"""Resolve client and project files against live evidence and native bank originals."""
import asyncio
from collections import defaultdict
import hashlib
import re
from pathlib import PureWindowsPath
from urllib.parse import quote

import httpx
from fastapi.responses import Response

from workspace import client_index, parties, paseo_access as access, paseo_files as files, paseo_memory as memory
from workspace import dialog_attachments
from workspace.paseo_clients import directory, registered, text_locations


FILE_ID = re.compile(r'(?<![\w-])file-[0-9a-f]{64}(?![\w-])')
EXTENSIONS = r'pdf|docx?|xlsx?|xlsm|pptx?|dwg|dxf|jpe?g|png|zip|txt|md'
MENTION = re.compile(
    r'(?:[«„“"\x60|]|(?:^|\b(?:файл|вложение|filename|attachment)\s*[:=])\s*)'
    r'(?P<name>[^«»„“”"\x60|\n/\\<>]{1,200}?\.(?:' + EXTENSIONS + r'))'
    r'(?=\s*(?:[»”"\x60|,;)]|$))', re.I | re.M)
LIST_ROW = re.compile(r'^\s*(?:[-*•]\s+|\d{1,3}[.)]\s+|\||(?:основной\s+)?адресат\b)', re.I)
GENERIC = {'кп', 'тп', 'ткп', 'смета', 'предложение', 'коммерческое', 'коммерч', 'расчет', 'расчёт',
           'файл', 'проект', 'счет', 'счёт', 'копия', 'итог', 'новый', 'финал', 'для', 'от', 'вариант',
           'pdf', 'xlsx', 'docx', 'quote', 'proposal', 'estimate', 'offer', 'copy', 'final', 'file'}
MEDIA = {'.pdf': 'application/pdf', '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
         '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', '.txt': 'text/plain'}


def context(data):
    if not isinstance(data, dict):
        access.fail(400, 'invalid_request')
    scope = {k: data.get(k, '') for k in ('client', 'project', 'dialog')}
    if (any(not isinstance(v, str) or len(v) > 160 for v in scope.values())
            or not (scope['client'] or scope['project'])
            or scope['project'] and not memory.PROJECT_ID.fullmatch(scope['project'])):
        access.fail(400, 'invalid_request')
    return scope


def permissions(s, who, scope):
    client, pid, dialog = scope['client'], scope['project'], scope['dialog']
    full, projects = memory.select_projects(s, who, client, pid or None, dialog)
    if pid:
        projects = {pid: projects[pid]}
    # Use the names and versions operators see in the linked order.
    versions = {}
    for job in files.targets(s):
        lead = s['leads'].get(job['dialog'])
        if (job['test'] or not lead or not client or lead.get('paseo_client') != client
                or not access.can_view(who, lead) or (dialog and dialog != job['dialog'])):
            continue
        for version in job.get('versions', {}).values():
            if version['state'] != 'ready' or (pid and version.get('memory_project') != pid):
                continue
            for kind, doc_id in version['originals'].items():
                stem = PureWindowsPath(version['name']).stem
                versions[doc_id] = f"{stem}-v{version['number']}.{kind}"
    for row in access.registry(s).get('dialog_attachments', {}).values():
        lead = s['leads'].get(row['dialog'])
        if (row['state'] == 'archived' and lead and client and lead.get('paseo_client') == client
                and (not row.get('client') or row['client'] == client) and access.can_view(who, lead)
                and (not dialog or dialog == row['dialog']) and (not pid or pid == row.get('project'))):
            versions[dialog_attachments.document(row)] = row['name']
    return full, projects, versions, parties.settings(s), registered(s)


def customer_passage(text, start, end, others):
    """A list of mail recipients can mention many different customers' proposals."""
    # Another customer with an unchecked or overlapping location cannot be disambiguated.
    if any(not span or span[0] < end and start < span[1] for span in others):
        return ''
    left = text.rfind('\n', 0, start) + 1
    right = text.find('\n', end)
    right = len(text) if right < 0 else right
    line = text[left:right]
    if ('\n' not in line and len(line) <= 1500 and LIST_ROW.match(line)
            and all(span[1] <= left or right <= span[0] for span in others)):
        return line
    return text[start:end]


def distinctive(name):
    words = re.findall(r'[^\W_]+', PureWindowsPath(name).stem.casefold())
    return any(len(w) >= 3 and any(c.isalpha() for c in w) and w not in GENERIC for w in words)


