"""Incremental, source-bound sales-party evidence from the corporate Hindsight bank."""
import asyncio
import fcntl
import hashlib
import json
import logging
import re
from pathlib import Path
from urllib.parse import quote

import httpx

from workspace.messenger_sources import DOCUMENT_PREFIXES
from workspace import parties
from workspace.client_schema import Checks, EXTRACT, Findings, REVIEW
from workspace.state import atomic


BASE = 'http://hindsight:8888/v1/default/banks/x-crm-ai'
ANALYSIS = 'http://hindsight:8888/ext/internal/paseo/directory/'
BUYER_FIELDS = {*parties.ROLE_FIELDS['buyer'], 'client_name', 'customer_name', 'buyer_name', 'bill_to',
                'конечный заказчик', 'наименование заказчика'}
CONTEXT_FIELDS = BUYER_FIELDS | set(parties.ROLE_FIELDS['seller']) | {
    'recipient', 'counterparty', 'contact', 'object', 'building', 'project', 'filename', 'title', 'type',
    'status', 'sent', 'source', 'buyer_inn', 'customer_inn', 'client_inn', 'supplier_inn',
    'quote_status', 'document_status', 'request_status', 'commercial_proposal', 'supplier_quote','procurement'}
KINDS = ('customer', 'prospect', 'alias')
EXTRACTION_VERSION = hashlib.sha256(('1'+EXTRACT).encode()).hexdigest()
VERSION = hashlib.sha256(('2'+EXTRACT+REVIEW).encode()).hexdigest()
WINDOW = 18000
OVERLAP = 800


def fields(doc):
    result = {k.casefold(): v for k,v in (doc.get('document_metadata') or {}).items()
              if k.casefold() in CONTEXT_FIELDS and isinstance(v,str) and 0 < len(v) <= 800}
    values = set()
    for tag in doc.get('tags') or []:
        prefix,sep,value = tag.partition(':')
        if sep and prefix.casefold() in BUYER_FIELDS and 0 < len(value.strip()) <= 160:
            values.add(value.strip())
    for i,value in enumerate(sorted(values)):
        # Slugs and IDs help interpret an original, but cannot supply a display name on their own.
        readable = re.search(r'[А-Яа-яЁё]',value) or (value[:1].isupper() and ' ' in value)
        prefix = 'customer_tag' if readable and parties.possible_name(value) else 'customer_id_tag'
        result[f'{prefix}_{i}'] = value
    return result


def buyer_field(field):
    return field in BUYER_FIELDS or bool(re.fullmatch(r'customer_tag_[0-9]+',field))


def fingerprint(doc, config, version=VERSION):
    data = [version, doc['id'], doc.get('content_hash'), fields(doc), config['companies']]
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def eligible(identifier):
    # Archive sections repeat a passage of their parent original.
    return not identifier.startswith(('workspace-archive-part-', *DOCUMENT_PREFIXES))


async def original(c, item):
    docid = item['id']
    res = await c.get(BASE+'/documents/'+quote(docid, safe=''))
    if res.status_code == 404:
        return None
    res.raise_for_status()
    doc = res.json()
    if doc.get('id') == docid and doc.get('bank_id') == 'x-crm-ai':
        return doc
    return None


def span(text, value):
    index = text.find(value)
    if index >= 0 and value:
        return [index, index+len(value)]
    if value.strip():
        match = re.search(r'\s+'.join(re.escape(w) for w in value.split()), text, re.I)
        if match:
            return list(match.span())
    return None


def anchor(doc, offset, part, item, group):
    meta = fields(doc)
    name, field, quote_text = item.name.strip(), item.field, item.quote.strip()
    if not (2 <= len(name) <= 160 and 2 <= len(quote_text) <= 600 and parties.possible_name(name)):
        return None
    if field != 'text' and not buyer_field(field):
        return None
    source = part if field == 'text' else meta.get(field,'')
    bounds = span(source, quote_text)
    if not bounds:
        return None
    passage = source[bounds[0]:bounds[1]]
    if field == 'text' and (len(passage.strip()) < 9 or passage.strip() == meta.get('filename')):
        return None
    npos = span(passage,name)
    name_field = field
    if npos:
        name_pos = [i+bounds[0] for i in npos]
        if field == 'text':
            name_pos = [i+offset for i in name_pos]
    else:
        name_field = next((k for k,v in sorted(meta.items()) if buyer_field(k) and parties.party_key(v)==parties.party_key(name)), '')
        if not name_field:
            return None
        name_pos = [0,len(meta[name_field])]
    if field == 'text':
        bounds = [i+offset for i in bounds]
    inn = next((meta.get(k+'_inn','') for k in BUYER_FIELDS
                if meta.get(k) and parties.party_key(meta[k]) == parties.party_key(name) and meta.get(k+'_inn')), '')
    if group.identify(name,inn) is not False:
        return None
    return {'field':field,'span':bounds,'name_field':name_field,'name_span':name_pos,'kind':item.kind}


