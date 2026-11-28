"""Read-only, short-lived view of customer evidence in the corporate Hindsight bank."""
import asyncio
import json
import re
import time
from collections import defaultdict
from urllib.parse import quote

import httpx

from workspace import parties, paseo_access as access

BASE = 'http://hindsight:8888/v1/default/banks/x-crm-ai'
BUYER = r'(?:заказчик(?:ом|а|у)?|покупател(?:ь|ем|я|ю)|клиент(?:ом|а|у)?|customer|buyer)'
LEGAL = r'(?:ООО|АО|ПАО|ОАО|ЗАО|ИП|ФГБУ|МБУ|ГБУ|МКУ|ФКУ|АНО|ТСЖ|ЖСК)'
QUOTED = re.compile(LEGAL+r'\s+[«„“"]([^»”"\n]{1,130})[»”"]', re.I)
MARKER = re.compile(r'(?<!\w)'+BUYER+r'(?!\w)', re.I)
RELATION = re.compile(r'(?:\s+[—–-]\s*|\s+(?:является|выступает|стал[аи]?)\s+|[,(]\s*)'
                      r'(?:(?:ключев\w*|повторн\w*|постоянн\w*|наш\w*|основн\w*|прям\w*|давн\w*)\s+)*$', re.I)
ASSIGN = re.compile(r'\s*(?::|[—–-]|является\b|выступает\b|по договору\s*:)\s*', re.I)
PROJECT_LABEL = re.compile(r'\b(?:проект|объект)\s*[/|]\s*клиент\b|\bклиент\s*[/|]\s*(?:проект|объект)\b', re.I)
GENERIC = {'клиент', 'заказчик', 'покупатель', 'customer', 'buyer', 'компания', 'ооо', 'ао', 'ип',
           'инн', 'банк', 'договор', 'объект', 'организация', 'подрядчик', 'поставщик', 'заказ', 'проект',
           'бик', 'директор', 'представитель', 'менеджер', 'кп', 'россия', 'стороны'}
TTL = 300


def norm(s):
    return ' '.join(re.findall(r'[\w]+', s.casefold().replace('ё', 'е')))


def excerpt(text, size=320):
    return ' '.join(str(text or '').split())[:size]


async def pages(c, endpoint, **params):
    offset = 0
    while offset < 50000:
        response = await c.get(BASE + endpoint, params={**params, 'offset': offset, 'limit': 200})
        response.raise_for_status()
        page = response.json()
        for row in page['items']:
            yield row
        offset += len(page['items'])
        if offset >= page['total']:
            return
        if not page['items']:
            break
    raise ValueError('directory_incomplete')


