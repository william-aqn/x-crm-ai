"""Verified snapshot of the published site catalogue: the second checked source for customers.

The reader token exports published products every 5 minutes (If-None-Match/304) and on demand.
Strict schema, deterministic text cleanup, an atomic 0600 file with SHA-256 per record and for the
snapshot, verified again on read. Customers see it only while fresh; staff get a stale flag.
Site data is never retained into Hindsight. Tokens stay in the private registry and are never returned.
"""
import asyncio
import json
import logging
import re
import time
import unicodedata
from collections import Counter
from contextlib import suppress
from datetime import datetime, timezone
from decimal import Decimal
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from panel_i18n import board_text

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from workspace.catalog_rules import digest, encode
from workspace.catalog_search import WordIndex
from workspace.site_client import TOKEN, SiteClient, SiteError, normalize_origin
from workspace.state import SITE_ORIGIN, atomic

FORMAT = 1
INTERVAL = 300
FRESH = 3600
PREFIX = 'site-'
PRODUCTS_PER_PAGE = 40
SITE_SHARE = {'product': 12, 'all': 8}
TAX = {'with_vat': 'с НДС', 'without_vat': 'без НДС', 'unknown': 'НДС не указан'}
DEFAULTS = {'origin': SITE_ORIGIN, 'reader_token': '', 'writer_token': '', 'tax': 'with_vat',
            'writes_enabled': False, 'tokens': {}}
TOKEN_ERRORS = {
    'invalid_token': 'site_token.rejected', 'forbidden': 'site_token.forbidden',
    'not_found': 'site_error.not_found', 'unexpected_redirect': 'site_error.unexpected_redirect',
    'timeout': 'site_token.timeout', 'unreachable': 'site_token.unreachable',
}


class SiteConflict(ValueError):
    pass


def Text(maximum, minimum=0):
    return Annotated[str, StringConstraints(min_length=minimum, max_length=maximum)]


Slug = Annotated[str, StringConstraints(min_length=1, max_length=200, pattern=r'^[\w-]+$')]


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class Ref(Strict):
    slug: Slug
    name: Text(120, 1)


class ColorRef(Ref):
    hex: Annotated[str, StringConstraints(pattern=r'^#[0-9a-fA-F]{6}$')]


class CategoryRef(Ref):
    show_in_catalog: bool
    url: Text(600)


class AttributeRef(Strict):
    slug: Slug
    name: Text(120, 1)
    value_type: Literal['number', 'text']
    unit: Text(30)
    categories: list[Slug] = Field(max_length=1000)
    show_in_filters: bool


class Reference(Strict):
    categories: list[CategoryRef] = Field(max_length=1000)
    brands: list[Ref] = Field(max_length=2000)
    colors: list[ColorRef] = Field(max_length=1000)
    attributes: list[AttributeRef] = Field(max_length=2000)


class Spec(Strict):
    name: Text(120)
    value: Text(200)
    unit: Text(30)
    attribute: Slug | None


class Cover(Strict):
    url: Text(2048)
    file_hash: Text(128)


class Product(Strict):
    pk: int = Field(ge=1, le=2 ** 31)
    sku: Text(80, 1)
    name: Text(200, 1)
    category: Ref
    brand: Ref | None
    color: ColorRef | None
    series: Text(120)
    card_description: Text(300)
    price: Annotated[str, StringConstraints(pattern=r'^\d{1,10}(\.\d{1,2})?$')] | None
    is_featured: bool
    detail_enabled: bool
    cover: Cover | None
    specifications: list[Spec] = Field(max_length=200)
    description_text: Text(2000)
    permalink: Text(600)
    version: Text(100)


class Export(Strict):
    api: Literal['agent/v1']
    generated_at: Text(40)
    site_url: Text(300)
    reference: Reference
    products: list[Product] = Field(max_length=5000)