def materialize(doc, proof):
    meta = fields(doc)
    def passage(field, bounds):
        value = doc.get('original_text','') if field == 'text' else meta.get(field,'')
        start,end = bounds
        return value[start:end] if 0 <= start < end <= len(value) else ''
    name = passage(proof['name_field'],proof['name_span'])
    evidence = passage(proof['field'],proof['span'])
    if name and evidence and proof['kind'] in KINDS:
        return ' '.join(name.split()), evidence, proof['kind']
    return None


def checked_kind(verdict, value, meta, proof):
    if verdict not in KINDS or not value:
        return None
    name, passage, _ = value
    labeled = buyer_field(proof['field']) or any(buyer_field(k) and parties.party_key(v)==parties.party_key(name) for k,v in meta.items())
    explicit_alias = re.search(r'(?:клиент|заказчик|покупател|псевдоним|customer|buyer)',passage,re.I)
    if verdict=='alias' and not (labeled or explicit_alias):
        return None
    if verdict=='prospect' and not labeled and proof['field']=='text':
        # Hindsight retains Markdown tables and the underscores in attachment names.
        markup = r'[*_\x60#|«»„“”"]+'
        plain = re.sub(markup,' ',passage)
        plain_name = re.sub(markup,' ',name).strip()
        pos = span(plain,plain_name)
        if pos:
            before,after = plain[:pos[0]],plain[pos[1]:]
            # A job named on the cover or in the titles of two quote variants is not a recipient.
            name_pattern = r'\s+'.join(re.escape(w) for w in plain_name.split())
            recipient = re.search(r'\b(?:адресат|кому|получатель|клиент|заказчик|покупатель|для|в адрес)(?:\s*[:–—-]\s*|\s+)'+name_pattern+r'(?!\w)',plain,re.I)
            variant_pattern = r'(?<!\w)КП\s*[–—:-]?\s*'+name_pattern+r'\s+(с|без)\b'
            variant = {v.casefold() for v in re.findall(variant_pattern,plain,re.I)} == {'с','без'}
            cover = ('\n' in before and re.match(r'^\s*коммерческое\s+предложение\s+(?:на|по)\b',plain,re.I)
                     and re.match(r'\s*\(\s*(?:г\.|город\b|ул\.|улица\b|пос\.)',after,re.I))
            if not recipient and (variant or cover):
                return None
    if re.match(r'^(?:ул(?:ица|\.)?\s|квартир[аы]\s|жилой комплекс\b|жилой дом\b|дом\s*№?\s*\d|объект\s*[:№])',name,re.I):
        return 'alias' if labeled or verdict=='alias' and explicit_alias else None
    return verdict


def batches(items, weight):
    batch, size = [], 0
    for item in items:
        length = weight(item)
        if batch and (size+length > 24000 or len(batch) >= 12):
            yield batch
            batch, size = [], 0
        batch.append(item)
        size += length
    if batch:
        yield batch


def by_slot(rows, expected):
    result = {r.slot:r for r in rows}
    if len(result) != len(rows) or set(result) != set(expected):
        raise ValueError('directory_incomplete')
    return result


def payload(config, items):
    own = [row['name'] for row in config['companies']]
    input_text = json.dumps(items,ensure_ascii=False).casefold()
    for row in config['companies']:
        own.extend(a for a in row['aliases'] if a.casefold() in input_text)
    return {'own':list(dict.fromkeys(own)),'items':items}


def review_context(doc, proofs):
    raw = doc.get('original_text') or ''
    if len(raw) <= WINDOW:
        return raw
    windows = [(0,2000),(len(raw)-1000,len(raw))]
    for p in proofs:
        if p['field']=='text':
            start,end = p['span']
            windows.append((max(0,start-700),min(len(raw),end+700)))
    merged = []
    for start,end in sorted(windows):
        if merged and start<=merged[-1][1]:
            merged[-1][1]=max(merged[-1][1],end)
        else:
            merged.append([start,end])
    return '\n[…]\n'.join(raw[start:end] for start,end in merged)


