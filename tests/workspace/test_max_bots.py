import asyncio
from contextlib import nullcontext
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx

os.environ.setdefault('WORKSPACE_DATA', tempfile.mkdtemp(prefix='max-tests-'))
from workspace import telegram_bots
from workspace import app, correspondence, customer_replies, max_api, max_bots, staff_messages
from workspace import messengers
from workspace.messenger import Incoming, Messenger
from workspace import paseo_access as access, telegram_inbox as inbox
from workspace.state import Store


def incoming(mid='mid.000000000001', text='Добрый день', user=42, bot=54321):
    return {'update_type': 'message_created', 'message': {
        'sender': {'user_id': user, 'is_bot': False, 'first_name': 'Test'},
        'recipient': {'chat_type': 'dialog', 'user_id': bot, 'chat_id': 9900 + user},
        'body': {'mid': mid, 'text': text}}}


class MaxTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store = Store(Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.store.initialize()
        self.enterContext(patch.object(app, 'store', self.store))
        for name in ('customer_wake', 'staff_wake'):
            setattr(app.app.state, name, asyncio.Event())
        self.http = httpx.AsyncClient
        self.api = await self.enterAsyncContext(self.http(transport=httpx.ASGITransport(app=app.app), base_url=app.PUBLIC))
        self.owner = {'remote-user': app.OWNER, 'x-workspace-proxy': self.store.read()['board_key'], 'origin': app.PUBLIC}
        self.station = 'a' * 64
        self.paseo = {'Authorization': 'Bearer ' + self.station}
        with self.store.transaction() as s:
            self.device = access.register_owner(s, access.digest(self.station), 'Test', 'integrator')['id']
        self.calls = []
        self.bots = {'staff-test': 12345, 'client-test': 54321, 'rotated-test': 54321, 'new-test': 99999}
        self.subscriptions = {}
        self.sent = []
        self.outcome = 'sent'

    def upstream(self, req):
        self.calls.append(req)
        if req.url.host in ('hermes', 'hermes-client'):
            if req.url.path == '/status':
                return httpx.Response(200, json={'connected': True})
            return httpx.Response(200, json={'choices': [{'message': {'content': 'Ответ помощника'}}]})
        self.assertEqual(req.url.host, 'platform-api2.max.ru')
        token = req.headers['authorization']
        self.assertNotIn(token, str(req.url))
        bot = self.bots.get(token)
        if not bot:
            return httpx.Response(401, json={'message': 'upstream-private'})
        if req.url.path == '/me':
            return httpx.Response(200, json={'is_bot': True, 'user_id': bot, 'username': 'demo'})
        if req.url.path == '/subscriptions':
            subscriptions = self.subscriptions.setdefault(bot, {})
            if req.method == 'GET':
                return httpx.Response(200, json={'subscriptions': list(subscriptions.values())})
            if req.method == 'DELETE':
                subscriptions.pop(req.url.params['url'], None)
            else:
                body = json.loads(req.content)
                self.assertEqual(body['update_types'], ['message_created', 'bot_started'])
                subscriptions[body['url']] = body
            return httpx.Response(200, json={'success': True})
        if req.url.path.endswith('/actions'):
            self.assertEqual(json.loads(req.content), {'action': 'typing_on'})
            return httpx.Response(200, json={'success': True})
        self.assertEqual(req.url.path, '/messages')
        self.sent.append((bot, req.url.params['user_id'], json.loads(req.content)['text']))
        if self.outcome == 'unknown':
            raise httpx.ReadTimeout('upstream-private', request=req)
        if self.outcome == 'malformed':
            return httpx.Response(200, json={'message': {}})
        return httpx.Response(200, json={'message': {'body': {'mid': 'mid-out'}}})

    def network(self):
        return patch.object(httpx, 'AsyncClient', lambda **kw: self.http(transport=httpx.MockTransport(self.upstream)))

    async def test_old_telegram_settings_and_new_form_share_credentials_and_revision(self):
        prefix = '/board/api/'
        token = '12345:' + 'A' * 24
        def telegram(req):
            if req.url.host != 'api.telegram.org':
                return self.upstream(req)
            method = req.url.path.rsplit('/', 1)[-1]
            self.assertIn(method, ('getMe', 'getWebhookInfo'))
            result = {'id': 12345, 'is_bot': True, 'username': 'office_bot'} if method == 'getMe' else {'url': ''}
            return httpx.Response(200, json={'ok': True, 'result': result})
        with patch.object(httpx, 'AsyncClient', lambda **kw: self.http(transport=httpx.MockTransport(telegram))):
            saved = await self.api.post(prefix + 'telegram', headers=self.owner,
                                        json={'token': token, 'allowed_users': ['42']})
            self.assertEqual(saved.status_code, 200)
            view = await self.api.get(prefix + 'settings?role=staff', headers=self.owner)
            tg = next(c for c in view.json()['messengers'] if c['channel'] == 'telegram')
            self.assertEqual((tg['name'], tg['revision']), ('@office_bot', 1))
            self.assertNotIn(token, view.text)
            path = prefix + 'messengers/telegram'
            update = {'role': 'staff', 'allowed_users': ['84'], 'token': ''}
            self.assertEqual((await self.api.post(path, headers=self.owner, json={**update, 'revision': 0})).status_code, 409)
            self.assertEqual((await self.api.post(path, headers=self.owner, json={**update, 'revision': 1})).status_code, 200)
            state = self.store.read()
            self.assertEqual((state['telegram']['token'], state['telegram']['allowed_users']), (token, ['84']))
            self.assertEqual(state['hermes_revision'], 2)
            self.assertEqual((await self.api.post(path, headers=self.owner, json={'role': 'client', 'revision': 0,
                                                                                'token': token})).status_code, 400)

    async def test_registered_source_uses_same_settings_inbox_and_reply_pipeline(self):
        sent = []

        class Fixture(Messenger):
            code = 'fixture'
            text_limit, caption_limit = 3500, 900

            async def identify(self, http, token):
                return ('100', 'employee') if token == 'private-one' else ('200', 'customer')

            def normalize(self, update, cfg):
                return Incoming(update['sender'], 'Ada', update['body'], message_id='incoming-1')

            def typing(self, http, token, chat, active):
                return nullcontext()

            async def send(self, http, token, peer, text, file=None, active=None):
                if active is not None and not active():
                    return 'failed', None
                sent.append((token, peer, text))
                return 'sent', 'outgoing-1'

            async def read_drawing(self, http, token, reference, peer, limit):
                raise ValueError('no_fixture_drawing')

        adapter = Fixture()
        with patch.dict(messengers.CHANNELS, fixture=adapter), patch.dict(messengers.SOURCE_NAMES, fixture='Fixture'), self.network():
            path = '/board/api/messengers/fixture'
            settings = await self.api.post(path, headers=self.owner, json={'role': 'staff', 'revision': 0,
                                           'token': 'private-one', 'allowed_users': ['42']})
            self.assertEqual(settings.status_code, 200)
            with self.store.transaction() as s:
                s['catalog']['items'] = ['sample']
                app.apply_action(s, 'manager_messenger', {'name': 'team', 'channel': 'fixture', 'user_id': '42'})
            client = await self.api.post(path, headers=self.owner, json={'role': 'client', 'revision': 0,
                                         'enabled': True, 'token': 'private-two'})
            self.assertEqual(client.status_code, 200)
            view = await self.api.get('/board/api/settings?role=client', headers=self.owner)
            self.assertNotIn('private-two', view.text)
            self.assertEqual(next(p['label'] for p in view.json()['messengers'] if p['channel'] == 'fixture'), 'Fixture')
            with self.store.transaction() as s:
                cfg = adapter.config(s, 'client')
                msg = adapter.normalize({'sender': '42', 'body': 'Hello'}, cfg)
                lid = customer_replies.receive(self.store, s, adapter, cfg, msg)
            await customer_replies.answer(self.store, lid)
            row, = inbox.conversations(self.store, self.paseo['Authorization'])
            self.assertEqual((row['channel'], row['id'], row['writable']), ('fixture', lid, True))
            self.assertEqual(sent, [('private-two', '42', 'Ответ помощника')])
            with self.store.transaction() as s:
                staff_messages.enqueue(s, adapter, adapter.config(s, 'staff'), 'staff-receipt', msg)
            self.assertTrue(await staff_messages.staff_one(self.store, app.ask_assistant))
            self.assertEqual(sent[-1], ('private-one', '42', 'Ответ помощника'))

    async def save(self, role, **data):
        cfg = self.store.read()['max_bots'][role]
        result = await self.api.post('/board/api/messengers/max', headers=self.owner,
                                      json={'role': role, 'revision': cfg.get('revision', 0), **data})
        for secret in (*self.bots, 'upstream-private', cfg.get('secret') or 'no-such-secret'):
            self.assertNotIn(secret, result.text)
        return result

    async def enable_bots(self):
        self.assertEqual((await self.save('staff', token='staff-test', allowed_users=['42'])).status_code, 200)
        with self.store.transaction() as s:
            s['catalog']['items'] = ['sample']
            app.apply_action(s, 'manager_messenger', {'name': 'team', 'channel': 'max', 'user_id': '42'})
        self.assertEqual((await self.save('client', token='client-test', enabled=True)).status_code, 200)

    async def post(self, role, update, cfg=None, secret=None):
        cfg = cfg or self.store.read()['max_bots'][role]
        return await self.api.post(cfg['url'], headers={'X-Max-Bot-Api-Secret': cfg['secret'] if secret is None else secret},
                                   json=update)

    async def test_owner_setup_distinct_verified_bots_rotation_and_disconnect(self):
        with self.network():
            path = '/board/api/messengers/max'
            for headers, code in (({}, 401), ({**self.owner, 'origin': 'https://other.test'}, 403)):
                self.assertEqual((await self.api.post(path, headers=headers, json={'role': 'staff'})).status_code, code)
            self.assertEqual((await self.save('staff', token='staff-test', allowed_users=[])).status_code, 400)
            self.assertEqual((await self.save('client', token='bad-token')).status_code, 400)
            self.assertEqual((await self.save('client', token='client-test', enabled=True)).status_code, 400)
            self.subscriptions[54321] = {'other': {'url': 'https://other.test/existing'}}
            await self.save('staff', token='staff-test', allowed_users=['42'])
            with self.store.transaction() as s:
                s['catalog']['items'] = ['sample']
                s['managers']['team']['max_id'] = '42'
            self.assertEqual((await self.save('client', token='client-test', enabled=True)).status_code, 400)
            self.assertEqual(self.subscriptions[54321], {'other': {'url': 'https://other.test/existing'}})
            self.subscriptions[54321] = {}
            await self.enable_bots()
            self.assertEqual((await self.save('staff', token='rotated-test', allowed_users=['42'])).status_code, 400)
            cfg = self.store.read()['max_bots']['client']
            for role in ('staff', 'client'):
                data = await self.api.get('/board/api/settings?role=' + role, headers=self.owner)
                self.assertEqual(next(p for p in data.json()['messengers'] if p['channel'] == 'max')['configured'], True)
                for secret in [*self.bots, cfg['secret']]:
                    self.assertNotIn(secret, data.text)
                state = self.store.read()
                key = state['board_key' if role == 'staff' else 'client_key']
                agent = await self.api.get('/agent-config/'+role, headers={'authorization': 'Bearer '+key})
                self.assertEqual(agent.status_code, 200)
                for bot in state['max_bots'].values():
                    self.assertNotIn(bot['token'], agent.text)
                    self.assertNotIn(bot['secret'], agent.text)
            self.assertEqual((await self.api.post(path, headers=self.owner, json={'revision': 0, 'role': 'client',
                                  'disconnect': True})).status_code, 409)
            self.assertEqual((await self.save('client', token='rotated-test', enabled=True)).status_code, 200)
            self.assertEqual((await self.post('client', incoming(), cfg)).status_code, 403)
            self.assertEqual((await self.save('client', token='', enabled=False)).status_code, 200)
            self.assertFalse(self.subscriptions[54321])
            self.assertEqual((await self.save('client', disconnect=True)).status_code, 200)
            self.assertNotIn('rotated-test', self.store.path.read_text())
            self.assertTrue(self.store.read()['max_bots']['staff']['enabled'])

    async def test_direct_customer_webhook_dedup_session_history_and_operator_routing(self):
        with self.network():
            await self.enable_bots()
            tg = {'enabled': True, 'username': 'demo', 'token': '54321:telegram'}
            with self.store.transaction() as s:
                s['client_telegram'] = tg
            telegram_id = telegram_bots.capture(self.store, tg, {'update_id': 1, 'message': {
                'chat': {'id': 42, 'type': 'private'}, 'text': 'TG', 'from': {'first_name':'Test'}}})
            first = incoming()
            self.assertEqual((await self.post('client', first, secret='invalid')).status_code, 403)
            for changed in ({'recipient': {'chat_type': 'chat'}}, {'recipient': {'chat_type':'dialog','user_id':12345}},
                            {'sender': {'user_id':42, 'is_bot': True}}):
                await self.post('client', {**first, 'message': {**first['message'], **changed}})
            await self.post('client', first)
            lid = inbox.hashed_id('max:bot:54321', '42')
            self.assertNotEqual(lid, telegram_id)
            self.assertEqual(set(self.store.read()['leads']), {lid, telegram_id})
            restarted = Store(self.store.root)
            inbox.initialize(restarted)
            await self.post('client', first)
            self.assertEqual(restarted.read()['leads'][lid]['message_seq'], 1)
            await customer_replies.answer(restarted, lid)
            await self.post('client', incoming('mid-2', 'Уточнение'))
            await customer_replies.answer(restarted, lid)
            await self.post('client', incoming(user=84))
            await customer_replies.answer(restarted, inbox.hashed_id('max:bot:54321', '84'))
            sessions = [r.headers['X-Hermes-Session-Id'] for r in self.calls if r.url.host == 'hermes-client'
                        and r.url.path.endswith('completions')]
            self.assertEqual(sessions[:2], ['customer-' + lid] * 2)
            self.assertNotEqual(sessions[1], sessions[2])
            self.assertEqual([peer for _, peer, _ in self.sent], ['42', '42', '84'])
            rows = inbox.conversations(restarted, self.paseo['Authorization'])
            self.assertEqual({r['channel'] for r in rows}, {'telegram', 'max'})
            row = next(r for r in rows if r['id'] == lid)
            self.assertTrue(row['writable'] and row['unread'])
            inbox.dialog_window(restarted, self.paseo['Authorization'], lid, {'person':'owner','device':self.device,
                                'operation':'enter','window':'1'*32})
            self.outcome = 'malformed'
            reply = {'dialog': lid, 'text':'Добрый день!', 'revision':row['revision'], 'department':'sales','window':'1'*32}
            response = await self.api.post('/paseo/api/reply', headers=self.paseo, json=reply)
            self.assertEqual(response.json(), {'status':'unknown'})
            count = len(self.sent)
            self.assertEqual((await self.api.post('/paseo/api/reply', headers=self.paseo, json=reply)).json(), response.json())
            self.assertEqual(len(self.sent), count)
            self.outcome = 'sent'
            reply['revision'] = restarted.read()['leads'][lid]['inbox_revision']
            self.assertEqual((await self.api.post('/paseo/api/reply', headers=self.paseo, json=reply)).json(), {'status':'sent'})
            self.assertEqual(self.sent[-1][:2], (54321, '42'))
            batch_id, active, rows = correspondence.next_batch(restarted)
            self.assertEqual(batch_id, lid)
            item = correspondence.item(lid, active, rows[-1])
            self.assertTrue(item['document_id'].startswith('workspace-max-'))
            self.assertEqual(item['metadata']['max_message_id'], 'mid-out')
            await self.save('client', token='new-test', enabled=True)
            self.assertFalse(inbox.detail(restarted, self.paseo['Authorization'], lid)['writable'])
            self.assertTrue(inbox.detail(restarted, self.paseo['Authorization'], telegram_id)['writable'])

    async def test_staff_allowlist_source_and_sessions_are_independent(self):
        with self.network():
            await self.enable_bots()
            cfg = self.store.read()['max_bots']['staff']
            await self.post('staff', incoming(user=8, bot=12345))
            await self.post('staff', incoming(bot=12345), secret=self.store.read()['max_bots']['client']['secret'])
            self.assertFalse(self.store.read().get('staff_messages'))
            for _ in range(2):
                await self.post('staff', incoming(bot=12345))
            self.assertTrue(await staff_messages.staff_one(Store(self.store.root), app.ask_assistant))
            self.assertFalse(await staff_messages.staff_one(self.store, app.ask_assistant))
            request = next(r for r in self.calls if r.url.host == 'hermes')
            self.assertTrue(request.headers['X-Hermes-Session-Id'].startswith('max-staff-'))
            self.assertEqual(self.sent, [(12345, '42', 'Ответ помощника')])
            await self.post('staff', incoming('mid-2', bot=12345))
            await self.save('staff', allowed_users=['11'])
            self.assertFalse(await staff_messages.staff_one(self.store, app.ask_assistant))
            await self.post('staff', incoming('mid-3', bot=12345), cfg)
            self.assertFalse(self.store.read()['staff_messages'])
            self.assertFalse(self.store.read()['leads'])

    async def test_subscriptions_restored_after_downtime_and_max_reminders_sent_once(self):
        with self.network():
            await self.enable_bots()
            client = self.store.read()['max_bots']['client']
            self.subscriptions[54321].clear()
            await max_bots.check_subscriptions(Store(self.store.root))
            self.assertEqual(self.subscriptions[54321][client['url']]['secret'], client['secret'])
            self.subscriptions[54321] = {'other': {'url': 'https://other.test/'}}
            await max_bots.check_subscriptions(self.store)
            self.assertTrue(self.store.read()['max_webhook_issues']['client'])
            self.assertEqual(len(self.subscriptions[54321]), 1)
            await self.post('client', incoming())
            with patch.object(app, 'agenda', return_value={'events': [], 'tasks': [], 'deals': []}):
                await app.reminders()
                await app.reminders()
            self.assertEqual([msg[:2] for msg in self.sent], [(12345, '42')])

    async def test_drawing_resolves_fresh_private_media_only_for_its_sender(self):
        mid = 'mid.1234'
        event = incoming(mid, text='')
        url = 'https://fd.oneme.ru/doc?fixture=signed'
        event['message']['body']['attachments'] = [{'type': 'file', 'filename': 'plan.dwg', 'size': 7,
                                                      'payload': {'url': url, 'token': 'media-test-token'}}]
        with self.network():
            await self.enable_bots()
            await self.post('client', event)
        lead, = self.store.read()['leads'].values()
        self.assertEqual(lead['drawing']['file'], mid)
        self.assertEqual(lead['messages'][0]['incoming_file'], 'plan.dwg')
        self.assertNotIn(url, self.store.path.read_text())
        self.assertNotIn('media-test-token', self.store.path.read_text())
        def file_api(req):
            if req.url.host == 'platform-api2.max.ru':
                self.assertEqual(req.url.path, '/messages/' + mid)
                self.assertEqual(req.headers['authorization'], 'client-test')
                return httpx.Response(200, json=event['message'])
            self.assertEqual(str(req.url), url)
            self.assertNotIn('authorization', req.headers)
            return httpx.Response(200, content=b'AC1024!')
        async with self.http(transport=httpx.MockTransport(file_api)) as http:
            self.assertEqual(await max_api.read_drawing(http, 'client-test', mid, '42', 8), b'AC1024!')
            with self.assertRaises(ValueError):
                await max_api.read_drawing(http, 'client-test', mid, '84', 8)
            with self.assertRaises(ValueError):
                await max_api.read_drawing(http, 'client-test', mid, '42', 5)

    async def test_max_upload_is_confirmed_before_sending_and_timeout_never_replayed(self):
        calls = []
        def fake(req):
            calls.append(req)
            if req.url.path == '/uploads':
                return httpx.Response(200, json={'url':'https://fu.oneme.ru/upload?sig=private'})
            if req.url.host == 'fu.oneme.ru':
                self.assertNotIn('authorization', req.headers)
                self.assertIn(b'sample-pdf', req.content)
                return httpx.Response(200, json={'token':'uploaded-file'})
            self.assertEqual(json.loads(req.content)['attachments'], [{'type':'file','payload':{'token':'uploaded-file'}}])
            if len(calls) == 3:
                return httpx.Response(400, json={'code':'attachment.not.ready'})
            return httpx.Response(200, json={'message':{'body':{'mid':'sent-mid'}}})
        async with self.http(transport=httpx.MockTransport(fake)) as http:
            with patch('workspace.max_api.asyncio.sleep', new_callable=AsyncMock):
                result = await max_api.send(http, 'client-test', '42', 'Счёт', ('x.pdf', b'sample-pdf', 'application/pdf'))
            self.assertEqual(result, ('sent', 'sent-mid'))
        self.assertEqual(len(calls), 4)
        with self.network():
            await self.enable_bots()
            self.outcome = 'unknown'
            await self.post('client', incoming(text='Позовите менеджера'))
            lid = inbox.hashed_id('max:bot:54321', '42')
            await customer_replies.answer(self.store, lid)
            await self.post('client', incoming(text='Позовите менеджера'))
            await customer_replies.answer(self.store, lid)
            self.assertEqual(len(self.sent), 1)
            self.assertEqual(self.store.read()['leads'][lid]['reply']['reason'], 'max_timeout')
