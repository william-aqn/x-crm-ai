"""Verified source excerpts and object-scoped corporate memory for Paseo."""
import asyncio
from collections import Counter, deque
from datetime import date
import json
import re
from urllib.parse import quote

import httpx

from workspace.messenger_sources import DOCUMENT_PREFIXES
from workspace import catalog_revisions, parties, paseo_access as access
from workspace.paseo_clients import BASE, directory, excerpt
from workspace import client_index


BANK = 'x-crm-ai'
ROOT = BASE.rsplit('/banks/', 1)[0]
PROJECT_ID = re.compile(r'^[a-f0-9]{32}$')
UUID = re.compile(r'^[0-9a-fA-F-]{36}$')
MODEL_QUERY = (
    'На чём мы остановились по этому объекту? Назови оборудование, последнюю документированную стадию, '
    'согласованные условия и следующий открытый вопрос. Указывай даты и редакции, если они есть. '
    'Предложение цены и факт согласования различай по документам. Если подтверждения нет, прямо скажи об этом. '
    'Пиши по-русски, кратко, опирайся только на факты этого объекта. Приведи основания.'
)
project_lock = asyncio.Lock()


def projects(s):
    return access.registry(s).setdefault('memory_projects', {})


def scope(project):
    return 'xcrm-object:' + project['id']


def project_client(s, project):
    name = project.get('customer_name')
    if name and (not parties.possible_name(name) or parties.Group(parties.settings(s)).identify(name, project.get('customer_inn')) is not False):
        return ''
    return project['client']


def visible(s, who, project):
    return who['role'] in access.FULL or bool(project_client(s, project)) and any(
        lead.get('paseo_project') == project['id'] and lead.get('paseo_client') == project['client']
        and access.can_view(who, lead) for lead in s['leads'].values())


def select_projects(s, who, client, project_id=None, dialog=None):
    full = who['role'] in access.FULL
    if not full and (not client or not any(lead.get('paseo_client') == client and access.can_view(who, lead)
                                           for lead in s['leads'].values())):
        access.fail(404, 'client_missing')
    allowed = {key: p for key, p in projects(s).items() if project_client(s, p) == client and visible(s, who, p)}
    if dialog:
        lead = access.visible_lead(s, who, dialog)
        if lead.get('paseo_client') != client:
            access.fail(404, 'client_missing')
        if not full:
            allowed = {key: p for key, p in allowed.items() if key == lead.get('paseo_project')}
    if project_id is not None and project_id not in allowed:
        access.fail(404, 'project_missing')
    return full, allowed


def selection(store, auth, client, project_id=None, dialog=None):
    with store.transaction() as s:
        who, _ = access.identity(s, auth)
        return select_projects(s, who, client, project_id, dialog)


def source_excerpt(raw, hint):
    """Return a contiguous source passage centered on a matching phrase or group of terms."""
    raw = str(raw or '').strip()
    if not raw:
        return ''
    if len(raw) <= 400:
        return raw
    words = {w.casefold() for w in re.findall(r'[\w-]+', hint) if len(w) >= 4 or any(c.isdigit() for c in w)}
    weights = {word: 2 if any(c.isdigit() for c in word) else 1 for word in words}
    hits, counts = deque(), Counter()
    start = best_score = score = 0
    for match in re.finditer(r'[\w-]+', raw):
        word = match[0].casefold()
        if word not in weights or len(word) > 400:
            continue
        while hits and match.end()-hits[0][0] > 400:
            _, old = hits.popleft()
            counts[old] -= 1
            if not counts[old]:
                score -= weights[old]
        hits.append((match.start(), word))
        if not counts[word]:
            score += weights[word]
        counts[word] += 1
        if score > best_score:
            best_score = score
            padding = (400 - (match.end()-hits[0][0])) // 2
            start = max(0, min(hits[0][0]-padding, len(raw)-400))
    return raw[start:start + 400].strip()


async def read(c, url, **params):
    res = await c.get(url, params=params)
    if res.status_code == 404:
        return None
    res.raise_for_status()
    return res.json()