class Matches:
    def __init__(self, originals):
        self.originals = {v['id']: v for v in originals}
        self.names = defaultdict(list)
        for item in originals:
            # Workstation files have their own order access rules.
            if not item['id'].startswith('workspace-'):
                self.names[item['name'].casefold()].append(item['id'])
        # An original name can itself contain quotes, e.g. КП для «Отеля».pdf.
        names = '|'.join(re.escape(n) for n in sorted(self.names, key=len, reverse=True))
        self.quoted_names = re.compile(r'[«„“"\x60|]\s*(' + names + r')\s*(?=[»”"\x60|])', re.I) if names else None
        self.found = {}
        self.mentions = {}

    def add(self, doc_id, name=None):
        original = self.originals.get(doc_id)
        if original:
            self.found[doc_id] = dict(original, name=name or original['name'])

    def named(self, name, shared=False):
        key = name.casefold()
        candidates = self.names.get(key, [])
        if not shared and len(candidates) == 1 and distinctive(name):
            self.add(candidates[0])
        else:
            reason = 'shared' if shared else 'ambiguous' if candidates else 'missing'
            self.mentions[key] = {'name': name, 'reason': reason}

    def passage(self, text, shared=False):
        for identifier in FILE_ID.findall(text):
            if shared:
                item = self.originals.get(identifier)
                if item:
                    self.named(item['name'], shared=True)
            else:
                self.add(identifier)
        names = {m['name'].strip() for m in MENTION.finditer(text)}
        if self.quoted_names:
            names.update(self.quoted_names.findall(text))
        for name in sorted(names):
            self.named(name, shared)

    def metadata(self, meta):
        for field in ('file_id', 'original_file_id', 'profile_file_id', 'library_file_id'):
            value = meta.get(field)
            if isinstance(value, str) and FILE_ID.fullmatch(value):
                self.add(value)
        for field in ('filename', 'xlsx_path', 'source_workbook'):
            value = meta.get(field)
            if isinstance(value, str) and '://' not in value:
                name = PureWindowsPath(value).name
                if re.fullmatch(r'[^<>\x00-\x1f]{1,240}\.(?:'+EXTENSIONS+r')', name, re.I):
                    sha = meta.get('xlsx_sha256') if field in ('xlsx_path','source_workbook') else meta.get('sha256')
                    if isinstance(sha, str) and re.fullmatch('[a-fA-F0-9]{64}', sha):
                        exact = next((v for v in self.originals.values() if v['sha256'] == sha.lower()
                                      and not v['id'].startswith('workspace-')), None)
                        if exact:
                            self.add(exact['id'])
                        else:
                            self.mentions[name.casefold()] = {'name': name, 'reason': 'missing'}
                    else:
                        self.named(name)

    def unresolved(self):
        present = {item['name'].casefold() for item in self.found.values()}
        return [self.mentions[k] for k in sorted(self.mentions) if k not in present or len(self.names.get(k, [])) > 1
                or self.mentions[k]['reason'] == 'shared']

    def customer_source(self, doc, ref, others):
        if not ref.get('content_hash') or ref['content_hash'] != doc.get('content_hash'):
            return
        raw = doc.get('original_text') or ''
        if 'span' in ref:
            field = ref['field']
            source = raw if field == 'text' else client_index.fields(doc).get(field)
            start, end = ref['span']
            if not source or source[start:end] != ref['text']:
                return
        doc_id = doc['id']
        if doc_id in self.originals:
            if doc_id not in self.found:
                self.add(doc_id)
            return
        meta = doc.get('document_metadata') or {}
        if FILE_ID.fullmatch(doc_id):
            # A missing immutable original cannot be replaced by another copy with the same name.
            self.metadata({'filename': meta.get('filename'), 'sha256': doc_id[5:]})
            return
        for start, end, excerpt in text_locations(ref):
            if 0 <= start < end <= len(raw) and raw[start:end] == excerpt:
                passage = customer_passage(raw, start, end, others)
                self.passage(passage or excerpt, shared=not passage)
        if not others:
            self.metadata(meta)