class SourceIndex:
    def __init__(self, root):
        self.path = root / 'client-directory'
        self.wake = asyncio.Event()

    def record(self, identifier):
        return self.path / (hashlib.sha256(identifier.encode()).hexdigest()+'.json')

    def read_record(self, doc):
        try:
            return json.loads(self.record(doc['id']).read_text(encoding='utf-8'))
        except (FileNotFoundError, ValueError):
            return {}

    def load(self, doc, config):
        record = self.read_record(doc)
        if record.get('revision') == fingerprint(doc,config) and isinstance(record.get('proofs'),list):
            return record['proofs']
        return None

    async def infer(self, c, phase, payload):
        key = Path('/run/secrets/workspace_key').read_text().strip()
        res = await c.post(ANALYSIS+phase,headers={'authorization':'Bearer '+key},json=payload,timeout=250)
        res.raise_for_status()
        return (Findings if phase=='extract' else Checks).model_validate(res.json())

    async def extract(self, c, config, docs):
        group = parties.Group(config)
        records = {}
        pieces = []
        for doc in docs:
            revision = fingerprint(doc,config,EXTRACTION_VERSION)
            cached = self.read_record(doc)
            if cached.get('candidate_revision')==revision and isinstance(cached.get('candidates'),list):
                records[doc['id']] = cached
                continue
            records[doc['id']] = {'candidate_revision':revision,'candidates':[]}
            raw = doc.get('original_text') or ''
            for offset in range(0,max(1,len(raw)),WINDOW-OVERLAP):
                pieces.append((doc,offset,raw[offset:offset+WINDOW]))
                if offset+WINDOW >= len(raw):
                    break
        for batch in batches(pieces,lambda p:len(p[2])+sum(map(len,fields(p[0]).values()))):
            items = [{'slot':i,'fields':fields(d),'text':part} for i,(d,_,part) in enumerate(batch)]
            parsed = by_slot((await self.infer(c,'extract',payload(config,items))).items,range(len(items)))
            for i,(doc,offset,part) in enumerate(batch):
                candidates = records[doc['id']]['candidates']
                for item in parsed[i].parties:
                    proof = anchor(doc,offset,part,item,group)
                    if proof and proof not in candidates:
                        candidates.append(proof)
        self.path.mkdir(mode=0o700,parents=True,exist_ok=True)
        for identifier in {d['id'] for d,_,_ in pieces}:
            atomic(self.record(identifier),json.dumps(records[identifier]))
        return records

    async def process(self, c, config, docs):
        records = await self.extract(c,config,docs)
        proofs = {d['id']:[] for d in docs}
        checks = []
        for doc in docs:
            candidates = records[doc['id']]['candidates']
            for start in range(0,len(candidates),10):
                group = candidates[start:start+10]
                items = []
                for proof in group:
                    name,quote_text,_ = materialize(doc,proof)
                    items.append({'name':name,'field':proof['field'],'quote':quote_text})
                checks.append((doc,group,{'fields':fields(doc),'text':review_context(doc,group),'candidates':items}))
        for batch in batches(checks,lambda row:len(json.dumps(row[2],ensure_ascii=False))):
            items = [{**item,'slot':i} for i,(_,_,item) in enumerate(batch)]
            checked = by_slot((await self.infer(c,'review',payload(config,items))).items,range(len(items)))
            for i,(doc,group,_) in enumerate(batch):
                decisions = checked[i].decisions
                if sorted(v.index for v in decisions)!=list(range(len(group))):
                    raise ValueError('directory_incomplete_review')
                for decision in decisions:
                    proof = group[decision.index]
                    kind = checked_kind(decision.verdict,materialize(doc,proof),fields(doc),proof)
                    if kind:
                        verified = {**proof,'kind':kind}
                        if verified not in proofs[doc['id']]:
                            proofs[doc['id']].append(verified)
        for doc in docs:
            record = {**records[doc['id']],'revision':fingerprint(doc,config),'proofs':proofs[doc['id']]}
            atomic(self.record(doc['id']),json.dumps(record))

    async def sync(self, c, inventory, config, changed):
        self.path.mkdir(mode=0o700,parents=True,exist_ok=True)
        with (self.path / '.scan.lock').open('a') as lock:
            try:
                fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            pending = [v for v in inventory if eligible(v['id']) and self.load(v,config) is None]
            await self.fill(c,pending,config,changed)

    async def fill(self, c, pending, config, changed):
        limits = asyncio.Semaphore(2)
        async def process(items):
            async with limits:
                docs = [doc for item in items if (doc := await original(c,item)) is not None]
                await self.process(c,config,docs)
                changed()
        jobs = [process(batch) for batch in batches(pending,lambda v:int(v.get('text_length') or 1))]
        results = await asyncio.gather(*jobs,return_exceptions=True)
        if any(isinstance(r,Exception) for r in results):
            raise RuntimeError('directory_scan_incomplete')

    async def run(self, store, changed):
        from workspace.paseo_clients import pages
        while True:
            self.wake.clear()
            delay = 300
            try:
                async with httpx.AsyncClient(timeout=30,trust_env=False) as c:
                    await self.sync(c,[v async for v in pages(c,'/documents')],parties.settings(store.read()),changed)
            except Exception as error:
                logging.getLogger('workspace').warning('XCRM directory scan incomplete: %s',type(error).__name__)
                delay = 30 if isinstance(error,httpx.TransportError) else 90
            try:
                await asyncio.wait_for(self.wake.wait(),timeout=delay)
            except TimeoutError:
                pass
