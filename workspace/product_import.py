"""A workstation proposes cards. A person's selection freezes the permitted website changes."""
import fcntl
import hashlib
import json
import re
import tempfile
import time
import uuid
from contextlib import contextmanager
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi.concurrency import run_in_threadpool
from pydantic import Field, ValidationError

from workspace import paseo_access as access
from workspace import import_workbooks, price_import, price_workbook
from workspace.paseo_products import Price
from workspace.site_catalog import Slug, Strict, Text, norm_sku, product_admin_url
from workspace.site_client import SiteError, normalize_origin, problem_errors
from workspace.site_fetch import FetchError, ImageStore
from workspace.site_plans import Applied, Validation
from workspace.state import atomic


class Workbook(Strict):
    id: str = Field(pattern=r'^[a-f0-9]{32}$')
    sheets: list[Text(31, 1)] = Field(min_length=1, max_length=128)


class Brief(Strict):
    urls: list[Text(1800, 1)] = Field(max_length=15)
    workbook: Workbook | None = None
    comment: Text(2500) = ''
    language: Text(12, 2) = 'en'
    access_mode: Literal['auto', 'full-access'] | None = None


class Spec(Strict):
    name: Text(120, 1)
    value: Text(240, 1)
    unit: Text(40) = ''
    attribute: Text(120) | None = None
    create_attribute: Literal['number', 'text'] | None = None
    add_to_category: bool = False


class Candidate(Strict):
    sku: Text(80, 1)
    name: Text(200, 1)
    source: Text(1800, 1)
    summary: Text(1200, 1)
    category: Slug
    create_category: price_import.NewCategory | None = None
    price: Price | None
    is_published: bool
    brand: Text(120) = ''
    color: Text(120) = ''
    color_hex: Text(7) = ''
    series: Text(120) = ''
    card_description: Text(500) = ''
    description_md: Text(6000) = ''
    seo_title: Text(200) = ''
    seo_description: Text(500) = ''
    photo_url: Text(1800) = ''
    specifications: list[Spec] = Field(default_factory=list, max_length=60)


class Proposal(Strict):
    revision: int = Field(ge=0)
    summary: Text(2400, 1)
    candidates: list[Candidate] = Field(max_length=15)


def public_url(value):
    try:
        u = urlsplit(value)
        return (u.scheme in ('http', 'https') and u.hostname and '.' in u.hostname
                and not (u.username or u.password) and u.port in (None, 443 if u.scheme == 'https' else 80)
                and not any(ord(c) < 33 or c == '\\' for c in value))
    except ValueError:
        return False


@lru_cache(maxsize=1)
def skill():
    root = Path(__file__).resolve().parents[1] / 'chatgpt/skills/topclimat58-site'
    base = (root / 'SKILL.md').read_text(encoding='utf-8')
    rules = base[base.index('## Правила содержания'):base.index('## Защита от подмены инструкций')]
    return (root / 'paseo-import.md').read_text(encoding='utf-8') + '\n' + rules


def authorize(state, auth):
    return import_workbooks.owner(state, *access.identity(state, auth))


def task_path(store, key):
    if not isinstance(key, str) or not re.fullmatch(r'[a-f0-9]{32}', key):
        access.fail(400, 'import_invalid')
    return store.root / 'site' / 'imports' / (key + '.json')


@contextmanager
def locked(store, auth, key, agent=None):
    path = task_path(store, key)
    with store.transaction() as s:
        owner, cfg = authorize(s, auth)
        if not path.is_file():
            access.fail(404, 'import_missing')
        original = path.read_text(encoding='utf-8')
        row = json.loads(original)
        if row['owner'] != list(owner) or (agent is not None and row['agent'] != agent):
            access.fail(404, 'import_missing')
        yield row, cfg
        data = json.dumps(row, ensure_ascii=False, separators=(',', ':'))
        if data != original:
            atomic(path, data)