# A rejected export is reported to the owner board by product pk and schema field names only.
FIELD_NAMES = frozenset(name for model in (Export, Reference, CategoryRef, ColorRef, AttributeRef, Spec, Cover, Product)
                        for name in model.model_fields)
PROBLEMS = 5


def invalid(field, pk=None):
    return SiteError('invalid_export', errors=[{'pk': pk, 'field': field}])


def schema_problems(raw, error):
    """{pk, field} of schema errors, never exported values: unknown keys are shown as '?'."""
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        data = None
    products = data.get('products') if isinstance(data, dict) else None
    products = products if isinstance(products, list) else []
    found = []
    for entry in error.errors(include_url=False, include_context=False, include_input=False):
        parts, pk = list(entry['loc']), None
        if not parts:
            continue
        if len(parts) > 1 and parts[0] == 'products' and isinstance(parts[1], int):
            value = products[parts[1]] if parts[1] < len(products) else None
            pk = value.get('pk') if isinstance(value, dict) else None
            pk = pk if type(pk) is int and 1 <= pk <= 2 ** 31 else None
            parts = parts[2:]
        field = '.'.join(p if p in FIELD_NAMES else '?' for p in parts if isinstance(p, str)) or '?'
        if {'pk': pk, 'field': field} not in found:
            found.append({'pk': pk, 'field': field})
            if len(found) == PROBLEMS:
                break
    return found


def clean(value):
    """Deterministic, unlike catalog_rules.unsafe(): names, codes, EAN and links are kept.
    Control, format (zero-width, bidi), private-use and unassigned characters are removed."""
    value = unicodedata.normalize('NFC', value)
    return ' '.join(''.join(c for c in value if c.isspace() or unicodedata.category(c) not in
                            ('Cc', 'Cf', 'Co', 'Cs', 'Cn')).split())


def norm_sku(value):
    """Contract norm_sku: NFKC, casefold, ё→е, without spaces and - _ / . characters."""
    return re.sub(r'[\s\-_/.]+', '', unicodedata.normalize('NFKC', value).casefold().replace('ё', 'е'))


def item_id(pk):
    return PREFIX + digest('site:' + str(pk))[:24]


def product_admin_url(origin, pk):
    return f'{origin}/admin/snippets/catalog/product/edit/{pk}/'


