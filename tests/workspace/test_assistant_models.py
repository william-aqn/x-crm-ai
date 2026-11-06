import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import HTTPException
from starlette.requests import Request

os.environ.setdefault('WORKSPACE_DATA', tempfile.mkdtemp(prefix='model-tests-'))
from workspace import app
from workspace.assistant_models import model_info, save_model
from workspace.state import Store


class ModelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root); self.store.initialize()
        self.enterContext(patch.object(app, 'store', self.store))
        self.verify = self.enterContext(patch.object(app, 'model_control', AsyncMock(return_value={'ok': True})))
        self.headers = {'Remote-User': app.OWNER, 'X-Workspace-Proxy': self.store.read()['board_key'], 'Origin': app.PUBLIC}

    async def asyncSetUp(self):
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url=app.PUBLIC)

    async def asyncTearDown(self):
        await self.client.aclose()

    def payload(self, role='client', **kwargs):
        return {'revision': model_info(self.store.read(), role)['model_revision'], 'model': 'gpt-6-luna', 'effort': 'high', **kwargs}

    def config(self, role):
        state = self.store.read()
        key = state['board_key' if role == 'staff' else 'client_key']
        return app.agent_config(role, Request({'type': 'http','method': 'GET','path': '/agent-config/'+role,
            'headers': [(b'authorization', ('Bearer '+key).encode())]}))

    async def test_independent_persistent_choices_reach_agent_config(self):
        before = self.store.read()
        r = await self.client.post('/board/api/models/client', headers=self.headers, json=self.payload())
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()['changed'])
        self.verify.assert_awaited_once_with('client', 'verify-model', {'model': 'gpt-6-luna', 'effort': 'high'})
        self.assertEqual(self.config('client')['model_choice'], {'model': 'gpt-6-luna','effort':'high'})
        self.assertEqual(self.config('staff')['model_choice'], {'model':'gpt-6-luna','effort':None})
        state = Store(self.root).read()
        self.assertEqual(state['client_revision'], before['client_revision']+1)
        self.assertEqual(state['hermes_revision'], before['hermes_revision'])
        self.assertFalse(state['memory_queue'])
        await self.client.post('/board/api/models/staff', headers=self.headers,
                               json=self.payload('staff',model='gpt-6-sol',effort='low'))
        self.assertEqual(self.config('staff')['model_choice'], {'model':'gpt-6-sol','effort':'low'})
        self.assertEqual(self.config('client')['model_choice']['effort'], 'high')

    async def test_same_choice_does_not_restart_or_spend_model_request(self):
        before = self.store.read()
        r = await self.client.post('/board/api/models/client', headers=self.headers, json=self.payload(effort=None))
        self.assertEqual(r.status_code, 200);self.assertFalse(r.json()['changed'])
        self.verify.assert_not_awaited();self.assertEqual(self.store.read(), before)

    async def test_failure_preserves_active_settings(self):
        before = self.store.read()
        self.verify.side_effect = HTTPException(400, 'Модель недоступна.')
        r = await self.client.post('/board/api/models/client', headers=self.headers, json=self.payload())
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.store.read(), before)

    async def test_revision_checked_again_after_slow_validation(self):
        async def concurrent_change(*args):
            payload = self.payload(effort='low')
            with self.store.transaction() as s:
                save_model(s, 'client', payload)
            return {'ok': True}
        self.verify.side_effect = concurrent_change
        r = await self.client.post('/board/api/models/client', headers=self.headers, json=self.payload())
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.config('client')['model_choice']['effort'], 'low')

    async def test_owner_origin_role_and_payload_cannot_expand_permissions(self):
        before = self.store.read()
        for headers, status in (({},401),({'Authorization':'Bearer '+before['client_key']},401),
            (self.headers|{'Origin':'https://other.test'},403)):
            r = await self.client.post('/board/api/models/client',headers=headers,json=self.payload())
            self.assertEqual(r.status_code,status)
        r = await self.client.post('/board/api/models/other',headers=self.headers,json=self.payload())
        self.assertEqual(r.status_code,404)
        for change in ({'model':'https://other.test'},{'model':False},{'effort':'ultra'},{'effort':{}},
                       {'tools':['all']},{'provider':'other'},{'revision':'тест'}):
            r = await self.client.post('/board/api/models/client',headers=self.headers,json=self.payload(**change))
            self.assertIn(r.status_code,(400,409))
        self.verify.assert_not_awaited();self.assertEqual(self.store.read(),before)


class ControlTests(unittest.IsolatedAsyncioTestCase):
    async def test_provider_errors_are_safe_and_success_must_match_choice(self):
        root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        store=Store(root);store.initialize()
        self.enterContext(patch.object(app,'store',store))
        choice={'model':'gpt-6-luna','effort':'high'}
        class Client:
            response=httpx.Response(400,json={'detail':'PRIVATE_PROVIDER_ERROR'})
            async def __aenter__(self):return self
            async def __aexit__(self,*args):pass
            async def post(self,url,**kwargs):
                assert url=='http://hermes-client:8765/verify-model'
                assert kwargs['json']==choice
                return self.response
        with patch.object(app.httpx,'AsyncClient',return_value=Client()):
            for response in (httpx.Response(400,json={'detail':'PRIVATE_PROVIDER_ERROR'}),
                             httpx.Response(200,json={'ok':True,'model':'gpt-6-sol','effort':'high'})):
                Client.response=response
                with self.assertRaises(HTTPException) as result:
                    await app.model_control('client','verify-model',choice)
                self.assertNotIn('PRIVATE_PROVIDER_ERROR',str(result.exception))
            Client.response=httpx.Response(200,json={'ok':True,**choice})
            self.assertTrue((await app.model_control('client','verify-model',choice))['ok'])


if __name__=='__main__':unittest.main()
