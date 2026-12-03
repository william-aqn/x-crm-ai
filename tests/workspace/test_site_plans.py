import ast
import asyncio
import copy
import hashlib
import json
import logging
import os
import stat
import tempfile
import time
import unittest
import uuid
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import httpx

os.environ.setdefault('WORKSPACE_DATA', tempfile.mkdtemp(prefix='site-plan-tests-'))
from workspace import app, site_plans
from workspace.site_catalog import norm_sku
from workspace.site_client import SiteClient
from workspace.site_plans import PlanConflict, SitePlans
from workspace.state import Store

ORIGIN = 'https://xn--58-6kc5ajgimj2ah.xn--p1ai'
READER = 'wagtail_' + 'Rd' * 20
WRITER = 'wagtail_' + 'Wr' * 20
PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 64


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def state(sku, price='35000.00', published=True, cover=None, specs=None, description='<p>Описание</p>'):
    return {'sku': sku, 'name': 'Кондиционер ' + sku, 'category': 'konditsionery', 'brand': 'aux', 'color': None,
            'series': '', 'card_description': '', 'price': price, 'cover': cover, 'is_published': published,
            'is_featured': False, 'sort_order': 0, 'detail_enabled': False, 'description': description,
            'seo_title': '', 'seo_description': '',
            'specifications': specs if specs is not None else [{'attribute': 'cooling', 'name': 'Мощность охлаждения',
                                                                 'value': '2.6', 'unit': 'кВт'}]}


