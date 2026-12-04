import hashlib
import json
import logging
import os
import stat
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import httpx
from starlette.requests import Request

os.environ.setdefault('WORKSPACE_DATA', tempfile.mkdtemp(prefix='site-tests-'))
from workspace import app, paseo_access as access
from workspace.catalog import Catalog
from workspace.catalog_rules import digest, encode
from workspace.site_catalog import SiteCatalog, build, clean, item_id
from workspace.site_client import SiteClient, SiteError
from workspace.state import Store

ORIGIN = 'https://xn--58-6kc5ajgimj2ah.xn--p1ai'
READER = 'wagtail_' + 'Rd' * 20
WRITER = 'wagtail_' + 'Wr' * 20


def product(pk=12, sku='ACH-2501 PF', price='39000.00', **changes):
    value = {'pk': pk, 'sku': sku, 'name': 'Кондиционер AUX', 'category': {'slug': 'konditsionery', 'name': 'Кондиционеры'},
             'brand': {'slug': 'aux', 'name': 'AUX'}, 'color': None, 'series': 'Prime', 'card_description': 'До 25 м²',
             'price': price, 'is_featured': False, 'detail_enabled': False,
             'cover': {'url': ORIGIN + '/media/images/a.max-800x600.webp', 'file_hash': 'abc'},
             'specifications': [{'name': 'Мощность охлаждения', 'value': '2.6', 'unit': 'кВт', 'attribute': 'cooling'}],
             'description_text': 'Описание', 'permalink': f'{ORIGIN}/catalog/item/{pk}/', 'version': 'v1:' + 'a' * 64}
    value.update(changes)
    return value


def export(*products):
    return {'api': 'agent/v1', 'generated_at': '2026-11-16T12:00:00Z', 'site_url': ORIGIN, 'reference': {
        'categories': [{'slug': 'konditsionery', 'name': 'Кондиционеры', 'show_in_catalog': True,
                        'url': ORIGIN + '/catalog/category/konditsionery/'}],
        'brands': [{'slug': 'aux', 'name': 'AUX'}], 'colors': [{'slug': 'belyj', 'name': 'Белый', 'hex': '#FFFFFF'}],
        'attributes': [{'slug': 'cooling', 'name': 'Мощность охлаждения', 'value_type': 'number', 'unit': 'кВт',
                        'categories': ['konditsionery'], 'show_in_filters': True},
                       {'slug': 'noise', 'name': 'Шум', 'value_type': 'number', 'unit': 'дБ',
                        'categories': ['ventilyatsiya'], 'show_in_filters': False},
                       {'slug': 'warranty', 'name': 'Гарантия', 'value_type': 'text', 'unit': '', 'categories': [],
                        'show_in_filters': False}]},
        'products': list(products) or [product()]}


def who(user, write, age=3):
    return {'user': user, 'groups': ['agent-api-write' if write else 'agent-api-read'], 'can_read': True,
            'can_write': write, 'writes_enabled': True, 'token': {'name': user, 'prefix': 'wagtail_x', 'age_days': age}}


def kp_card(name, model, kind='product', price=None):
    pricing = price and {'low': price, 'high': price, 'unit': 'шт', 'currency': 'RUB', 'tax': 'with_vat',
                         'as_of': '2026-11', 'freshness': 'current', 'confidence': 'public_price'}
    return {'kind': kind, 'name': name, 'model': model, 'specifications': [], 'scope': '', 'pricing': pricing,
            'item_id': 'item-' + digest([name, model, kind])[:24], 'text': name}


class FakeSite:
    def __init__(self):
        self.data = export()
        self.users = {READER: who('x-crm-ai-reader', False), WRITER: who('x-crm-ai-writer', True)}
        self.requests = []
        self.fail = None

    def handler(self, request):
        self.requests.append(request)
        token = request.headers.get('authorization', '')[len('Bearer '):]
        if self.fail:
            raise self.fail('SENSITIVE ' + str(request.url) + ' ' + token, request=request)
        if request.url.path == '/api/agent/v1/whoami/':
            if token in self.users:
                return httpx.Response(200, json=self.users[token])
            return httpx.Response(401, json={'code': 'invalid_token', 'title': 'SENSITIVE ' + token})
        if request.url.path == '/api/agent/v1/export/' and token == READER:
            body = json.dumps(self.data, ensure_ascii=False).encode()
            tag = '"' + hashlib.sha256(body).hexdigest() + '"'
            if request.headers.get('if-none-match') == tag:
                return httpx.Response(304, headers={'ETag': tag})
            return httpx.Response(200, content=body, headers={'ETag': tag, 'Content-Type': 'application/json'})
        return httpx.Response(401, json={'code': 'invalid_token'})

    def factory(self, origin):
        return SiteClient(origin, transport=httpx.MockTransport(self.handler))


class SiteCatalogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root)
        self.store.initialize()
        self.site = FakeSite()
        self.catalog = SiteCatalog(self.store, client=self.site.factory)
        with self.store.transaction() as s:
            s['site']['reader_token'] = READER
        self.path = self.root / 'site' / 'catalog.json'

    def stale(self, seconds=3601):
        with self.store.transaction() as s:
            s['site_sync']['verified_at'] = time.time() - seconds

    def test_schema_rejects_extra_fields_oversize_and_foreign_links(self):
        body = build(json.dumps(export()).encode(), ORIGIN, '"tag"')
        self.assertEqual(body['records'][0]['record']['item_id'], item_id(12))
        changes = [lambda e: e.update(extra=1), lambda e: e['products'][0].update(stock=5),
                   lambda e: e['products'][0]['specifications'][0].update(hidden='x'),
                   lambda e: e['reference']['brands'][0].update(logo='x'),
                   lambda e: e['products'][0].update(name='x' * 201), lambda e: e['products'][0].update(sku='x' * 81),
                   lambda e: e['products'][0].update(description_text='x' * 2001),
                   lambda e: e['products'][0].update(specifications=[e['products'][0]['specifications'][0]] * 201),
                   lambda e: e['products'][0].update(price=39000), lambda e: e['products'][0].update(price='39 000'),
                   lambda e: e['products'][0].update(price='-1.00'), lambda e: e['products'][0].update(pk='12'),
                   lambda e: e['products'][0].update(is_featured='false'), lambda e: e['products'][0].pop('version'),
                   lambda e: e['products'][0].update(permalink='https://evil.test/catalog/item/12/'),
                   lambda e: e['products'][0].update(permalink=ORIGIN + '/catalog/item/13/'),
                   lambda e: e['reference']['categories'][0].update(url='https://evil.test/catalog/'),
                   lambda e: e.update(site_url='http://' + ORIGIN[8:]), lambda e: e.update(api='agent/v2'),
                   lambda e: e.update(generated_at='yesterday'), lambda e: e['products'].append(product()),
                   lambda e: e['products'][0].update(sku='​‮'),
                   lambda e: e['products'].extend(product(pk=n, sku='S-' + str(n)) for n in range(100, 5101))]
        for number, change in enumerate(changes):
            with self.subTest(number=number):
                data = export()
                change(data)
                with self.assertRaises(SiteError) as error:
                    build(json.dumps(data).encode(), ORIGIN, None)
                self.assertEqual(error.exception.code, 'invalid_export')
        for raw in (b'not json', b'[]', b'{"api": "agent/v1"}'):
            with self.assertRaises(SiteError):
                build(raw, ORIGIN, None)
        # A Unicode SITE_URL on the site is stored in punycode, links included.
        idn = 'https://топклимат58.рф'
        data = json.loads(json.dumps(export()).replace(ORIGIN, idn))
        body = build(json.dumps(data, ensure_ascii=False).encode(), ORIGIN, None)
        self.assertEqual((body['site_url'], body['records'][0]['record']['url']), (ORIGIN, ORIGIN + '/catalog/item/12/'))
        self.assertEqual(body['reference']['categories'][0]['url'], ORIGIN + '/catalog/category/konditsionery/')

    def test_cleanup_is_deterministic_and_keeps_real_names_codes_and_links(self):
        self.assertEqual(clean('Кондиционер​  AUX‮ ASW-H07\x07\n\tPF'), 'Кондиционер AUX ASW-H07 PF')
        self.assertEqual(clean('Сплит система⁦ é'), 'Сплит система é')
        for kept in ('EAN 4601234567890', 'https://example.test/manual.pdf', 'Иванов Иван Иванович', 'ООО «Климат»'):
            self.assertEqual(clean(kept), kept)
        data = export(product(name='Сплит система⁦ AUX', card_description='Инструкция: https://example.test/a.pdf​',
                              specifications=[{'name': 'Шум‍', 'value': '‪24', 'unit': 'дБ', 'attribute': None},
                                              {'name': '​', 'value': '1', 'unit': '', 'attribute': None}]))
        record = build(json.dumps(data).encode(), ORIGIN, None)['records'][0]['record']
        self.assertEqual(record['name'], 'Сплит система AUX')
        self.assertEqual(record['description'], 'Инструкция: https://example.test/a.pdf')
        self.assertEqual(record['specifications'], [{'name': 'Шум', 'value': '24', 'unit': 'дБ', 'attribute': None}])
        self.assertEqual(build(json.dumps(data).encode(), ORIGIN, None), build(json.dumps(data).encode(), ORIGIN, None))

    async def test_snapshot_is_atomic_private_and_verified_on_read(self):
        await self.catalog.sync()
        state = self.store.read()['site_sync']
        self.assertEqual((state['status'], state['products'], state['priced'], state['error']), ('ready', 1, 1, ''))
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        stored = json.loads(self.path.read_text())
        self.assertEqual(stored['sha256'], state['snapshot_sha256'])
        self.assertEqual(digest(stored['body']), stored['sha256'])
        self.assertTrue(all(digest(e['record']) == e['sha256'] for e in stored['body']['records']))
        self.assertEqual(len(self.catalog.search('AUX', kind='product')), 1)
        stored['body']['records'][0]['record']['price'] = '1.00'
        self.path.write_text(encode(stored))
        self.assertEqual(self.catalog.search('AUX', kind='product'), [])
        # A consistent outer hash cannot hide a modified record.
        stored['sha256'] = digest(stored['body'])
        self.path.write_text(encode(stored))
        with self.store.transaction() as s:
            s['site_sync']['snapshot_sha256'] = stored['sha256']
        self.assertEqual(self.catalog.search('AUX', kind='product'), [])
        self.assertIsNone(self.catalog.resolve({item_id(12)}))
        await self.catalog.sync()
        self.assertEqual(len(self.catalog.search('AUX', kind='product')), 1)
        # A cached record changed in memory is never served.
        self.catalog.loaded['by_id'][item_id(12)]['record']['price'] = '1.00'
        self.assertEqual(self.catalog.search('AUX', kind='product'), [])

    async def test_etag_304_refreshes_verification_and_changes_replace_snapshot(self):
        await self.catalog.sync()
        before = self.path.read_bytes()
        self.stale()
        self.assertEqual(self.catalog.search('AUX'), [])
        await self.catalog.sync()
        self.assertEqual(self.site.requests[-1].headers['if-none-match'], json.loads(before)['body']['etag'])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(len(self.catalog.search('AUX')), 1)
        self.site.data['products'][0]['price'] = '41000.50'
        await self.catalog.sync()
        self.assertEqual(self.catalog.search('AUX')[0]['pricing']['low'], 41000.5)
        self.assertIn('41 000,50 ₽', self.catalog.search('AUX')[0]['text'])
        self.assertIsNone(self.site.requests[0].headers.get('if-none-match'))

    async def test_freshness_gating_for_clients_and_stale_flag_for_staff(self):
        await self.catalog.sync()
        fresh = self.catalog.search('AUX', kind='product', owner=True)[0]
        self.assertFalse(fresh['stale'])
        self.assertEqual(self.catalog.public()['banners'], [])
        self.stale()
        self.assertEqual(self.catalog.search('AUX', kind='product'), [])
        self.assertIsNone(self.catalog.resolve({item_id(12)}))
        self.assertTrue(self.catalog.search('AUX', kind='product', owner=True)[0]['stale'])
        self.assertTrue(self.catalog.resolve({item_id(12)}, owner=True))
        self.assertEqual(self.catalog.public()['banners'], ['stale'])
        self.assertEqual(self.catalog.search('AUX', kind='work', owner=True), [])
        self.site.fail = httpx.ConnectError
        await self.catalog.sync()
        self.assertEqual(self.catalog.public()['banners'], ['stale', 'sync_error'])
        self.assertEqual(self.catalog.public()['sync']['error'], 'unreachable')

    async def test_card_matches_plan_and_tax_setting_applies_without_refetch(self):
        self.site.data = export(product(), product(pk=13, sku='ACH-2502 PF', price=None), product(pk=14, sku='Z-1', price='0.00'))
        await self.catalog.sync()
        card = self.catalog.search('ACH-2501 PF', kind='product')[0]
        moscow = datetime.fromtimestamp(self.store.read()['site_sync']['verified_at'], ZoneInfo('Europe/Moscow'))
        self.assertEqual(card, {
            'kind': 'product', 'name': 'Кондиционер AUX', 'model': 'ACH-2501 PF',
            'specifications': [{'name': 'Мощность охлаждения', 'value': '2.6 кВт'}], 'scope': '',
            'pricing': {'low': 39000.0, 'high': 39000.0, 'unit': 'шт', 'currency': 'RUB', 'tax': 'with_vat',
                        'as_of': moscow.date().isoformat(), 'freshness': 'current', 'confidence': 'site_price'},
            'item_id': 'site-' + hashlib.sha256(b'site:12').hexdigest()[:24], 'source': 'site',
            'url': ORIGIN + '/catalog/item/12/',
            'text': 'Цена на сайте 39 000 ₽ за шт., с НДС. До 25 м². Бренд: AUX. Серия: Prime. '
                    'Наличие и срок поставки подтверждает менеджер.'})
        unpriced = {c['model']: c for c in self.catalog.search('', kind='product')}
        self.assertIsNone(unpriced['ACH-2502 PF']['pricing'])
        self.assertIsNone(unpriced['Z-1']['pricing'])
        self.assertIn('уточнит менеджер', unpriced['Z-1']['text'])
        self.assertEqual(self.store.read()['site_sync']['priced'], 1)
        requests = len(self.site.requests)
        with self.store.transaction() as s:
            s['site']['tax'] = 'without_vat'
        card = self.catalog.search('ACH-2501 PF', kind='product')[0]
        self.assertEqual(card['pricing']['tax'], 'without_vat')
        self.assertIn('без НДС', card['text'])
        self.assertEqual(len(self.site.requests), requests)

    async def test_estimate_combines_site_price_and_kp_work_with_vat(self):
        await self.catalog.sync()
        work = kp_card('Монтаж кондиционера', '', 'work', 12000.0)
        raw = encode(work)
        record = {'id': 'auto-client-work', 'sha256': digest(raw), 'kind': 'work', 'item_id': work['item_id']}
        kp = Catalog(self.store, target='customer-test', site=self.catalog,
                     client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(
                         lambda request: httpx.Response(200, json={'original_text': raw}))))
        kp.update(status='ready', generation='generation', items=[record], checked_at=time.time())
        items = [{'item_id': item_id(12), 'quantity': 2}, {'item_id': work['item_id'], 'quantity': 2}]
        result = await kp.estimate(items)
        total = {'currency': 'RUB', 'tax': 'with_vat', 'low': 102000.0, 'high': 102000.0}
        self.assertEqual((result['status'], result['subtotals'], result['total']), ('preliminary', [total], total))
        self.assertEqual(result['included_kinds'], ['product', 'work'])
        self.assertEqual(result['lines'][0]['unit_price']['confidence'], 'site_price')
        self.assertEqual((result['lines'][0]['line_low'], result['lines'][0]['line_high']), (78000.0, 78000.0))
        with patch.object(app, 'store', self.store), patch.object(app, 'catalog', kp):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url=app.PUBLIC) as c:
                r = await c.post('/client/estimate', json={'items': items},
                                 headers={'Authorization': 'Bearer ' + self.store.read()['client_key']})
        self.assertEqual(r.json()['total'], total)
        # A different VAT mode on the site is never merged into one total.
        with self.store.transaction() as s:
            s['site']['tax'] = 'without_vat'
        result = await kp.estimate(items)
        self.assertIsNone(result['total'])
        self.assertEqual(len(result['subtotals']), 2)

    async def test_site_items_stay_calculable_while_kp_projection_is_not_ready(self):
        await self.catalog.sync()
        kp = Catalog(self.store, site=self.catalog)
        kp.update(status='building', items=[])
        work = 'item-' + 'b' * 24
        result = await kp.estimate([{'item_id': item_id(12), 'quantity': 1}, {'item_id': work, 'quantity': 1}])
        self.assertEqual(result['status'], 'incomplete')
        self.assertIsNone(result['total'])
        self.assertEqual([line['item_id'] for line in result['lines']], [item_id(12)])
        self.assertEqual(result['missing'], [{'item_id': work, 'reason': 'Каталог КП обновляется. Цену уточнит менеджер.'}])
        self.assertEqual((await kp.estimate([{'item_id': work, 'quantity': 1}]))['status'], 'unavailable')
        unknown = await kp.estimate([{'item_id': 'site-' + '0' * 24, 'quantity': 1}])
        self.assertIn('не найдена', unknown['missing'][0]['reason'])
        self.stale()
        result = await kp.estimate([{'item_id': item_id(12), 'quantity': 1}])
        self.assertEqual(result['missing'], [{'item_id': item_id(12), 'reason': 'Каталог сайта обновляется. Цену уточнит менеджер.'}])
        self.assertEqual((await kp.estimate([{'item_id': item_id(12), 'quantity': 1}], owner=True))['total']['low'], 39000.0)
        with self.assertRaises(ValueError):
            await kp.estimate([{'item_id': item_id(12), 'quantity': 1.5}], owner=True)

    async def test_published_skus_differing_only_by_separators_are_both_kept(self):
        self.site.data = export(product(pk=20, sku='AUX-09/W'), product(pk=21, sku='AUX-09W', price='41000.00'),
                                product(pk=22, sku='ACH 2501 PF'))
        await self.catalog.sync()
        state = self.store.read()['site_sync']
        self.assertEqual((state['status'], state['products'], state['priced'], state['problems']), ('ready', 3, 3, []))
        cards = {c['model']: c for c in self.catalog.search('', kind='product')}
        self.assertEqual({m: c['item_id'] for m, c in cards.items()},
                         {'AUX-09/W': item_id(20), 'AUX-09W': item_id(21), 'ACH 2501 PF': item_id(22)})
        self.assertEqual([c['model'] for c in self.catalog.search('AUX-09W', kind='product')], ['AUX-09W'])
        prices = self.catalog.resolve({item_id(20), item_id(21)})
        self.assertEqual((prices[item_id(20)]['pricing']['low'], prices[item_id(21)]['pricing']['low']), (39000.0, 41000.0))
        # An ambiguous normalized SKU hides no КП card; an unambiguous one still does.
        ambiguous = kp_card('Кондиционер', 'aux 09w', price=35000.0)
        duplicate = kp_card('Кондиционер', 'ACH-2501-PF', price=30000.0)
        items = self.catalog.client_items('', 'product', [ambiguous, duplicate])
        self.assertEqual([(i['source'], i['item_id']) for i in items],
                         [('site', item_id(20)), ('site', item_id(21)), ('site', item_id(22)), ('kp', ambiguous['item_id'])])

    async def test_kp_duplicate_gives_way_to_its_site_card_beyond_the_site_share(self):
        self.site.data = export(*(product(pk=n, sku=f'ASW-H{n:02}') for n in range(1, 11)))
        await self.catalog.sync()
        query = 'кондиционер AUX 25 м²'
        ranked = [c['model'] for c in self.catalog.search(query, kind='product', limit=20)]
        self.assertEqual(len(ranked), 10)
        lower = ranked[8]  # Ranked below the site share of a mixed search (8 of 12).
        duplicate = kp_card('Кондиционер AUX', lower.lower().replace('-', ' '), price=30000.0)
        shown = kp_card('Кондиционер AUX', ranked[0], price=30000.0)
        other = kp_card('Кондиционер старый', 'OLD-1', price=25000.0)
        items = self.catalog.client_items(query, 'all', [duplicate, shown, other])
        self.assertEqual([(i['source'], i['model']) for i in items],
                         [('site', m) for m in ranked[:8]] + [('site', lower), ('kp', 'OLD-1')])
        self.assertEqual(items[8]['pricing']['confidence'], 'site_price')

    async def test_rejected_export_names_only_pk_and_field_for_the_owner(self):
        secret = 'SENSITIVE ' * 30
        cases = [(lambda e: e['products'][1].update(name=secret), [{'pk': 13, 'field': 'name'}]),
                 (lambda e: e['products'][1]['specifications'][0].update(value=secret),
                  [{'pk': 13, 'field': 'specifications.value'}]),
                 (lambda e: e['products'][1].update(**{secret.strip()[:20]: 1}), [{'pk': 13, 'field': '?'}]),
                 (lambda e: e['products'][1].update(pk=secret), [{'pk': None, 'field': 'pk'}]),
                 (lambda e: e['products'][1].update(permalink=ORIGIN + '/catalog/item/99/'), [{'pk': 13, 'field': 'permalink'}]),
                 (lambda e: e['products'][1].update(sku='​'), [{'pk': 13, 'field': 'sku'}]),
                 (lambda e: e['products'].append(product(pk=13, sku='OTHER-1')), [{'pk': 13, 'field': 'pk'}]),
                 (lambda e: e['reference']['brands'][0].update(name='​'), [{'pk': None, 'field': 'reference.brands.name'}]),
                 (lambda e: e.update(site_url=secret[:200]), [{'pk': None, 'field': 'site_url'}])]
        for number, (change, problems) in enumerate(cases):
            with self.subTest(number=number):
                data = export(product(), product(pk=13, sku='ACH-2502 PF'))
                change(data)
                with self.assertRaises(SiteError) as error:
                    build(json.dumps(data).encode(), ORIGIN, None)
                self.assertEqual((error.exception.code, error.exception.errors), ('invalid_export', problems))
        await self.catalog.sync()
        self.site.data['products'].append(product(pk=13, sku='ACH-2502 PF', name=secret))
        await self.catalog.sync()
        board = self.catalog.public()
        self.assertEqual((board['sync']['status'], board['sync']['error'], board['banners']),
                         ('error', 'invalid_export', ['sync_error']))
        self.assertEqual(board['sync']['problems'], [
            {'pk': 13, 'field': 'name', 'admin_url': ORIGIN + '/admin/snippets/catalog/product/edit/13/'}])
        self.assertNotIn('SENSITIVE', json.dumps(board) + json.dumps(self.store.read()))
        # The previous verified snapshot stays in use until the export is fixed.
        self.assertEqual(len(self.catalog.search('AUX', kind='product')), 1)
        self.site.data['products'][1]['name'] = 'Кондиционер AUX'
        await self.catalog.sync()
        self.assertEqual((self.catalog.public()['sync']['status'], self.catalog.public()['sync']['problems']), ('ready', []))


class SiteRouteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root)
        self.store.initialize()
        self.site = FakeSite()
        self.catalog = SiteCatalog(self.store, client=self.site.factory)
        self.enterContext(patch.object(app, 'store', self.store))
        self.enterContext(patch.object(app, 'site_catalog', self.catalog))
        self.enterContext(patch.object(app, 'catalog', Catalog(self.store, site=self.catalog)))
        s = self.store.read()
        self.owner = {'Remote-User': app.OWNER, 'X-Workspace-Proxy': s['board_key'], 'Origin': app.PUBLIC}
        self.service = {'Authorization': 'Bearer ' + s['board_key']}
        self.customer = {'Authorization': 'Bearer ' + s['client_key']}

    async def asyncSetUp(self):
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url=app.PUBLIC)

    async def asyncTearDown(self):
        await self.client.aclose()

    def config(self, role):
        state = self.store.read()
        key = state['board_key' if role == 'staff' else 'client_key']
        return app.agent_config(role, Request({'type': 'http', 'method': 'GET', 'path': '/agent-config/' + role,
                                               'headers': [(b'authorization', ('Bearer ' + key).encode())]}))

    async def connect(self):
        r = await self.client.post('/board/api/site', headers=self.owner,
                                   json={'reader_token': READER, 'writer_token': WRITER, 'tax': 'with_vat'})
        self.assertEqual(r.status_code, 200, r.text)
        await self.catalog.sync()
        return r

    def sales_station(self):
        auth = 'Bearer ' + 'b' * 64
        with self.store.transaction() as s:
            access.register_owner(s, access.digest('a' * 64), 'Office', 'integrator')
            owner = access.registry(s)['people']['owner']
            invite = access.invite(s, owner, 'Sales', 'sales')
            access.redeem(s, {**invite, 'name': 'Shop', 'proof': access.digest('b' * 64)})
            person, _ = access.identity(s, auth)
        return {'Authorization': auth}, person['id']

    async def test_paseo_products_pages_search_and_links_use_the_verified_catalog(self):
        headers, employee = self.sales_station()
        self.site.data = export(*(product(pk, f'TS-{pk:03}/Q', price=None if pk == 42 else '0',
                                          name=f'Unit {pk:02}') for pk in range(43, 0, -1)))
        # A site can export canonical storefront links on a domain distinct from its admin host.
        self.site.data = json.loads(json.dumps(self.site.data).replace(ORIGIN, 'https://store.example.test'))
        await self.connect()
        requests_after_sync = len(self.site.requests)
        url = '/paseo/api/products'
        for invalid in ({}, self.customer, self.service, self.owner):
            self.assertEqual((await self.client.get(url, headers=invalid)).status_code, 401)
        listing = (await self.client.get(url, headers=headers)).json()
        self.assertEqual((listing['status'], listing['total'], listing['page'], listing['pages']), ('ready', 43, 1, 2))
        self.assertEqual([p['pk'] for p in listing['products']], list(range(1, 41)))
        self.assertIsNotNone(listing['verified_at'])
        self.assertEqual(listing['products'][0], {
            'pk': 1, 'sku': 'TS-001/Q', 'name': 'Unit 01', 'brand': 'AUX', 'category': 'Кондиционеры',
            'price': '0.00', 'url': 'https://store.example.test/catalog/item/1/',
            'admin_url': ORIGIN + '/admin/snippets/catalog/product/edit/1/'})
        for query in ('', 'кОнДиЦиОнЕрЫ aux UNIT'):
            last = (await self.client.get(url, params={'q': query, 'page': 50}, headers=headers)).json()
            self.assertEqual((last['page'], [p['pk'] for p in last['products']]), (2, [41, 42, 43]))
        for query in ('ts042q', 'UNIT 42', 'ts-042/q'):
            found = (await self.client.get(url, params={'q': query}, headers=headers)).json()
            self.assertEqual((found['total'], found['products'][0]['pk'], found['products'][0]['price']), (1, 42, None))
        absent = (await self.client.get(url, params={'q': 'zzz'}, headers=headers)).json()
        self.assertEqual((absent['status'], absent['total'], absent['products']), ('ready', 0, []))
        for params in ({'page': 0}, {'page': 5001}, {'q': 'x' * 161}):
            self.assertEqual((await self.client.get(url, headers=headers, params=params)).status_code, 422)
        self.assertEqual(len(self.site.requests), requests_after_sync)
        with self.store.transaction() as s:
            access.revoke(s, access.registry(s)['people']['owner'], employee)
        self.assertEqual((await self.client.get(url, headers=headers)).status_code, 401)

    async def test_paseo_products_distinguish_empty_stale_and_disconnected_catalogs(self):
        headers, _ = self.sales_station()

        async def catalog_status(status, count=0):
            response = await self.client.get('/paseo/api/products', headers=headers)
            self.assertEqual(response.status_code, 200)
            data = response.json()
            self.assertEqual((data['status'], data['total'], len(data['products'])), (status, count, count))

        await catalog_status('unconfigured')
        self.site.data['products'] = []
        await self.connect()
        await catalog_status('ready')
        self.site.data = export()
        await self.catalog.sync()
        await catalog_status('ready', 1)
        self.site.fail = httpx.ConnectError
        await self.catalog.sync()
        await catalog_status('stale', 1)
        self.site.fail = None
        await self.catalog.sync()
        with self.store.transaction() as s:
            s['site_sync']['verified_at'] = time.time() - 7200
        await catalog_status('stale', 1)
        self.catalog.path.write_bytes(b'{}')
        await catalog_status('unavailable')
        await self.client.post('/board/api/site', headers=self.owner, json={'clear': ['reader']})
        await catalog_status('unconfigured')

    async def test_staff_sections_forward_filters_and_reject_mismatched_results(self):
        sales, _ = self.sales_station()
        await self.connect()
        url = '/paseo/api/products'
        sections = [{'slug': 'duct', 'name': 'Cooling', 'count': 41}, {'slug': 'wall', 'name': 'Cooling', 'count': 2}]
        response = {'site_url': ORIGIN, 'publication': 'all', 'products': [], 'page': 1, 'total': 43,
                    'sections': sections, 'writes_enabled': True}
        calls = []

        def handler(req):
            self.assertEqual(req.headers['authorization'], 'Bearer ' + READER)
            calls.append(dict(req.url.params))
            return httpx.Response(200, json=response)

        self.catalog.client_factory = lambda origin: SiteClient(origin, transport=httpx.MockTransport(handler))

        async def read(**params):
            return (await self.client.get(url, headers=sales, params={'publication': 'all', **params})).json()

        summary = await read(group_by='category', q='cooling')
        self.assertEqual((summary['sections'], summary['products'], summary['total'], summary['pages']), (sections, [], 43, 0))
        self.assertEqual(calls[-1], {'publication': 'all', 'group_by': 'category', 'q': 'cooling', 'page': '1'})
        for invalid in ([sections[0], sections[0]], [{**sections[0], 'count': 42}]):
            response['sections'] = invalid
            self.assertEqual((await read(group_by='category'))['status'], 'unavailable')
        response.pop('sections')
        row = {'pk': 51, 'sku': 'CL-51', 'name': 'Model', 'category': 'Cooling', 'category_slug': 'duct', 'brand': '',
               'is_published': False, 'price': None, 'version': 'a' * 64, 'thumbnail': None}
        response.update(products=[row], page=2, total=41, category='duct')
        page = await read(category='duct', page=2, q='cooling')
        self.assertEqual((page['category'], page['page'], page['total'], page['products'][0]['pk']), ('duct', 2, 41, 51))
        self.assertEqual(calls[-1], {'publication': 'all', 'category': 'duct', 'q': 'cooling', 'page': '2'})
        row['category_slug'] = 'wall'
        self.assertEqual((await read(category='duct', page=2))['status'], 'unavailable')
        response.pop('category')
        row.pop('category_slug')
        response.update(page=1, total=1)
        self.assertEqual((await read(category='duct'))['status'], 'unavailable')
        legacy = await read(group_by='category')
        self.assertNotIn('sections', legacy)
        self.assertEqual(legacy['products'][0]['pk'], 51)
        for params in ({'category': 'a/b'}, {'group_by': 'brand'}, {'group_by': 'category', 'category': 'duct'}):
            self.assertEqual((await self.client.get(url, headers=sales, params=params)).status_code, 422)
        self.assertEqual((await self.client.get(url, params={'group_by': 'category'})).status_code, 401)

    async def test_sections_in_the_published_snapshot_preserve_category_identity_and_paging(self):
        sales, _ = self.sales_station()
        second = {'slug': 'special', 'name': 'Кондиционеры'}
        self.site.data = export(*(product(pk, f'AC-{pk:03}', name=f'Unit {pk:02}') for pk in range(1, 43)),
                                product(43, 'D-43', category=second))
        self.site.data['reference']['categories'].insert(0, {**second, 'show_in_catalog': True,
            'url': ORIGIN + '/catalog/category/special/'})
        await self.connect()

        async def read(publication='published', **params):
            return (await self.client.get('/paseo/api/products', headers=sales,
                                          params={'publication': publication, **params})).json()

        summary = await read(group_by='category')
        self.assertEqual((summary['status'], summary['total'], summary['sections']), ('stale', 43, [
            {**second, 'count': 1}, {'slug': 'konditsionery', 'name': 'Кондиционеры', 'count': 42}]))
        self.assertFalse(summary['can_edit'])
        page = await read(category='konditsionery', page=2)
        self.assertEqual((page['category'], page['total'], [p['pk'] for p in page['products']]), ('konditsionery', 42, [41, 42]))
        self.assertTrue(all(p['is_published'] and p['version'] is None for p in page['products']))
        self.assertEqual((await read(group_by='category', q='d43'))['sections'], [{**second, 'count': 1}])
        self.assertEqual((await read(category='missing'))['products'], [])
        for publication in ('unpublished', 'all'):
            self.assertEqual((await read(publication, group_by='category'))['status'], 'unavailable')

    async def test_staff_products_policy_private_images_and_scoped_edits(self):
        sales, employee = self.sales_station()
        owner = {'Authorization': 'Bearer ' + 'a' * 64}
        url = '/paseo/api/products'
        await self.connect()
        row = {'pk': 36, 'name': 'Staff item', 'sku': 'SPECIAL-3', 'brand': 'AB', 'category': 'Heat',
               'is_published': False, 'price': '11.50', 'version': 'f'*64, 'thumbnail': ORIGIN+'/media/images/36.jpg'}
        writes = []
        def handler(req):
            if req.method == 'GET':
                self.assertEqual(req.headers['authorization'], 'Bearer ' + READER)
                self.assertEqual(req.url.path, '/api/agent/v1/products/')
                return httpx.Response(200, json={'site_url': ORIGIN, 'publication': req.url.params['publication'],
                    'writes_enabled': True, 'products': [row], 'total': 1, 'page': 1})
            self.assertEqual(req.headers['authorization'], 'Bearer ' + WRITER)
            self.assertEqual(req.url.path, '/api/agent/v1/products/36/edit/')
            body = json.loads(req.content)
            writes.append((req.headers['idempotency-key'], body))
            return httpx.Response(200, json={'pk': 36, 'version': 'e'*64, 'editor': body['actor'],
                'name': 'Staff item', 'price': '11.50', 'is_published': False, **body['fields']})
        self.catalog.client_factory = lambda origin: SiteClient(origin, transport=httpx.MockTransport(handler))
        async def listed():
            return (await self.client.get(url, params={'publication': 'unpublished'}, headers=sales)).json()
        data = await listed()
        self.assertEqual((data['status'], data['total'], data['can_edit']), ('ready', 1, False))
        self.assertIsNone(data['products'][0]['url'])
        self.assertEqual(data['products'][0]['thumbnail'], row['thumbnail'])
        self.assertEqual(data['products'][0]['admin_url'], ORIGIN+'/admin/snippets/catalog/product/edit/36/')
        self.assertNotIn(row['sku'], self.catalog.path.read_text())
        with patch.object(app.catalog, 'search', AsyncMock(return_value=[])):
            known = await self.client.get('/client/knowledge', headers=self.customer,
                                          params={'query': row['sku'], 'kind': 'product'})
        self.assertEqual(known.status_code, 200)
        self.assertNotIn(row['sku'], known.text)
        path = url+'/36/edit'
        body = {'site': data['site'], 'version': row['version'], 'request_id': 'a'*32, 'fields': {'price': None}}
        async def edit(payload, who=sales):
            return await self.client.post(path, headers=who, json=payload)
        self.assertEqual((await edit(body)).json()['status'], 'disabled')
        self.assertEqual((await edit(body, self.customer)).status_code, 401)
        defaults = (await self.client.get(url+'/access', headers=owner)).json()
        self.assertEqual(set(defaults['roles']), {'integrator', 'director', 'sales'})
        self.assertEqual((await self.client.get(url+'/access', headers=sales)).status_code, 403)
        policy = {'roles': defaults['roles'], 'revision': 0, 'previous_writes': False, 'writes_enabled': True}
        self.assertEqual((await self.client.post(url+'/access', headers=sales, json=policy)).status_code, 403)
        saved = (await self.client.post(url+'/access', headers=owner, json=policy)).json()
        self.assertTrue(saved['writes_enabled'])
        self.assertTrue((await listed())['can_edit'])
        for invalid in ({**body, 'actor': 'owner'}, {**body, 'fields': {'sku': 'BAD'}},
                        {**body, 'fields': {'name': '  '}}, {**body, 'fields': {'is_published': None}}):
            self.assertEqual((await edit(invalid)).status_code, 422)
        self.assertEqual((await edit({**body, 'site': 'b'*64})).json()['status'], 'conflict')
        self.assertFalse(writes)
        self.assertEqual((await edit(body)).json()['status'], 'saved')
        self.assertEqual((await edit(body)).json()['status'], 'saved')
        self.assertEqual(writes[0], writes[1])
        self.assertEqual(writes[0][1], {'actor': employee, 'version': row['version'], 'fields': {'price': None}})
        change = {'roles': [], 'revision': saved['revision']}
        self.assertEqual((await self.client.post(url+'/access', headers=owner, json=change)).status_code, 200)
        self.assertEqual((await self.client.post(url+'/access', headers=owner, json=change)).status_code, 409)
        self.assertFalse((await listed())['can_edit'])
        self.assertEqual((await edit(body)).status_code, 403)
        self.assertEqual((await edit(body, owner)).json()['status'], 'saved')
        self.assertEqual(writes[-1][1]['actor'], 'owner')

    async def test_staff_products_validate_status_site_changes_and_unknown_edits(self):
        sales, _ = self.sales_station()
        await self.connect()
        with self.store.transaction() as s:
            s['site']['writes_enabled'] = True
        url = '/paseo/api/products'
        row = {'pk': 7, 'sku': 'TO-7', 'name': 'A', 'price': None, 'is_published': False, 'category': 'C',
               'brand': '', 'thumbnail': 'https://other.example.test/media/foreign.jpg', 'version': 'c'*64}
        response = {'site_url': ORIGIN, 'publication': 'all', 'products': [row], 'total': 1,
                    'writes_enabled': False, 'page': 1}
        edit_status = 409
        def handler(req):
            if req.method == 'POST':
                return httpx.Response(edit_status, json={'code': 'version_conflict'} if edit_status == 409 else {})
            return httpx.Response(200, json=response)
        self.catalog.client_factory = lambda origin: SiteClient(origin, transport=httpx.MockTransport(handler))
        async def read(pub):
            return (await self.client.get(url, params={'publication': pub}, headers=sales)).json()
        all_rows = await read('all')
        self.assertFalse(all_rows['can_edit'])
        self.assertIsNone(all_rows['products'][0]['thumbnail'])
        mismatch = await read('unpublished')
        self.assertEqual((mismatch['status'], mismatch['products']), ('unavailable', []))
        response['publication'] = 'published'  # Broken upstream returns an unpublished row in the public view.
        fallback = await read('published')
        self.assertEqual(fallback['status'], 'stale')
        self.assertTrue(all(p['is_published'] and p['sku'] != 'TO-7' for p in fallback['products']))
        body = {'site': all_rows['site'], 'version': row['version'], 'request_id': '1'*32, 'fields': {'is_published': True}}
        self.assertEqual((await self.client.post(url+'/7/edit', headers=sales, json=body)).json()['status'], 'conflict')
        edit_status = 503
        self.assertEqual((await self.client.post(url+'/7/edit', headers=sales, json=body)).json()['status'], 'unconfirmed')
        self.assertEqual((await self.client.get(url, params={'publication': 'some'}, headers=sales)).status_code, 422)

    async def test_owner_settings_never_echo_tokens_and_check_roles_on_site(self):
        with self.assertLogs(level='DEBUG') as logs:
            r = await self.connect()
            body = r.json()
            self.assertEqual((body['reader_configured'], body['writer_configured'], body['writes_enabled']), (True, True, False))
            self.assertEqual(body['tokens']['writer']['user'], 'x-crm-ai-writer')
            self.assertEqual(body['tokens']['reader']['age_days'], 3)
            listing = await self.client.get('/board/api/site', headers=self.owner)
            self.assertEqual(listing.json()['sync']['products'], 1)
            enabled = await self.client.post('/board/api/site', headers=self.owner, json={'writes_enabled': True})
            self.assertTrue(enabled.json()['writes_enabled'])
            self.site.fail = httpx.ConnectError
            await self.catalog.sync()
            self.site.fail = None
            for payload in ({'reader_token': WRITER}, {'writer_token': READER}, {'reader_token': 'wagtail_' + 'X' * 30},
                            {'reader_token': 'short'}, {'reader_token': READER, 'writer_token': READER},
                            {'origin': 'http://example.test'}, {'tax': 'vat_20'}, {'writes_enabled': 'yes'},
                            {'clear': ['all']}, {'reader_token': READER, 'clear': ['reader']}, {'token': READER}):
                with self.subTest(payload=payload):
                    failed = await self.client.post('/board/api/site', headers=self.owner, json=payload)
                    self.assertEqual(failed.status_code, 400)
                    self.assertNotIn(READER, failed.text)
                    self.assertNotIn(WRITER, failed.text)
                    self.assertNotIn('SENSITIVE', failed.text)
            logging.getLogger('workspace').warning('canary')
        state = self.store.read()['site']
        self.assertEqual((state['reader_token'], state['writer_token']), (READER, WRITER))
        output = '\n'.join(logs.output)
        responses = r.text + listing.text + enabled.text + json.dumps(self.config('staff')) + json.dumps(self.config('client'))
        for secret in (READER, WRITER):
            self.assertNotIn(secret, responses)
            self.assertNotIn(secret, output)
        self.assertNotIn(ORIGIN, output)
        cleared = await self.client.post('/board/api/site', headers=self.owner, json={'clear': ['writer']})
        self.assertEqual((cleared.json()['writer_configured'], cleared.json()['writes_enabled']), (False, False))
        with_writes = await self.client.post('/board/api/site', headers=self.owner, json={'writes_enabled': True})
        self.assertEqual(with_writes.status_code, 400)

    async def test_owner_origin_and_role_are_required(self):
        before = self.store.read()
        s = before
        for headers, status in (({}, 401), (self.customer, 401), (self.service, 401),
                                (self.owner | {'X-Workspace-Proxy': s['client_key']}, 401),
                                (self.owner | {'Origin': 'https://untrusted.test'}, 403)):
            r = await self.client.post('/board/api/site', headers=headers, json={'reader_token': READER})
            self.assertEqual(r.status_code, status)
            r = await self.client.post('/board/api/site/sync', headers=headers, json={})
            self.assertEqual(r.status_code, status)
        for headers in ({}, self.customer, self.service):
            self.assertEqual((await self.client.get('/board/api/site', headers=headers)).status_code, 401)
        self.assertEqual(self.store.read(), before)
        self.assertEqual(self.site.requests, [])
        self.assertEqual((await self.client.get('/board/assets/site.js', headers=self.owner)).status_code, 200)

    async def test_address_change_rechecks_kept_tokens_and_revokes_snapshot(self):
        await self.connect()
        self.assertTrue(self.catalog.path.exists())
        self.catalog.wake.clear()
        count = len(self.site.requests)
        r = await self.client.post('/board/api/site', headers=self.owner, json={'origin': 'https://shop.example.test'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual([q.url.host for q in self.site.requests[count:]], ['shop.example.test'] * 2)
        self.assertEqual(r.json()['sync']['status'], 'pending')
        self.assertFalse(self.catalog.path.exists())
        self.assertEqual(self.catalog.search('AUX', owner=True), [])
        self.assertTrue(self.catalog.wake.is_set())
        self.site.users.pop(READER)
        r = await self.client.post('/board/api/site', headers=self.owner, json={'origin': ORIGIN})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.store.read()['site']['origin'], 'https://shop.example.test')

    async def test_client_knowledge_merges_site_first_and_hides_exact_kp_duplicate(self):
        await self.connect()
        duplicate = kp_card('Кондиционер', 'ach 2501-pf', price=35000.0)
        other = kp_card('Кондиционер', 'ACH-2501', price=30000.0)
        work = kp_card('Монтаж кондиционера', 'ACH-2501 PF', 'work', 12000.0)
        with patch.object(app.catalog, 'search', AsyncMock(return_value=[duplicate, other, work])) as search:
            r = await self.client.get('/client/knowledge', params={'query': 'кондиционер ACH-2501 PF', 'kind': 'all'},
                                      headers=self.customer)
            search.assert_awaited_once_with('кондиционер ACH-2501 PF', kind='all')
            items = r.json()['items']
            self.assertEqual([(i['source'], i['item_id']) for i in items],
                             [('site', item_id(12)), ('kp', other['item_id']), ('kp', work['item_id'])])
            self.assertEqual(items[0]['url'], ORIGIN + '/catalog/item/12/')
            self.assertNotIn('stale', items[0])
            self.assertIn('source=site', r.json()['instruction'])
            r = await self.client.get('/client/knowledge', params={'query': 'монтаж', 'kind': 'work'}, headers=self.customer)
            self.assertEqual([i['source'] for i in r.json()['items']], ['kp', 'kp', 'kp'])
            with self.store.transaction() as s:
                s['site_sync']['verified_at'] = time.time() - 3601
            r = await self.client.get('/client/knowledge', params={'query': 'кондиционер', 'kind': 'product'},
                                      headers=self.customer)
            self.assertEqual([i['item_id'] for i in r.json()['items']], [c['item_id'] for c in (duplicate, other, work)])

    async def test_client_results_are_limited_and_keep_room_for_kp_in_mixed_search(self):
        self.site.data = export(*(product(pk=n, sku='ACH-' + str(n)) for n in range(1, 16)))
        await self.connect()
        cards = [kp_card('Кондиционер старый ' + str(n), 'OLD-' + str(n)) for n in range(5)]
        with patch.object(app.catalog, 'search', AsyncMock(return_value=cards)):
            for kind, sources in (('product', ['site'] * 12), ('all', ['site'] * 8 + ['kp'] * 4)):
                r = await self.client.get('/client/knowledge', params={'query': 'кондиционер', 'kind': kind},
                                          headers=self.customer)
                self.assertEqual([i['source'] for i in r.json()['items']], sources)

    async def test_mixed_staff_search_keeps_room_for_kp_works(self):
        self.site.data = export(*(product(pk=n, sku='ACH-' + str(n)) for n in range(1, 16)))
        await self.connect()
        works = [kp_card('Монтаж кондиционера ' + str(n), '', 'work', 12000.0) for n in range(5)]
        query = 'Подбери кондиционер AUX до 25 м² и посчитай два комплекта с монтажом'
        for cards, params, sources in ((works, {}, ['site'] * 7 + ['kp'] * 3), (works[:1], {}, ['site'] * 9 + ['kp']),
                                       (works, {'limit': 20}, ['site'] * 15 + ['kp'] * 5), ([], {}, ['site'] * 10),
                                       (works, {'kind': 'product'}, ['site'] * 10), (works, {'source': 'site'}, ['site'] * 10),
                                       (works, {'source': 'kp'}, ['kp'] * 5)):
            with self.subTest(cards=len(cards), params=params), \
                    patch.object(app.catalog, 'search', AsyncMock(return_value=cards)):
                r = await self.client.get('/internal/site/search', headers=self.service, params={'query': query, **params})
                items = r.json()['items']
                self.assertEqual([i['source'] for i in items], sources)
                if sources[-1] == 'kp':
                    self.assertEqual(items[-1]['kind'], 'work')

    async def test_internal_routes_require_service_and_label_sources(self):
        await self.connect()
        for headers in ({}, self.customer, {'Authorization': 'Bearer ' + self.store.read()['client_hermes_key']}):
            self.assertEqual((await self.client.get('/internal/site/search', headers=headers)).status_code, 401)
            self.assertEqual((await self.client.get('/internal/site/reference', headers=headers)).status_code, 401)
            self.assertEqual((await self.client.post('/internal/site/estimate', headers=headers,
                                                     json={'items': []})).status_code, 401)
        work = kp_card('Монтаж кондиционера', '', 'work', 12000.0)
        with patch.object(app.catalog, 'search', AsyncMock(return_value=[work])) as search:
            r = await self.client.get('/internal/site/search', headers=self.service,
                                      params={'query': 'AUX', 'source': 'all', 'limit': 5})
            search.assert_awaited_once_with('AUX', kind='all', owner=True, limit=5)
            body = r.json()
            self.assertEqual([i['source'] for i in body['items']], ['site', 'kp'])
            self.assertFalse(body['items'][0]['stale'])
            self.assertEqual(body['site']['products'], 1)
            r = await self.client.get('/internal/site/search', headers=self.service, params={'query': 'AUX', 'source': 'site'})
            self.assertEqual([i['source'] for i in r.json()['items']], ['site'])
            self.assertEqual(search.await_count, 1)
            for params in ({'limit': 21}, {'limit': 0}, {'query': 'x' * 1001}):
                self.assertEqual((await self.client.get('/internal/site/search', headers=self.service,
                                                        params=params)).status_code, 400)
        r = await self.client.get('/internal/site/reference', headers=self.service, params={'category': 'konditsionery'})
        self.assertEqual([a['slug'] for a in r.json()['attributes']], ['cooling', 'warranty'])
        self.assertEqual(r.json()['categories'][0]['products'], 1)
        self.assertEqual((await self.client.get('/internal/site/reference', headers=self.service,
                                                params={'category': 'unknown'})).status_code, 400)
        r = await self.client.post('/internal/site/estimate', headers=self.service,
                                   json={'items': [{'item_id': item_id(12), 'quantity': 3}]})
        self.assertEqual(r.json()['total']['low'], 117000.0)
        self.assertFalse(r.json()['site']['stale'])
        r = await self.client.post('/internal/site/estimate', headers=self.service, json={'items': [], 'prices': [1]})
        self.assertEqual(r.status_code, 400)
        # The site snapshot is never queued for Hindsight.
        self.assertFalse(self.store.read()['memory_queue'])


if __name__ == '__main__':
    unittest.main()
