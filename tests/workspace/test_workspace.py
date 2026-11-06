import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('WORKSPACE_DATA', tempfile.mkdtemp(prefix='workspace-tests-'))
from fastapi import HTTPException
from starlette.requests import Request
from workspace import app
from workspace.state import Store, manager_create, manager_archive, device_password, deal_save


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root)
        self.store.initialize()
        self.enterContext(patch.object(app, 'store', self.store))

    def request(self, path='/internal/agenda', key=None, owner=False, proxy=None, method='GET', origin=None):
        headers = []
        for name, value in [('authorization', 'Bearer ' + key if key else None),
                            ('remote-user', app.OWNER if owner else None), ('x-workspace-proxy', proxy), ('origin', origin)]:
            if value:
                headers.append((name.encode(), value.encode()))
        return Request({'type': 'http', 'method': method, 'path': path, 'headers': headers})

    def test_client_cannot_escalate_to_owner_or_staff(self):
        s = self.store.read()
        for key in (None, s['client_key'], s['client_hermes_key']):
            with self.assertRaises(HTTPException):
                app.require_service(self.request(key=key))
            with self.assertRaises(HTTPException):
                app.require_owner(self.request(owner=True, proxy=key))
        app.require_service(self.request(key=s['board_key']))
        with self.assertRaises(HTTPException):
            app.require_owner(self.request(owner=True, proxy=s['board_key'], method='POST', origin='https://evil.test'))
        app.require_owner(self.request(owner=True, proxy=s['board_key'], method='POST', origin=app.PUBLIC))
        with self.assertRaises(HTTPException):
            app.agent_config('staff', self.request(key=s['client_key']))
        cfg = app.agent_config('client', self.request(key=s['client_key']))
        self.assertEqual(cfg['token'], '')
        self.assertNotIn(s['board_key'], str(cfg))

    def test_archive_transfers_records_and_revokes_only_that_calendar(self):
        with self.store.transaction() as s:
            first = manager_create(s, 'Анна')
            target = manager_create(s, 'Борис')
            device_password(s, 'Анна')
            device_password(s, 'Борис')
            deal_save(s, 'КП для клиента', manager='Анна')
            s['tasks']['test'] = {'id':'test', 'manager_id':first['id'], 'done':False}
            s['leads']['test'] = {'id':'test', 'manager_id':first['id']}
        with self.assertRaises(ValueError), self.store.transaction() as s:
            manager_archive(s, 'Анна')
        self.assertIn(first['login'] + ':', (self.root / 'users').read_text())
        with self.store.transaction() as s:
            manager_archive(s, 'Анна', 'Борис')
        s = self.store.read()
        self.assertTrue(s['managers'][first['id']]['archived'])
        self.assertEqual(s['tasks']['test']['manager_id'], target['id'])
        self.assertEqual(s['leads']['test']['manager_id'], target['id'])
        self.assertNotIn(first['login'] + ':', (self.root / 'users').read_text())
        self.assertIn(target['login'] + ':', (self.root / 'users').read_text())
        self.assertNotIn('password_hash', str(s['memory_queue']))

    def test_customer_search_never_returns_inbox_or_internal_data(self):
        with self.store.transaction() as s:
            deal_save(s, 'Чужой закрытый клиент', notes='INTERNAL_SECRET')
            s['leads']['untrusted'] = {'text':'POISON', 'id':'untrusted'}
        app.action('knowledge_publish', {'name':'Общие услуги', 'text':'Монтаж по согласованию.'})
        s = self.store.read()
        data = asyncio.run(app.client_knowledge(self.request(key=s['client_key']), ''))
        self.assertEqual(data['items'][0]['text'], 'Монтаж по согласованию.')
        self.assertNotIn('INTERNAL_SECRET', str(data))
        self.assertNotIn('POISON', str(data))
        uid = next(iter(s['published']))
        app.action('knowledge_remove', {'id':uid})
        self.assertEqual(asyncio.run(app.client_knowledge(self.request(key=s['client_key']), ''))['items'], [])

    def test_transaction_failure_preserves_complete_previous_state(self):
        before = self.store.path.read_bytes()
        with self.assertRaises(RuntimeError):
            with self.store.transaction() as s:
                manager_create(s, 'Не сохранять')
                raise RuntimeError('interrupted request')
        self.assertEqual(self.store.path.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