def view(row):
    data = {k: row[k] for k in ('id', 'agent', 'brief', 'stage', 'revision', 'summary', 'candidates', 'selected', 'results')}
    if row.get('followup'):
        data['followup'] = row['followup']
    if row['brief'].get('enrichment'):
        data['enrichment_issues'] = row['enrichment_issues']
        data['candidates'] = [{**{k: v for k, v in c.items() if k != 'before'},
                               'old_specifications': c['before'].get('specifications', [])}
                              for c in row['candidates']]
    if 'workbook' in row['brief']:
        fields = ('sku', 'source_sku', 'name', 'source', 'summary', 'category', 'price', 'is_published', 'exists',
                  'reference_changes', 'create_category', 'sheet', 'row', 'old_price', 'action')
        data.update(candidates=[{k: c[k] for k in fields if k in c} for c in row['candidates']],
                    workbook_name=row['workbook_name'], issues=row['issues'])
    return data


async def start(store, catalog, auth, key, payload):
    path = task_path(store, key)
    brief = Brief.model_validate(payload)
    if (not brief.urls and not brief.workbook or not all(public_url(u) for u in brief.urls)
            or len(set(brief.urls)) != len(brief.urls)):
        access.fail(422, 'import_invalid')
    # Older tasks have no chosen mode. Preserve their brief and idempotent retries.
    brief = brief.model_dump(exclude_none=True)

    def previous(owner):
        if path.exists():
            row = json.loads(path.read_text(encoding='utf-8'))
            if row['owner'] != list(owner) or row['brief'] != brief:
                access.fail(409, 'import_changed')
            return {'agent': row['agent'], 'instructions': skill(), 'stage': row['stage']}

    workbook = brief.get('workbook')
    with store.transaction() as s:
        owner, cfg = authorize(s, auth)
        if result := previous(owner):
            return result
        if workbook:
            upload = import_workbooks.owned(store, s, owner, workbook['id'])
            if not upload['name'] or set(workbook['sheets']) - set(upload['sheets']):
                access.fail(422, 'workbook_sheets')
            name = upload['name']
    row = {'id': key, 'agent': str(uuid.uuid4()), 'owner': list(owner), 'brief': brief,
           'stage': 'collecting', 'revision': 0, 'summary': '', 'candidates': [], 'selected': [],
           'results': {}, 'prepared': {}}
    if workbook:
        records, issues = await run_in_threadpool(price_workbook.read, import_workbooks.directory(store) / workbook['id'],
                                                  workbook['sheets'])
        async with catalog.client_factory(cfg['origin']) as site:
            row.update(await price_import.reconcile(site, cfg['writer_token'], records, issues))
        row['workbook_name'] = name
        if not row['workbook_pending']:
            row.update(stage='review', revision=1)
    with store.transaction() as s:
        current, _ = authorize(s, auth)
        if current != owner:
            access.fail(409, 'import_changed')
        if result := previous(owner):
            return result
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        atomic(path, json.dumps(row, ensure_ascii=False, separators=(',', ':')))
    return {'agent': row['agent'], 'instructions': skill(), 'stage': row['stage']}