class FakeSite:
    """The write endpoints of contract agent/v1 over an in-memory catalogue."""

    def __init__(self):
        self.products = {}
        self.brands = {'aux'}
        self.categories = {'konditsionery'}
        self.images = {}
        self.changesets = {}
        self.requests = []
        self.applies = []
        self.apply_plan = []  # Scripted outcomes: 'timeout', 'commit_timeout', 'retry_later', or a Response.
        self.validate_override = None
        self.gate = None
        self.add('ACH-2501 PF', state('ACH-2501 PF'))

    def add(self, sku, value, pk=None):
        pk = pk or len(self.products) + 12
        self.products[norm_sku(sku)] = {'pk': pk, 'state': value}

    def version(self, value):
        return 'v1:' + hashlib.sha256(canonical(value).encode()).hexdigest()

    def evaluate(self, operations):
        items, references, expected, images = [], [], {}, []
        for index, op in enumerate(operations):
            if op['op'] != 'upsert_product':
                name = op.get('name') or op.get('attribute') or ''
                exists = (op['op'] == 'ensure_brand' and name.casefold() in self.brands or
                          op['op'] == 'ensure_category' and op['slug'] in self.categories)
                references.append({'index': index, 'op': op['op'], 'name': name, 'slug': op.get('slug', name.casefold()),
                                   'action': 'exists' if exists else 'create' if op['op'] != 'attribute_add_category'
                                   else 'update'})
                continue
            current = self.products.get(norm_sku(op['match']['sku']))
            if current is None and not op.get('create', True):
                items.append({'index': index, 'op': 'upsert_product', 'sku': op['match']['sku'], 'action': None,
                              'before': None, 'after': None, 'errors': [{'path': f'operations[{index}].match.sku',
                              'code': 'not_found', 'message': 'Товар не найден.', 'secret': 'SENSITIVE'}]})
                continue
            before = copy.deepcopy(current['state']) if current else None
            after = copy.deepcopy(before) if before else state(op['match']['sku'], price=None, specs=[], description='')
            for field, value in op.get('fields', {}).items():
                if field == 'cover':
                    after['cover'] = value and 'sha256:' + value['image_sha256']
                    if value:
                        images.append(value['image_sha256'])
                elif field == 'price':
                    after['price'] = None if value is None else f'{Decimal(value):.2f}'
                elif field == 'description_md':
                    after['description'] = '<p>' + value + '</p>'
                else:
                    after[field] = value
            if op.get('specifications'):
                after['specifications'] = op['specifications']['rows']
            warnings = [{'code': 'price_missing', 'message': 'Цена не указана.'}] if after['price'] is None else []
            if after['cover'] is None:
                warnings.append({'code': 'no_cover', 'message': 'Нет фото.'})
            expected[op['match']['sku']] = self.version(before) if before else None
            items.append({'index': index, 'op': 'upsert_product', 'sku': op['match']['sku'],
                          'action': 'create' if before is None else 'unchanged' if before == after else 'update',
                          'pk': current and current['pk'], 'before': before, 'after': after,
                          'changes': [{'field': k, 'before': (before or {}).get(k), 'after': after[k]}
                                      for k in after if (before or {}).get(k) != after[k]],
                          'warnings': warnings, 'errors': []})
        digest = 'sha256:' + hashlib.sha256(canonical(
            [{'match': {'sku': i['sku']}, 'after': i['after']} for i in items] + references).encode()).hexdigest()
        valid = not any(i['errors'] for i in items)
        return {'valid': valid, 'items': items, 'references': references, 'expected_versions': expected,
                'after_digest': digest, 'images': images, 'errors': []}

    def commit(self, key, body):
        payload = json.loads(body)
        result = self.evaluate(payload['operations'])
        if result['expected_versions'] != payload['expected_versions']:
            return httpx.Response(409, json={'code': 'version_conflict', 'errors': []})
        if result['after_digest'] != payload['after_digest']:
            return httpx.Response(409, json={'code': 'plan_changed', 'errors': []})
        if any(sha not in self.images for sha in result['images']):
            return httpx.Response(422, json={'code': 'image_missing', 'errors': []})
        results = []
        self.categories.update(op['slug'] for op in payload['operations'] if op['op'] == 'ensure_category')
        for item in result['items']:
            if item['action'] in ('create', 'update'):
                self.add(item['after']['sku'], item['after'], pk=item['pk'])
                self.products.pop(norm_sku(item['sku']), None) if norm_sku(item['sku']) != norm_sku(item['after']['sku']) else None
            pk = self.products[norm_sku(item['after']['sku'])]['pk']
            results.append({'index': item['index'], 'sku': item['after']['sku'], 'pk': pk,
                            'action': {'create': 'created', 'update': 'updated'}.get(item['action'], 'unchanged'),
                            'version': self.version(item['after']), 'is_published': item['after']['is_published'],
                            'permalink': f'https://топклимат58.рф/catalog/item/{pk}/',
                            'admin_url': f'{ORIGIN}/admin/snippets/catalog/product/edit/{pk}/'})
        response = {'changeset_id': key, 'status': 'applied', 'log_uuid': str(uuid.uuid4()), 'results': results,
                    'references': [{k: r[k] for k in ('index', 'op', 'slug', 'action')} for r in result['references']]}
        self.changesets[key] = {'body': canonical(payload), 'response': response}
        return httpx.Response(200, json=response)

    async def handler(self, request):
        self.requests.append(request)
        path = request.url.path
        if path.startswith('/catalog/item/'):
            assert 'authorization' not in request.headers
            found = [p for p in self.products.values() if p['pk'] == int(path.split('/')[3])]
            return httpx.Response(302 if found and found[0]['state']['is_published'] else 404)
        assert request.headers['authorization'] == 'Bearer ' + WRITER
        if path == '/api/agent/v1/lookup/':
            items = []
            for query in json.loads(request.content)['skus']:
                found = self.products.get(norm_sku(query))
                items.append({'query': query, 'match': 'exact' if found else 'none', 'near': [],
                              'product': found and {'pk': found['pk'], 'is_published': found['state']['is_published'],
                                                    'permalink': f"{ORIGIN}/catalog/item/{found['pk']}/",
                                                    'version': self.version(found['state']), 'state': found['state']}})
            return httpx.Response(200, json={'items': items})
        if path == '/api/agent/v1/validate/':
            if isinstance(self.validate_override, httpx.Response):
                return self.validate_override
            result = self.validate_override or self.evaluate(json.loads(request.content)['operations'])
            return httpx.Response(200 if result['valid'] else 422, json=result)
        if path == '/api/agent/v1/images/':
            body = request.content
            sha = body.split(b'name="sha256"\r\n\r\n')[1][:64].decode()
            self.images[sha] = True
            return httpx.Response(200, json={'image_id': 27, 'sha256': sha, 'reused': False})
        if path == '/api/agent/v1/apply/':
            key = request.headers['idempotency-key']
            self.applies.append((key, request.content))
            if self.gate:
                await self.gate.wait()
            outcome = self.apply_plan.pop(0) if self.apply_plan else None
            if outcome == 'timeout':
                raise httpx.ReadTimeout('SENSITIVE ' + str(request.url), request=request)
            if outcome == 'retry_later':
                return httpx.Response(503, json={'code': 'retry_later'})
            if isinstance(outcome, httpx.Response):
                return outcome
            stored = self.changesets.get(key)
            if stored:
                if stored['body'] != canonical(json.loads(request.content)):
                    return httpx.Response(422, json={'code': 'idempotency_mismatch'})
                return httpx.Response(200, json=stored['response'])
            response = self.commit(key, request.content)
            if outcome == 'commit_timeout':
                raise httpx.ReadTimeout('SENSITIVE', request=request)
            return response
        if path.startswith('/api/agent/v1/changesets/'):
            stored = self.changesets.get(path.split('/')[-2])
            return httpx.Response(200, json=stored['response']) if stored else httpx.Response(404, json={'code': 'not_found'})
        return httpx.Response(404)

    def factory(self, origin):
        return SiteClient(origin, transport=httpx.MockTransport(self.handler))

    def calls(self, start=0):
        return [r.url.path.split('/v1/')[-1] for r in self.requests[start:]]


class Snapshot:
    """The parts of SiteCatalog that plans use: category names and a sync request."""

    def __init__(self):
        self.synced = 0

    def reference(self):
        return {'available': True, 'categories': [{'slug': 'konditsionery', 'name': 'Кондиционеры'}]}

    def request_sync(self):
        self.synced += 1


class FakeFetcher:
    def __init__(self, images):
        self.images, self.calls = images, []

    async def fetch(self, url, insecure=frozenset()):
        self.calls.append((url, insecure))
        return self.images.put(PNG + url.encode())['image_ref']


class PlanTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root)
        self.store.initialize()
        with self.store.transaction() as s:
            s['site'].update(reader_token=READER, writer_token=WRITER, writes_enabled=True)
        self.site = FakeSite()
        self.snapshot = Snapshot()
        self.plans = self.instance()
        self.enterContext(patch.object(site_plans, 'DELAYS', (0, 0)))

    def instance(self):
        plans = SitePlans(self.store, self.snapshot, client=self.site.factory)
        plans.fetcher = FakeFetcher(plans.images)
        return plans

    def operations(self):
        return [{'op': 'upsert_product', 'match': {'sku': 'ACH-2501 PF'}, 'fields': {'price': '50000'}},
                {'op': 'upsert_product', 'match': {'sku': 'ACH-2502 PF'}, 'create': True,
                 'fields': {'name': 'Кондиционер AUX', 'category': 'konditsionery', 'price': '39000'}},
                {'op': 'ensure_brand', 'name': 'AURUS'}]

    async def preview(self, **payload):
        payload = payload or {'operations': self.operations(), 'images': [{'sku': 'ach 2502-pf', 'url': 'https://example.test/a.png'}]}
        return await self.plans.preview(payload)

    async def apply(self, plan, confirm=None):
        return await self.plans.apply({'plan_id': plan['plan_id'], 'confirm': plan['confirm_text'] if confirm is None else confirm})

    def entry(self, plan_id):
        return self.store.read()['site_plans'][plan_id]

    async def test_preview_builds_confirmation_on_the_server_and_stores_the_exact_body(self):
        plan = await self.preview()
        plan_id = plan['plan_id']
        self.assertEqual(str(uuid.UUID(plan_id)), plan_id)
        self.assertEqual(plan['status'], 'ready')
        sha = self.plans.fetcher.images.put(PNG + b'https://example.test/a.png')['image_ref']
        self.assertEqual(plan['confirm_text'].splitlines(), [
            f'План {plan_id[:8]}: товаров 2 (создать 1, изменить 1).',
            '1. ⚠ Изменить ACH-2501 PF (Кондиционеры); цена 35 000 ₽ → 50 000 ₽ (+43 %); без фото; виден на сайте',
            '2. Создать ACH-2502 PF (Кондиционеры); цена 39 000 ₽; фото новое; виден на сайте; характеристик 0',
            'Справочники: новый бренд «AURUS».'])
        self.assertEqual(plan['table'][0]['risks'], ['price_change_large'])
        self.assertEqual(plan['table'][1]['warnings'], [])
        self.assertEqual(self.plans.fetcher.calls, [('https://example.test/a.png', frozenset({ORIGIN[8:]}))])
        sent = json.loads(self.site.requests[-1].content)['operations']
        self.assertEqual(sent[1]['fields']['cover'], {'image_sha256': sha})
        stored = json.loads((self.root / 'site' / 'plans' / (plan_id + '.json')).read_text())
        self.assertEqual(stat.S_IMODE((self.root / 'site' / 'plans' / (plan_id + '.json')).stat().st_mode), 0o600)
        validation = self.site.evaluate(sent)
        self.assertEqual(json.loads(stored['body']), {'operations': sent, 'expected_versions': validation['expected_versions'],
                                                      'after_digest': validation['after_digest']})
        self.assertEqual(stored['upload'], [sha])
        self.assertEqual(self.entry(plan_id)['status'], 'ready')
        self.assertAlmostEqual(self.entry(plan_id)['expires_at'] - self.entry(plan_id)['created_at'], 1800)
        self.assertEqual(self.site.calls(), ['validate/'])

    async def test_confirmation_supersede_expiry_and_board_switch(self):
        first = await self.preview()
        for wrong in ('Да', first['confirm_text'].replace('50 000', '5 000'), first['confirm_text'] + ' и ещё товар'):
            with self.assertRaises(ValueError) as error:
                await self.apply(first, wrong)
            self.assertIn('confirm', str(error.exception))
        second = await self.preview()
        self.assertEqual(self.entry(first['plan_id'])['status'], 'superseded')
        with self.assertRaises(PlanConflict):
            await self.apply(first)
        with self.store.transaction() as s:
            s['site']['writes_enabled'] = False
        with self.assertRaises(ValueError) as error:
            await self.apply(second)
        self.assertIn('выключено', str(error.exception))
        with self.assertRaises(ValueError):
            await self.preview()
        with self.store.transaction() as s:
            s['site']['writes_enabled'] = True
            s['site_plans'][second['plan_id']]['expires_at'] = time.time() - 1
        with self.assertRaises(PlanConflict):
            await self.apply(second)
        self.assertEqual(self.entry(second['plan_id'])['status'], 'expired')
        self.assertEqual(self.site.applies, [])
        third = await self.preview()
        # Whitespace, line breaks and an emoji selector do not change the confirmation.
        loose = '  ' + third['confirm_text'].replace('\n', ' ').replace('⚠', '⚠️').replace(' ', '  ') + '\n'
        result = await self.apply(third, loose)
        self.assertEqual(result['status'], 'applied')

    async def test_apply_uploads_images_then_the_exact_body_and_verifies(self):
        plan = await self.preview()
        start = len(self.site.requests)
        with self.assertLogs(level='DEBUG') as logs:
            result = await self.apply(plan)
            logging.getLogger('workspace').warning('canary')
        self.assertEqual(self.site.calls(start), ['images/', 'apply/', 'lookup/', '/catalog/item/12/', '/catalog/item/13/'])
        stored = json.loads((self.root / 'site' / 'plans' / (plan['plan_id'] + '.json')).read_text())
        self.assertEqual(self.site.applies, [(plan['plan_id'], stored['body'].encode())])
        self.assertEqual(result['status'], 'applied')
        self.assertEqual(result['verification'], {'checked': True, 'versions': 'ok', 'links': 'ok', 'problems': []})
        self.assertEqual([(r['sku'], r['action'], r['permalink']) for r in result['results']], [
            ('ACH-2501 PF', 'updated', ORIGIN + '/catalog/item/12/'), ('ACH-2502 PF', 'created', ORIGIN + '/catalog/item/13/')])
        self.assertEqual(result['results'][1]['admin_url'], ORIGIN + '/admin/snippets/catalog/product/edit/13/')
        self.assertEqual(self.snapshot.synced, 1)
        self.assertIsNone(self.entry(plan['plan_id'])['lease_until'])
        self.assertEqual(self.entry(plan['plan_id'])['attempts'], 1)
        # A repeated call returns the journal without touching the site.
        count = len(self.site.requests)
        self.assertEqual((await self.apply(plan))['status'], 'applied')
        self.assertEqual(len(self.site.requests), count)
        journal = self.plans.journal()
        self.assertEqual((journal[0]['plan_id'], journal[0]['status'], len(journal[0]['links'])), (plan['plan_id'], 'applied', 2))
        output = '\n'.join(logs.output) + json.dumps(result) + json.dumps(journal)
        output += ''.join(p.read_text() for p in (self.root / 'site' / 'plans').iterdir())
        for secret in (WRITER, READER, 'SENSITIVE'):
            self.assertNotIn(secret, output)

    async def test_ambiguous_failures_are_retried_with_the_identical_key_and_body(self):
        plan = await self.preview()
        body = json.loads((self.root / 'site' / 'plans' / (plan['plan_id'] + '.json')).read_text())['body'].encode()
        self.site.apply_plan = ['timeout', 'retry_later']
        result = await self.apply(plan)
        self.assertEqual(result['status'], 'applied')
        self.assertEqual(self.site.applies, [(plan['plan_id'], body)] * 3)
        self.assertEqual(self.entry(plan['plan_id'])['attempts'], 3)
        self.assertEqual(self.site.calls()[1:5], ['images/', 'apply/', 'changesets/' + plan['plan_id'] + '/', 'apply/'])
        # Committed but the answer was lost: the site's journal confirms it without a second send.
        self.site.add('ACH-2503 PF', state('ACH-2503 PF'))
        second = await self.preview(operations=[{'op': 'upsert_product', 'match': {'sku': 'ACH-2503 PF'},
                                                 'fields': {'is_published': False}}])
        self.assertIn('скрывается', second['confirm_text'])
        self.assertTrue(second['confirm_text'].splitlines()[1].startswith('1. ⚠ Изменить'))
        self.site.apply_plan = ['commit_timeout']
        result = await self.apply(second)
        self.assertEqual((result['status'], result['results'][0]['is_published']), ('applied', False))
        self.assertEqual([k for k, _ in self.site.applies].count(second['plan_id']), 1)

    async def test_definitive_failures_record_the_code_without_changes(self):
        for outcome, code in ((httpx.Response(409, json={'code': 'version_conflict'}), 'version_conflict'),
                              (httpx.Response(503, json={'code': 'writes_disabled'}), 'writes_disabled'),
                              (httpx.Response(422, json={'code': 'validation_failed', 'title': 'SENSITIVE'}), 'validation_failed')):
            with self.subTest(code=code):
                plan = await self.preview()
                self.site.apply_plan = [outcome]
                result = await self.apply(plan)
                self.assertEqual((result['status'], result['error']), ('failed', code))
                self.assertNotIn('SENSITIVE', json.dumps(result))
                self.assertNotIn('results', result)
        self.assertEqual(self.site.products[norm_sku('ACH-2501 PF')]['state']['price'], '35000.00')
        # The owner turns the switch off after the reservation: nothing is sent.
        plan = await self.preview()
        original = self.plans.send

        async def switched_off(value):
            with self.store.transaction() as s:
                s['site']['writes_enabled'] = False
            return await original(value)
        count = len(self.site.applies)
        with patch.object(self.plans, 'send', switched_off):
            result = await self.apply(plan)
        self.assertEqual((result['status'], result['error']), ('failed', 'board_disabled'))
        self.assertEqual(len(self.site.applies), count)

    async def test_unparsed_or_partial_apply_answers_are_not_reported_as_checked(self):
        unchecked = {'checked': False, 'versions': 'unknown', 'links': 'unknown', 'problems': []}
        plan = await self.preview()
        self.site.apply_plan = [httpx.Response(200, json={'status': 'applied', 'results': 'changed format'})]
        result = await self.apply(plan)
        self.assertEqual((result['status'], result['unparsed'], result['results']), ('applied', True, []))
        self.assertEqual(result['verification'], unchecked)
        self.assertIn('site_lookup', result['instruction'])
        journal = self.plans.journal()[0]
        self.assertEqual((journal['unparsed'], journal['verification'], journal['links']), (True, unchecked, []))
        # A well-formed answer that omits products of the plan is not a checked write either.
        plan = await self.preview()
        self.site.apply_plan = [httpx.Response(200, json={'changeset_id': plan['plan_id'], 'status': 'applied',
                                                          'results': []})]
        result = await self.apply(plan)
        self.assertEqual((result['status'], result['unparsed'], result['verification']), ('applied', False, unchecked))
        self.assertNotIn('lookup/', self.site.calls())

    async def test_reservation_survives_a_crash_and_is_reconciled_after_restart(self):
        plan = await self.preview()
        with patch.object(SitePlans, 'spawn', lambda self, plan_id: None):
            result = await self.apply(plan)
        self.assertEqual(result['status'], 'applying')
        other = await self.preview(operations=[{'op': 'ensure_brand', 'name': 'Новый'}])
        with self.assertRaises(PlanConflict) as error:
            await self.apply(other)
        self.assertIn('другой план', str(error.exception))
        restarted = self.instance()
        await restarted.maintain()
        self.assertEqual(self.entry(plan['plan_id'])['status'], 'applying')
        self.assertEqual(self.site.calls()[-1], 'validate/')
        with self.store.transaction() as s:
            s['site_plans'][plan['plan_id']]['lease_until'] = time.time() - 1
        await restarted.maintain()
        entry = self.entry(plan['plan_id'])
        self.assertEqual((entry['status'], entry['error']), ('failed', 'not_applied'))
        self.assertEqual(self.site.applies, [])
        # Here the request reached the site before the crash: the site's journal decides.
        plan = await self.preview()
        with patch.object(SitePlans, 'spawn', lambda self, plan_id: None):
            await self.apply(plan)
        stored = json.loads((self.root / 'site' / 'plans' / (plan['plan_id'] + '.json')).read_text())
        self.site.images[stored['upload'][0]] = True
        self.assertEqual(self.site.commit(plan['plan_id'], stored['body'].encode()).status_code, 200)
        with self.store.transaction() as s:
            s['site_plans'][plan['plan_id']]['lease_until'] = time.time() - 1
        status = await self.instance().status(plan['plan_id'])
        self.assertEqual(status['status'], 'applied')
        self.assertEqual(status['verification']['versions'], 'ok')
        self.assertEqual(self.site.calls()[-4:-2], ['changesets/' + plan['plan_id'] + '/', 'lookup/'])

    async def test_waiting_is_bounded_and_status_follows_the_background_write(self):
        plan = await self.preview()
        self.site.gate = asyncio.Event()
        with patch.object(site_plans, 'WAIT', 0.05):
            result = await self.apply(plan)
        self.assertEqual(result['status'], 'applying')
        self.assertEqual((await self.plans.status(plan['plan_id']))['status'], 'applying')
        self.site.gate.set()
        await self.plans.tasks[plan['plan_id']]
        self.assertEqual((await self.plans.status(plan['plan_id']))['status'], 'applied')

    async def test_revert_hides_created_products_and_restores_the_before_state(self):
        self.site.add('ACH-2509 PF', state('ACH-2509 PF', cover='image:5', specs=[]), pk=40)
        plan = await self.preview(operations=[
            {'op': 'upsert_product', 'match': {'sku': 'ACH-2509 PF'}, 'fields': {'price': '36000', 'description_md': 'Новое'},
             'specifications': {'mode': 'replace', 'rows': [{'attribute': None, 'name': 'Шум', 'value': '24', 'unit': 'дБ'}]}},
            {'op': 'upsert_product', 'match': {'sku': 'NEW-1'}, 'create': True,
             'fields': {'name': 'Новинка', 'category': 'konditsionery'}}, {'op': 'ensure_brand', 'name': 'AURUS'}],
            images=[{'sku': 'ACH-2509 PF', 'url': 'https://example.test/b.png'}])
        self.assertEqual((await self.apply(plan))['status'], 'applied')
        start = len(self.site.requests)
        revert = await self.plans.preview({'revert_of': plan['plan_id']})
        sent = json.loads(self.site.requests[start].content)['operations']
        self.assertEqual(sent, [
            {'op': 'upsert_product', 'match': {'sku': 'ACH-2509 PF'}, 'create': False, 'fields': {'price': '35000.00'},
             'specifications': {'mode': 'replace', 'rows': []}},
            {'op': 'upsert_product', 'match': {'sku': 'NEW-1'}, 'create': False, 'fields': {'is_published': False}}])
        self.assertIn(f'откат плана {plan["plan_id"][:8]}', revert['confirm_text'].splitlines()[0])
        self.assertIn('скрывается', revert['confirm_text'])
        self.assertEqual(len(revert['notes']), 3)
        self.assertEqual(revert['revert_of'], plan['plan_id'])
        self.assertEqual((await self.apply(revert))['status'], 'applied')
        self.assertFalse(self.site.products[norm_sku('NEW-1')]['state']['is_published'])
        self.assertEqual(self.site.products[norm_sku('ACH-2509 PF')]['state']['price'], '35000.00')
        self.assertIn('NEW-1', [p['state']['sku'] for p in self.site.products.values()])
        pending = await self.preview(operations=[{'op': 'ensure_brand', 'name': 'Другой'}])
        for target in (pending['plan_id'], str(uuid.uuid4()), '../x'):
            with self.assertRaises(ValueError):
                await self.plans.preview({'revert_of': target})
        with self.assertRaises(ValueError):
            await self.plans.preview({'revert_of': plan['plan_id'], 'operations': [{'op': 'ensure_brand', 'name': 'X'}]})

    async def test_preview_limits_invalid_unchanged_and_long_confirmations(self):
        product = lambda n: {'op': 'upsert_product', 'match': {'sku': f'S-{n}'}, 'create': True,
                             'fields': {'name': 'Товар', 'category': 'konditsionery'}}
        bad = [{'operations': []}, {'operations': [product(n) for n in range(16)]},
               {'operations': [{'op': 'ensure_brand', 'name': str(n)} for n in range(21)]},
               {'operations': [product(1), {'op': 'upsert_product', 'match': {'sku': 's 1'}}]},
               {'operations': [{'op': 'delete_product', 'match': {'sku': 'A'}}]},
               {'operations': [{'op': 'upsert_product', 'match': {'sku': 'A', 'pk': 1}}]},
               {'operations': [{'op': 'upsert_product', 'match': {'sku': 'A'}, 'fields': {'cover': {'url': 'https://x.test/a.png'}}}]},
               {'operations': [product(1)], 'images': [{'sku': 'S-2', 'url': 'https://example.test/a.png'}]},
               {'operations': [product(1)], 'images': [{'sku': 'S-1', 'image_ref': '0' * 64}]},
               {'operations': [product(1)], 'images': [{'sku': 'S-1', 'url': 'https://e.test/a', 'image_ref': '0' * 64}]},
               {'operations': [product(1)], 'images': [{'sku': 'S-1', 'url': 'a'}, {'sku': 'S-1', 'url': 'b'}]},
               {'operations': [product(1)], 'extra': True}, ['not', 'an', 'object']]
        for payload in bad:
            with self.subTest(payload=str(payload)[:80]):
                with self.assertRaises(ValueError):
                    await self.plans.preview(payload)
        self.assertEqual(self.site.requests, [])
        attached = self.plans.images.put(PNG)['image_ref']
        ready = await self.plans.preview({'operations': [product(1)], 'images': [{'sku': 'S-1', 'image_ref': attached}]})
        self.assertIn('фото новое', ready['confirm_text'])
        self.site.validate_override = {'valid': False, 'items': [{'index': 0, 'op': 'upsert_product', 'sku': 'S-1',
            'errors': [{'path': 'operations[0].fields.price', 'code': 'invalid_price', 'message': 'Цена — строка.',
                        'suggestion': 'Например "39000"', 'detail': 'SENSITIVE'}]}], 'errors': []}
        invalid = await self.plans.preview({'operations': [product(1)]})
        self.assertEqual(invalid['status'], 'invalid')
        self.assertEqual(invalid['items'][0]['errors'][0]['code'], 'invalid_price')
        self.assertNotIn('SENSITIVE', json.dumps(invalid))
        self.assertEqual(self.entry(ready['plan_id'])['status'], 'superseded')
        self.site.validate_override = httpx.Response(422, json={'code': 'validation_failed', 'title': 'SENSITIVE', 'errors': [
            {'path': 'operations', 'code': 'too_many_products', 'message': 'Не больше 15 товаров.', 'trace': 'SENSITIVE'}]})
        invalid = await self.plans.preview({'operations': [product(1)]})
        self.assertEqual((invalid['status'], invalid['errors'][0]['code']), ('invalid', 'too_many_products'))
        self.assertNotIn('SENSITIVE', json.dumps(invalid))
        # An answer above the size limit asks to split the plan; it does not claim the site is down.
        self.site.validate_override = httpx.Response(200, content=b'{"valid": true, "pad": "' + b'x' * (8 << 20) + b'"}')
        with self.assertRaises(ValueError) as error:
            await self.plans.preview({'operations': [product(1)]})
        self.assertIn('Разделите план или список SKU', str(error.exception))
        self.site.validate_override = None
        unchanged = await self.plans.preview({'operations': [{'op': 'upsert_product', 'match': {'sku': 'ACH-2501 PF'},
                                                               'fields': {'price': '35000'}}]})
        self.assertEqual(unchanged['status'], 'unchanged')
        with patch.object(site_plans, 'CONFIRM_LIMIT', 120):
            with self.assertRaises(ValueError) as error:
                await self.preview()
        self.assertIn('Разделите', str(error.exception))
        self.assertEqual(len(self.store.read()['site_plans']), 1)
        with self.store.transaction() as s:
            s['site']['writer_token'] = ''
        for call in (self.plans.preview({'operations': [product(1)]}), self.plans.lookup({'skus': ['A']})):
            with self.assertRaises(ValueError) as error:
                await call
            self.assertIn('Токен записи', str(error.exception))

    async def test_failed_operations_and_capped_lists_reach_the_owner(self):
        """The site's 422 body: failed entries carry action and slug null, every list holds at most 100 entries."""
        hex_error = {'path': 'operations[0].hex', 'code': 'missing_field',
                     'message': 'Для нового цвета укажите hex, например #333333.', 'allowed': None, 'suggestion': None}
        rows = [{'path': f'operations[1].specifications.rows[{n}].value', 'code': 'unit_mismatch',
                 'message': 'Единица «Вт» не совпадает с «кВт».', 'allowed': None,
                 'suggestion': 'Переведите 2600 Вт в 2,6 кВт.'} for n in range(99)]
        more = {'allowed': None, 'suggestion': None, 'code': 'too_many_errors', 'message': 'Не показано ошибок: 21.'}
        self.site.validate_override = {
            'valid': False, 'expected_versions': {}, 'after_digest': None, 'images': [],
            'references': [{'index': 0, 'op': 'ensure_color', 'name': 'Новый', 'action': None, 'slug': None,
                            'warnings': [], 'errors': [hex_error]}],
            'items': [{'index': 1, 'op': 'upsert_product', 'sku': 'S-1', 'action': None, 'pk': None, 'before': None,
                       'after': None, 'changes': [], 'errors': rows + [{**more, 'path': 'operations[1]'}],
                       'warnings': [{'code': 'unlinked_numeric', 'message': 'Строка без характеристики.'}] * 99
                       + [{'code': 'too_many_warnings', 'message': 'Не показано предупреждений: 5.'}]}],
            'errors': [hex_error, *rows[:98], {**more, 'path': ''}]}
        invalid = await self.plans.preview({'operations': [
            {'op': 'ensure_color', 'name': 'Новый'},
            {'op': 'upsert_product', 'match': {'sku': 'S-1'}, 'create': True,
             'fields': {'name': 'Товар', 'category': 'konditsionery'}}]})
        self.assertEqual(invalid['status'], 'invalid')
        self.assertEqual(len(invalid['errors']), 100)
        self.assertEqual([(e['path'], e['code']) for e in invalid['errors'][::99]],
                         [('operations[0].hex', 'missing_field'), ('', 'too_many_errors')])
        self.assertEqual(invalid['errors'][0]['message'], hex_error['message'])
        item = invalid['items'][0]
        self.assertEqual((item['sku'], len(item['errors']), item['errors'][-1]['code'], len(item['warnings'])),
                         ('S-1', 100, 'too_many_errors', 100))
        self.assertEqual(self.store.read().get('site_plans', {}), {})

    async def test_maintenance_expires_prunes_and_keeps_the_journal_180_days(self):
        applied = await self.preview()
        await self.apply(applied)
        old = await self.preview()
        ready = await self.preview()
        day = 86400
        with self.store.transaction() as s:
            s['site_plans'][applied['plan_id']]['created_at'] -= 179 * day
            s['site_plans'][old['plan_id']]['created_at'] -= 8 * day
            s['site_plans'][ready['plan_id']]['expires_at'] = time.time() - 1
        orphan = self.root / 'site' / 'plans' / (str(uuid.uuid4()) + '.json')
        orphan.write_text('{}')
        os.utime(orphan, (time.time() - 2 * day, time.time() - 2 * day))
        await self.plans.maintain()
        plans = self.store.read()['site_plans']
        self.assertEqual({k: v['status'] for k, v in plans.items()},
                         {applied['plan_id']: 'applied', ready['plan_id']: 'expired'})
        self.assertFalse(orphan.exists())
        self.assertFalse((self.root / 'site' / 'plans' / (old['plan_id'] + '.json')).exists())
        with self.store.transaction() as s:
            s['site_plans'][applied['plan_id']]['created_at'] -= 2 * day
        await self.plans.maintain()
        self.assertNotIn(applied['plan_id'], self.store.read()['site_plans'])
        self.assertEqual(sorted(p.name for p in (self.root / 'site' / 'plans').iterdir()), [ready['plan_id'] + '.json'])


class OwnerRouteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root)
        self.store.initialize()
        with self.store.transaction() as s:
            s['site'].update(reader_token=READER, writer_token=WRITER, writes_enabled=True)
        self.site = FakeSite()
        self.plans = SitePlans(self.store, Snapshot(), client=self.site.factory)
        self.plans.fetcher = FakeFetcher(self.plans.images)
        self.enterContext(patch.object(app, 'store', self.store))
        self.enterContext(patch.object(app, 'site_plans', self.plans))
        self.enterContext(patch.object(site_plans, 'DELAYS', (0, 0)))
        s = self.store.read()
        self.service = {'Authorization': 'Bearer ' + s['board_key']}
        self.owner = {'Remote-User': app.OWNER, 'X-Workspace-Proxy': s['board_key'], 'Origin': app.PUBLIC}
        self.denied = ({}, {'Authorization': 'Bearer ' + s['client_key']},
                       {'Authorization': 'Bearer ' + s['client_hermes_key']}, self.owner)

    async def asyncSetUp(self):
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url='http://workspace:8090')

    async def asyncTearDown(self):
        await self.client.aclose()

    async def test_owner_routes_require_the_service_key(self):
        routes = [('POST', 'lookup', {'json': {'skus': ['A']}}), ('POST', 'images', {'content': PNG}),
                  ('POST', 'preview', {'json': {'operations': []}}),
                  ('POST', 'apply', {'json': {'plan_id': str(uuid.uuid4()), 'confirm': 'x'}}),
                  ('GET', 'status', {'params': {'plan_id': str(uuid.uuid4())}})]
        for headers in self.denied:
            for method, path, kwargs in routes:
                r = await self.client.request(method, '/internal/site/owner/' + path, headers=headers, **kwargs)
                self.assertEqual(r.status_code, 401, (path, headers))
        self.assertEqual(self.site.requests, [])
        self.assertEqual(list((self.root / 'site').glob('**/*.*')), [])
        for headers, status in (({}, 401), (self.service, 401), (self.owner, 200)):
            self.assertEqual((await self.client.get('/board/api/site/plans', headers=headers)).status_code, status)

    async def test_body_limits_are_per_route(self):
        large = {'operations': [{'op': 'upsert_product', 'match': {'sku': 'ACH-2501 PF'},
                                 'fields': {'description_md': 'Текст. ' * 20000}}]}
        r = await self.client.post('/internal/site/owner/preview', headers=self.service, json=large)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertGreater(len(r.request.content), 65536)
        huge = {'operations': [{'op': 'ensure_brand', 'name': 'x' * (1024 * 1024)}]}
        self.assertEqual((await self.client.post('/internal/site/owner/preview', headers=self.service, json=huge)).status_code, 413)

        async def chunked(size, head=b'{"skus": ["'):
            yield head
            for _ in range(size // 65536):
                yield b'a' * 65536
        r = await self.client.post('/internal/site/owner/lookup', headers=self.service, content=chunked(2 * 1024 * 1024))
        self.assertEqual(r.status_code, 413)
        r = await self.client.post('/internal/actions/task_create', headers=self.service,
                                   json={'title': 'x', 'due': '2026-11-16T12:00:00+03:00', 'pad': 'x' * 70000})
        self.assertEqual(r.status_code, 413)
        image = PNG + b'\x00' * (5 * 1024 * 1024)
        r = await self.client.post('/internal/site/owner/images', headers=self.service, content=image)
        self.assertEqual(r.json()['image_ref'], hashlib.sha256(image).hexdigest())
        self.assertTrue(self.plans.images.has(r.json()['image_ref']))
        for body in (PNG + b'\x00' * (13 * 1024 * 1024), chunked(13 * 1024 * 1024, PNG)):
            r = await self.client.post('/internal/site/owner/images', headers=self.service, content=body)
            self.assertEqual(r.status_code, 413)
        r = await self.client.post('/internal/site/owner/images', headers=self.service, content=PNG + b'\x00' * (11 * 1024 * 1024))
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()['detail'], 'Нужно фото до 10 МБ.')
        self.assertEqual(list(self.plans.images.tmp.iterdir()), [])

    async def test_background_write_outlives_the_request(self):
        plan = (await self.client.post('/internal/site/owner/preview', headers=self.service, json={
            'operations': [{'op': 'upsert_product', 'match': {'sku': 'ACH-2501 PF'}, 'fields': {'price': '36000'}}]})).json()
        self.site.gate = asyncio.Event()
        with patch.object(site_plans, 'WAIT', 0.05):
            r = await self.client.post('/internal/site/owner/apply', headers=self.service,
                                       json={'plan_id': plan['plan_id'], 'confirm': plan['confirm_text']})
        self.assertEqual(r.json()['status'], 'applying')
        await asyncio.sleep(0.05)
        self.assertIn(plan['plan_id'], self.plans.tasks)
        self.site.gate.set()
        await self.plans.tasks[plan['plan_id']]
        r = await self.client.get('/internal/site/owner/status', headers=self.service, params={'plan_id': plan['plan_id']})
        self.assertEqual(r.json()['status'], 'applied')

    async def test_full_flow_over_routes_never_exposes_tokens(self):
        with self.assertLogs(level='DEBUG') as logs:
            responses = []
            r = await self.client.post('/internal/site/owner/lookup', headers=self.service, json={'skus': ['ACH-2501 PF']})
            responses.append(r)
            self.assertEqual(r.json()['items'][0]['match'], 'exact')
            r = await self.client.post('/internal/site/owner/images', headers=self.service, content=PNG)
            responses.append(r)
            plan = await self.client.post('/internal/site/owner/preview', headers=self.service, json={
                'operations': [{'op': 'upsert_product', 'match': {'sku': 'ACH-2501 PF'}, 'fields': {'price': '36000'}}],
                'images': [{'sku': 'ACH-2501 PF', 'image_ref': r.json()['image_ref']}]})
            responses.append(plan)
            plan = plan.json()
            r = await self.client.post('/internal/site/owner/apply', headers=self.service,
                                       json={'plan_id': plan['plan_id'], 'confirm': 'не тот текст'})
            responses.append(r)
            self.assertEqual(r.status_code, 400)
            r = await self.client.post('/internal/site/owner/apply', headers=self.service,
                                       json={'plan_id': plan['plan_id'], 'confirm': plan['confirm_text']})
            responses.append(r)
            self.assertEqual(r.json()['status'], 'applied')
            r = await self.client.get('/internal/site/owner/status', headers=self.service, params={'plan_id': plan['plan_id']})
            responses.append(r)
            self.assertEqual(r.json()['results'][0]['permalink'], ORIGIN + '/catalog/item/12/')
            r = await self.client.get('/board/api/site/plans', headers=self.owner)
            responses.append(r)
            self.assertEqual(r.json()['plans'][0]['links'][0]['sku'], 'ACH-2501 PF')
            other = await self.client.post('/internal/site/owner/preview', headers=self.service,
                                           json={'operations': [{'op': 'ensure_brand', 'name': 'AURUS'}]})
            with self.store.transaction() as s:
                s['site_plans'][plan['plan_id']]['status'] = 'applying'
                s['site_plans'][plan['plan_id']]['lease_until'] = time.time() + 60
            r = await self.client.post('/internal/site/owner/apply', headers=self.service,
                                       json={'plan_id': other.json()['plan_id'], 'confirm': other.json()['confirm_text']})
            responses.append(r)
            self.assertEqual(r.status_code, 409)
            logging.getLogger('workspace').warning('canary')
        output = '\n'.join(logs.output) + ''.join(r.text for r in responses)
        for secret in (WRITER, READER):
            self.assertNotIn(secret, output)


