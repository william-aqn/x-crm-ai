"""Read-only, short-lived view of customer evidence in the corporate Hindsight bank."""
import asyncio
import json
import re
import time
from collections import defaultdict

import httpx

from workspace import parties, paseo_access as access
from workspace import client_index
from workspace.state import ROOT

BASE = 'http://hindsight:8888/v1/default/banks/x-crm-ai'
BUYER = r'(?:заказчик(?:ом|а|у)?|покупател(?:ь|ем|я|ю)|клиент(?:ом|а|у)?|customer|buyer)'
LEGAL = r'(?:ООО|АО|ПАО|ОАО|ЗАО|ИП|ФГБУ|ОГКУ|ГКУ|МБУ|ГБУ|МКУ|ФКУ|АНО|ТСЖ|ЖСК|МУП|ГУП|ФГБОУ|[ГМ][АБ]ОУ)'
QUOTED = re.compile(LEGAL+r'\s+[«„“"]([^»”"\n]{1,130})[»”"]', re.I)
MARKER = re.compile(r'(?<!\w)'+BUYER+r'(?!\w)', re.I)
RELATION = re.compile(r'(?:\s+[—–-]\s*|\s+(?:является|выступает|стал[аи]?)\s+|[,(]\s*)'
                      r'(?:(?:ключев\w*|повторн\w*|постоянн\w*|наш\w*|основн\w*|прям\w*|давн\w*)\s+)*$', re.I)
ASSIGN = re.compile(r'\s*(?::|[—–-]|является\b|выступает\b|по договору\s*:)\s*', re.I)
PROJECT_LABEL = re.compile(r'\b(?:проект|объект)\s*[/|]\s*клиент\b|\bклиент\s*[/|]\s*(?:проект|объект)\b', re.I)
CUSTOMER_ALIASES = re.compile(
    r'\b(?:проект\s*/\s*клиент|клиент(?:\s*/\s*проект)?|заказчик)\s*[:–—]?\s+'
    r'(?P<name>[^\n();:,.]{2,140}?)\s*\(\s*(?:также(?:\s+извест\w*\s+как)?|он[ао]?\s+же|псевдонимы?|alias(?:es)?)'
    r'\s*[:–—]?\s+(?P<aliases>[^()\n]{2,220})\)',re.I)
MAILBOX = re.compile(r"[\w.!#$%&'*+/=?^_`{|}~-]+@[\w-]+(?:\.[\w-]+)+",re.I)
GENERIC = {'клиент', 'заказчик', 'покупатель', 'customer', 'buyer', 'компания', 'ооо', 'ао', 'ип',
           'инн', 'банк', 'договор', 'объект', 'организация', 'подрядчик', 'поставщик', 'заказ', 'проект',
           'бик', 'директор', 'представитель', 'менеджер', 'кп', 'россия', 'стороны'}
TTL = 300


def norm(s):
    return ' '.join(re.findall(r'[\w]+', s.casefold().replace('ё', 'е')))


def account_key(name):
    return name.casefold() if MAILBOX.fullmatch(name) else parties.party_key(name)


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
        if MAILBOX.fullmatch(name):
            matches = [v for v in matches if v['canonical_name'].casefold()==name.casefold()]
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


def registered(state):
    projects = state.get('paseo',{}).get('memory_projects',{})
    anchors = [(p['client'],p['customer_name'],tuple(sorted(p.get('documents',[])))) for p in projects.values()
               if p.get('client') and p.get('customer_name')]
    linked = {l['paseo_client'] for l in state.get('leads',{}).values() if l.get('paseo_client')}
    return sorted(anchors), sorted(linked)