def admitted(doc, project):
    if not doc or doc.get('bank_id') != BANK:
        return False
    if project is None:
        return True
    expected = project.get('source_hashes', {}).get(doc.get('id'))
    if expected and expected != doc.get('content_hash'):
        return False
    meta = doc.get('document_metadata') or {}
    known = doc.get('id') in project.get('documents', []) or (
        str(doc.get('id', '')).startswith(('workspace-paseo-', *DOCUMENT_PREFIXES)) and meta.get('xcrm_project') == project['id'])
    return known and scope(project) in (doc.get('tags') or [])


async def archive_passage(c, section):
    parent = await read(c, BASE+'/documents/'+quote(section['parent'], safe=''))
    if not parent or parent.get('bank_id') != BANK or parent.get('content_hash') != section['hash']:
        return None
    text = parent.get('original_text') or ''
    start, end = section['span']
    if not 0 <= start < end <= min(start+320, len(text)):
        return None
    return text[start:end]


async def evidence(c, ref, project=None):
    identifier = ref.get('id', '')
    if identifier == ref.get('document_id') and not ref.get('chunk_id'):
        if not identifier or project is not None:
            return None
        doc = await read(c, BASE + '/documents/' + quote(identifier, safe=''))
        if (not admitted(doc, None) or doc.get('id') != identifier or
                ref.get('content_hash') and doc.get('content_hash') != ref['content_hash']):
            return None
        meta = doc.get('document_metadata') or {}
        if 'span' in ref:
            field = ref['field']
            source = doc.get('original_text','') if field=='text' else client_index.fields(doc).get(field,'')
            start,end = ref['span']
            if not isinstance(source,str) or source[start:end] != ref['text']:
                return None
            label = 'Метка клиента' if field.startswith('customer_tag_') else field
            snippet = ref['text'] if field=='text' else label+' · '+ref['text']
        else:
            snippet = source_excerpt(doc.get('original_text'), ref['text'])
        if not snippet:
            return None
        return {'source': access.digest(identifier), 'title': excerpt(meta.get('filename') or ref['text'], 140),
                'page': 0, 'date': ref['date'], 'fact': ref['text'], 'excerpt': snippet}
    if not UUID.fullmatch(identifier):
        return None
    fact = await read(c, BASE + '/memories/' + quote(identifier, safe=''))
    if not fact or fact.get('invalidated_at') or fact.get('state') in ('retracted', 'invalidated'):
        return None
    doc_id, chunk_id = fact.get('document_id'), fact.get('chunk_id')
    if not doc_id or not chunk_id or ref.get('document_id', doc_id) != doc_id:
        return None
    if project and scope(project) not in (fact.get('tags') or []):
        return None
    doc, chunk = await asyncio.gather(
        read(c, BASE + '/documents/' + quote(doc_id, safe='')),
        read(c, ROOT + '/chunks/' + quote(chunk_id, safe='')))
    if not admitted(doc, project) or not chunk or chunk.get('bank_id') != BANK or chunk.get('document_id') != doc_id:
        return None
    metadata = doc.get('document_metadata') or {}
    title = metadata.get('filename') or metadata.get('title') or doc.get('file_original_name')
    key = access.digest(doc_id)
    section = (project or {}).get('sections', {}).get(doc_id)
    if section:
        passage = await archive_passage(c, section)
        if not passage or passage != doc.get('original_text'):
            return None
        key = access.digest(section['parent'])
    return {'source': key, 'title': excerpt(title or ('Документ ' + key[:8]), 140),
            'page': int(chunk.get('chunk_index') or 0) + 1,
            'date': str(fact.get('occurred_start') or fact.get('date') or '')[:10],
            'fact': excerpt(fact.get('text'), 450), 'excerpt': source_excerpt(chunk.get('chunk_text'), fact.get('text', ''))}


def fact_refs(based):
    if not isinstance(based, dict) or any(based.get(k) for k in ('opinion', 'observation', 'observations', 'mental_models', 'mental-models')):
        return []
    refs = {}
    for kind in ('world', 'experience', 'memories'):
        for value in based.get(kind) or []:
            if (not isinstance(value, dict) or not UUID.fullmatch(str(value.get('id', '')))
                    or value.get('type', 'world') not in ('world', 'experience')):
                return []
            refs[value['id']] = {'id': value['id']}
    return list(refs.values())


