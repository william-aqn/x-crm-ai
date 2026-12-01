import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from test_site_plans import FakeSite, Snapshot, ORIGIN, READER, WRITER, PNG
from workspace import app, paseo_access as access
from workspace.site_catalog import norm_sku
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