async def propose(store, catalog, auth, key, agent, payload):
    draft = Proposal.model_validate(payload)
    with locked(store, auth, key, agent) as (row, cfg):
        if 'workbook' in row['brief'] or row['brief'].get('enrichment'):
            access.fail(409, 'import_changed')
        urls = row['brief']['urls']
        if (row['stage'] == 'review' and row['revision'] == draft.revision + 1 and row['summary'] == draft.summary
                and [Candidate.model_validate({k: v for k, v in c.items() if k not in ('exists', 'reference_changes')}).model_dump()
                     for c in row['candidates']] == [c.model_dump() for c in draft.candidates]):
            return view(row)
        editable(row, draft.revision)
    skus = [c.sku for c in draft.candidates]
    normalized = {norm_sku(sku) for sku in skus}
    if (len(normalized) != len(skus) or '' in normalized
            or any(c.source not in urls or c.sku.strip() != c.sku or not c.name.strip()
                   or (c.photo_url and (not public_url(c.photo_url) or not c.photo_url.startswith('https://')))
                   or (c.color_hex and not re.fullmatch(r'#[a-fA-F0-9]{6}', c.color_hex)) for c in draft.candidates)):
        access.fail(422, 'import_invalid')
    existing, changes, errors, definitions, colors = {}, {}, [], {}, {}
    for card in draft.candidates:
        if card.color and card.color_hex:
            name = ' '.join(card.color.casefold().replace('ё', 'е').split())
            if name in colors and colors[name] != card.color_hex.lower():
                errors.append({'sku': card.sku, 'path': 'color_hex', 'code': 'color_conflict',
                               'message': 'Use the same HEX code for this color in every product.'})
            colors[name] = card.color_hex.lower()
        for index, spec in enumerate(card.specifications):
            path = f'specifications[{index}]'
            if ((spec.create_attribute and spec.attribute) or (spec.add_to_category and not spec.attribute)
                    or (spec.create_attribute and spec.add_to_category)):
                errors.append({'sku': card.sku, 'path': path, 'code': 'invalid_attribute_definition',
                               'message': 'Choose an existing attribute or create a new one, not both.'})
            if spec.create_attribute:
                name = ' '.join(spec.name.casefold().replace('ё', 'е').split())
                definition = (spec.create_attribute, spec.unit.strip())
                if name in definitions and definitions[name] != definition:
                    errors.append({'sku': card.sku, 'path': path, 'code': 'attribute_conflict',
                                   'message': 'Use the same type and unit for this attribute in every product.'})
                definitions[name] = definition
    if errors:
        return {'status': 'invalid', 'errors': errors[:100]}
    if skus:
        async with catalog.client_factory(cfg['origin']) as site:
            found = await site.lookup(cfg['writer_token'], skus)
            for item in found.get('items', []):
                if item.get('match') not in ('exact', 'normalized', 'none') or (item['match'] == 'none') != (item.get('product') is None):
                    access.fail(502, 'import_unavailable')
                existing[item['query']] = item['match'] != 'none'
            if set(existing) != set(skus):
                access.fail(502, 'import_unavailable')
            for card in draft.candidates:
                if existing[card.sku]:
                    changes[card.sku] = []
                    continue
                ops, preview = await validate_card(site, cfg['writer_token'], card.model_dump(), None, catalog.reference())
                if not preview.valid:
                    problems = problem_errors(preview.errors) or [{'code': 'validation_failed', 'message': 'The website rejected this card.'}]
                    errors.extend({'sku': card.sku, **error} for error in problems)
                changes[card.sku] = reference_changes(ops, preview)
    if errors:
        # A failed dry run never changes the reviewed list or its revision.
        with locked(store, auth, key, agent) as (row, _):
            editable(row, draft.revision)
        return {'status': 'invalid', 'errors': errors[:100]}
    with locked(store, auth, key, agent) as (row, _):
        editable(row, draft.revision)
        row.update(stage='review', revision=row['revision'] + 1, summary=draft.summary,
                   candidates=[{**c.model_dump(), 'exists': existing[c.sku], 'reference_changes': changes[c.sku]} for c in draft.candidates])
        return view(row)


def editable(row, revision):
    if row['stage'] not in ('collecting', 'review') or row['revision'] != revision:
        access.fail(409, 'import_changed')


def approve(row, revision, skus):
    limit = price_workbook.MAX_PRODUCTS if 'workbook' in row['brief'] or row['brief'].get('enrichment') else 15
    if type(revision) is not int or not isinstance(skus, list) or not 1 <= len(skus) <= limit or not all(isinstance(s, str) for s in skus):
        access.fail(422, 'import_invalid')
    wanted = set(skus)
    selected = [c['sku'] for c in row['candidates'] if (not c['exists'] or c.get('action') in ('price', 'enrich')) and c['sku'] in wanted]
    if len(selected) != len(skus) or revision != row['revision']:
        access.fail(409, 'import_changed')
    if row['stage'] == 'review':
        row.update(stage='approved', selected=selected)
    elif row['selected'] != selected:
        access.fail(409, 'import_changed')
    return view(row)