async def checked_sources(c, refs, project=None, *, require_all=False):
    results = []
    seen = set()
    for i in range(0, min(len(refs), 60 if require_all else 15), 5):
        batch = await asyncio.gather(*(evidence(c, ref, project) for ref in refs[i:i+5]))
        if require_all and any(v is None or not v['excerpt'] for v in batch):
            return []
        for v in batch:
            if v and v['excerpt'] and (v['source'], v['page'], v['fact']) not in seen:
                seen.add((v['source'], v['page'], v['fact']))
                results.append(v)
        if len(results) >= 6 and not require_all:
            break
    if require_all and len(refs) > 60:
        return []
    return results[:6]


def model_url(project):
    return BASE + '/mental-models/xcrm-' + project['id']


async def bind_document(c, p, doc_id, store=None):
    if store is None:
        return await _tag_document(c, p, doc_id)
    async with catalog_revisions.source_lock(store, write=True):
        return await _tag_document(c, p, doc_id, store)


async def _tag_document(c, p, doc_id, store=None):
    url = BASE + '/documents/' + quote(doc_id, safe='')
    doc = await read(c, url)
    if not doc or doc.get('bank_id') != BANK:
        access.fail(404, 'source_missing')
    reviewed_hash = p.get('source_hashes', {}).get(doc_id)
    if reviewed_hash and reviewed_hash != doc.get('content_hash'):
        access.fail(409, 'source_changed')
    tag = scope(p)
    tags = doc.get('tags') or []
    if any(t.startswith('xcrm-object:') and t != tag for t in tags):
        access.fail(409, 'source_has_project')
    if tag not in tags or doc.get('observation_scopes') != [[tag]]:
        merged = list(dict.fromkeys([*tags, tag]))
        res = await c.patch(url, json={'tags': merged, 'observation_scopes': [[tag]]})
        res.raise_for_status()
        current = await read(c, url)
        if (not current or not set(merged).issubset(current.get('tags') or [])
                or doc.get('content_hash') != current.get('content_hash')):
            access.fail(409, 'source_changed')
        if store is not None and set(current.get('tags') or []) == set(merged):
            catalog_revisions.remember(store, doc, current)


async def ensure_model(c, p):
    current = await read(c, model_url(p), detail='content')
    tag = scope(p)
    if current:
        if (current.get('tags') != [tag] or (current.get('trigger') or {}).get('tags_match') != 'all_strict'
                or current.get('source_query') != MODEL_QUERY):
            access.fail(409, 'model_scope_changed')
        return
    res = await c.post(BASE+'/mental-models', json={
        'id': 'xcrm-'+p['id'], 'name': p['name'], 'source_query': MODEL_QUERY, 'tags': [tag], 'max_tokens': 450,
        'trigger': {'tags_match': 'all_strict', 'fact_types': ['world', 'experience'],
                    'exclude_mental_models': True, 'include_chunks': True, 'refresh_after_consolidation': True},
    })
    res.raise_for_status()


async def provision(store, client, name, source, *, auth=None):
    # Called by the authenticated owner route or by a local operator inside workspace.
    name = access.clean(name, 140)
    with store.transaction() as s:
        if auth is not None:
            access.admin(access.identity(s, auth)[0])
        config = parties.settings(s)
    cards = await directory.for_state(s)
    if client not in cards:
        access.fail(404, 'client_missing')
    candidates = {v['document_id'] for v in directory.references.get(client, {}).values()
                  if access.digest(v['document_id']) == source}
    if len(candidates) != 1:
        access.fail(404, 'source_missing')
    doc_id = candidates.pop()
    pid = access.digest(client+'\n'+' '.join(name.casefold().split()))[:32]
    async with project_lock:
        with store.transaction() as s:
            if parties.settings(s) != config:
                access.fail(409, 'companies_changed')
            if auth is not None:
                access.admin(access.identity(s, auth)[0])
            registry = projects(s)
            for other in registry.values():
                if other['id'] != pid and doc_id in other['documents']:
                    access.fail(409, 'source_has_project')
            p = registry.setdefault(pid, {'id': pid, 'client': client, 'name': name, 'documents': []})
            p.setdefault('customer_name', cards[client]['name'])
            if doc_id not in p['documents']:
                p['documents'].append(doc_id)
        # The reservation survives transient failures. Repeating the same request
        # completes the two idempotent operations with the same model/source IDs.
        async with httpx.AsyncClient(timeout=50, trust_env=False) as c:
            await bind_document(c, p, doc_id, store)
            await ensure_model(c, p)
    return {'id': pid}