async def related(state, scope, grants):
    full, projects, versions, _, _ = grants
    direct = full and bool(scope['client']) and not scope['project']
    refs, others = {}, defaultdict(list)
    if direct:
        cards = await directory.for_state(state)
        if scope['client'] not in cards and not projects and not versions:
            access.fail(404, 'client_missing')
        refs = {r['document_id']: r for r in directory.references.get(scope['client'], {}).values()}
        for client, group in directory.references.items():
            if client != scope['client']:
                for r in group.values():
                    if r['document_id'] in refs:
                        others[r['document_id']].extend([pos[:2] for pos in text_locations(r)] or [None])

    manifest = (await files.bridge('GET', 'originals')).json()
    matches = Matches(manifest)
    for doc_id, name in versions.items():
        matches.add(doc_id, name)
    assigned = defaultdict(list)
    for p in projects.values():
        for doc_id in p['documents']:
            if doc_id not in p.get('sections', {}) and (doc_id in matches.originals or full and doc_id in p.get('binding_spans', {})):
                assigned[doc_id].append(p)
    async with httpx.AsyncClient(timeout=25, trust_env=False) as c:
        # Read every related source, independently of the six excerpts shown in a card.
        ids = sorted(set(refs) | set(assigned))
        for offset in range(0, len(ids), 8):
            batch = ids[offset:offset+8]
            docs = await asyncio.gather(*(client_index.original(c, {'id': k}) for k in batch))
            for doc_id, doc in zip(batch, docs):
                if not doc:
                    continue
                for project in assigned[doc_id]:
                    if not memory.admitted(doc, project):
                        continue
                    matches.add(doc_id, versions.get(doc_id))
                    if full and doc_id not in matches.originals:
                        text = doc.get('original_text') or ''
                        for bounds in project.get('binding_spans', {}).get(doc_id, {}).values():
                            if (isinstance(bounds, list) and len(bounds) == 2 and all(type(n) is int for n in bounds)
                                    and 0 <= bounds[0] < bounds[1] <= min(len(text), bounds[0]+320)):
                                matches.passage(text[bounds[0]:bounds[1]])
                ref = refs.get(doc_id)
                if ref:
                    matches.customer_source(doc, ref, others[doc_id])
        if full:
            for project in projects.values():
                for section in project.get('sections', {}).values():
                    passage = await memory.archive_passage(c, section)
                    if passage:
                        matches.passage(passage)
    return matches


async def listing(store, auth, data):
    scope = context(data)
    s = store.read()
    who, _ = access.identity(s, auth)
    grants = permissions(s, who, scope)
    matches = await related(s, scope, grants)
    rows = []
    with store.transaction() as current:
        person, device = access.identity(current, auth)
        if person['id'] != who['id'] or grants != permissions(current, person, scope):
            access.fail(409, 'source_changed')
        tickets = access.active_tickets(current)
        for item in sorted(matches.found.values(), key=lambda v: (v['name'].casefold(), v['id'])):
            ticket = access.issue_ticket(tickets, person, device, scope=scope, original=item['id'], sha256=item['sha256'])
            rows.append({'key': access.digest(item['id']), 'name': item['name'], 'size': item['size'],
                         'path': '/paseo/original/'+ticket})
    return {'files': rows, 'mentions': matches.unresolved()}


async def download(store, ticket):
    state = store.read()
    entry, who, _ = access.ticket_identity(state, ticket)
    doc_id = entry.get('original')
    if not doc_id:
        access.fail(404, 'ticket_expired')
    scope = entry['scope']
    grants = permissions(state, who, scope)
    result = await files.bridge('POST', 'original', data=doc_id.encode(), timeout=60)
    matches = await related(state, scope, grants)
    item = matches.found.get(doc_id)
    if not item or item['sha256'] != entry['sha256'] or hashlib.sha256(result.content).hexdigest() != item['sha256']:
        access.fail(404, 'original_unavailable')
    with store.transaction() as current:
        _, person, _ = access.ticket_identity(current, ticket)
        if permissions(current, person, scope) != grants:
            access.fail(404, 'original_unavailable')
    name = item['name']
    ext = PureWindowsPath(name).suffix.lower()
    inline = ext == '.pdf' and b'%PDF-' in result.content[:1024]
    mime = MEDIA.get(ext, 'application/octet-stream') if inline or ext != '.pdf' else 'application/octet-stream'
    disposition = 'inline' if inline else 'attachment'
    return Response(result.content, media_type=mime, headers={
        'Content-Disposition': disposition + "; filename*=UTF-8''" + quote(name, safe=''),
        'Cache-Control': 'private, no-store', 'Referrer-Policy': 'no-referrer', 'X-Content-Type-Options': 'nosniff'})