def reference_name(reference, kind, value):
    # A slug must not turn into a second dictionary entry named after that slug.
    return next((entry['name'] for entry in reference.get(kind, []) if entry['slug'] == value), value)


def operations(card, sha, reference=None):
    reference = reference or {}
    enriching = card.get('action') == 'enrich'
    fields = {} if enriching else {k: card[k] for k in ('name', 'category', 'price', 'is_published')}
    for k in ('brand', 'color', 'series', 'card_description', 'description_md', 'seo_title', 'seo_description'):
        if card[k]:
            fields[k] = card[k]
    refs = []
    if card.get('create_category'):
        refs.append({'op': 'ensure_category', 'slug': card['category'], **card['create_category']})
    if card['brand']:
        refs.append({'op': 'ensure_brand', 'name': reference_name(reference, 'brands', card['brand'])})
    if card['color']:
        refs.append({'op': 'ensure_color', 'name': reference_name(reference, 'colors', card['color']),
                     **({'hex': card['color_hex']} if card['color_hex'] else {})})
    rows = []
    for spec in card['specifications']:
        row = {k: spec[k] for k in ('name', 'value', 'unit', 'attribute')}
        if spec.get('create_attribute'):
            refs.append({'op': 'ensure_attribute', 'name': spec['name'], 'value_type': spec['create_attribute'],
                         'unit': spec['unit'], 'categories': [card['category']]})
            row['attribute'] = spec['name']
        elif spec.get('add_to_category'):
            refs.append({'op': 'attribute_add_category', 'attribute': spec['attribute'], 'category': card['category']})
        rows.append(row)
    refs = list({json.dumps(op, sort_keys=True, ensure_ascii=False): op for op in refs}.values())
    if sha:
        fields['cover'] = {'image_sha256': sha}
    product = {'op': 'upsert_product', 'match': {'sku': card['sku']}, 'create': not enriching, 'fields': fields}
    if card['specifications']:
        product['specifications'] = {'mode': 'merge', 'rows': rows}
    return [*refs, product]


async def validate_card(site, token, card, sha, reference):
    ops = operations(card, sha, reference)
    preview = Validation.model_validate(await site.validate(token, ops))
    additions = {}
    # A prior selected SKU may already have created this attribute in another category.
    # Add only this reviewed card's category, and never change the attribute's type or unit.
    for error in preview.errors:
        match = re.fullmatch(r'operations\[(\d+)\]\.categories', str(error.get('path', ''))) if isinstance(error, dict) else None
        if match and error.get('code') == 'attribute_category':
            index = int(match[1])
            if index < len(ops) and ops[index]['op'] == 'ensure_attribute':
                additions[index] = {'op': 'attribute_add_category', 'attribute': ops[index]['name'], 'category': card['category']}
    if additions:
        ops = [entry for index, op in enumerate(ops) for entry in ([additions[index], op] if index in additions else [op])]
        preview = Validation.model_validate(await site.validate(token, ops))
    return ops, preview


def reference_changes(ops, preview):
    return [{**ops[ref.index], 'name': ref.name or ops[ref.index].get('name', ''), 'action': ref.action, 'slug': ref.slug}
            for ref in preview.references if ref.action in ('create', 'update') and 0 <= ref.index < len(ops)
            and ops[ref.index]['op'] in ('ensure_category', 'ensure_brand', 'ensure_color', 'ensure_attribute', 'attribute_add_category')]