def bind_dialog(store, auth, client, pid, dialog, revision):
    with store.transaction() as s:
        who, _ = access.identity(s, auth)
        access.admin(who)
        lead = access.visible_lead(s, who, dialog)
        project = projects(s).get(pid)
        if lead.get('paseo_client') != client or (pid and (not client or not project or project_client(s, project) != client)):
            access.fail(409, 'client_changed')
        if lead.get('paseo_project', '') == pid:
            return {'ok': True}
        from workspace import telegram_inbox as inbox
        if revision != lead.get('inbox_revision', 0):
            access.fail(409, 'dialog_changed')
        lead['paseo_project'] = pid
        inbox.touch(lead)
        return {'ok': True}


async def project_summary(c, project):
    result = {'id': project['id'], 'name': project['name'], 'summary': '', 'updated': '',
              'stale': False, 'sources': []}
    model = await read(c, model_url(project), detail='full')
    if not model or not model.get('content') or not model.get('last_refreshed_at'):
        return result
    trigger = model.get('trigger') or {}
    if model.get('tags') != [scope(project)] or trigger.get('tags_match') != 'all_strict':
        return result
    refs = fact_refs((model.get('reflect_response') or {}).get('based_on'))
    sources = await checked_sources(c, refs, project, require_all=True)
    if sources:
        result.update(summary=str(model['content'])[:4000], updated=model['last_refreshed_at'],
                      stale=bool(model.get('is_stale') or model.get('last_refresh_failed_at')), sources=sources)
    return result


async def card_detail(store, auth, client, dialog=None):
    full, allowed = selection(store, auth, client, dialog=dialog)
    state = store.read()
    config = parties.settings(state)
    cards = await directory.for_state(state)
    if client not in cards and not allowed:
        access.fail(404, 'client_missing')
    refs = sorted(directory.references.get(client, {}).values(), key=lambda v: v['date'], reverse=True)
    async with httpx.AsyncClient(timeout=20, trust_env=False) as c:
        sources = await checked_sources(c, refs) if full else []
        summaries = [await project_summary(c, p) for p in allowed.values()]
    still_full, live = selection(store, auth, client, dialog=dialog)
    if config != parties.settings(store.read()):
        access.fail(409, 'companies_changed')
    return {'sources': sources if still_full else [], 'projects': [s for s in summaries if s['id'] in live]}


def archive_clients(s, rows):
    """A customer's name comes from a reviewed source. An unknown buyer gets no customer card."""
    merged = dict(rows)
    for p in projects(s).values():
        if p.get('customer_name') and project_client(s, p) and p['client'] not in rows:
            card = merged.setdefault(p['client'], {'id': p['client'], 'name': p['customer_name'], 'summary': '', 'sources': 0, 'last': ''})
            card['summary'] = '\n'.join(filter(None,(card['summary'],p['name'])))
            card['sources'] += len(p['documents'])
    return merged


def archive_index(store, auth):
    with store.transaction() as s:
        access.admin(access.identity(s, auth)[0])
        registry = projects(s)
        try:
            report = json.loads((store.root / 'project-reconciliation.json').read_text(encoding='utf-8'))
        except FileNotFoundError:
            return {'updated': '', 'documents': [], 'projects': []}
        documents = [{key: row[key] for key in ('source', 'project', 'title', 'site', 'buyer', 'reason')} | {'sections': row.get('sections', [])}
                     for row in report['documents']]
        found = {row['project'] for row in documents if row['project']}
        found.update(pid for row in documents for pid in row['sections'])
        items = []
        group = parties.Group(parties.settings(s))
        for key, p in registry.items():
            if key not in found:
                continue
            name = p.get('customer_name', '')
            own = bool(name and group.own(name,p.get('customer_inn')))
            client = project_client(s,p)
            items.append({'id':key,'name':p['name'],'client':client,'customer':name if client or own else '', 'own_buyer':own})
        return {'updated': report['updated'], 'documents': documents,
                'projects': sorted(items, key=lambda p: p['name'].casefold())}