def branch_names(groups, anchors, protected):
    """Resolve exact co-occurring spellings and a legal parent explicitly named by its branch."""
    names = {key: rows[0][0] for key,rows in groups.items()}
    sources = {key:{r['document_id'] for _,_,r in rows} for key,rows in groups.items()}
    anchored = set(protected)
    for _,name,docs in anchors:
        key = account_key(name)
        anchored.add(key)
        names[key] = name
        sources.setdefault(key,set()).update(docs)
    branch = re.compile(r'\b(?:филиал(?:а)?|отделени[ея])\b',re.I)
    by_words = defaultdict(list)
    legal_forms = defaultdict(list)
    for key,name in names.items():
        legal = re.match(LEGAL+r'\b',name,re.I)
        if legal:
            by_words[parties.party_key(branch.sub(' ',name))].append(key)
            body = name[legal.end():]
            for alias in {parties.party_key(body),parties.party_key(branch.sub(' ',body))}:
                legal_forms[alias].append(key)
    resolved = {}
    for key,rows in groups.items():
        name = names[key]
        equivalent = by_words.get(parties.party_key(branch.sub(' ',name)),[])
        choices = {other for other in equivalent if other!=key and sources[other]&sources[key]
                   and (branch.search(name) or branch.search(names[other]))}
        # A short brand must be attested together with exactly one full legal name.
        exact_legal = legal_forms.get(key,[])
        alternatives = {other for other in exact_legal if sources[other]&sources[key]}
        if len(alternatives)==1 or len(alternatives&anchored)==1 and len(
                {parties.party_key(branch.sub(' ',names[v])) for v in alternatives})==1:
            choices.update(alternatives)
        branch_marker = branch.search(name)
        if branch_marker and re.match(LEGAL+r'\b',name,re.I):
            # Branches sometimes occur only in their own proposals. Require the full legal name
            # and a branch designation in the suffix. A shared brand or city is insufficient.
            full = norm(name)
            parents = [other for other,legal_name in names.items() if other!=key and
                       re.match(LEGAL+r'\b',legal_name,re.I) and full.startswith(norm(legal_name)+' ') and
                       branch.search(full[len(norm(legal_name)):])]
            if parents:
                choices.add(max(parents,key=lambda v:len(norm(names[v]))))
        choices.add(key)
        taxes = {inn for choice in choices for _,inn,_ in groups.get(choice,()) if inn}
        preferred = choices & anchored
        if len(choices)>1 and len(preferred)<=1 and len(taxes)<=1:
            chosen = next(iter(preferred)) if preferred else min(choices,key=lambda v:(
                not bool(re.match(LEGAL+r'\b',names[v],re.I)),len(v),v))
            resolved[key] = names[chosen]
    return resolved


def text_locations(ref):
    if 'locations' in ref:
        return ref['locations']
    if ref.get('field') == 'text' and 'span' in ref:
        return [(*ref['span'], ref['text'])]
    return []


def combine_locations(preferred, other):
    # The UI shows one excerpt, but separate recipient entries may name different files.
    locations = sorted(set(text_locations(preferred) + text_locations(other)))
    return dict(preferred, locations=locations) if locations else preferred


def merge_recipient_addresses(cards, references, protected):
    """Join a mailbox to a named party only when its exact address accompanies that addressee."""
    addresses = {c['name'].casefold():k for k,c in cards.items() if MAILBOX.fullmatch(c['name'])}
    if not addresses:
        return
    recipients = defaultdict(set)
    for key,card in cards.items():
        if MAILBOX.fullmatch(card['name']):
            continue
        name = r'\s+'.join(re.escape(w) for w in card['name'].split())
        labeled = re.compile(r'\b(?:адресат|получатель|кому|заказчик|клиент|recipient|to)\s*[:—–-]\s*'+
                             name+r'(?!\w)[\s,;:(<«—–-]{0,15}(?:(?:e-?mail|эл\.?\s*почта|почта)\s*[:—–-]?\s*)?<?('+
                             MAILBOX.pattern+r')(?![\w@-])',re.I)
        for ref in references[key].values():
            for match in labeled.finditer(ref['text']):
                address = match[1].casefold()
                if address in addresses:
                    recipients[address].add(key)
    mailboxes_by_name = defaultdict(set)
    for address,matches in recipients.items():
        if len(matches)==1:
            mailboxes_by_name[next(iter(matches))].add(addresses[address])
    for named,mailboxes in mailboxes_by_name.items():
        keys = {named} | mailboxes
        existing = keys & protected
        if len(existing)>1:
            continue
        keep = next(iter(existing)) if existing else named
        cards[keep]['name'] = cards[named]['name']
        for drop in sorted(keys-{keep}):
            cards[keep]['documents'].update(cards.pop(drop)['documents'])
            for doc,ref in references.pop(drop).items():
                current = references[keep].get(doc)
                if current is None:
                    references[keep][doc] = ref
                else:
                    references[keep][doc] = combine_locations(ref, current) if drop==named else combine_locations(current, ref)