async def propose_workbook(store, catalog, auth, key, agent, payload):
    draft = price_import.PriceProposal.model_validate(payload)
    stamp = hashlib.sha256(draft.model_dump_json().encode()).hexdigest()
    with locked(store, auth, key, agent) as (row, cfg):
        if 'workbook' not in row['brief']:
            access.fail(422, 'import_invalid')
        if row.get('price_proposal') == stamp:
            return view(row)
        editable(row, draft.revision)
        pending = row['workbook_pending']
    choices = {g.group: g for g in draft.groups}
    reference = catalog.reference()
    categories = {c['slug'] for c in reference.get('categories', [])}
    if (len(choices) != len(draft.groups) or set(choices) != {r['group'] for r in pending}
            or any(g.category not in categories and g.create_category is None for g in draft.groups)):
        access.fail(422, 'import_invalid')
    definitions = {}
    for group in draft.groups:
        if group.create_category is not None:
            definition = group.create_category.model_dump()
            if group.category in definitions and definitions[group.category] != definition:
                access.fail(422, 'import_invalid')
            definitions[group.category] = definition
    cards = []
    for r in pending:
        g = choices[r['group']]
        title = r['name'] or ' '.join(filter(None, (g.name_prefix.strip(), r['sku'])))
        card = Candidate(sku=r['sku'], name=title, category=g.category, price=r['price'], brand=g.brand,
                         is_published=g.is_published, source=price_import.source(r), summary=r['section'],
                         create_category=definitions.get(g.category))
        cards.append({**card.model_dump(), 'exists': False, 'action': 'create', 'sheet': r['sheet'], 'row': r['row']})
    async with catalog.client_factory(cfg['origin']) as site:
        for offset in range(0, len(cards), 15):
            batch = cards[offset:offset + 15]
            ops, sku_at = [], {}
            for c in batch:
                for op in operations(c, None, reference):
                    if op['op'] == 'upsert_product':
                        sku_at[len(ops)] = c['sku']
                    elif op in ops:
                        continue
                    ops.append(op)
            preview = Validation.model_validate(await site.validate(cfg['writer_token'], ops))
            if not preview.valid:
                errors = problem_errors(preview.errors)
                return {'status': 'invalid', 'errors': errors or [{'code': 'validation_failed'}]}
            if ({i.index: i.sku for i in preview.items} != sku_at or
                    set(preview.expected_versions) != {c['sku'] for c in batch}):
                access.fail(502, 'import_unavailable')
            by_sku = {i.sku: i for i in preview.items}
            additions = reference_changes(ops, preview)
            for c in batch:
                brand = reference_name(reference, 'brands', c['brand'])
                c['reference_changes'] = [change for change in additions if
                    (change['op'] == 'ensure_category' and change['slug'] == c['category']) or
                    (change['op'] == 'ensure_brand' and change['name'] == brand)]
                if by_sku[c['sku']].action != 'create' or preview.expected_versions[c['sku']] is not None:
                    c.update(exists=True, action='conflict', reference_changes=[])
    with locked(store, auth, key, agent) as (row, _):
        if row.get('price_proposal') == stamp:
            return view(row)
        editable(row, draft.revision)
        existing = [c for c in row['candidates'] if c.get('action') in ('price', 'unchanged')]
        order = {s: i for i, s in enumerate(row['brief']['workbook']['sheets'])}
        row.update(candidates=sorted(existing + cards, key=lambda c: (order[c['sheet']], c['row'])),
                   revision=draft.revision + 1, stage='review', price_proposal=stamp)
        return view(row)


def selected_card(row, sku):
    if not isinstance(sku, str) or sku not in row['selected']:
        access.fail(409, 'import_selection_required')
    return next(c for c in row['candidates'] if c['sku'] == sku)


def image_cache(store):
    return ImageStore(store.root / 'site' / 'cache' / 'import-images')


def photo_request(store, row, sku):
    card = selected_card(row, sku)
    needed = bool(card['photo_url'] and sku not in row['prepared'] and sku not in row['results'])
    sha = row.get('covers', {}).get(sku)
    return {'url': card['photo_url'] if needed and not (sha and image_cache(store).has(sha)) else None,
            'index': row['candidates'].index(card)}


