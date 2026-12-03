import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from test_site_plans import FakeSite, Snapshot, ORIGIN, READER, WRITER, PNG, state
from test_price_workbook import workbook, worksheet
from workspace import app, import_workbooks, paseo_access as access, price_import, product_import
from workspace.site_catalog import norm_sku
from workspace.site_client import SiteClient, SiteError
from workspace.state import Store


class ProductImportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store = Store(Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.site, catalog = FakeSite(), Snapshot()
        self.catalog = catalog
        catalog.client_factory = self.site.factory
        self.enterContext(patch.object(app, 'store', self.store))
        self.enterContext(patch.object(app, 'site_catalog', catalog))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url='https://crm.test'))
        self.owner = {'Authorization': 'Bearer ' + 'a' * 64}
        self.sales = {'Authorization': 'Bearer ' + 'b' * 64}
        with self.store.transaction() as s:
            s['site'] = {'origin': ORIGIN, 'reader_token': READER, 'writer_token': WRITER, 'writes_enabled': True}
            access.register_owner(s, access.digest('a' * 64), 'Office', 'integrator')
            invite = access.invite(s, access.registry(s)['people']['owner'], 'Sales', 'sales')
            access.redeem(s, {**invite, 'name': 'Sales PC', 'proof': access.digest('b' * 64)})
        self.base = '/paseo/api/product-import/' + 'a' * 32 + '/'
        self.sources = ['https://supplier.example/ac', 'https://supplier.example/other']
        self.brief = {'urls': self.sources, 'comment': 'First as a draft', 'language': 'en'}
        first = await self.client.post(self.base + 'start', json=self.brief, headers=self.sales)
        self.assertEqual(first.status_code, 200, first.text)
        self.agent = first.json()['agent']
        self.assertIn('xcrm_present_products', first.json()['instructions'])
        self.assertIn('create_attribute', first.json()['instructions'])

    def card(self, sku, **changes):
        return {'sku': sku, 'name': 'Unit ' + sku, 'category': 'konditsionery', 'source': self.sources[0],
                'summary': 'Confirmed model', 'price': '1500.00', 'is_published': True, **changes}

    async def call(self, operation, **payload):
        return await self.client.post(self.base + operation, headers=self.sales, json={'agent': self.agent, **payload})

    async def attach(self, rows, *, large=False):
        response = await self.client.post('/paseo/api/import-workbooks/begin', headers=self.sales, json={})
        self.assertEqual(response.status_code, 200, response.text)
        grant = response.json()
        headers = {'Authorization': 'Upload ' + grant['token'], 'X-Filename': 'supplier.xlsx'}
        body = workbook([('Prices', 'visible', worksheet(rows)), ('Unused', 'visible', 'not XML')], large=large)
        url = '/paseo/workbook-upload'
        self.assertEqual((await self.client.post(url, headers=self.sales, content=b'x')).status_code, 401)
        self.assertEqual((await self.client.post(url, headers=headers, content=body)).status_code, 204)
        self.assertNotEqual((await self.client.post(url, headers=headers, content=b'x')).status_code, 204)
        info = '/paseo/api/import-workbooks/status'
        self.assertEqual((await self.client.post(info, headers=self.owner, json={'id': grant['id']})).status_code, 404)
        self.assertEqual((await self.client.post(info, headers=self.sales, json={'id': grant['id']})).json(),
                         {'name': 'supplier.xlsx', 'sheets': ['Prices', 'Unused']})
        return {'urls': [], 'language': 'en', 'comment': '', 'workbook': {'id': grant['id'], 'sheets': ['Prices']}}

    async def test_enrichment_is_separate_selected_frozen_and_only_changes_photo_and_specs(self):
        original = [self.card('ENRICH-A'), self.card('ENRICH-B', is_published=False)]
        review = await self.call('propose', proposal={'revision': 0, 'summary': 'Initial import', 'candidates': original})
        self.assertEqual(review.status_code, 200, review.text)
        await self.call('approve', revision=1, skus=['ENRICH-A', 'ENRICH-B'])
        for sku in ('ENRICH-A', 'ENRICH-B'):
            self.assertEqual((await self.call('create', sku=sku)).json()['status'], 'created')
        parent = (await self.call('state')).json()
        parent_base = self.base
        brief = {'request_id': 'e' * 32, 'urls': ['https://supplier.example/'], 'comment': 'Photos and specs only'}
        child = await self.call('begin-enrichment', brief=brief)
        self.assertEqual(child.status_code, 200, child.text)
        self.assertEqual(child.json(), (await self.call('begin-enrichment', brief=brief)).json())
        after = (await self.call('state')).json()
        self.assertEqual({k: v for k, v in after.items() if k != 'followup'}, parent)
        self.assertNotEqual(child.json()['id'], parent['id'])
        self.base = '/paseo/api/product-import/' + child.json()['id'] + '/'
        self.assertEqual((await self.client.post(self.base + 'state', headers=self.owner,
                                               json={'agent': self.agent})).status_code, 404)
        spec = {'name': 'Размеры', 'value': '800×300×200', 'unit': 'мм', 'attribute': None}
        addition = {'sku': 'ENRICH-A', 'source': 'https://supplier.example/model-a', 'summary': 'Exact model',
                    'photo_url': 'https://supplier.example/a.png', 'specifications': [spec]}
        draft = {'revision': 0, 'summary': 'Reviewed additions', 'candidates': [addition],
                 'issues': [{'sku': 'ENRICH-B', 'reason': 'No exact source'}]}
        for extra in ({'price': '1'}, {'is_published': False}, {'category': 'other'}):
            rejected = await self.call('enrichment-preview', proposal={**draft, 'candidates': [{**addition, **extra}]})
            self.assertEqual(rejected.status_code, 422, rejected.text)
        self.assertEqual((await self.call('enrichment-preview', proposal={**draft, 'issues': []})).status_code, 422)
        applied_before = len(self.site.applies)
        reviewed = await self.call('enrichment-preview', proposal=draft)
        self.assertEqual(reviewed.status_code, 200, reviewed.text)
        self.assertEqual(reviewed.json(), (await self.call('enrichment-preview', proposal=draft)).json())
        self.assertEqual(len(self.site.applies), applied_before)
        self.assertEqual(reviewed.json()['candidates'][0]['action'], 'enrich')
        self.assertEqual((await self.call('create', sku='ENRICH-A')).status_code, 409)
        self.assertEqual((await self.call('approve', revision=1, skus=['ENRICH-B'])).status_code, 409)
        self.assertEqual((await self.call('approve', revision=1, skus=['ENRICH-A'])).status_code, 200)
        self.assertEqual((await self.call('enrichment-preview', proposal={**draft, 'revision': 1})).status_code, 409)
        upload = await self.client.put(self.base + 'photo/' + self.agent + '/0', content=PNG, headers=self.sales)
        self.assertEqual(upload.status_code, 200, upload.text)
        before = dict(self.site.products[norm_sku('ENRICH-A')]['state'])
        result = await self.call('create', sku='ENRICH-A')
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['status'], 'updated')
        self.assertEqual(result.json(), (await self.call('create', sku='ENRICH-A')).json())
        saved = self.site.products[norm_sku('ENRICH-A')]['state']
        self.assertEqual({k: v for k, v in saved.items() if k not in ('cover', 'specifications')},
                         {k: v for k, v in before.items() if k not in ('cover', 'specifications')})
        self.assertEqual(saved['specifications'], [spec])
        self.assertEqual(saved['cover'], 'sha256:' + hashlib.sha256(PNG).hexdigest())
        checked = await self.call('verify', sku='ENRICH-A')
        self.assertTrue(checked.json()['matches'], checked.text)
        receipt = await self.call('checked', sku='ENRICH-A', verification='verified')
        self.assertEqual(receipt.json(), {'verification': 'verified'})
        self.assertEqual(len(self.site.applies), applied_before + 1)
        self.assertEqual((await self.call('create', sku='ENRICH-B')).status_code, 409)
        original_after = await self.client.post(parent_base + 'state', headers=self.sales, json={'agent': self.agent})
        self.assertEqual(original_after.json()['results'], parent['results'])

    async def test_large_enrichment_respects_site_lookup_limits_and_preserves_every_target(self):
        # A completed parent fixture and a real SiteClient over the in-memory HTTP site.
        skus = [f'ENRICH-{i:03d}' for i in range(330)]
        for sku in skus:
            self.site.add(sku, state(sku, specs=[]))
        path = product_import.task_path(self.store, 'a' * 32)
        parent = json.loads(path.read_text(encoding='utf-8'))
        parent.update(stage='done', selected=skus,
                      results={sku: {'status': 'created', 'pk': self.site.products[norm_sku(sku)]['pk']}
                               for sku in skus})
        path.write_text(json.dumps(parent), encoding='utf-8')
        child = await self.call('begin-enrichment', brief={'request_id': 'd' * 32, 'urls': self.sources})
        self.assertEqual(child.status_code, 200, child.text)
        self.base = '/paseo/api/product-import/' + child.json()['id'] + '/'
        specifications = [{'name': f'Dimension {i}', 'value': '800×300×200 ' * 10, 'unit': 'мм', 'attribute': None}
                          for i in range(48)]
        candidates = [{'sku': sku, 'source': self.sources[0], 'summary': 'Exact model',
                       'photo_url': 'https://supplier.example/model.png', 'specifications': specifications}
                      for sku in skus[:226]]
        notes = [{'sku': sku, 'reason': 'No exact source'} for sku in skus[226:]]
        draft = {'revision': 0, 'summary': 'Large complete review', 'candidates': candidates, 'issues': notes}
        self.assertGreater(len(json.dumps(draft, ensure_ascii=False).encode()), 1024 * 1024)
        response = await self.call('enrichment-preview', proposal=draft)
        self.assertEqual(response.status_code, 200, response.text[:1000])
        reviewed = response.json()
        self.assertEqual((reviewed['stage'], reviewed['revision'], reviewed['selected']), ('review', 1, []))
        self.assertEqual([c['sku'] for c in reviewed['candidates']], skus[:226])
        self.assertTrue(all(c['specifications'] == [{**s, 'create_attribute': None, 'add_to_category': False}
                                                  for s in specifications] for c in reviewed['candidates']))
        self.assertEqual(reviewed['enrichment_issues'], notes)
        progress = await self.call('progress')
        self.assertEqual(progress.json(), {k: reviewed[k] for k in
                                          ('id', 'agent', 'brief', 'stage', 'revision', 'selected', 'results')})
        self.assertLess(len(progress.content), 10000)
        self.assertEqual((await self.client.post(self.base + 'progress', headers=self.owner,
                                               json={'agent': self.agent})).status_code, 404)
        lookups = [json.loads(r.content)['skus'] for r in self.site.requests if r.url.path.endswith('/lookup/')]
        self.assertTrue(all(0 < len(batch) <= 50 for batch in lookups))
        self.assertEqual([sku for batch in lookups for sku in batch], skus[:226])
        self.assertEqual((await self.call('enrichment-preview', proposal=draft)).json(), reviewed)
        self.assertEqual((await self.call('create', sku=skus[0])).status_code, 409)
        self.assertFalse(self.site.applies)
        self.assertFalse(self.site.images)
        self.assertTrue(all(not p['state']['specifications'] for key, p in self.site.products.items()
                            if key in {norm_sku(sku) for sku in skus}))
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['results'], parent['results'])

    async def test_enrichment_does_not_overwrite_newer_edits_or_existing_photos(self):
        await self.call('propose', proposal={'revision': 0, 'summary': 'Initial', 'candidates': [self.card('RACE-PHOTO')]})
        await self.call('approve', revision=1, skus=['RACE-PHOTO'])
        await self.call('create', sku='RACE-PHOTO')
        child = (await self.call('begin-enrichment', brief={'request_id': 'f' * 32, 'urls': self.sources})).json()
        self.base = '/paseo/api/product-import/' + child['id'] + '/'
        addition = {'sku': 'RACE-PHOTO', 'source': self.sources[0], 'summary': 'Exact model',
                    'photo_url': 'https://supplier.example/a.png'}
        draft = {'revision': 0, 'summary': 'Photo', 'candidates': [addition]}
        with patch.object(SiteClient, 'lookup', side_effect=SiteError('timeout')):
            failed = await self.call('enrichment-preview', proposal=draft)
        self.assertEqual(failed.json()['errors'][0]['code'], 'site_timeout')
        self.assertIn('lookup', failed.json()['errors'][0]['message'])
        self.site.validate_override = httpx.Response(503, json={'code': 'retry_later', 'secret': 'SENSITIVE'})
        failed = await self.call('enrichment-preview', proposal=draft)
        self.assertEqual(failed.json()['errors'][0]['code'], 'site_retry_later')
        self.assertEqual(failed.json()['errors'][0]['sku'], 'RACE-PHOTO')
        self.assertNotIn('SENSITIVE', failed.text)
        self.assertEqual((await self.call('state')).json()['stage'], 'collecting')
        self.site.validate_override = httpx.Response(503, json={'code': 'writes_disabled'})
        self.assertEqual((await self.call('enrichment-preview', proposal=draft)).status_code, 409)
        self.site.validate_override = None
        product = self.site.products[norm_sku('RACE-PHOTO')]['state']
        product['cover'] = 'image:12'
        self.assertEqual((await self.call('enrichment-preview', proposal=draft)).json()['status'], 'invalid')
        product['cover'] = None
        self.assertEqual((await self.call('enrichment-preview', proposal=draft)).status_code, 200)
        await self.call('approve', revision=1, skus=['RACE-PHOTO'])
        await self.client.put(self.base + 'photo/' + self.agent + '/0', content=PNG, headers=self.sales)
        product['price'] = '1999.00'
        self.assertEqual((await self.call('create', sku='RACE-PHOTO')).json()['status'], 'conflict')
        self.assertIsNone(product['cover'])
        self.assertEqual(product['price'], '1999.00')

    async def test_workbook_review_selection_frozen_price_only_updates_and_large_batches(self):
        existing = 'ACH-2501 PF'
        self.site.add(existing, state(existing, published=False))
        self.site.add('SAME', state('SAME', price='1200.00'))
        self.site.add('RACE', state('RACE'))
        rows = [{'A': 'Модель', 'D': 'РРЦ, руб.', 'E': 'Опт, USD'}, {'A': existing, 'D': 42000, 'E': 150},
                {'A': 'SAME', 'D': 1200}, {'A': 'RACE', 'D': 45200}]
        new = [f'AC-{i}' for i in range(32)]
        rows.extend({'A': sku, 'D': 15500} for sku in new)
        brief = await self.attach(rows, large=True)
        self.base = '/paseo/api/product-import/' + 'c' * 32 + '/'
        for sheets in ([], ['Unknown sheet']):
            empty = {**brief, 'workbook': {**brief['workbook'], 'sheets': sheets}}
            rejected = await self.client.post(self.base + 'start', json=empty, headers=self.sales)
            self.assertEqual(rejected.status_code, 422)
        self.assertFalse(self.site.requests)
        start = await self.client.post(self.base + 'start', json=brief, headers=self.sales)
        self.assertEqual(start.status_code, 200, start.text)
        self.agent = start.json()['agent']
        self.assertEqual((await self.client.post(self.base + 'start', json=brief, headers=self.sales)).json(), start.json())
        ctx = (await self.call('context')).json()
        self.assertEqual(ctx['counts']['price'], 2)
        self.assertEqual(ctx['counts']['unchanged'], 1)
        self.assertEqual([g['count'] for g in ctx['groups']], [32])
        self.assertNotIn('candidates', ctx)
        self.assertEqual((await self.call('propose', proposal={'revision': 0, 'summary': 'x', 'candidates': []})).status_code, 409)
        draft = {'revision': 0, 'groups': [{'group': 1, 'category': 'konditsionery',
                                           'name_prefix': 'Air conditioner', 'is_published': False}]}
        self.assertEqual((await self.call('price-preview', proposal={**draft, 'price': '1'})).status_code, 422)
        review = await self.call('price-preview', proposal=draft)
        self.assertEqual(review.status_code, 200, review.text)
        self.assertEqual(review.json(), (await self.call('price-preview', proposal=draft)).json())
        first = review.json()['candidates'][0]
        self.assertEqual((first['action'], first['old_price'], first['price'], first['sheet'], first['row']),
                         ('price', '35000.00', '42000.00', 'Prices', 2))
        self.assertFalse(self.site.applies)
        self.assertEqual((await self.call('create', sku=existing)).status_code, 409)
        self.assertEqual((await self.call('approve', revision=1, skus=['SAME'])).status_code, 409)
        self.assertEqual((await self.call('approve', revision=1, skus=[existing, 'RACE', *new[:-1]])).status_code, 200)
        self.assertEqual((await self.call('create', sku=new[-1])).status_code, 409)
        self.site.products[norm_sku('RACE')]['state']['price'] = '8.00'
        self.assertEqual((await self.call('create', sku='RACE')).json()['status'], 'conflict')
        self.site.apply_plan = ['commit_timeout']
        self.assertEqual((await self.call('create', sku=existing)).status_code, 503)
        saved = (await self.call('create', sku=existing)).json()
        self.assertEqual(saved['status'], 'updated')
        self.assertEqual((await self.call('create', sku=existing)).json(), saved)
        self.assertEqual(len(self.site.changesets), 1)
        plan = json.loads(self.site.applies[0][1])
        self.assertEqual(plan['operations'], [{'op': 'upsert_product', 'match': {'sku': existing}, 'create': False,
                                               'fields': {'price': '42000.00'}}])
        self.assertEqual(plan['expected_versions'], {existing: self.site.version(state(existing, published=False))})
        self.assertEqual(self.site.products[norm_sku(existing)]['state'], state(existing, price='42000.00', published=False))
        self.assertTrue((await self.call('verify', sku=existing)).json()['matches'])
        self.assertEqual((await self.call('checked', sku=existing, verification='verified')).status_code, 200)
        self.assertEqual((await self.call('create', sku=new[0])).json()['status'], 'created')
        self.assertTrue((await self.call('verify', sku=new[0])).json()['matches'])
        repeat = await self.attach([rows[0], rows[1], rows[4]])
        self.base = '/paseo/api/product-import/' + 'd' * 32 + '/'
        self.agent = (await self.client.post(self.base + 'start', json=repeat, headers=self.sales)).json()['agent']
        row = (await self.call('state')).json()
        self.assertEqual(row['stage'], 'review')
        self.assertEqual([c['action'] for c in row['candidates']], ['unchanged', 'unchanged'])
        self.assertEqual((await self.call('approve', revision=1, skus=[existing])).status_code, 409)

    async def test_workbook_ambiguous_match_is_skipped_unique_match_preserves_shop_sku(self):
        source = {'sheet': 'Selected', 'row': 2, 'section': 'Equipment', 'sku': 'ACH_2501 PF', 'price': '500.00'}
        saved = state('ACH-2501 PF')
        item = {'query': source['sku'], 'match': 'normalized', 'product': {'pk': 17, 'state': saved,
                'version': self.site.version(saved)}, 'near': [{'pk': 8, 'sku': 'ACH 2501 PF'}]}
        site = AsyncMock()
        site.lookup.return_value = {'items': [item]}
        review = await price_import.reconcile(site, WRITER, [source], [])
        self.assertEqual(review['issues'], [{'sheet': 'Selected', 'row': 2, 'sku': source['sku'], 'code': 'ambiguous'}])
        self.assertFalse(review['candidates'] or review['workbook_pending'])
        item['near'] = [{'pk': 18, 'sku': 'ACH-2501 PF XL'}]
        review = await price_import.reconcile(site, WRITER, [source], [])
        self.assertEqual(review['candidates'][0]['sku'], saved['sku'])
        self.assertEqual(review['candidates'][0]['source_sku'], source['sku'])

    async def test_workbook_revocation_expiry_and_private_file_cleanup(self):
        grant = (await self.client.post('/paseo/api/import-workbooks/begin', headers=self.sales, json={})).json()
        with self.store.transaction() as s:
            access.registry(s)['product_access'] = {'roles': [], 'revision': 1}
        upload = await self.client.post('/paseo/workbook-upload', content=b'x',
            headers={'Authorization': 'Upload ' + grant['token'], 'X-Filename': 'file.xlsx'})
        self.assertEqual(upload.status_code, 403)
        with self.store.transaction() as s:
            access.registry(s)['product_access']['roles'] = ['sales']
        brief = await self.attach([{'A': 'SKU', 'B': 'РРЦ, руб.'}, {'A': 'ONE', 'B': 10}])
        key = brief['workbook']['id']
        file = import_workbooks.directory(self.store) / key
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        with self.store.transaction() as s:
            access.registry(s)['import_workbooks'][key]['until'] = 1
        import_workbooks.cleanup(self.store)
        self.assertFalse(file.exists())
        response = await self.client.post(self.base.replace('a'*32, 'f'*32) + 'start', json=brief, headers=self.sales)
        self.assertEqual(response.status_code, 404)

    async def test_workbook_new_category_is_reviewed_and_saved_only_with_selected_rows(self):
        brief = await self.attach([{'A': 'Модель', 'B': 'РРЦ, руб.'},
                                   {'A': 'MULTI-1', 'B': 15000}, {'A': 'MULTI-2', 'B': 20000}])
        self.base = '/paseo/api/product-import/' + 'e' * 32 + '/'
        self.agent = (await self.client.post(self.base + 'start', json=brief, headers=self.sales)).json()['agent']
        group = {'group': 1, 'category': 'multi', 'is_published': True}
        self.assertEqual((await self.call('price-preview', proposal={'revision': 0, 'groups': [group]})).status_code, 422)
        group['create_category'] = {'name': 'Мультисплит-системы', 'show_in_navigation': False}
        review = await self.call('price-preview', proposal={'revision': 0, 'groups': [group]})
        self.assertEqual(review.status_code, 200, review.text)
        for card in review.json()['candidates']:
            change = card['reference_changes'][0]
            self.assertEqual((change['op'], change['slug'], change['name']),
                             ('ensure_category', 'multi', 'Мультисплит-системы'))
            self.assertEqual((change['show_in_catalog'], change['show_in_navigation']), (True, False))
        self.assertNotIn('multi', self.site.categories)
        self.assertFalse(self.site.applies)
        self.assertEqual((await self.call('create', sku='MULTI-1')).status_code, 409)
        self.assertEqual((await self.call('approve', revision=1, skus=['MULTI-1'])).status_code, 200)
        self.assertEqual((await self.call('create', sku='MULTI-2')).status_code, 409)
        self.assertEqual((await self.call('create', sku='MULTI-1')).json()['status'], 'created')
        self.assertIn('multi', self.site.categories)
        self.assertNotIn(norm_sku('MULTI-2'), self.site.products)
        frozen = json.loads(self.site.applies[0][1])['operations'][0]
        self.assertEqual(frozen, {'op': 'ensure_category', 'slug': 'multi', 'name': 'Мультисплит-системы',
                                  'description': '', 'show_in_catalog': True, 'show_in_navigation': False})

    def rejected(self, code, path, message='Check the dictionary entry.'):
        return {'valid': False, 'errors': [{'code': code, 'path': path, 'message': message, 'secret': 'SENSITIVE'}]}

    async def test_dictionary_additions_are_reviewed_and_applied_only_with_selected_product(self):
        specs = [
            {'name': 'Airflow', 'value': '150', 'unit': 'm3/h', 'attribute': None, 'create_attribute': 'number'},
            {'name': 'Filter class', 'value': 'H13', 'create_attribute': 'text'},
            {'name': 'Area', 'value': '30', 'unit': 'm2', 'attribute': 'area', 'add_to_category': True},
            {'name': 'Dimensions', 'value': '800×300×200', 'unit': 'mm', 'attribute': None},
        ]
        card = self.card('NEW-REF', brand='New brand', color='Grey', color_hex='#808080', specifications=specs)
        draft = {'revision': 0, 'summary': 'Two models', 'candidates': [card, self.card('NOT-SELECTED', brand='Other brand')]}
        proposed = (await self.call('propose', proposal=draft)).json()
        changes = proposed['candidates'][0]['reference_changes']
        self.assertEqual([r['op'] for r in changes], ['ensure_brand', 'ensure_color', 'ensure_attribute', 'ensure_attribute', 'attribute_add_category'])
        self.assertEqual(changes[1]['hex'], '#808080')
        self.assertEqual(changes[2]['categories'], ['konditsionery'])
        self.assertEqual(changes[2]['value_type'], 'number')
        self.assertEqual((await self.call('propose', proposal=draft)).json(), proposed)
        self.assertFalse(self.site.applies)
        self.assertEqual((await self.call('create', sku='NEW-REF')).status_code, 409)
        await self.call('approve', revision=1, skus=['NEW-REF'])
        self.site.apply_plan = ['commit_timeout']
        self.assertEqual((await self.call('create', sku='NEW-REF')).status_code, 503)
        created = (await self.call('create', sku='NEW-REF')).json()
        self.assertEqual(created['status'], 'created')
        self.assertEqual((await self.call('create', sku='NEW-REF')).json(), created)
        self.assertEqual(len(self.site.changesets), 1)
        body = json.loads(self.site.applies[0][1])
        self.assertEqual(body['expected_versions'], {'NEW-REF': None})
        ops = body['operations']
        self.assertEqual([r['op'] for r in ops[:-1]], [r['op'] for r in changes])
        rows = ops[-1]['specifications']['rows']
        self.assertEqual(rows[0], {'name': 'Airflow', 'value': '150', 'unit': 'm3/h', 'attribute': 'Airflow'})
        self.assertEqual(rows[1]['attribute'], 'Filter class')
        self.assertEqual(rows[3], specs[3])
        self.assertTrue(all(set(r) == {'name', 'value', 'unit', 'attribute'} for r in rows))
        self.assertNotIn(norm_sku('NOT-SELECTED'), self.site.products)
        self.assertNotIn('Other brand', json.dumps(body))

    async def test_existing_brand_and_color_slugs_resolve_to_dictionary_names(self):
        self.enterContext(patch.object(self.catalog, 'reference', return_value={
            'brands': [{'slug': 'aux', 'name': 'AUX'}], 'colors': [{'slug': 'graphite', 'name': 'Graphite'}]}))
        draft = {'revision': 0, 'summary': 'Existing dictionaries',
                 'candidates': [self.card('SLUG', brand='aux', color='graphite')]}
        response = await self.call('propose', proposal=draft)
        self.assertEqual(response.status_code, 200, response.text)
        ops = json.loads(self.site.requests[-1].content)['operations']
        self.assertEqual(ops[:2], [{'op': 'ensure_brand', 'name': 'AUX'}, {'op': 'ensure_color', 'name': 'Graphite'}])
        self.assertNotIn('hex', ops[1])  # Existing colors do not need an invented HEX value.

    async def test_preflight_failure_preserves_current_review_and_revision(self):
        draft = {'revision': 0, 'summary': 'Original', 'candidates': [self.card('ORIGINAL')]}
        original = (await self.call('propose', proposal=draft)).json()
        self.site.validate_override = self.rejected('missing_field', 'operations[0].hex', 'Provide HEX for the new color.')
        changed = {'revision': 1, 'summary': 'New color', 'candidates': [self.card('GREY', color='Grey')]}
        invalid = (await self.call('propose', proposal=changed)).json()
        self.assertEqual(invalid['status'], 'invalid')
        self.assertEqual(invalid['errors'][0]['sku'], 'GREY')
        self.assertEqual(invalid['errors'][0]['code'], 'missing_field')
        self.assertNotIn('SENSITIVE', json.dumps(invalid))
        self.assertEqual((await self.call('state')).json(), original)
        self.assertFalse(self.site.applies)
        self.site.validate_override = None
        changed['candidates'][0]['color_hex'] = '#808080'
        self.assertEqual((await self.call('propose', proposal=changed)).json()['revision'], 2)

    async def test_attribute_definition_conflicts_are_rejected_before_review(self):
        async def submit(*specs):
            return (await self.call('propose', proposal={'revision': 0, 'summary': 'Attributes',
                'candidates': [self.card(str(i), specifications=[spec]) for i, spec in enumerate(specs)]})).json()
        number = {'name': 'Airflow', 'value': '150', 'unit': 'm3/h', 'create_attribute': 'number'}
        for invalid in ({**number, 'attribute': 'airflow'}, {**number, 'add_to_category': True},
                        {'name': 'Manual', 'value': 'x', 'add_to_category': True}):
            self.assertEqual((await submit(invalid))['errors'][0]['code'], 'invalid_attribute_definition')
        for other in ({**number, 'create_attribute': 'text'}, {**number, 'unit': 'l/s'}):
            self.assertEqual((await submit(number, other))['errors'][0]['code'], 'attribute_conflict')
        self.assertFalse(self.site.requests)
        self.assertEqual((await self.call('state')).json()['revision'], 0)

    async def test_existing_attribute_from_another_category_is_reused_without_type_or_unit_change(self):
        original_evaluate = self.site.evaluate
        def evaluate(ops):
            if any(op['op'] == 'ensure_attribute' for op in ops) and not any(op['op'] == 'attribute_add_category' for op in ops):
                return self.rejected('attribute_category', 'operations[0].categories')
            return original_evaluate(ops)
        self.enterContext(patch.object(self.site, 'evaluate', side_effect=evaluate))
        spec = {'name': 'Airflow', 'value': '150', 'unit': 'm3/h', 'create_attribute': 'number'}
        response = (await self.call('propose', proposal={'revision': 0, 'summary': 'Reuse attribute',
                    'candidates': [self.card('CATEGORY', specifications=[spec])]})).json()
        changes = response['candidates'][0]['reference_changes']
        self.assertEqual(changes[0]['op'], 'attribute_add_category')
        self.assertEqual(changes[0]['category'], 'konditsionery')
        self.assertFalse(self.site.applies)
        await self.call('approve', revision=1, skus=['CATEGORY'])
        self.assertEqual((await self.call('create', sku='CATEGORY')).json()['status'], 'created')
        ops = json.loads(self.site.applies[0][1])['operations']
        self.assertEqual(ops[0], {'op': 'attribute_add_category', 'attribute': 'Airflow', 'category': 'konditsionery'})
        self.assertEqual(ops[1], {'op': 'ensure_attribute', 'name': 'Airflow', 'unit': 'm3/h',
                                  'value_type': 'number', 'categories': ['konditsionery']})

    async def test_invalid_attempt_can_retry_but_approved_fields_stay_frozen(self):
        spec = {'name': 'Noise', 'value': '25', 'unit': 'dB', 'create_attribute': 'number'}
        draft = {'revision': 0, 'summary': 'Noise', 'candidates': [self.card('RETRY', specifications=[spec])]}
        await self.call('propose', proposal=draft)
        await self.call('approve', revision=1, skus=['RETRY'])
        self.site.validate_override = self.rejected('attribute_conflict', 'operations[0]')
        self.assertEqual((await self.call('create', sku='RETRY')).json()['status'], 'invalid')
        self.assertFalse(self.site.applies)
        self.assertEqual((await self.call('propose', proposal={**draft, 'revision': 1})).status_code, 409)
        self.site.validate_override = None
        self.assertEqual((await self.call('create', sku='RETRY')).json()['status'], 'created')
        self.assertEqual((await self.call('create', sku='RETRY')).json()['status'], 'created')
        self.assertEqual(len(self.site.applies), 1)

    async def test_inconsistent_color_codes_and_empty_site_errors_do_not_save_review(self):
        draft = {'revision': 0, 'summary': 'Colors', 'candidates': [self.card('GREY-1', color='Grey', color_hex='#808080'),
                 self.card('GREY-2', color='grey', color_hex='#888888')]}
        result = (await self.call('propose', proposal=draft)).json()
        self.assertEqual(result['errors'][0]['code'], 'color_conflict')
        self.assertFalse(self.site.requests)
        for errors in ([], ['unstructured error']):
            self.site.validate_override = {'valid': False, 'errors': errors}
            result = (await self.call('propose', proposal={**draft, 'candidates': [draft['candidates'][0]]})).json()
            self.assertEqual(result['status'], 'invalid')
            self.assertEqual(result['errors'][0]['code'], 'validation_failed')
            self.assertEqual((await self.call('state')).json()['revision'], 0)
        self.assertFalse(self.site.applies)

    async def test_access_choice_is_bound_to_one_new_chat_and_legacy_requests_still_open(self):
        async def start_at(path, **changes):
            return await self.client.post(path + 'start', headers=self.sales, json={**self.brief, **changes})

        self.assertEqual((await start_at(self.base)).json()['agent'], self.agent)
        self.assertEqual((await start_at(self.base, access_mode='full-access')).status_code, 409)
        other = self.base.replace('a' * 32, 'f' * 32)
        self.assertEqual((await start_at(other, access_mode='unknown')).status_code, 422)
        created = await start_at(other, access_mode='full-access')
        self.assertEqual(created.status_code, 200)
        self.assertNotEqual(created.json()['agent'], self.agent)
        self.assertEqual((await start_at(other, access_mode='full-access')).json(), created.json())
        self.assertEqual((await start_at(other, access_mode='auto')).status_code, 409)
        agent = created.json()['agent']
        state = (await self.client.post(other + 'state', headers=self.sales, json={'agent': agent})).json()
        self.assertEqual(state['brief']['access_mode'], 'full-access')
        self.assertEqual((await self.client.post(other + 'create', headers=self.sales,
                                                json={'agent': agent, 'sku': 'UNSELECTED'})).status_code, 409)
        self.assertFalse(self.site.applies)

    async def test_checkbox_selection_only_replay_after_commit_and_verify(self):
        draft = {'revision': 0, 'summary': 'Three matches', 'candidates': [self.card('NEW-1'), self.card('NEW-2'),
                 self.card('ACH-2501 PF')]}
        proposal = await self.call('propose', proposal=draft)
        self.assertEqual(proposal.status_code, 200, proposal.text)
        self.assertTrue(proposal.json()['candidates'][2]['exists'])
        self.assertEqual((await self.call('propose', proposal=draft)).json()['revision'], 1)
        self.assertEqual((await self.call('create', sku='NEW-1')).status_code, 409)
        self.assertEqual((await self.call('approve', revision=1, skus=['ACH-2501 PF'])).status_code, 409)
        for _ in range(2):
            self.assertEqual((await self.call('approve', revision=1, skus=['NEW-1'])).json()['stage'], 'approved')
        self.assertEqual((await self.call('create', sku='NEW-2')).status_code, 409)
        self.assertEqual((await self.call('approve', revision=1, skus=['NEW-2'])).status_code, 409)
        self.assertEqual((await self.call('propose', proposal=draft)).status_code, 409)
        self.assertFalse(self.site.applies)
        self.site.apply_plan = ['commit_timeout']
        self.assertEqual((await self.call('create', sku='NEW-1')).status_code, 503)
        result = await self.call('create', sku='NEW-1')
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['status'], 'created')
        self.assertEqual(len(self.site.changesets), 1)
        self.assertEqual(set(self.site.products), {norm_sku('NEW-1'), norm_sku('ACH-2501 PF')})
        self.assertEqual((await self.call('create', sku='NEW-1')).json(), result.json())
        check = (await self.call('verify', sku='NEW-1')).json()
        self.assertTrue(check['matches'])
        self.assertTrue(check['url'].startswith(ORIGIN + '/catalog/item/'))
        row = (await self.call('checked', sku='NEW-1', verification='verified')).json()
        self.assertEqual(row['results']['NEW-1']['verification'], 'verified')
        self.assertNotIn(WRITER, json.dumps(row))
        self.site.products[norm_sku('NEW-1')]['state']['price'] = '900.00'
        self.assertFalse((await self.call('verify', sku='NEW-1')).json()['matches'])

    async def test_workstation_photo_private_draft_and_revocation(self):
        draft = self.card('IMG-1', photo_url='https://cdn.example/pic.jpg', is_published=False)
        photo = self.base + 'photo/' + self.agent + '/0'
        await self.call('propose', proposal={'revision': 0, 'summary': 'Photo', 'candidates': [draft]})
        self.assertEqual((await self.client.put(photo, headers=self.sales, content=PNG)).status_code, 409)
        self.assertEqual((await self.client.post(self.base+'state',headers=self.owner,json={'agent':self.agent})).status_code, 404)
        self.assertEqual((await self.call('state', agent='different')).status_code, 404)
        await self.call('approve', revision=1, skus=['IMG-1'])
        self.assertEqual((await self.call('create', sku='IMG-1')).status_code, 409)
        self.assertEqual((await self.client.put(photo, headers=self.sales, content=b'not an image')).status_code, 422)
        self.assertEqual((await self.client.put(photo, headers=self.sales, content=PNG)).status_code, 200)
        self.assertIsNone((await self.call('photo', sku='IMG-1')).json()['url'])
        with self.store.transaction() as s:
            access.registry(s)['product_access'] = {'roles': [], 'revision': 1}
        self.assertEqual((await self.call('create', sku='IMG-1')).status_code, 403)
        with self.store.transaction() as s:
            access.registry(s)['product_access']['roles'] = ['sales']
        receipt = await self.call('create', sku='IMG-1')
        self.assertEqual(receipt.status_code, 200, receipt.text)
        self.assertEqual(len(self.site.images), 1)
        checked = (await self.call('verify', sku='IMG-1')).json()
        self.assertTrue(checked['matches'])
        self.assertIsNone(checked['url'])

    async def test_replaced_proposal_and_product_created_in_the_meantime(self):
        draft = {'revision': 0, 'summary': 'Found', 'candidates': [self.card('NEW-2')]}
        await self.call('propose', proposal=draft)
        await self.call('propose', proposal={**draft, 'revision': 1, 'summary': 'Corrected'})
        self.assertEqual((await self.call('approve', revision=1, skus=['NEW-2'])).status_code, 409)
        self.assertEqual((await self.call('approve', revision=2, skus=['NEW-2'])).status_code, 200)
        self.site.add('NEW-2', {**next(iter(self.site.products.values()))['state'], 'sku': 'NEW-2', 'name': 'Existing'})
        self.assertEqual((await self.call('create', sku='NEW-2')).json()['status'], 'exists')
        self.assertEqual(self.site.products[norm_sku('NEW-2')]['state']['name'], 'Existing')
        self.assertFalse(self.site.applies)

    async def test_large_photo_keeps_gateway_requests_small_and_checks_complete_hash(self):
        card = self.card('PHOTO', photo_url='https://supplier.example/model.png')
        await self.call('propose', proposal={'revision': 0, 'summary': 'Photo', 'candidates': [card]})
        await self.call('approve', revision=1, skus=['PHOTO'])
        image = PNG + bytes(8 * 1024 * 1024)
        digest = hashlib.sha256(image).hexdigest()
        url = self.base + 'photo/' + self.agent + '/0'
        half = 5 * 1024 * 1024
        async def send(part, sha, data):
            return await self.client.put(url, params={'part': part, 'sha': sha}, headers=self.sales, content=data)
        self.assertEqual((await send(1, digest, image[:half])).json(), {'ready': False})
        self.assertEqual((await send(2, '0' * 64, image[half:])).status_code, 409)
        self.assertEqual((await send(2, digest, image[half:])).json(), {'ready': True})
        self.assertIsNone((await self.call('photo', sku='PHOTO')).json()['url'])
        self.assertEqual((await self.call('create', sku='PHOTO')).json()['status'], 'created')
        self.assertIn(digest, self.site.images)
