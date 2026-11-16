import asyncio
import json
import tempfile
import time
import unittest
from collections import Counter
from pathlib import Path

import httpx

from workspace.catalog import Catalog, digest, encode
from workspace.catalog_search import WordIndex
from workspace.state import Store


def card(name, model='', kind='product'):
    return dict(kind=kind, name=name, model=model, specifications=[], scope='', pricing=None,
                item_id=digest([name, model, kind]), text='Цена и наличие уточняются у менеджера.')


class SearchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root)
        self.store.initialize()
        self.cards = {'humidifier': card('Увлажнитель воздуха', 'Xiaomi Mijia Smart'),
                      'duct': card('Воздуховод'),
                      'work': card('Монтаж бризера', kind='work')}
        self.calls = Counter()
        self.recall = [{'document_id': 'duct', 'tags': ['humidifier', 'duct']}]
        self.read_hook = None
        async def handler(request):
            self.assertIn('/banks/customer-only/', request.url.path)
            if request.url.path.endswith('/recall'):
                self.calls['recall'] += 1
                payload = json.loads(request.content)
                self.assertEqual(payload['tags_match'], 'all_strict')
                self.assertEqual(payload['tags'], ['generation', 'catalog-kind:product'])
                return httpx.Response(200, json={'results': self.recall})
            identifier = request.url.path.rsplit('/', 1)[-1]
            self.calls[identifier] += 1
            if self.read_hook:
                self.read_hook(identifier)
            return httpx.Response(200, json={'original_text': encode(self.cards[identifier])})
        self.catalog = Catalog(self.store, target='customer-only',
            client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        self.publish()

    def publish(self, generation='generation'):
        self.catalog.update(status='ready', generation=generation, checked_at=time.time(), items=[
            {'id': k, 'sha256': digest(encode(v)), 'kind': v['kind'], 'item_id': v['item_id']}
            for k, v in self.cards.items()])

    async def test_russian_word_forms_find_unpriced_model_despite_irrelevant_recall(self):
        for query in ('увлажнитель', 'Какие увлажнители есть?', 'Цена увлажнителя воздуха'):
            self.assertEqual(await self.catalog.search(query, kind='product'), [self.cards['humidifier']])
        self.assertEqual(self.calls['recall'], 0)
        self.assertEqual(self.calls['duct'], 1)
        self.assertEqual(self.calls['humidifier'], 4)  # Selected card rechecked each time.
        self.assertEqual(self.calls['work'], 0)

    async def test_cached_match_does_not_bypass_hash_verification(self):
        await self.catalog.search('увлажнитель', kind='product')
        self.cards['humidifier']['model'] = 'TAMPERED'
        self.assertEqual(await self.catalog.search('увлажнитель', kind='product'), [])

    async def test_generation_change_reloads_index_and_removes_deleted_model(self):
        await self.catalog.search('увлажнитель', kind='product')
        self.cards['humidifier'] = card('Очиститель воздуха', 'Clean-40')
        self.publish('new')
        self.assertEqual(await self.catalog.search('Clean-40', kind='product'), [self.cards['humidifier']])
        self.assertEqual(self.calls['duct'], 2)
        self.assertEqual(await self.catalog.search('Missing-41', kind='product'), [])

    async def test_revocation_during_index_or_card_read_returns_nothing(self):
        for cached in (False, True):
            self.publish('generation-' + str(cached))
            if cached:
                await self.catalog.search('увлажнитель', kind='product')
            self.read_hook = lambda _: self.catalog.update(status='pending', generation=None, items=[])
            self.assertEqual(await self.catalog.search('увлажнитель', kind='product'), [])
            self.read_hook = None

    async def test_stale_source_check_disables_cached_search(self):
        await self.catalog.search('увлажнитель', kind='product')
        self.catalog.update(checked_at=time.time() - 181)
        self.assertEqual(await self.catalog.search('увлажнитель', kind='product'), [])

    async def test_semantic_fallback_uses_document_id_not_extra_tags(self):
        self.assertEqual(await self.catalog.search('другое назначение', kind='product'), [self.cards['duct']])
        self.recall = [{'tags': ['humidifier', 'duct']}]
        self.assertEqual(await self.catalog.search('другое назначение', kind='product'), [])
        self.recall = [{'document_id': 'foreign-source', 'tags': ['humidifier']}]
        self.assertEqual(await self.catalog.search('другое назначение', kind='product'), [])

    def test_exact_factory_codes_and_room_measurements(self):
        index = WordIndex([('a', card('Кондиционер', 'AC-24X')), ('b', card('Кондиционер', 'AC-25X'))])
        self.assertEqual(index.rank('кондиционер AC-24X'), ['a'])
        self.assertEqual(index.rank('кондиционер AC-26X'), [])
        self.assertEqual(set(index.rank('кондиционер для 40м²')), {'a', 'b'})
        self.assertEqual(set(index.rank('кондиционер AUX до 25 м² с монтажом')), {'a', 'b'})
        self.assertEqual(index.rank('кондиционер AC-24X на 40 м2'), ['a'])
        self.assertEqual(index.rank('Цена, сколько стоит?'), [])


if __name__ == '__main__':
    unittest.main()