class BuyerNames:
    def __init__(self, entities, group):
        self.group = group
        self.names = defaultdict(list)
        for entity in entities:
            name = entity.get('canonical_name') or ''
            key = norm(name)
            if len(key) >= 3 and key not in GENERIC and re.search(r'[А-ЯЁA-Z]', name) and parties.possible_name(name):
                self.names[key].append(entity)

    def edge(self, text, *, left=False):
        # Prefer the full party name over a shorter overlapping Hindsight entity.
        tokens = norm(text).split()
        for size in range(min(len(tokens), 30), 0, -1):
            key = ' '.join(tokens[-size:] if left else tokens[:size])
            if key in self.names:
                matches = self.names[key]
                return matches[0]['canonical_name'] if len(matches) == 1 else ''
        return ''

    def identifier(self, name, doc):
        matches = self.names.get(norm(name), ())
        return 'e-'+matches[0]['id'] if len(matches) == 1 else 'd-'+access.digest(doc+'\n'+norm(name))[:28]

    def declarations(self, text):
        for role in MARKER.finditer(text):
            before = text[max(0, role.start()-210):role.start()].split('\n')[-1]
            after = text[role.end():role.end()+210].split('\n')[0]
            if re.search(r'(?:проект|объект)\s*[/|]\s*$', before, re.I) or re.match(r'\s*[/|]\s*(?:проект|объект)', after, re.I):
                continue
            assignment = ASSIGN.match(after)
            subject = RELATION.search(before)
            right = after[assignment.end():] if assignment else after.lstrip()
            supplier_prefix = re.match(r'^(?:компании|фирмы|of)\s+', right, re.I)
            if supplier_prefix:
                right = right[supplier_prefix.end():]
            quoted = QUOTED.match(right)
            candidate = self.edge(right) or (quoted[0] if quoted else '')
            if subject:
                left = before[:subject.start()].rstrip(' ,')
                # A branch may follow the legal name between two commas.
                left = re.sub(r',\s*[^,;:.]{1,60}\b(?:филиал|отделение)\s*$', '', left, flags=re.I)
                customer = self.edge(left, left=True)
                if not customer:
                    ending = list(QUOTED.finditer(left))
                    if ending and not left[ending[-1].end():].strip():
                        customer = ending[-1][0]
                if customer:
                    # In "X — клиент Y" the buyer is X. A named Y must be one of ours.
                    owner = self.group.own(candidate or re.split(r'[.,;:()]',right,maxsplit=1)[0].strip())
                    named_supplier = candidate or supplier_prefix or re.match(r'^[«"А-ЯЁA-Z]',right)
                    delimiter = subject.group().lstrip()
                    apposition = not delimiter.startswith((',', '(')) or after.lstrip().startswith((')', ',')) or owner
                    if apposition and (not named_supplier or owner):
                        yield customer, self.statement(text, role)
                    continue
            # A role field assigns a party. A bare oblique form also precedes
            # things sent to a buyer ("заказчику XLSX-файл") or their author.
            if not candidate:
                continue
            is_party = bool(re.match(LEGAL+r'\s', candidate, re.I))
            if not assignment and not is_party:
                continue
            if role[0].casefold() not in ('заказчик','клиент','покупатель','buyer','customer') and not re.match(r'\s*(?:является|выступает)\b',after,re.I):
                continue
            if right.lstrip(' «"').casefold().startswith(candidate.casefold()+'.') and parties.FILENAME.search(right):
                continue
            yield candidate, self.statement(text, role)

    @staticmethod
    def statement(text, role):
        start = max(text.rfind('\n', 0, role.start()), text.rfind('. ', 0, role.start()), role.start()-180)
        stop = min([len(text), role.end()+250] + [i for i in (text.find('\n',role.end()), text.find('. ',role.end())) if i >= 0])
        return excerpt(text[max(0,start+1):stop].strip(' .'), 360)


def combine(names, records, references):
    cards = {}
    for name, inn, ref in records:
        if not parties.possible_name(name) or names.group.identify(name, inn) is not False:
            continue
        doc = ref['document_id']
        key = names.identifier(name,doc)
        references.setdefault(key, {})[ref['id']] = ref
        card = cards.setdefault(key, {'id':key,'name':name,'documents':set()})
        card['documents'].add(doc)
    for key, card in cards.items():
        refs = sorted(references[key].values(), key=lambda r:r['date'], reverse=True)
        card.update(summary='\n'.join(list(dict.fromkeys(r['text'] for r in refs if r['text']))[:3]),
                    last=refs[0]['date'], sources=len(card.pop('documents')))
    return cards


def from_evidence(entities, facts, references=None, group=None):
    names = BuyerNames(entities, group or parties.Group())
    records = []
    for fact in facts:
        if fact.get('invalidated_at') or fact.get('state') in ('invalidated','retracted'):
            continue
        for name, statement in names.declarations(fact.get('text') or ''):
            # Each reference describes the specific customer identified by this statement.
            records.append((name,'',{'id':fact['id'], 'document_id':fact.get('document_id') or fact['id'],
                            'chunk_id':fact.get('chunk_id') or '', 'text':excerpt(fact.get('text')) if not fact.get('chunk_id') else statement,
                            'date':str(fact.get('occurred_start') or fact.get('date') or '')[:10]}))
    return combine(names, records, references if references is not None else {})


