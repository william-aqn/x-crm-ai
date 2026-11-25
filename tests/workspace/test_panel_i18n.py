import ast
import asyncio
import json
import os
import re
import tempfile
import unittest
from string import Formatter
from unittest.mock import patch

import httpx

os.environ.setdefault('WORKSPACE_DATA', tempfile.mkdtemp(prefix='workspace-tests-'))
from panel_i18n import LANGUAGES, catalog
from panel_i18n.web import COOKIE, preferred_language
from workspace import app


class PanelCatalogTests(unittest.TestCase):
    def test_supported_languages_have_the_same_codes_and_named_parameters(self):
        def params(text):
            return sorted((name, spec) for _, name, spec, _ in Formatter().parse(text) if name)

        for domain in ('settings', 'board'):
            original = catalog(domain, 'ru')
            for locale in LANGUAGES:
                messages = catalog(domain, locale)
                self.assertEqual(set(messages), set(original))
                for key, value in messages.items():
                    with self.subTest(domain=domain, locale=locale, key=key):
                        self.assertRegex(key, r'^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$')
                        self.assertTrue(value.strip())
                        self.assertEqual(params(value), params(original[key]))

    def test_board_static_assets_reference_catalog_codes(self):
        keys = catalog('board', 'ru')
        for path in app.ASSETS.glob('*.js'):
            source = path.read_text(encoding='utf-8')
            for key in re.findall(r'''\btr\(["']([^"']+)["']''', source):
                self.assertIn(key, keys, path.name)
        template = (app.ASSETS / 'index.html').read_text(encoding='utf-8')
        for key in re.findall(r'\[\[([^\]]+)\]\]', template):
            self.assertIn(key, keys)
        for path in app.ASSETS.parent.glob('*.py'):
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                        and node.func.id in ('board_text', 'ModelInputError', 'ModelConflict')
                        and node.args and isinstance(node.args[0], ast.Constant)):
                    self.assertIn(node.args[0].value, keys, path.name)

    def test_language_negotiation(self):
        self.assertEqual(preferred_language(None, 'fr, en-GB;q=0.9, ru;q=0.7'), 'en')
        self.assertEqual(preferred_language('ru', 'en'), 'ru')
        self.assertEqual(preferred_language('unsupported', 'en;q=0.2, ru;q=0.9'), 'ru')
        self.assertEqual(preferred_language(None, 'de, en;q=0'), 'ru')


class BoardLanguageTests(unittest.IsolatedAsyncioTestCase):
    async def test_board_language_switch_persists_and_errors_use_selected_language(self):
        host = 'https://mcp.example.test'
        headers = {'Remote-User': app.OWNER, 'X-Workspace-Proxy': 'test-key', 'Origin': host, 'Accept-Language': 'ru'}
        with patch.object(app.store, 'read', return_value={'board_key': 'test-key'}):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url=host) as client:
                denied = await client.get('/board/?lang=en')
                self.assertEqual(denied.status_code, 401)
                self.assertNotIn(COOKIE, client.cookies)
                en, ru = await asyncio.gather(*(
                    client.get('/board/', headers={**headers, 'Accept-Language': code}) for code in ('en', 'ru')))
                self.assertIn('<h1>Today</h1>', en.text)
                self.assertIn('<h1>Сегодня</h1>', ru.text)
                selected = await client.get('/board/?lang=en', headers=headers, follow_redirects=True)
                self.assertEqual(selected.history[0].status_code, 303)
                self.assertEqual(selected.url.path, '/board/')
                self.assertEqual(client.cookies.get(COOKIE), 'en')
                self.assertIn('Path=/', selected.history[0].headers['set-cookie'])
                self.assertIn('Secure', selected.history[0].headers['set-cookie'])
                self.assertEqual(selected.headers['content-language'], 'en')
                self.assertIn('aria-label="Previous day"', selected.text)
                self.assertIn('hreflang="en" aria-current="true"', selected.text)
                self.assertNotIn('[[', selected.text)
                data = re.search(r'id="ui-messages">([^<]+)</script>', selected.text)[1]
                self.assertEqual(json.loads(data)['calendar.new_meeting'], 'New meeting')
                invalid = await client.post('/board/api/telegram', json={'allowed_users': ['bad']}, headers=headers)
                self.assertEqual(invalid.status_code, 400)
                self.assertEqual(invalid.json()['detail'], catalog('board', 'en')['telegram.invalid_ids'])
                model = await client.post('/board/api/models/staff', json={}, headers=headers)
                self.assertEqual(model.status_code, 400)
                self.assertEqual(model.json()['detail'], catalog('board', 'en')['model.invalid'])