def iso(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat() if value else None


def settings(state):
    return {**DEFAULTS, 'tokens': {}, **state.get('site', {})}


def build(raw, origin, etag):
    """Validated, cleaned snapshot body. Any contract violation rejects the whole export; the error names the
    product pk and field, never values. Products sharing a normalized SKU are kept: item_id follows the pk."""
    try:
        export = Export.model_validate_json(raw)
    except ValidationError as error:
        raise SiteError('invalid_export', errors=schema_problems(raw, error)) from None
    try:
        generated = datetime.fromisoformat(export.generated_at.replace('Z', '+00:00'))
    except ValueError:
        raise invalid('generated_at') from None
    if generated.tzinfo is None:
        raise invalid('generated_at')
    exported = export.site_url.rstrip('/')
    try:
        site_url = normalize_origin(exported)  # SITE_URL of the site; an IDN host is kept in punycode.
    except ValueError:
        raise invalid('site_url') from None

    def url(value, field, pk=None, path=None):
        # Links must point to the exported site itself: a category page or the product permalink.
        if not value.startswith(exported + '/'):
            raise invalid(field, pk)
        value = site_url + value[len(exported):]
        if not re.fullmatch(r'[!-~]+', value) or path is not None and value != site_url + path:
            raise invalid(field, pk)
        return value

    def named(value, field, pk=None):
        name = clean(value.name)
        if not name:
            raise invalid(field + '.name', pk)
        return {'slug': value.slug, 'name': name}

    ref = export.reference
    reference = {
        'categories': [named(c, 'reference.categories') | {
            'show_in_catalog': c.show_in_catalog, 'url': url(c.url, 'reference.categories.url')} for c in ref.categories],
        'brands': [named(b, 'reference.brands') for b in ref.brands],
        'colors': [named(c, 'reference.colors') | {'hex': c.hex.lower()} for c in ref.colors],
        'attributes': [named(a, 'reference.attributes') | {
            'value_type': a.value_type, 'unit': clean(a.unit), 'categories': a.categories,
            'show_in_filters': a.show_in_filters} for a in ref.attributes]}
    records, pks = [], set()
    for p in export.products:
        sku, name = clean(p.sku), clean(p.name)
        if p.pk in pks:
            raise invalid('pk', p.pk)
        if not sku or not name:
            raise invalid('name' if sku else 'sku', p.pk)
        pks.add(p.pk)
        specs = [{'name': clean(s.name), 'value': clean(s.value), 'unit': clean(s.unit), 'attribute': s.attribute}
                 for s in p.specifications]
        records.append({
            'pk': p.pk, 'item_id': item_id(p.pk), 'sku': sku, 'name': name, 'category': named(p.category, 'category', p.pk),
            'brand': clean(p.brand.name) if p.brand else '', 'color': clean(p.color.name) if p.color else '',
            'series': clean(p.series), 'description': clean(p.card_description),
            'price': str(Decimal(p.price).quantize(Decimal('0.01'))) if p.price is not None else None,
            'specifications': [s for s in specs if s['name'] and s['value']],
            'url': url(p.permalink, 'permalink', p.pk, f'/catalog/item/{p.pk}/'), 'version': p.version})
    return {'format': FORMAT, 'origin': origin, 'site_url': site_url, 'etag': etag,
            'generated_at': generated.astimezone(timezone.utc).isoformat(), 'reference': reference,
            'records': [{'sha256': digest(r), 'record': r} for r in records]}


def priced(record):
    return record['price'] is not None and Decimal(record['price']) > 0


def money(value):
    whole, cents = f'{value:.2f}'.split('.')
    whole = f'{int(whole):,}'.replace(',', ' ')
    return whole if cents == '00' else whole + ',' + cents


def card(record, tax, as_of):
    """Customer card of the plan; tax and as_of come from the current setting and verification."""
    price = Decimal(record['price']) if priced(record) else None
    pricing = None if price is None else {
        'low': float(price), 'high': float(price), 'unit': 'шт', 'currency': 'RUB', 'tax': tax,
        'as_of': as_of, 'freshness': 'current', 'confidence': 'site_price'}
    specs = [{'name': s['name'], 'value': s['value'] if not s['unit'] or s['value'].endswith(s['unit'])
              else s['value'] + ' ' + s['unit']} for s in record['specifications']]
    bits = [f'Цена на сайте {money(price)} ₽ за шт., {TAX[tax]}' if pricing else
            'Цена на сайте не указана; стоимость уточнит менеджер', record['description'],
            'Бренд: ' + record['brand'] if record['brand'] else '', 'Серия: ' + record['series'] if record['series'] else '',
            'Наличие и срок поставки подтверждает менеджер']
    return {'kind': 'product', 'name': record['name'], 'model': record['sku'], 'specifications': specs, 'scope': '',
            'pricing': pricing, 'item_id': record['item_id'], 'source': 'site', 'url': record['url'],
            'text': '. '.join(b.rstrip('. ') for b in bits if b) + '.'}


def index_card(record):
    # Category and brand improve word recall; full SKUs remain the only model codes.
    return {'name': ' '.join((record['name'], record['category']['name'], record['brand'])), 'model': record['sku'],
            'specifications': [{'name': s['name'], 'value': s['value']} for s in record['specifications']],
            'scope': ' '.join((record['series'], record['color'], record['description']))}


class SiteCatalog:
    def __init__(self, store, client=None):
        self.store = store
        self.client_factory = client or SiteClient
        self.directory = store.root / 'site'
        self.directory.mkdir(mode=0o700, exist_ok=True)
        self.path = self.directory / 'catalog.json'
        self.lock = asyncio.Lock()
        self.wake = asyncio.Event()
        self.loaded = None

    def request_sync(self):
        self.wake.set()

    def commit(self, cfg, problems=(), **values):
        # A request started with the previous address or token never overwrites newer settings.
        with self.store.transaction() as s:
            latest = settings(s)
            if latest['origin'] != cfg['origin'] or latest['reader_token'] != cfg['reader_token']:
                return False
            s.setdefault('site_sync', {}).update(values, problems=list(problems), checked_at=time.time())
            return True

    async def sync(self):
        async with self.lock:
            s = self.store.read()
            cfg, state = settings(s), s.get('site_sync', {})
            if not cfg['reader_token']:
                if state.get('status') != 'not_configured':
                    self.commit(cfg, status='not_configured', error='')
                return
            current = self.load(state.get('snapshot_sha256'))
            etag = current['body']['etag'] if current and current['body']['origin'] == cfg['origin'] else None
            try:
                async with self.client_factory(cfg['origin']) as site:
                    raw, tag = await site.export(cfg['reader_token'], etag)
                if raw is None:
                    # 304: the verified snapshot is still the current published catalogue.
                    self.commit(cfg, status='ready', error='', verified_at=time.time())
                    return
                body = build(raw, cfg['origin'], tag)
                sha = digest(body)
                atomic(self.path, encode({'sha256': sha, 'body': body}))
            except (SiteError, OSError) as error:
                code = error.code if isinstance(error, SiteError) else 'storage_failed'
                # A rejected export points the owner at the product (pk and field only) in the site admin.
                self.commit(cfg, error.errors[:PROBLEMS] if code == 'invalid_export' else (),
                            status='error', error=code, error_at=time.time())
                logging.getLogger('workspace').warning('Site catalogue sync failed: %s', code)
                return
            records = [e['record'] for e in body['records']]
            self.commit(cfg, status='ready', error='', verified_at=time.time(), snapshot_sha256=sha,
                        products=len(records), priced=sum(map(priced, records)),
                        generated_at=body['generated_at'], site_url=body['site_url'])

    async def run(self):
        while True:
            self.wake.clear()
            try:
                await self.sync()
            except Exception as error:
                with suppress(Exception):
                    self.commit(settings(self.store.read()), status='error', error='internal_error', error_at=time.time())
                logging.getLogger('workspace').warning('Site catalogue sync failed: %s', type(error).__name__)
            with suppress(TimeoutError):
                await asyncio.wait_for(self.wake.wait(), INTERVAL)

    def load(self, sha):
        """The committed snapshot, verified again whenever the file changes."""
        if not sha:
            return None
        try:
            stat = self.path.stat()
            key = (sha, stat.st_ino, stat.st_mtime_ns, stat.st_size)
            if self.loaded and self.loaded['key'] == key:
                return self.loaded
            stored = json.loads(self.path.read_bytes())
            body = stored['body']
            if set(stored) != {'sha256', 'body'} or stored['sha256'] != sha or digest(body) != sha \
                    or body['format'] != FORMAT:
                return None
            by_id = {}
            for entry in body['records']:
                if digest(entry['record']) != entry['sha256']:
                    return None
                by_id[entry['record']['item_id']] = entry
        except (OSError, ValueError, RecursionError, KeyError, TypeError, AttributeError):
            return None
        records = [e['record'] for e in by_id.values()]
        keys = Counter(norm_sku(r['sku']) for r in records)
        self.loaded = {'key': key, 'body': body, 'by_id': by_id,
                       'index': WordIndex((r['item_id'], index_card(r)) for r in records),
                       # A normalized SKU shared by several published products is ambiguous and hides no КП card.
                       'priced': {norm_sku(r['sku']): r['item_id'] for r in records
                                  if priced(r) and keys[norm_sku(r['sku'])] == 1}}
        return self.loaded

    def view(self, *, owner=False, state=None):
        s = self.store.read() if state is None else state
        cfg, sync = settings(s), s.get('site_sync', {})
        loaded = self.load(sync.get('snapshot_sha256'))
        if loaded is None or loaded['body']['origin'] != cfg['origin'] or not cfg['reader_token']:
            return None
        verified = sync.get('verified_at') or 0
        stale = time.time() - verified > FRESH
        if stale and not owner:
            return None
        return {**loaded, 'stale': stale, 'verified_at': iso(verified), 'tax': cfg['tax'] if cfg['tax'] in TAX else 'unknown',
                'as_of': datetime.fromtimestamp(verified, ZoneInfo('Europe/Moscow')).date().isoformat()}

    def cards(self, view, identifiers, owner=False):
        result = []
        for identifier in identifiers:
            entry = view['by_id'].get(identifier)
            # Every served card is checked against its record hash again.
            if entry is None or digest(entry['record']) != entry['sha256']:
                continue
            value = card(entry['record'], view['tax'], view['as_of'])
            if owner:
                value.update(as_of=view['verified_at'], stale=view['stale'])
            result.append(value)
        return result

    def found(self, view, query, limit, owner=False):
        identifiers = view['index'].rank(query) if query.strip() else list(view['by_id'])
        return self.cards(view, identifiers[:limit], owner)

    def search(self, query, *, kind='all', owner=False, limit=12):
        view = self.view(owner=owner) if kind in ('all', 'product') else None
        return self.found(view, query, limit, owner) if view else []

    def products_page(self, state, query, page, *, group_by=None, category=None):
        """Browse published products in the verified snapshot from the current site connection."""
        empty = {'verified_at': None, 'products': [], 'total': 0, 'page': 1, 'pages': 0}
        if group_by:
            empty['sections'] = []
        if category is not None:
            empty['category'] = category
        if not settings(state)['reader_token']:
            return {**empty, 'status': 'unconfigured'}
        view = self.view(owner=True, state=state)
        if view is None:
            return {**empty, 'status': 'unavailable'}

        words = clean(query).casefold().replace('ё', 'е').split()
        sku_query = norm_sku(query)
        entries = []
        groups = {}
        for entry in view['by_id'].values():
            record = entry['record']
            if category is not None and record['category']['slug'] != category:
                continue
            if words:
                fields = (record['name'], record['sku'], record['category']['name'], record['brand'])
                text = ' '.join(fields).casefold().replace('ё', 'е')
                if not all(word in text for word in words) and not (sku_query and sku_query in norm_sku(record['sku'])):
                    continue
            if group_by:
                if digest(record) != entry['sha256']:
                    return {**empty, 'status': 'unavailable'}
                ref = record['category']
                section = groups.setdefault(ref['slug'], {'slug': ref['slug'], 'name': ref['name'], 'count': 0})
                section['count'] += 1
            else:
                entries.append(entry)
        stale = view['stale'] or state.get('site_sync', {}).get('status') == 'error'
        status = {'status': 'stale' if stale else 'ready', 'verified_at': view['verified_at']}
        if group_by:
            sections = []
            for ref in view['body']['reference']['categories']:
                section = groups.pop(ref['slug'], None)
                if section is not None:
                    sections.append({**section, 'name': ref['name']})
            sections.extend(sorted(groups.values(), key=lambda c: (c['name'], c['slug'])))
            return {**empty, **status, 'sections': sections, 'total': sum(c['count'] for c in sections)}
        entries.sort(key=lambda e: (e['record']['name'].casefold(), e['record']['pk']))
        total = len(entries)
        pages = (total + PRODUCTS_PER_PAGE - 1) // PRODUCTS_PER_PAGE
        page = min(page, max(pages, 1))
        start = (page - 1) * PRODUCTS_PER_PAGE
        products = []
        for entry in entries[start:start + PRODUCTS_PER_PAGE]:
            record = entry['record']
            if digest(record) != entry['sha256']:
                return {**empty, 'status': 'unavailable'}
            products.append({key: record[key] for key in ('pk', 'sku', 'name', 'brand', 'price', 'url')} |
                            {'category': record['category']['name'],
                             'admin_url': product_admin_url(view['body']['origin'], record['pk'])})
        return {**empty, **status, 'products': products, 'total': total, 'page': page, 'pages': pages}

    def client_items(self, query, kind, kp_cards):
        """Fresh site cards first, then КП cards, at most 12. A КП product whose model code equals the SKU of
        one priced published site product exactly gives way to that site card: the site price is authoritative."""
        view = self.view() if kind in ('all', 'product') else None
        site = self.found(view, query, SITE_SHARE[kind]) if view else []
        shown, kp = {c['item_id'] for c in site}, []
        for c in kp_cards:
            identifier = view['priced'].get(norm_sku(c['model'])) if view and c['kind'] == 'product' and c['model'] else None
            if identifier is None:
                kp.append(c | {'source': 'kp'})
            elif identifier not in shown:
                # The matching site card ranked below the site share: it takes the place of the КП card.
                shown.add(identifier)
                kp += self.cards(view, [identifier])
        return (site + kp)[:12]

    def resolve(self, identifiers, *, owner=False):
        """Cards of the requested site item_ids, or None while no usable snapshot exists."""
        view = self.view(owner=owner)
        if view is None:
            return None
        return {c['item_id']: c for c in self.cards(view, sorted(identifiers))}

    def info(self):
        view = self.view(owner=True)
        if view is None:
            return {'available': False, 'stale': True, 'as_of': None}
        return {'available': True, 'stale': view['stale'], 'as_of': view['verified_at'], 'tax': view['tax'],
                'products': len(view['by_id']), 'site_url': view['body']['site_url']}

    def reference(self, category=None):
        view = self.view(owner=True)
        if view is None:
            return {'available': False, 'notice': 'Каталог сайта ещё не загружен. Проверьте вкладку «Сайт» на доске.'}
        ref = view['body']['reference']
        counts = Counter(e['record']['category']['slug'] for e in view['by_id'].values())
        categories = [c | {'products': counts[c['slug']]} for c in ref['categories']]
        attributes = ref['attributes']
        if category is not None:
            if category not in {c['slug'] for c in categories}:
                raise ValueError(board_text('site.unknown_category'))
            categories = [c for c in categories if c['slug'] == category]
            attributes = [a for a in attributes if not a['categories'] or category in a['categories']]
        return {'available': True, 'stale': view['stale'], 'as_of': view['verified_at'], 'tax': view['tax'],
                'site_url': view['body']['site_url'], 'categories': categories, 'brands': ref['brands'],
                'colors': ref['colors'], 'attributes': attributes}

    def public(self, s=None):
        """Owner board status. Tokens are never returned, only whether they are configured."""
        s = self.store.read() if s is None else s
        cfg, sync, current = settings(s), s.get('site_sync', {}), time.time()
        tokens = {}
        for role in ('reader', 'writer'):
            meta = cfg['tokens'].get(role) if cfg[role + '_token'] else None
            tokens[role] = {'user': meta['user'], 'name': meta['name'],
                            'age_days': max(0, int((current - meta['created_at']) // 86400)),
                            'site_writes_enabled': meta['writes_enabled']} if meta else None
        stale = bool(sync.get('snapshot_sha256')) and current - (sync.get('verified_at') or 0) > FRESH
        banners = [code for code, active in (('stale', stale), ('sync_error', sync.get('status') == 'error')) if active]
        problems = [{'pk': p['pk'], 'field': p['field'],
                     'admin_url': product_admin_url(cfg['origin'], p['pk']) if p['pk'] else None}
                    for p in sync.get('problems', [])]
        return {'origin': cfg['origin'], 'tax': cfg['tax'], 'writes_enabled': cfg['writes_enabled'],
                'reader_configured': bool(cfg['reader_token']), 'writer_configured': bool(cfg['writer_token']),
                'tokens': tokens, 'banners': banners,
                'sync': {'status': sync.get('status', 'not_configured'), 'error': sync.get('error') or '',
                         'checked_at': iso(sync.get('checked_at')), 'verified_at': iso(sync.get('verified_at')),
                         'stale': stale, 'products': sync.get('products'), 'priced': sync.get('priced'),
                         'generated_at': sync.get('generated_at'), 'site_url': sync.get('site_url'),
                         'problems': problems}}

    async def save_settings(self, payload):
        if not isinstance(payload, dict) or not set(payload) <= {'origin', 'reader_token', 'writer_token', 'tax',
                                                                 'writes_enabled', 'clear'}:
            raise ValueError(board_text('site.invalid_settings'))
        previous = self.store.read()
        old = settings(previous)
        origin = normalize_origin(payload.get('origin', old['origin']))
        tax, clear = payload.get('tax', old['tax']), payload.get('clear', [])
        if tax not in TAX or not isinstance(clear, list) or not set(clear) <= {'reader', 'writer'}:
            raise ValueError(board_text('site.invalid_settings'))
        tokens, verify = {}, []
        for role in ('reader', 'writer'):
            supplied = payload.get(role + '_token', '')
            if not isinstance(supplied, str):
                raise ValueError(board_text('site.invalid_settings'))
            supplied = supplied.strip()
            if supplied and (role in clear or not TOKEN.fullmatch(supplied)):
                raise ValueError(board_text('site_token.invalid'))
            tokens[role] = '' if role in clear else supplied or old[role + '_token']
            # New tokens, and kept ones after an address change, are checked on the site itself.
            if tokens[role] and (supplied or origin != old['origin'] or role not in old['tokens']):
                verify.append(role)
        if tokens['reader'] and tokens['reader'] == tokens['writer']:
            raise ValueError(board_text('site_token.distinct'))
        # Removing the writer token also turns ChatGPT site changes off.
        writes = payload.get('writes_enabled', old['writes_enabled'] and bool(tokens['writer']))
        if not isinstance(writes, bool):
            raise ValueError(board_text('site.invalid_settings'))
        if writes and not tokens['writer']:
            raise ValueError(board_text('site_token.writer_required'))
        info = {role: old['tokens'][role] for role in ('reader', 'writer')
                if tokens[role] and role not in verify and role in old['tokens']}
        if verify:
            async with self.client_factory(origin) as site:
                for role in verify:
                    try:
                        who = await site.whoami(tokens[role])
                    except SiteError as error:
                        raise ValueError(board_text(TOKEN_ERRORS.get(error.code, 'site_token.check_failed'))) from None
                    writer = who['can_write'] and 'agent-api-write' in who['groups']
                    if role == 'reader' and (not who['can_read'] or writer or who['can_write']):
                        raise ValueError(board_text('site_token.reader_rights'))
                    if role == 'writer' and not writer:
                        raise ValueError(board_text('site_token.writer_rights'))
                    info[role] = {'user': who['user'][:150], 'name': who['token']['name'][:255],
                                  'created_at': time.time() - who['token']['age_days'] * 86400,
                                  'writes_enabled': who['writes_enabled'], 'checked_at': time.time()}
        with self.store.transaction() as s:
            if settings(s) != old:
                raise SiteConflict(board_text('site.edit_conflict'))
            reset = origin != old['origin'] or tokens['reader'] != old['reader_token']
            s['site'] = {'origin': origin, 'reader_token': tokens['reader'], 'writer_token': tokens['writer'],
                         'tax': tax, 'writes_enabled': writes, 'tokens': info}
            if reset:
                # Another address or reader revokes the previous snapshot immediately.
                s['site_sync'] = {'status': 'pending' if tokens['reader'] else 'not_configured'}
            result = self.public(s)
        if reset:
            self.loaded = None
            with suppress(OSError):
                self.path.unlink(missing_ok=True)
            self.request_sync()
        return result