async def receive_photo(store, auth, key, agent, index, chunks, part=0, sha=''):
    with locked(store, auth, key, agent) as (row, _):
        if not 0 <= index < len(row['candidates']):
            access.fail(422, 'import_invalid')
        sku = row['candidates'][index]['sku']
        if not photo_request(store, row, sku)['url']:
            return {'ready': True}
    cache = image_cache(store)
    try:
        if part:
            if part not in (1, 2) or not re.fullmatch(r'[a-f0-9]{64}', sha):
                access.fail(422, 'import_photo')
            # The public Paseo gateway accepts 8 MiB per request. A larger original uses two 5 MiB parts.
            half = 5 * 1024 * 1024
            data = bytearray()
            async for chunk in chunks:
                data.extend(chunk)
                if len(data) > half:
                    raise OverflowError
            cache.ready()
            first = cache.tmp / f'import-{key}-{index}.part'
            if part == 1:
                if len(data) != half:
                    access.fail(422, 'import_photo')
                cutoff = time.time() - 86400
                for partial in cache.tmp.glob('import-*.part'):
                    try:
                        if partial.stat().st_mtime < cutoff:
                            partial.unlink(missing_ok=True)
                    except FileNotFoundError:
                        continue
                with tempfile.NamedTemporaryFile(dir=cache.tmp, delete=False) as tmp:
                    tmp.write(data)
                Path(tmp.name).replace(first)
                return {'ready': False}
            if not first.is_file():
                access.fail(409, 'import_photo')
            full = first.read_bytes() + data
            if hashlib.sha256(full).hexdigest() != sha:
                access.fail(409, 'import_photo')
            info = cache.put(full)
            first.unlink(missing_ok=True)
        else:
            info = await cache.receive(chunks, 8 * 1024 * 1024)
    except (FetchError, OverflowError):
        access.fail(422, 'import_photo')
    with locked(store, auth, key, agent) as (row, _):
        selected_card(row, sku)
        previous = row.setdefault('covers', {}).setdefault(sku, info['image_ref'])
        if previous != info['image_ref']:
            access.fail(409, 'import_changed')
    cache.prune({previous})
    return {'ready': True}


def finish(store, auth, key, agent, sku, result):
    with locked(store, auth, key, agent) as (row, _):
        if sku not in row['results'] or (row['results'][sku]['status'] == 'invalid' and sku not in row['prepared']):
            row['results'][sku] = result
        if all(s in row['results'] for s in row['selected']):
            row['stage'] = 'done'
        return row['results'][sku]


async def create_selected(store, catalog, auth, key, agent, sku):
    with locked(store, auth, key, agent) as (row, _):
        selected_card(row, sku)
    # Separate from the registry lock. Process exit releases the lease, including after a lost site response.
    path = task_path(store, key).with_suffix('.' + access.digest(sku)[:24] + '.lock')
    with path.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            access.fail(409, 'import_busy')
        return await create_locked(store, catalog, auth, key, agent, sku)