class SurfaceTests(unittest.TestCase):
    def test_owner_tools_never_reach_the_staff_assistant(self):
        """mcp_server.py (staff Hermes) registers only the shared business tools, and the staff
        corporate_memory include list names no site tools."""
        folder = Path(app.__file__).parent
        tree = ast.parse((folder / 'mcp_server.py').read_text())
        imports = {(node.module, alias.name) for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                   for alias in node.names}
        self.assertEqual(imports, {('mcp.server.mcpserver', 'MCPServer'), ('business_tools', 'register_business_tools')})
        self.assertFalse([node for node in ast.walk(tree) if isinstance(node, ast.Import)])
        calls = {node.func.id for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
        self.assertEqual(calls, {'MCPServer', 'register_business_tools'})
        runner = (folder / 'hermes_runner.py').read_text()
        include = next(node for node in ast.walk(ast.parse(runner))
                       if isinstance(node, ast.Dict) and any(isinstance(k, ast.Constant) and k.value == 'include' for k in node.keys))
        tools = ast.literal_eval(include.values[0])
        self.assertEqual(tools, ['recall', 'reflect', 'retain', 'list_documents', 'get_document', 'get_file'])
        self.assertNotIn('site_owner_tools', runner)


if __name__ == '__main__':
    unittest.main()
