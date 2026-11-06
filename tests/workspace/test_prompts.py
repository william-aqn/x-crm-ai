import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from starlette.requests import Request

os.environ.setdefault('WORKSPACE_DATA', tempfile.mkdtemp(prefix='prompt-tests-'))
from workspace import app
from workspace.assistant_prompts import MAX_LENGTH, default_prompt, prompt_info
from workspace.state import Store


class PromptTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(root)
        self.store.initialize()
        self.enterContext(patch.object(app, 'store', self.store))
        self.headers = {'Remote-User': app.OWNER, 'X-Workspace-Proxy': self.store.read()['board_key'], 'Origin': app.PUBLIC}

    async def asyncSetUp(self):
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url=app.PUBLIC)

    async def asyncTearDown(self):
        await self.client.aclose()

    async def save(self, role, **data):
        data.setdefault('revision', prompt_info(self.store.read(), role)['prompt_revision'])
        return await self.client.post('/board/api/prompts/' + role, headers=self.headers, json=data)

    def config(self, role):
        state = self.store.read()
        key = state['board_key' if role == 'staff' else 'client_key']
        request = Request({'type':'http','method':'GET','path':'/agent-config/'+role,
                           'headers':[(b'authorization', ('Bearer '+key).encode())]})
        return app.agent_config(role, request)

    async def test_edit_reset_persistence_and_role_isolation(self):
        original = self.store.read()
        text = 'Говори кратко. Уточняй только то, чего клиент ещё не сообщил.'
        response = await self.save('client', prompt=text)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['changed'])
        self.assertTrue(response.json()['prompt_customized'])
        self.assertEqual(self.config('client')['prompt'], text)
        self.assertEqual(self.config('staff')['prompt'], default_prompt('staff'))
        state = Store(self.store.root).read()
        self.assertEqual(state['assistant_prompts']['client'], text)
        self.assertEqual(state['client_revision'], original['client_revision'] + 1)
        self.assertEqual(state['hermes_revision'], original['hermes_revision'])
        unchanged = await self.save('client', prompt=text)
        self.assertFalse(unchanged.json()['changed'])
        self.assertEqual(self.store.read()['client_revision'], state['client_revision'])
        reset = await self.save('client', reset=True)
        self.assertEqual(reset.status_code, 200)
        self.assertFalse(reset.json()['prompt_customized'])
        self.assertEqual(self.config('client')['prompt'], default_prompt('client'))
        self.assertNotIn('client', self.store.read()['assistant_prompts'])
        await self.save('staff', prompt='Служебный помощник: отвечай кратко.')
        self.assertEqual(self.config('client')['prompt'], default_prompt('client'))
        self.assertEqual(self.config('staff')['revision'], original['hermes_revision'] + 1)
        self.assertFalse(self.store.read()['memory_queue'])

    async def test_stale_editor_cannot_overwrite_newer_instructions(self):
        old = prompt_info(self.store.read(), 'client')['prompt_revision']
        await self.save('client', prompt='Новые инструкции владельца.')
        for payload in ({'prompt':'Старая вкладка'}, {'reset':True}):
            response = await self.save('client', revision=old, **payload)
            self.assertEqual(response.status_code, 409)
        self.assertEqual(self.config('client')['prompt'], 'Новые инструкции владельца.')

    async def test_owner_and_origin_are_required(self):
        state = self.store.read()
        payload = {'prompt':'Попытка замены', 'revision':prompt_info(state, 'client')['prompt_revision']}
        for headers, status in (({},401),
            ({'Authorization':'Bearer '+state['client_key']},401),
            (self.headers | {'X-Workspace-Proxy':state['client_key']},401),
            (self.headers | {'Origin':'https://untrusted.test'},403)):
            response = await self.client.post('/board/api/prompts/client', headers=headers, json=payload)
            self.assertEqual(response.status_code, status)
        response = await self.client.post('/board/api/prompts/other', headers=self.headers, json=payload)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.store.read(), state)

    async def test_validation_and_default_save_do_not_restart_gateway(self):
        before = self.store.read()
        for payload in ({'prompt':''},{'prompt':'  \n  '},{'prompt':'bad\x00text'},
                        {'prompt':'x'*(MAX_LENGTH+1)},{'prompt':[]},{'reset':False},
                        {'prompt':'text','reset':True},{'prompt':'text','tools':['write']}):
            response = await self.save('client', **payload)
            self.assertEqual(response.status_code, 400)
        response = await self.save('client', prompt=default_prompt('client'))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()['changed'])
        self.assertEqual(self.store.read(), before)

    async def test_settings_return_effective_prompt_without_service_keys(self):
        class Status:
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            async def get(self, *args, **kwargs): return httpx.Response(200, json={'connected':False})
        await self.save('client', prompt='Текст из панели.')
        with patch.object(app.httpx, 'AsyncClient', return_value=Status()):
            response = await self.client.get('/board/api/settings?role=client', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(result['prompt'], 'Текст из панели.')
        self.assertTrue(result['prompt_customized'])
        for name in ('board_key','client_key','hermes_key','client_hermes_key'):
            self.assertNotIn(self.store.read()[name], response.text)


if __name__ == '__main__':
    unittest.main()