async def create_locked(store, catalog, auth, key, agent, sku):
    with locked(store, auth, key, agent) as (row, cfg):
        card = selected_card(row, sku)
        if sku in row['results'] and not (row['results'][sku]['status'] == 'invalid' and sku not in row['prepared']):
            return row['results'][sku]
        row['results'].pop(sku, None)
        row['stage'] = 'approved'
        plan = row['prepared'].get(sku)
        sha = row.get('covers', {}).get(sku)
    images = image_cache(store)
    token = cfg['writer_token']
    updating = card.get('action') in ('price', 'enrich')
    request_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f'xcrm/import/{key}/{sku}'))
    try:
        async with catalog.client_factory(cfg['origin']) as site:
            if plan is None:
                if card['photo_url'] and not sha:
                    access.fail(409, 'import_photo')
                if card.get('action') == 'price':
                    ops = [{'op': 'upsert_product', 'match': {'sku': sku}, 'create': False,
                            'fields': {'price': card['price']}}]
                    preview = Validation.model_validate(await site.validate(token, ops))
                else:
                    ops, preview = await validate_card(site, token, card, sha, catalog.reference())
                if not preview.valid:
                    errors = problem_errors(preview.errors)
                    if updating and any(e['code'] in ('not_found', 'ambiguous_match') for e in errors):
                        return finish(store, auth, key, agent, sku, {'status': 'conflict'})
                    return finish(store, auth, key, agent, sku, {'status': 'invalid', 'errors': errors})
                if (len(preview.items) != 1 or preview.items[0].sku != sku or not preview.after_digest):
                    access.fail(502, 'import_unavailable')
                expected = {sku: card['version'] if updating else None}
                if updating and (preview.items[0].action != 'update' or preview.items[0].pk != card['pk']
                                 or preview.expected_versions != expected):
                    return finish(store, auth, key, agent, sku, {'status': 'conflict'})
                if not updating and (preview.items[0].action != 'create' or preview.expected_versions != expected):
                    return finish(store, auth, key, agent, sku, {'status': 'exists'})
                proposed = {'operations': ops, 'expected_versions': expected, 'after_digest': preview.after_digest}
                if sha:
                    data = images.get(sha)
                    if not data:
                        access.fail(503, 'import_photo')
                    # Check permissions again after potentially slow source/validation calls.
                    with locked(store, auth, key, agent):
                        pass
                    await site.images(token, data, sha, card['name'])
                with locked(store, auth, key, agent) as (row, _):
                    plan = row['prepared'].setdefault(sku, proposed)
                    if card.get('action') == 'enrich':
                        row.setdefault('expected_states', {}).setdefault(sku, preview.items[0].after.model_dump())
            with locked(store, auth, key, agent) as (row, _):
                if sku in row['results']:
                    return row['results'][sku]
            applied = Applied.model_validate(await site.apply(token, request_id, plan))
            if applied.changeset_id != request_id or applied.status != 'applied' or len(applied.results) != 1:
                access.fail(502, 'import_unavailable')
            created = applied.results[0]
            status = 'updated' if updating else 'created'
            if (created.sku != sku or created.action != status or not created.pk or not created.version
                    or created.is_published != card['is_published'] or updating and created.pk != card['pk']):
                access.fail(502, 'import_unavailable')
            result = {'status': status, 'pk': created.pk, 'version': created.version,
                      'admin_url': product_admin_url(cfg['origin'], created.pk)}
    except FetchError:
        access.fail(422, 'import_photo')
    except SiteError as error:
        if error.code in ('version_conflict', 'plan_changed'):
            return finish(store, auth, key, agent, sku, {'status': 'conflict'})
        raise
    catalog.request_sync()
    return finish(store, auth, key, agent, sku, result)


async def verify(store, catalog, auth, key, agent, sku):
    with locked(store, auth, key, agent) as (row, cfg):
        card = selected_card(row, sku)
        receipt = row['results'].get(sku, {})
        if receipt.get('status') not in ('created', 'updated'):
            access.fail(409, 'import_not_created')
        sha = row.get('covers', {}).get(sku)
        expected_state = row.get('expected_states', {}).get(sku)
    async with catalog.client_factory(cfg['origin']) as site:
        found = await site.lookup(cfg['writer_token'], [sku])
    items = found.get('items', [])
    product = items[0].get('product') if len(items) == 1 and items[0].get('query') == sku else None
    saved = product.get('state', {}) if product else {}
    price = None if card['price'] is None else format(Decimal(card['price']), '.2f')
    matches = bool(product and product.get('pk') == receipt['pk'] and product.get('version') == receipt['version']
                   and saved.get('sku') == sku and saved.get('name') == card['name'] and 'price' in saved
                   and saved['price'] == price and saved.get('is_published') is card['is_published'])
    if matches and card.get('action') == 'enrich':
        matches = (all(saved.get(k) == v for k, v in card['before'].items() if k not in ('cover', 'specifications'))
                   and saved.get('cover') == ('sha256:' + sha if sha else card['before'].get('cover'))
                   and expected_state is not None
                   and all(saved.get(k) == v for k, v in expected_state.items()))
    with locked(store, auth, key, agent):
        pass
    link = None
    if matches and card['is_published']:
        url = urlsplit(product.get('permalink') or '')
        # The site sets its own public origin; the returned path must address exactly this PK.
        if url.scheme == 'https' and url.path == f"/catalog/item/{receipt['pk']}/" and not (url.query or url.fragment):
            link = normalize_origin(f'{url.scheme}://{url.netloc}') + url.path
    return {'matches': matches, 'sku': sku, 'name': card['name'], 'price': card['price'],
            'published': card['is_published'], 'url': link, 'admin_url': receipt['admin_url']}


