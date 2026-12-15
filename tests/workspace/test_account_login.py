import asyncio
import base64
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

os.environ.setdefault('WORKSPACE_DATA', tempfile.mkdtemp(prefix='account-owner-tests-'))
from workspace import account_channels, account_connector, account_login, app
from workspace.account_transports import profile_dir, registration, save_registration
from workspace.state import Store


class OwnerLoginTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(root / 'crm')
        self.store.initialize()
        self.enterContext(patch.object(app, 'store', self.store))
        accounts = root / 'accounts'
        accounts.mkdir()
        self.bridge = account_connector.Connector(accounts)
        self.addCleanup(self.bridge.journal.db.close)
        self.addAsyncCleanup(self.bridge.logins.close)
        private = account_connector.application(accounts)
        private.state.bridge = self.bridge
        self.enterContext(patch.object(account_channels, 'connection', lambda: httpx.AsyncClient(
            transport=httpx.ASGITransport(app=private), base_url='http://connector')))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app.app), base_url='https://owner.test'))
        self.owner = {'Remote-User': app.OWNER, 'X-Workspace-Proxy': self.store.read()['board_key'], 'Origin': app.PUBLIC}
        self.path = '/board/api/work-accounts'
        self.form = {'revision': 'none', 'chats': ['7000000000000000023'], 'phone': '+15555550199',
                     'api_id': '13579', 'api_hash': 'e'*32}

    async def command(self, platform, action, data, expected=200):
        if platform == 'max' and action != 'guest-replies' and expected == 200:
            return await self.bridge.logins.command(platform, action, data)
        r = await self.client.post(f'{self.path}/{platform}/{action}', headers=self.owner, json=data)
        self.assertEqual(r.status_code, expected, r.text)
        self.assertEqual(r.headers.get('Cache-Control'), 'no-store')
        return r.json()

    async def phase(self, platform, name):
        async with asyncio.timeout(4):
            while True:
                status = (await self.client.get(self.path, headers=self.owner)).json()[platform]
                if status['attempt'] and status['attempt']['phase'] == name:
                    return status
                await asyncio.sleep(.005)

    async def test_owner_origin_and_no_active_login_on_read(self):
        for headers in ({}, {'Remote-User': app.OWNER}, {'Authorization': 'Bearer '+self.store.read()['client_hermes_key']}):
            self.assertEqual((await self.client.get(self.path, headers=headers)).status_code, 401)
        for origin in ('https://untrusted.test', ''):
            response = await self.client.post(self.path+'/telegram/start', json=self.form,
                                              headers={**self.owner, 'Origin': origin})
            self.assertEqual(response.status_code, 403)
        self.assertFalse(self.bridge.logins.attempts)
        status = (await self.client.get(self.path, headers=self.owner)).json()
        self.assertEqual(set(status), {'telegram', 'max'})
        await self.command('max', 'start', {'revision': 'none', 'chats': []}, 409)
        self.assertEqual(status['telegram'], {'attempt':None, 'configured':False, 'online':False, 'chats':[],
                                              'revision':'none', 'guest_replies':False, 'guest_revision':0})
        for extra in ({'phone':'invalid'}, {'api_hash':'secret'}, {'chats':['9223372036854775808']}, {'token':'unused'}):
            r = await self.command('telegram', 'start', {**self.form, **extra}, 400)
            self.assertNotIn(self.form['phone'], json.dumps(r))
        self.assertFalse(self.bridge.logins.attempts)

    async def test_local_max_owner_handover_dedup_delivery_and_revocation(self):
        from workspace import max_local, max_station, paseo_access as access
        from workspace.messenger import MaxSendBlocked
        code = 'max_account'
        cfg = {'account':'201','chats':[],'binding':'a'*48}
        save_registration(self.bridge.root, code, cfg)
        body = {'name':'User','text':'one','outgoing':False,'media':[]}
        journal = self.bridge.journal
        journal.record(code, '201',cfg['binding'],'22','12','45',body)
        event = journal.events()[0]
        account_channels.ingest(self.store, {'profiles':self.bridge.profiles(),'events':[event], 'journal':journal.id})
        journal.acknowledge(journal.id, event['seq'])
        headers = {'Authorization':'Bearer '+'b'*64}
        other = {'Authorization':'Bearer '+'c'*64}
        with self.store.transaction() as s:
            for h in (headers, other):
                access.register_owner(s, access.digest(h['Authorization'][7:]), 'Test', 'integrator')
        api = '/paseo/api/local-max/'
        self.assertEqual((await self.client.get(api+'status',headers=self.owner)).status_code,401)
        info = (await self.client.get(api+'status',headers=headers)).json()
        self.assertFalse(info['here'])
        registration = account_login.version(cfg)
        self.assertEqual(info['previous'],registration)
        await self.command('max','guest-replies',{'enabled':True,'revision':registration,'guest_revision':0})
        local = {**cfg,'binding':'d'*48}
        activate = {**local,'revision':'none','previous':registration}
        bad = await self.client.post(api+'activate',json={**activate,'previous':'stale'},headers=headers)
        self.assertEqual(bad.status_code,409)
        self.assertFalse((self.bridge.root/'max-on-station').exists())
        active = (await self.client.post(api+'activate',json=activate,headers=headers)).raise_for_status().json()
        self.assertTrue(active['here'] and active['guest'])
        self.assertTrue((self.bridge.root/'max-on-station').exists())
        self.assertEqual(active['routes'][0]['route'],event['route'])
        self.assertEqual((await self.client.post(api+'activate',json=activate,headers=other)).status_code,409)
        pc = self.bridge.root/'pc'
        pc.mkdir()
        bridge = account_connector.Connector(pc,(code,))
        self.addCleanup(bridge.journal.db.close)
        save_registration(pc,code,local)
        bridge.live[code] = SimpleNamespace(online=True,binding=local['binding'],account='201',permitted=lambda c:True)
        max_local.seed(bridge,local,active['routes'])
        bridge.route(event['route'],code,local['binding'])
        bridge.journal.record(code,'201',local['binding'],'22','12','46',{**body,'text':'two'})
        packet = await max_local.command(bridge,None,'packet',local)
        packet['revision'] = active['revision']
        async def sync():
            return (await self.client.post(api+'sync',json=packet,headers=headers)).raise_for_status().json()
        self.assertEqual((await self.client.post(api+'sync',json=packet,headers=other)).status_code,409)
        for _ in range(2):
            self.assertEqual((await sync())['ack'],packet['events'][0]['seq'])
        s = self.store.read()
        self.assertEqual(len(s['leads']),1)
        lead = next(iter(s['leads'].values()))
        self.assertEqual([m['text'] for m in lead['messages']], ['one','two'])
        self.assertTrue(lead['account_auto'])
        adapter = account_channels.AccountChannel(code)
        current = adapter.config(s,'client')
        self.assertTrue(adapter.writable(lead,current))
        token = current['token']
        send = asyncio.create_task(adapter.send(None,token,event['route'],'test',operation='auto:2',incoming='46'))
        await asyncio.sleep(0)
        task = (await sync())['task']
        self.assertEqual(task['kind'],'reply')
        self.assertIsNone((await sync())['task'])
        transfer = {'X-Max-Transfer':task['id'],'X-Max-Revision':active['revision'],
                    'X-Max-Status':'403','X-Max-Offset':'0','X-Max-Final':'1'}
        self.assertEqual((await self.client.post(api+'result',headers={**other,**transfer})).status_code,409)
        self.assertEqual((await self.client.post(api+'result',headers={**headers,**transfer})).status_code,200)
        with self.assertRaises(MaxSendBlocked):
            await send
        media = asyncio.create_task(adapter.read_attachment(None,token,event['route'],{'reference':{'mid':'46','index':1}},20))
        await asyncio.sleep(0)
        task = (await sync())['task']
        self.assertEqual(task['kind'],'attachment')
        transfer.update({'X-Max-Transfer':task['id'],'X-Max-Status':'200','X-Max-Final':'0'})
        (await self.client.post(api+'result',headers={**headers,**transfer},content=b'part')).raise_for_status()
        transfer.update({'X-Max-Offset':'4','X-Max-Final':'1'})
        (await self.client.post(api+'result',headers={**headers,**transfer},content=b'two')).raise_for_status()
        self.assertEqual(await media,b'parttwo')
        s['max_station']['seen'] = 1
        self.assertFalse(max_station.profile(s)['enabled'])
        with self.store.transaction() as s:
            access.registry(s)['devices'][access.digest('b'*64)]['revoked']=True
        self.assertFalse(max_station.profile(s)['enabled'])
        self.assertEqual((await self.client.post(api+'sync',json=packet,headers=headers)).status_code,401)

    async def test_owner_guest_setting_is_versioned_per_registration(self):
        cfg = {'binding':'a'*48, 'account':'123', 'chats':[]}
        save_registration(self.bridge.root, 'max_account', cfg)
        data = {'revision':account_login.version(cfg), 'guest_revision':0, 'enabled':True}
        url = self.path + '/max/guest-replies'
        self.assertEqual((await self.client.post(url, json=data)).status_code, 401)
        self.assertEqual((await self.client.post(url, headers={**self.owner, 'Origin':'https://else.test'}, json=data)).status_code, 403)
        await self.command('max', 'guest-replies', data, 409)  # The connector snapshot is not in the CRM yet.
        with self.store.transaction() as s:
            s['work_accounts'] = self.bridge.profiles()
        await self.command('max', 'guest-replies', {**data, 'enabled':'true'}, 400)
        row = await self.command('max', 'guest-replies', data)
        self.assertTrue(row['guest_replies'])
        self.assertEqual(row['guest_revision'], 1)
        self.assertNotIn(cfg['binding'], json.dumps(row))
        await self.command('max', 'guest-replies', {**data, 'enabled':False}, 409)
        self.assertEqual(row, await self.command('max', 'guest-replies', {**data, 'guest_revision':1}))
        rows = (await self.client.get(self.path, headers=self.owner)).json()
        self.assertEqual(rows['max'], row)
        self.assertFalse(rows['telegram']['guest_replies'])
        save_registration(self.bridge.root, 'max_account', {**cfg, 'binding':'b'*48})
        await self.command('max', 'guest-replies', {**data, 'guest_revision':1}, 409)
        replacement = (await self.client.get(self.path, headers=self.owner)).json()['max']
        self.assertFalse(replacement['guest_replies'])
        self.assertEqual(replacement['guest_revision'], 0)

    async def test_two_step_login_revisions_and_replacement(self):
        async def auth(tmp, platform, cfg, phone, a):
            self.assertEqual(cfg['api_hash'], self.form['api_hash'])
            self.assertEqual(await a.prompt('code'), '48517')
            self.assertEqual(await a.prompt('password'), 'fixture-2fa')
            (tmp/'telegram.session').write_text('fixture-session')
            return '4321'
        self.enterContext(patch.object(account_login,'authenticate',auth))
        created = await self.command('telegram','start',self.form)
        ticket = {'attempt':created['attempt']['id']}
        await self.phase('telegram','code')
        await self.command('telegram','start',self.form,409)
        await self.command('max','code',{**ticket,'value':'48517'},409)
        await self.command('telegram','password',{**ticket,'value':'fixture-2fa'},409)
        await self.command('telegram','code',{**ticket,'value':'48517'})
        await self.phase('telegram','password')
        await self.command('telegram','code',{**ticket,'value':'48517'},409)
        await self.command('telegram','password',{**ticket,'value':'fixture-2fa'})
        saved = await self.phase('telegram','connected')
        self.assertEqual(saved['chats'], self.form['chats'])
        cfg = registration(self.bridge.root,'telegram_account')
        self.assertTrue((profile_dir(self.bridge.root,'telegram_account',cfg['binding'])/'telegram.session').is_file())
        self.assertNotIn('phone',cfg)
        for secret in (self.form['phone'], self.form['api_hash'], cfg['binding'], 'fixture-2fa','48517'):
            self.assertNotIn(secret,json.dumps(saved))
        await self.command('telegram','disconnect',{'revision':'none'},409)
        new = {**self.form,'revision':saved['revision'],'api_id':'','api_hash':''}
        second = await self.command('telegram','start',new)
        await self.phase('telegram','code')
        await self.command('telegram','code',{**ticket,'value':'48517'},409)
        await self.command('telegram','cancel',{'attempt':second['attempt']['id']})
        self.assertEqual(registration(self.bridge.root,'telegram_account'),cfg)
        await self.command('telegram','disconnect',{'revision':saved['revision']})
        self.assertFalse(profile_dir(self.bridge.root,'telegram_account',cfg['binding']).exists())
        self.assertFalse(registration(self.bridge.root,'telegram_account'))

    async def test_failure_timeout_and_shutdown_leave_active_registration(self):
        old = {'binding':'b'*48,'account':'123','chats':[],'connected_ms':5}
        save_registration(self.bridge.root, 'max_account', old)
        directory = profile_dir(self.bridge.root,'max_account',old['binding'])
        directory.mkdir()
        staged = []
        async def pending(tmp, platform, cfg, phone, a):
            staged.append(tmp)
            (tmp/'secret').write_text('unfinished')
            await a.prompt('password')
            raise RuntimeError('private upstream text')
        self.enterContext(patch.object(account_login,'authenticate',pending))
        form = {'chats':[], 'revision':account_login.version(old)}
        first = await self.command('max','start',form)
        await self.phase('max','password')
        await self.command('max','password',{'attempt':first['attempt']['id'],'value':'fixture'})
        failure = await self.phase('max','failed')
        self.assertEqual(failure['attempt']['issue'],'login_failed')
        with patch.object(account_login,'TTL',.04):
            await self.command('max','start',form)
            await self.phase('max','expired')
        await self.command('max','start',form)
        await self.phase('max','password')
        await self.bridge.logins.close()
        self.assertEqual(registration(self.bridge.root,'max_account'),old)
        self.assertTrue(directory.is_dir())
        self.assertTrue(all(not p.exists() for p in staged))

    async def test_only_selected_worker_is_replaced_after_inflight_send(self):
        async def watch(code):
            await asyncio.Event().wait()
        self.enterContext(patch.object(self.bridge, 'serve_account', watch))
        for code in account_connector.CHANNELS:
            self.bridge.start_worker(code)
        async def stop_workers():
            workers = list(self.bridge.workers.values())
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
        self.addAsyncCleanup(stop_workers)
        old = {'binding':'d'*48, 'account':'321', 'chats':[]}
        save_registration(self.bridge.root, 'max_account', old)
        retired = profile_dir(self.bridge.root,'max_account',old['binding'])
        retired.mkdir()
        new = {**old, 'binding':'e'*48}
        other = self.bridge.workers['telegram_account']
        previous = self.bridge.workers['max_account']
        with tempfile.TemporaryDirectory() as prepared:
            async with self.bridge.locks['max_account']:
                change = asyncio.create_task(self.bridge.change_registration(
                    'max_account',account_login.version(old),new,Path(prepared)))
                await asyncio.sleep(0)
                self.assertEqual(registration(self.bridge.root,'max_account'),old)
            await change
            with self.assertRaises(FileExistsError):
                await self.bridge.change_registration('max_account',account_login.version(new),new,Path(prepared))
        self.assertTrue(previous.cancelled())
        self.assertFalse(retired.exists())
        self.assertTrue(profile_dir(self.bridge.root,'max_account',new['binding']).is_dir())
        self.assertEqual(registration(self.bridge.root,'max_account'),new)
        self.assertIs(self.bridge.workers['telegram_account'],other)
        self.assertFalse(other.done())

    def test_retired_session_cleanup_preserves_unknown_registration(self):
        root = self.bridge.root
        folder = profile_dir(root, 'max_account', 'a'*48)
        folder.mkdir()
        for manifest in ('{', '{}', '[]', '{"binding":"unrecognized"}'):
            (root/'max_account.json').write_text(manifest)
            self.bridge.remove_retired('max_account')
            self.assertTrue(folder.is_dir())

    @unittest.skipUnless(importlib.util.find_spec('max_mcp_server'),'work-accounts interpreter')
    async def test_max_sdk_qr_rotation_password_and_manual_disconnect(self):
        shared = asyncio.Event()
        async def login(settings, qr, passwords, *, timeout):
            await qr.show_qr('fixture-qr-one')
            await shared.wait()
            await qr.show_qr('fixture-qr-two')
            await rotated.wait()
            self.assertEqual(await passwords.get_password('private hint'), 'fixture')
            settings.state_path.mkdir()
            (settings.state_path/'session').write_text('fixture')
            return SimpleNamespace(id=201)
        rotated = asyncio.Event()
        self.enterContext(patch('max_mcp_server.adapter.pymax_adapter.login_qr',login))
        other = {'account':'333','chats':[],'binding':'c'*48,'api_id':1,'api_hash':'d'*32}
        save_registration(self.bridge.root, 'telegram_account', other)
        attempt = await self.command('max','start',{'revision':'none','chats':[]})
        ticket = {'attempt':attempt['attempt']['id']}
        public = await self.phase('max','qr')
        self.assertNotIn('qr',public)
        first = (await self.command('max','challenge',ticket))['qr']
        self.assertTrue(base64.b64decode(first).startswith(b'\x89PNG'))
        shared.set()
        async with asyncio.timeout(3):
            while (await self.command('max','challenge',ticket))['qr']==first:
                await asyncio.sleep(.005)
        rotated.set()
        await self.phase('max','password')
        self.assertIsNone((await self.command('max','challenge',ticket))['qr'])
        await self.command('max','password',{**ticket,'value':'fixture'})
        saved = await self.phase('max','connected')
        await self.command('max','disconnect',{'revision':saved['revision']})
        self.assertEqual(registration(self.bridge.root,'telegram_account'),other)

    @unittest.skipUnless(importlib.util.find_spec('telethon'),'work-accounts interpreter')
    async def test_real_telegram_sdk_follows_home_data_center_during_login(self):
        from telethon import TelegramClient, errors, types
        migrated = []

        class FixtureClient(TelegramClient):
            async def connect(client):
                def send(request, ordered=False):
                    result = asyncio.get_running_loop().create_future()
                    if not migrated:
                        result.set_exception(errors.PhoneMigrateError(request, capture=4))
                    else:
                        result.set_result(types.auth.SentCode(types.auth.SentCodeTypeApp(5), 'fixture-hash'))
                    return result
                client._sender.send = send

            async def _switch_dc(client, new_dc):
                migrated.append(new_dc)

            async def is_user_authorized(client):
                return False

            async def sign_in(client, **params):
                self.assertEqual(params['phone_code_hash'], 'fixture-hash')

            async def get_me(client):
                return SimpleNamespace(id=201, bot=False)

            async def disconnect(client):
                client.session.close()

        self.enterContext(patch('telethon.TelegramClient', FixtureClient))
        started = await self.command('telegram','start',self.form)
        await self.phase('telegram','code')
        await self.command('telegram','code',{'attempt':started['attempt']['id'],'value':'12345'})
        await self.phase('telegram','connected')
        self.assertEqual(migrated,[4])

    @unittest.skipUnless(importlib.util.find_spec('telethon'),'work-accounts interpreter')
    async def test_telegram_sdk_code_and_password_retries(self):
        from telethon import errors
        client = MagicMock()
        for name in ('connect','disconnect','is_user_authorized','send_code_request','get_me','sign_in'):
            setattr(client,name,AsyncMock())
        client.is_user_authorized.return_value = False
        client.get_me.return_value = SimpleNamespace(id=201,bot=False)
        client.send_code_request.return_value = SimpleNamespace(phone_code_hash='only-in-the-connector')
        client.sign_in.side_effect = [errors.PhoneCodeInvalidError(None),errors.SessionPasswordNeededError(None),
                                      errors.PasswordHashInvalidError(None),None]
        self.enterContext(patch('telethon.TelegramClient',return_value=client))
        started = await self.command('telegram','start',self.form)
        ticket = {'attempt':started['attempt']['id']}
        for phase,value,issue in [('code','999',''),('code','4841','invalid_code'),
                                  ('password','wrong',''),('password','correct','invalid_password')]:
            state = await self.phase('telegram',phase)
            self.assertEqual(state['attempt']['issue'],issue)
            await self.command('telegram',phase,{**ticket,'value':value})
        await self.phase('telegram','connected')
        self.assertEqual(client.sign_in.await_args_list[1].kwargs['phone_code_hash'],'only-in-the-connector')
        client.disconnect.assert_awaited_once()