class Directory:
    def __init__(self):
        self.cache = {}
        self.references = {}
        self.config = None
        self.until = 0
        self.generation = 0
        self.lock = asyncio.Lock()

    def invalidate(self):
        self.generation += 1
        self.until = 0

    async def rows(self, config=None):
        config = parties.settings() if config is None else config
        async with self.lock:
            if time.monotonic() < self.until and config == self.config:
                return self.cache
            generation = self.generation
            async with httpx.AsyncClient(timeout=25, trust_env=False) as c:
                group = parties.Group(config)
                names = BuyerNames([v async for v in pages(c, '/entities')], group)
                found = set()
                for word in ('заказчик','покупател','клиент','customer','buyer'):
                    async for fact in pages(c, '/memories/list', q=word):
                        if fact.get('document_id') and not fact.get('invalidated_at') and fact.get('state') not in ('invalidated','retracted'):
                            found.add(fact['document_id'])
                docs = [d async for d in pages(c, '/documents')
                        if d['id'] in found or d['id'].startswith('workspace-deal-') or
                        any(k in (d.get('document_metadata') or {}) for k in parties.ROLE_FIELDS['buyer'])]
                slots = asyncio.Semaphore(5)

                async def collect(doc):
                    docid = doc['id']
                    async with slots:
                        response = await c.get(BASE+'/documents/'+quote(docid, safe=''))
                    if response.status_code == 404:
                        return []
                    response.raise_for_status()
                    doc = response.json()
                    if doc.get('bank_id') != 'x-crm-ai' or doc.get('id') != docid:
                        return []
                    raw = doc.get('original_text') or ''
                    meta = doc.get('document_metadata') or {}
                    deal = {}
                    if docid.startswith('workspace-deal-') and '\n{' in raw:
                        try:
                            deal = json.loads(raw[raw.index('\n{')+1:])
                        except ValueError:
                            pass
                        if not isinstance(deal,dict):
                            deal = {}
                    roles = parties.document_parties({**meta, **deal}, raw)
                    direction = parties.direction(group, roles, raw)
                    if direction in ('purchase','internal','other'):
                        return []
                    # A generated fact locates the document. The document establishes the customer.
                    candidates = [(name, '', text) for name, text in names.declarations(raw)]
                    words = ' '+norm(raw)+' '
                    for name, inn in roles['buyer']:
                        if not name or ' '+norm(name)+' ' not in words:
                            continue
                        project = meta.get('object') or meta.get('building') or meta.get('project')
                        if not deal and (any(norm(name)==norm(str(meta.get(k) or '')) for k in ('object','building','project'))
                                or any(norm(raw[mark.end():mark.end()+190]).startswith(norm(name)+' ')
                                       for mark in PROJECT_LABEL.finditer(raw))):
                            continue
                        # Use actual customer fields, not a free-form role line as an unchecked name.
                        fields = [v for k,v in {**meta,**deal}.items() if k in parties.ROLE_FIELDS['buyer']]
                        grounded_project = isinstance(project,str) and bool(norm(project)) and ' '+norm(project)+' ' in words
                        if name in fields and (deal or grounded_project or direction == 'sale' or
                                               any(norm(candidate)==norm(name) for candidate,_,_ in candidates)):
                            candidates.append((name, inn, excerpt(deal.get('title') or meta.get('object') or meta.get('project') or name)))
                    stamp = str(deal.get('updated_at') or meta.get('date') or doc.get('updated_at') or '')[:10]
                    return [(name,inn,{'id':docid,'document_id':docid,'chunk_id':'','text':text,'date':stamp,
                                       'content_hash':doc.get('content_hash')})
                            for name,inn,text in candidates]

                documents = await asyncio.gather(*(collect(d) for d in docs))
                references = {}
                cards = combine(names, (row for rows in documents for row in rows), references)
            self.cache, self.references, self.config = cards, references, config
            self.until = time.monotonic()+TTL if self.generation == generation else 0
            return self.cache


directory = Directory()