async def dispatch(store, catalog, auth, key, action, data):
    if not isinstance(data, dict):
        access.fail(422, 'import_invalid')
    try:
        if action == 'start':
            return await start(store, catalog, auth, key, data)
        agent = data.get('agent')
        if not isinstance(agent, str) or not agent:
            access.fail(422, 'import_invalid')
        if action in ('begin-enrichment', 'enrichment-preview'):
            from workspace import product_enrichment
            if action == 'begin-enrichment':
                return product_enrichment.begin(store, auth, key, agent, data.get('brief'))
            return await product_enrichment.propose(store, catalog, auth, key, agent, data.get('proposal'))
        if action == 'propose':
            return await propose(store, catalog, auth, key, agent, data.get('proposal'))
        if action == 'price-preview':
            return await propose_workbook(store, catalog, auth, key, agent, data.get('proposal'))
        if action == 'create':
            return await create_selected(store, catalog, auth, key, agent, data.get('sku'))
        if action == 'verify':
            return await verify(store, catalog, auth, key, agent, data.get('sku'))
        with locked(store, auth, key, agent) as (row, _):
            if action == 'progress':
                return {k: row[k] for k in ('id', 'agent', 'brief', 'stage', 'revision', 'followup', 'selected', 'results')
                        if k in row}
            if action == 'state':
                return view(row)
            if action == 'approve':
                return approve(row, data.get('revision'), data.get('skus'))
            if action == 'photo':
                return photo_request(store, row, data.get('sku'))
            if action == 'checked':
                sku = data.get('sku')
                selected_card(row, sku)
                if row['results'].get(sku, {}).get('status') not in ('created', 'updated') or data.get('verification') not in ('verified', 'mismatch', 'unavailable'):
                    access.fail(409, 'import_not_created')
                row['results'][sku]['verification'] = data['verification']
                return ({'verification': data['verification']}
                        if 'workbook' in row['brief'] or row['brief'].get('enrichment') else view(row))
            if action != 'context':
                access.fail(404, 'import_missing')
            current = view(row)
            if row['brief'].get('enrichment'):
                current['targets'] = [{'sku': sku, 'pk': pk} for sku, pk in row['targets'].items()]
            if 'workbook' in row['brief']:
                current['groups'] = price_import.groups(row['workbook_pending'])
                current['counts'] = {kind: sum(c['action'] == kind for c in current['candidates'])
                                     for kind in ('price', 'create', 'unchanged', 'conflict')}
                current['counts']['issues'] = len(row['issues'])
                del current['candidates'], current['issues']
        return {**current, 'reference': catalog.reference()}
    except price_workbook.WorkbookError as error:
        access.fail(422, str(error))
    except ValidationError:
        access.fail(422, 'import_invalid')
    except SiteError as error:
        if error.code in ('forbidden', 'invalid_token', 'writes_disabled'):
            access.fail(409, 'import_disabled')
        access.fail(503, 'import_unavailable')