async def archive_summary(store, auth, pid):
    def lookup():
        with store.transaction() as s:
            access.admin(access.identity(s, auth)[0])
            project = projects(s).get(pid)
            if not project:
                access.fail(404, 'project_missing')
            return project, parties.settings(s)
    project, config = lookup()
    group = parties.Group(config)
    async with httpx.AsyncClient(timeout=25, trust_env=False) as c:
        result = await project_summary(c, project)
        bindings = []
        for doc_id, spans in project.get('binding_spans', {}).items():
            doc = await read(c, BASE+'/documents/'+quote(doc_id, safe=''))
            if not admitted(doc, project):
                continue
            original = doc.get('original_text') or ''
            passages = {}
            for key in ('site', 'buyer'):
                bounds = spans.get(key)
                if (isinstance(bounds, list) and len(bounds) == 2 and all(type(v) is int for v in bounds)
                        and 0 <= bounds[0] < bounds[1] <= min(len(original), bounds[0]+320)):
                    passages[key] = original[bounds[0]:bounds[1]]
            if passages:
                side = parties.direction(group, parties.document_parties(doc.get('document_metadata'), original), original)
                bindings.append({'source': access.digest(doc_id), 'site': passages.get('site', ''), 'buyer': passages.get('buyer', ''), 'direction': side})
        for section in project.get('sections', {}).values():
            passage = await archive_passage(c, section)
            if passage:
                bindings.append({'source': access.digest(section['parent']), 'site': passage, 'buyer': '',
                                 'direction': parties.direction(group, parties.document_parties({}, passage), passage)})
        result['bindings'] = bindings
    if lookup() != (project, config):
        access.fail(409, 'source_changed')
    return result


def window(data):
    try:
        start = date.fromisoformat(data['from']) if data.get('from') else None
        end = date.fromisoformat(data['to']) if data.get('to') else None
    except (ValueError, TypeError):
        access.fail(400, 'invalid_dates')
    if start and end and start > end:
        access.fail(400, 'invalid_dates')
    return start, end


async def ask(store, auth, data):
    client, pid = data.get('client'), data.get('project')
    if not isinstance(client, str) or not isinstance(pid, str) or not PROJECT_ID.fullmatch(pid):
        access.fail(400, 'invalid_project')
    _, allowed = selection(store, auth, client, pid)
    p = allowed[pid]
    question = access.clean(data.get('query'), 600)
    start, end = window(data)
    mode = data.get('mode')
    if mode not in ('recall', 'reflect') or mode == 'reflect' and (start or end):
        access.fail(400, 'invalid_memory_query')
    scoped = {'query': question, 'tags': [scope(p)], 'tags_match': 'all_strict', 'budget': 'mid'}
    async with httpx.AsyncClient(timeout=100, trust_env=False) as c:
        if mode == 'reflect':
            params = dict(scoped, fact_types=['world', 'experience'], exclude_mental_models=True,
                          include={'facts': {}}, max_tokens=500)
            res = await c.post(BASE + '/reflect', json=params)
            res.raise_for_status()
            result = res.json()
            sources = await checked_sources(c, fact_refs(result.get('based_on')), p, require_all=True)
            text = excerpt(result.get('text'), 4000) if sources else ''
        else:
            params = dict(scoped, types=['world', 'experience'], max_tokens=4096)
            if start and end:
                params['temporal_window'] = {'start': start.isoformat()+'T00:00:00Z',
                                             'end': end.isoformat()+'T23:59:59.999999Z'}
            res = await c.post(BASE + '/memories/recall', json=params)
            res.raise_for_status()
            def in_period(v):
                if not (start or end):
                    return True
                low = str(v.get('occurred_start') or v.get('mentioned_at') or '')[:10]
                high = str(v.get('occurred_end') or low)[:10]
                return bool(low) and (not start or high >= start.isoformat()) and (not end or low <= end.isoformat())
            refs = [v for v in res.json()['results'] if in_period(v)]
            sources = await checked_sources(c, refs, p)
            text = ''
    selection(store, auth, client, pid)
    return {'text': text, 'sources': sources}