def combine(names, records, references, known=((),())):
    anchors, linked = known
    linked = set(linked)
    groups = defaultdict(list)
    for name,inn,ref in records:
        if parties.possible_name(name) and names.group.identify(name,inn) is False:
            groups[account_key(name)].append((name,inn,ref))
    legacy_keys = defaultdict(set)
    for key,group in groups.items():
        legacy_keys[parties.party_key(group[0][0])].add(key)
    def linked_ids(normalized,group):
        options = {'c-'+access.digest(normalized)[:28]}
        for name,_,ref in group:
            doc = ref['document_id']
            options.update((names.identifier(name,doc),'d-'+access.digest(doc+'\n'+norm(name))[:28]))
            old = parties.party_key(name)
            if old!=normalized and len(legacy_keys[old])==1:
                options.add('c-'+access.digest(old)[:28])
        return options & linked
    protected = {k for k,v in groups.items() if linked_ids(k,v)} if linked else set()
    aliases = branch_names(groups,anchors,protected)
    for key,canonical in aliases.items():
        target = parties.party_key(canonical)
        while target in aliases and parties.party_key(aliases[target])!=target:
            canonical = aliases[target]
            target = parties.party_key(canonical)
        if key != target:
            groups[target].extend((canonical,inn,ref) for _,inn,ref in groups.pop(key))
    cards = {}
    for normalized,group in groups.items():
        org = bool(re.match(LEGAL+r'\b',group[0][0],re.I)) or '@' in group[0][0]
        inns = {inn for _,inn,_ in group if inn}
        for name,inn,ref in group:
            doc = ref['document_id']
            key = names.identifier(name,doc)
            preferred = {k for k,n,docs in anchors if account_key(n)==normalized and (doc in docs or org and len(inns)<=1)}
            if not preferred and linked and org and len(inns)<=1:
                preferred = linked_ids(normalized,group)
            if len(preferred)==1:
                key = preferred.pop()
            elif org and len(inns)>1:
                key = 'c-'+access.digest(normalized+'\n'+(inn or doc))[:28]
            elif org and not key.startswith('e-') and key not in linked:
                key = 'c-'+access.digest(normalized)[:28]
            refs = references.setdefault(key,{})
            # Prefer an exact reviewed passage to a heuristic excerpt from the same source.
            old = refs.get(ref['id'])
            if old is None:
                refs[ref['id']] = ref
            elif ('span' in ref, -client_index.KINDS.index(ref.get('kind','customer'))) > (
                    'span' in old,-client_index.KINDS.index(old.get('kind','customer'))):
                refs[ref['id']] = combine_locations(ref, old)
            else:
                refs[ref['id']] = combine_locations(old, ref)
            card = cards.setdefault(key, {'id':key,'name':name,'documents':set()})
            card['documents'].add(doc)
    merge_recipient_addresses(cards,references,linked | {k for k,_,_ in anchors})
    for key, card in cards.items():
        refs = sorted(references[key].values(), key=lambda r:r['date'], reverse=True)
        reviewed = [r['kind'] for r in refs if 'kind' in r]
        card.update(kind=min(reviewed,key=client_index.KINDS.index) if reviewed else 'customer',
                    summary='\n'.join(list(dict.fromkeys(r['text'] for r in refs if r['text']))[:3]),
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
    def __init__(self, index=None):
        self.index = index
        self.cache = {}
        self.references = {}
        self.config = None
        self.known = None
        self.entity_names = {}
        self.document_rows = {}
        self.progress = {'completed':0,'total':0}
        self.until = 0
        self.generation = 0
        self.lock = asyncio.Lock()

    def invalidate(self):
        self.generation += 1
        self.until = 0

    def sources_changed(self):
        self.invalidate()
        if self.index:
            self.index.wake.set()

    async def for_state(self, state):
        return await self.rows(parties.settings(state), registered(state))

    async def rows(self, config=None, known=((),())):
        config = parties.settings() if config is None else config
        async with self.lock:
            if time.monotonic() < self.until and config == self.config and known == self.known:
                return self.cache
            generation = self.generation
            async with httpx.AsyncClient(timeout=25, trust_env=False) as c:
                group = parties.Group(config)
                entities = [v async for v in pages(c,'/entities')]
                names = BuyerNames(entities,group)
                entity_names = {v['id']:v.get('canonical_name') for v in entities}
                previous = self.document_rows if config==self.config and known==self.known and entity_names==self.entity_names else {}
                anchored_names = {parties.party_key(n) for _,n,_ in known[0]}
                linked = set(known[1])
                docs = [d async for d in pages(c,'/documents') if client_index.eligible(d['id'])]
                slots = asyncio.Semaphore(5)
                snapshots = {}
                proofs = {d['id']:self.index.load(d,config) if self.index else None for d in docs}
                def read_rows(doc, verified):
                    docid = doc['id']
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
                    stamp = str(deal.get('updated_at') or meta.get('date') or doc.get('updated_at') or '')[:10]
                    base = {'id':docid,'document_id':docid,'chunk_id':'','date':stamp,'content_hash':doc.get('content_hash')}
                    reviewed = []
                    checked_fields = client_index.fields(doc)
                    aliases = {}
                    for declaration in CUSTOMER_ALIASES.finditer(raw):
                        primary = declaration['name'].strip(' «»„“”"')
                        if parties.possible_name(primary):
                            for alias in re.split(r'[,;|]',declaration['aliases']):
                                aliases[parties.party_key(alias)] = (primary,declaration)
                    for proof in verified or []:
                        value = client_index.materialize(doc,proof)
                        kind = client_index.checked_kind(proof['kind'],value,checked_fields,proof)
                        if kind:
                            name,quote_text,_ = value
                            field,bounds = proof['field'],proof['span']
                            if (kind=='alias' and parties.party_key(name) in aliases and parties.party_key(name) not in anchored_names
                                    and names.identifier(name,docid) not in linked
                                    and 'd-'+access.digest(docid+'\n'+norm(name))[:28] not in linked):
                                primary,declaration = aliases[parties.party_key(name)]
                                name = names.edge(primary) or primary
                                if parties.party_key(name)!=parties.party_key(primary):
                                    name = primary
                                quote_text,field,bounds = declaration[0],'text',list(declaration.span())
                            inn = next((i for n,i in roles['buyer'] if parties.party_key(n)==parties.party_key(name) and i),'')
                            reviewed.append((name,inn,{**base,'text':quote_text,'field':field,'span':bounds,'kind':kind}))
                    if direction in ('purchase','internal','other'):
                        return reviewed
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
                    return reviewed + [(name,inn,{**base,'text':text}) for name,inn,text in candidates]

                async def collect(item):
                    identifier = item['id']
                    proof = proofs[identifier]
                    version = (item.get('content_hash'),item.get('updated_at'),item.get('document_metadata'),proof)
                    saved = previous.get(identifier)
                    if version[0] and saved and saved[0]==version:
                        snapshots[identifier] = saved
                        return saved[1]
                    async with slots:
                        doc = await client_index.original(c,item)
                    if not doc:
                        return []
                    if doc.get('content_hash') != version[0] or doc.get('document_metadata') != version[2]:
                        return read_rows(doc,self.index.load(doc,config) if self.index else None)
                    rows = read_rows(doc,proof)
                    snapshots[identifier] = (version,rows)
                    return rows

                documents = await asyncio.gather(*(collect(d) for d in docs))
                references = {}
                cards = combine(names, (row for rows in documents for row in rows), references,known)
            self.cache, self.references, self.config, self.known = cards, references, config,known
            self.entity_names, self.document_rows = entity_names,snapshots
            self.progress = {'completed':sum(v is not None for v in proofs.values()),'total':len(docs)}
            self.until = time.monotonic()+TTL if self.generation == generation else 0
            return self.cache


directory = Directory(client_index.SourceIndex(ROOT))

