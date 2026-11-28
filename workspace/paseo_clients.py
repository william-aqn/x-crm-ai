"""Read-only, short-lived view of customer evidence in the corporate Hindsight bank."""
import asyncio
import json
import re
import time
from collections import defaultdict
from urllib.parse import quote

import httpx

from workspace import paseo_access as access

BASE = 'http://hindsight:8888/v1/default/banks/x-crm-ai'
BUYER = r'(?:заказчик(?:ом|а|у)?|покупател(?:ь|ем|я|ю)|клиент(?:ом|а|у)?|customer|buyer)'
COMPANY = r'(?:ООО|АО|ПАО|ОАО|ЗАО|ИП|ФГБУ|МБУ|ГБУ|МКУ|ФКУ|АНО|ТСЖ|ЖСК)\s+[«„"“]?[А-ЯA-ZЁ0-9][^\n,;:.()]{1,75}'
LABEL = re.compile(r'(?i:\b' + BUYER + r')\s*(?:(?i:является|выступает|по договору)\s+|[:—–-]\s*|\(\s*)?(' + COMPANY + r')')
MARKER = re.compile(BUYER, re.I)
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


def from_evidence(entities, facts):
    by_name = defaultdict(list)
    for e in entities:
        name = e.get('canonical_name', '')
        key = norm(name)
        if len(key) >= 3 and key not in GENERIC and re.search(r'[А-ЯЁA-Z]', name) and not key.isdigit():
            by_name[key].append(e)
    cards = {}
    def add(name, fact, entity=None):
        doc = fact.get('document_id') or fact['id']
        # Without a canonical identity, keep namesakes in separate source documents.
        identifier = 'e-' + entity['id'] if entity else 'd-' + access.digest(doc + '\n' + norm(name))[:28]
        card = cards.setdefault(identifier, {'id': identifier, 'name': name, 'facts': [], 'documents': set(), 'last': ''})
        card['documents'].add(doc)
        stamp = str(fact.get('occurred_start') or fact.get('date') or '')[:10]
        text = excerpt(fact.get('text'))
        if text and (stamp, text) not in card['facts']:
            card['facts'].append((stamp, text))
        card['last'] = max(card['last'], stamp)
    for fact in facts:
        if fact.get('state') in ('invalidated', 'retracted'):
            continue
        text = str(fact.get('text') or '')
        for match in LABEL.finditer(text):
            name = re.split(r'[»”"](?=\s|$)|\s+(?:в лице|обратил|заключил|запросил|является|по договору)\b',
                            match[1], maxsplit=1, flags=re.I)[0].strip(' «»"„“”')
            # A quoted legal name ends at the closing quote.
            if '«' in name and '»' not in name:
                name += '»'
            key = norm(name)
            matches = by_name.get(key, [])
            add(matches[0]['canonical_name'] if len(matches) == 1 else name, fact,
                matches[0] if len(matches) == 1 else None)
        # Also recognize a named native entity adjacent to an explicit customer role.
        for marker in MARKER.finditer(text):
            after = norm(text[marker.end():]) + ' '
            before = ' ' + norm(text[:marker.start()])
            for key, matches in by_name.items():
                if len(matches) != 1 or not (after.startswith(key + ' ') or
                        re.search(r'(?:\(|,\s*)\s*$', text[:marker.start()]) and before.endswith(' ' + key)):
                    continue
                add(matches[0]['canonical_name'], fact, matches[0])
    result = {}
    for key, card in cards.items():
        ordered = sorted(card.pop('facts'), reverse=True)
        card['summary'] = '\n'.join(row[1] for row in ordered[:3])
        card['sources'] = len(card.pop('documents'))
        result[key] = card
    return result


class Directory:
    def __init__(self):
        self.cache = {}
        self.until = 0
        self.lock = asyncio.Lock()

    async def rows(self):
        async with self.lock:
            if time.monotonic() >= self.until:
                async with httpx.AsyncClient(timeout=25, trust_env=False) as c:
                    entities = [v async for v in pages(c, '/entities')]
                    # Search Hindsight memory text. Deduplicate overlapping query results by native fact ID.
                    facts = {}
                    for word in ('заказчик', 'покупател', 'клиент', 'customer', 'buyer'):
                        async for fact in pages(c, '/memories/list', q=word):
                            facts[fact['id']] = fact
                    # Mirrored deals already have an explicit customer field authored by staff.
                    # Read it from the corporate bank even if entity extraction omitted the customer.
                    structured = []
                    async for doc in pages(c, '/documents', q='workspace-deal-'):
                        doc_id = doc['id']
                        if not doc_id.startswith('workspace-deal-'):
                            continue
                        res = await c.get(BASE + '/documents/' + quote(doc_id, safe=''))
                        if res.status_code == 404:
                            continue
                        res.raise_for_status()
                        original = res.json().get('original_text') or ''
                        pos = original.find('\n{')
                        if pos < 0:
                            continue
                        try:
                            deal = json.loads(original[pos+1:])
                        except ValueError:
                            continue
                        name = deal.get('customer') if isinstance(deal, dict) else None
                        if isinstance(name,str) and name.strip():
                            structured.append((name.strip(),doc_id,deal))
                    cards = from_evidence(entities, facts.values())
                    names = defaultdict(list)
                    for e in entities:
                        names[norm(e['canonical_name'])].append(e['id'])
                    for name, source, deal in structured:
                        matches = names[norm(name)]
                        ref = 'e-'+matches[0] if len(matches)==1 else 'd-'+access.digest(source+'\n'+norm(name))[:28]
                        note = excerpt(deal.get('title') or name)
                        if ref not in cards:
                            cards[ref] = {'id':ref,'name':name,'sources':1,'last':str(deal.get('updated_at',''))[:10],
                                          'summary':note}
                        elif note and note not in cards[ref]['summary']:
                            cards[ref]['summary'] = note+'\n'+cards[ref]['summary']
                    # Use Hindsight's existing entity observations for the short profile when available.
                    # Keep customer-role evidence alongside them. This is a RAM cache, never a retain/reflect.
                    slots = asyncio.Semaphore(5)
                    async def enrich(card):
                        if not card['id'].startswith('e-'):
                            return
                        async with slots:
                            res = await c.get(BASE + '/entities/' + quote(card['id'][2:], safe=''))
                            if res.status_code == 404:
                                return
                            res.raise_for_status()
                            obs = res.json().get('observations') or []
                            notes = [excerpt(o['text'], 240) for o in obs if isinstance(o.get('text'), str)]
                            if notes:
                                card['summary'] = '\n'.join(dict.fromkeys([card['summary'].split('\n')[0]] + notes[:2]))
                    await asyncio.gather(*(enrich(card) for card in cards.values()))
                    self.cache = cards
                self.until = time.monotonic() + TTL
            return self.cache


directory = Directory()

