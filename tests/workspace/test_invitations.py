import asyncio
import json
import os
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

import httpx

os.environ.setdefault('WORKSPACE_DATA', tempfile.mkdtemp(prefix='invitation-tests-'))
from workspace import app, audio_share, call_followup as flow, dialog_attachments, followup_routes, max_bots
from workspace import paseo_access as access, sms_providers as sms, sms_settings, telegram_bots
from workspace.messengers import MAX, TELEGRAM
from workspace.state import Store


PHONE = '70000000001'
CARD = 'synthetic-buyer'


class InvitationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store = Store(Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.store.initialize()
        self.enterContext(patch.object(app, 'store', self.store))
        self.http = httpx.AsyncClient
        self.api = await self.enterAsyncContext(self.http(transport=httpx.ASGITransport(app=app.app), base_url=app.PUBLIC))
        self.reg = 'a'*64
        self.station = {'Authorization': 'Bearer '+self.reg}
        self.board = {'Remote-User': app.OWNER, 'X-Workspace-Proxy': self.store.read()['board_key'], 'Origin': app.PUBLIC}
        self.internal = {'Authorization': 'Bearer '+self.store.read()['board_key']}
        self.sent, self.sms_calls = [], []
        self.outcome, self.delivery = 'ok', 'sent'
        self.sms_entered, self.release_sms = asyncio.Event(), asyncio.Event()
        self.audio = str(uuid.uuid4())
        with self.store.transaction() as s:
            device = access.register_owner(s, access.digest(self.reg), 'Station', 'integrator')
            s['client_telegram'].update(enabled=True, token='12345:'+'t'*30, username='old_test_bot')
            s['max_bots']['client'] = dict(bot_id='54321', username='Old display name', enabled=True, token='max-key', secret='hook')
            s['max_bots']['staff'] = dict(bot_id='12345', enabled=True, token='staff-key', secret='other', allowed_users=[])
            audio_share.bucket(s)['jobs'][self.audio] = dict(id=self.audio, person='owner', device=device['id'],
                agent=self.audio, state='chat', expires=time.time()+3600)
        self.enterContext(patch.object(followup_routes.directory, 'for_state',
                               AsyncMock(return_value={CARD: {'id': CARD, 'name': 'Покупатель'}})))
        self.enterContext(patch.object(sms, 'client', self.fake_client))
        for adapter in (TELEGRAM, MAX):
            self.enterContext(patch.object(adapter, 'client', self.fake_client))
            self.enterContext(patch.object(adapter, 'send', self.messenger))

    def fake_client(self, *args, **kwargs):
        return self.http(transport=httpx.MockTransport(self.vendor))

    async def vendor(self, request):
        self.assertFalse(request.url.query)
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        path = request.url.path
        if path == '/me':
            return httpx.Response(200, json={'user_id':54321, 'is_bot':True, 'username':'id123_bot'})
        if path.endswith('/getMe'):
            return httpx.Response(200, json={'ok':True,'result':{'id':12345,'is_bot':True,'username':'test_tg_bot'}})
        if path.startswith('/v2/'):
            self.assertTrue(request.headers['authorization'].startswith('Basic '))
        if path in ('/v2/balance', '/my/balance'):
            return httpx.Response(200, json={'success':True, 'status':'OK', 'status_code':100})
        phone, message = (form['to'], form['msg']) if path == '/sms/send' else (form['number'], form['text'])
        self.sms_calls.append((phone, message, path))
        self.sms_entered.set()
        if self.outcome == 'hold':
            await self.release_sms.wait()
        if self.outcome == 'timeout':
            raise httpx.ReadTimeout('private upstream details')
        if self.outcome == 'rejected':
            return httpx.Response(200, json={'status':'ERROR','sms':[], 'success':False, 'description':'private upstream details'})
        if path == '/sms/send':
            return httpx.Response(200, json={'status':'OK','status_code':100,'sms':{phone:{'status':'OK','status_code':100,'sms_id':'42-1'}}})
        self.assertEqual(form['sign'], 'TEST')
        return httpx.Response(200, json={'success':True,'data':{'id':42, 'status':0, 'number':phone}})

    async def messenger(self, _, token, peer, text, file=None, active=None):
        self.assertTrue(active())
        self.sent.append((token, peer, text, file))
        return self.delivery, 'msg-1'

    async def settings(self, provider='sms_ru', *, revision=0, fields=None):
        fields = fields if fields is not None else ({'api_id':'secret-fixture'} if provider == 'sms_ru'
                                                  else {'email':'qa@example.test','api_key':'secret-aero','sign':'TEST'})
        return await self.api.post('/board/api/sms',headers=self.board,json={
            'provider':provider,'revision':revision,'action':'save','fields':fields,'active':True})

    async def review(self, kind, subject, **extra):
        result = await self.api.post('/paseo/api/invitations/open',headers=self.station,
                                     json={'kind':kind,'subject':subject,**extra})
        self.assertEqual(result.status_code, 200, result.text)
        return {'Authorization':'Review '+result.json()['token']}

    async def submit(self, grant, channel, revision=0, text=''):
        return await self.api.post('/paseo/materials/send', headers=grant,
            json={'revision':revision, 'phone':'+'+PHONE, 'channel':channel, 'message':text})

    @property
    def payload(self):
        return parse_qs(urlsplit(self.sms_calls[-1][1].split()[-1]).query)['start'][0]

    def start(self, adapter, payload, peer=88, update=1):
        if adapter == MAX:
            max_bots.capture(self.store,'client','54321','hook',{'update_type':'bot_started','timestamp':update,
                'chat_id':peer*100,'user':{'user_id':peer, 'is_bot':False},'payload':payload})
        else:
            telegram_bots.capture(self.store, TELEGRAM.config(self.store.read(), 'client'),
                {'update_id':update,'message':{'chat':{'id':peer,'type':'private'},'from':{'id':peer,'is_bot':False},
                                               'message_id':update,'text':'/start '+payload}})

    async def test_admin_contract_redaction_and_concurrency(self):
        self.assertEqual((await self.api.get('/board/api/sms')).status_code,401)
        data={'provider':'sms_ru','revision':0,'action':'clear'}
        self.assertEqual((await self.api.post('/board/api/sms',headers={**self.board,'Origin':'https://other.test'},json=data)).status_code,403)
        first=await self.settings()
        self.assertEqual(first.json()['active'],'sms_ru')
        self.assertNotIn('secret-fixture', first.text)
        self.assertEqual((await self.settings('sms_aero')).status_code,409)
        second=await self.settings('sms_aero', revision=1)
        self.assertEqual(second.json()['active'],'sms_aero')
        self.assertNotIn('secret-aero',second.text)
        self.assertEqual((await self.settings(revision=2,fields={'api_id':'','sender':'TEST'})).status_code,200)
        self.assertEqual(self.store.read()['sms']['accounts']['sms_ru']['api_id'],'secret-fixture')
        self.assertEqual((await self.settings(revision=3,fields={'url':'https://unknown.test'})).status_code,400)
        result=await self.api.post('/board/api/sms',headers=self.board,json={**data,'revision':3})
        self.assertEqual(result.json()['active'],'')
        self.assertIn('sms_aero',self.store.read()['sms']['accounts'])
        self.assertFalse(self.sms_calls)

    async def test_audio_files_to_telegram_once_across_restart(self):
        await self.settings()
        grant=await self.review('audio',self.audio,draft='Обещанные материалы')
        for revision,name in [(1,'one.pdf'),(2,'two.pdf')]:
            payload=('%PDF-'+name).encode()
            result=await self.api.post('/paseo/materials/file',headers={**grant,'X-Review-Revision':str(revision),'X-Filename':name},content=payload)
            self.assertEqual(result.status_code,200,result.text)
        self.assertEqual((await self.submit(grant,'telegram',2,'Проверено')).status_code,409)
        self.outcome='hold'
        first=asyncio.create_task(self.submit(grant,'telegram',3,'Проверено'))
        await self.sms_entered.wait()
        retry=await self.submit(grant,'telegram',3,'Проверено')
        self.assertEqual(retry.json()['state'],'sms_sending')
        self.assertNotIn(self.payload,json.dumps(self.store.read()))
        self.start(MAX,self.payload)
        self.assertFalse(self.store.read()['leads'])
        self.start(TELEGRAM,self.payload)
        self.start(TELEGRAM,self.payload,peer=89,update=2)
        self.release_sms.set()
        self.assertEqual((await first).json()['state'],'queued')
        self.assertEqual(len(self.sms_calls),1)
        self.assertEqual(self.sms_calls[0][0],PHONE)
        self.assertIn('https://t.me/test_tg_bot?start=',self.sms_calls[0][1])
        self.assertTrue(await flow.deliver_one(self.store))
        reopened=Store(self.store.root)
        flow.recover(reopened)
        while await flow.deliver_one(reopened):
            pass
        self.assertEqual([(p,t,f and f[0]) for _,p,t,f in self.sent],
                         [('88','Проверено',None),('88','','one.pdf'),('88','','two.pdf')])
        self.assertEqual(flow.rows(reopened.read())[self.audio]['state'],'sent')
        lead=next(iter(reopened.read()['leads'].values()))
        self.assertEqual(lead['paseo_assignee'],'owner')
        self.assertNotIn('pending_auto',lead)
        self.assertNotIn(self.payload,json.dumps(lead,ensure_ascii=False))
        attachments=[dialog_attachments.available(reopened.read(),m['attachment']['id'],False)
                     for m in lead['messages'] if m.get('attachment')]
        self.assertEqual([a['name'] for a in attachments],['one.pdf','two.pdf'])
        for item in attachments:
            self.assertEqual(await dialog_attachments.original(reopened,item),('%PDF-'+item['name']).encode())

    async def test_old_audio_receipt_survives_pruning(self):
        with self.store.transaction() as s:
            audio_share.bucket(s)['jobs'][self.audio]['expires']=time.time()-1
        audio_share.prune(self.store)
        self.assertNotIn(self.audio,audio_share.bucket(self.store.read())['jobs'])
        grant=await self.review('audio',self.audio)
        self.assertEqual((await self.api.get('/paseo/materials/review',headers=grant)).json()['kind'],'audio')

    async def test_card_aero_max_binding_and_no_overwrite(self):
        await self.settings('sms_aero')
        grant=await self.review('client',CARD)
        state=(await self.api.get('/paseo/materials/review',headers=grant)).json()
        self.assertEqual(state['customer'],'Покупатель')
        self.assertEqual((await self.submit(grant,'max')).json()['state'],'waiting')
        self.assertIn('https://max.ru/id123_bot?start=',self.sms_calls[0][1])
        self.assertEqual(self.sms_calls[0][2],'/v2/sms/send')
        self.start(MAX,self.payload)
        self.start(MAX,self.payload,update=2)
        self.assertTrue(await flow.deliver_one(self.store))
        self.assertFalse(await flow.deliver_one(self.store))
        lead=next(iter(self.store.read()['leads'].values()))
        self.assertEqual(lead['paseo_client'],CARD)
        self.assertEqual(len(self.sent),1)
        with self.store.transaction() as s:
            s['leads'][lead['id']]['paseo_client']='another-card'
        grant=await self.review('client',CARD,context='another-request')
        await self.submit(grant,'max')
        self.start(MAX,self.payload,update=3)
        self.assertEqual((await self.api.get('/paseo/materials/review',headers=grant)).json()['state'],'link_conflict')
        self.assertEqual(self.store.read()['leads'][lead['id']]['paseo_client'],'another-card')
        self.assertFalse(await flow.deliver_one(self.store))

    async def test_definitive_and_ambiguous_failures(self):
        await self.settings()
        grant=await self.review('chat','proposal-a',phone='8 (000) 000-00-01')
        self.outcome='rejected'
        self.assertEqual((await self.submit(grant,'telegram')).json()['state'],'sms_failed')
        self.start(TELEGRAM,self.payload)
        self.assertFalse(self.store.read()['leads'])
        self.assertEqual((await self.submit(grant,'telegram')).json()['state'],'sms_failed')
        self.assertEqual(len(self.sms_calls),1)
        edit=(await self.api.post('/paseo/materials/edit',headers=grant,json={'revision':1})).json()
        self.outcome='timeout'
        self.assertEqual((await self.submit(grant,'telegram', edit['revision'])).json()['state'],'sms_unknown')
        self.start(TELEGRAM,self.payload,update=2)
        self.delivery='unknown'
        self.assertTrue(await flow.deliver_one(self.store))
        flow.recover(self.store)
        self.assertFalse(await flow.deliver_one(self.store))
        self.assertEqual((await self.api.get('/paseo/materials/review',headers=grant)).json()['state'],'delivery_unknown')

    async def test_max_card_phone_successor_and_reassigned_dialog(self):
        await self.settings('sms_aero')
        self.start(MAX,'',update=1)
        with self.store.transaction() as s:
            lead=next(iter(s['leads'].values()))
            lead['paseo_client']=CARD
            lead['messages'].append({'role':'user','text':'Телефон для связи: +'+PHONE,'shared_contact':True})
            lid=lead['id']
        grant=await self.review('client',CARD)
        state=(await self.api.get('/paseo/materials/review',headers=grant)).json()
        self.assertEqual(state['phone'],PHONE)
        uploaded=await self.api.post('/paseo/materials/file',headers={**grant,'X-Review-Revision':'0','X-Filename':'qa.pdf'},content=b'%PDF-QA')
        self.assertEqual(uploaded.status_code,200)
        waiting=(await self.submit(grant,'max',1,'Материалы')).json()
        self.start(MAX,self.payload,update=2)
        await flow.deliver_one(self.store)
        self.delivery='failed'
        await flow.deliver_one(self.store)
        retry=await self.api.post('/paseo/materials/retry',headers=grant,json={'revision':waiting['revision']})
        self.assertEqual(retry.json()['next_part'],1)
        self.delivery='sent'
        await flow.deliver_one(self.store)
        lead=self.store.read()['leads'][lid]
        self.assertEqual([m['attachment']['name'] for m in lead['messages'] if m.get('attachment')],['qa.pdf'])
        self.assertEqual([t for _,_,t,_ in self.sent if t],['Материалы'])
        sent=(await self.api.get('/paseo/materials/review',headers=grant)).json()
        options={'revision':sent['revision']}
        new=(await self.api.post('/paseo/materials/new',headers=grant,json=options)).json()
        another=(await self.api.post('/paseo/materials/new',headers=grant,json=options)).json()
        new_grant={'Authorization':'Review '+new['ticket']}
        await self.submit(new_grant,'max')
        self.assertEqual((await self.api.get('/paseo/materials/review',headers={'Authorization':'Review '+another['ticket']})).json()['state'],'waiting')
        self.assertEqual((await self.api.get('/paseo/materials/review',headers=grant)).json()['state'],'sent')
        self.start(MAX,self.payload,update=3)
        with self.store.transaction() as s:
            s['leads'][lid]['paseo_client']='other-card'
        count=len(self.sent)
        await flow.deliver_one(self.store)
        self.assertEqual(len(self.sent),count)
        self.assertEqual((await self.api.get('/paseo/materials/review',headers=new_grant)).json()['state'],'link_conflict')

    async def test_interrupted_sms_keeps_redeemable_link_without_resend(self):
        await self.settings()
        grant=await self.review('chat','interrupted-request')
        self.outcome='hold'
        attempt=asyncio.create_task(flow.submit(self.store,grant['Authorization'][7:],
                                   dict(revision=0,phone=PHONE,channel='telegram',message='')))
        await self.sms_entered.wait()
        attempt.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await attempt
        self.assertEqual((await self.submit(grant,'telegram')).json()['state'],'sms_unknown')
        self.assertEqual(len(self.sms_calls),1)
        self.start(TELEGRAM,self.payload)
        self.assertTrue(await flow.deliver_one(self.store))

    async def test_expiry_roles_and_revocation(self):
        await self.settings()
        with self.store.transaction() as s:
            person,_=access.identity(s,'Bearer '+self.reg)
            person['role']='sales'
        denied=await self.api.post('/paseo/api/invitations/open',headers=self.station,json={'kind':'client','subject':CARD})
        self.assertEqual(denied.status_code,404)
        grant=await self.review('chat','request')
        await self.submit(grant,'telegram')
        with self.store.transaction() as s:
            access.registry(s)['devices'][access.digest(self.reg)]['revoked']=True
        self.start(TELEGRAM,self.payload)
        self.assertFalse(self.store.read()['leads'])
        self.assertIn((await self.api.get('/paseo/materials/review',headers=grant)).status_code,(403,404))
        with self.store.transaction() as s:
            access.registry(s)['devices'][access.digest(self.reg)]['revoked']=False
            next(iter(flow.rows(s).values()))['until']=time.time()-1
        self.start(TELEGRAM,self.payload,update=2)
        self.assertFalse(self.store.read()['leads'])
        flow.prune(self.store)
        self.assertFalse(flow.rows(self.store.read()))

    async def test_owner_chatgpt_confirmation_and_browser_session(self):
        await self.settings()
        base='/internal/invitations/owner/'
        body={'phone':'+'+PHONE}
        self.assertEqual((await self.api.post(base+'prepare',json=body)).status_code,401)
        self.assertEqual((await self.api.post(base+'prepare',headers=self.internal,json=body)).json()['status'],'choose_channel')
        prep=(await self.api.post(base+'prepare',headers=self.internal,json={**body,'channel':'telegram'})).json()
        review_url=prep['review_url']
        self.assertFalse(self.sms_calls)
        self.assertEqual((await self.api.get(review_url)).status_code,401)
        with_owner=await self.api.get(review_url,headers=self.board)
        self.assertEqual(with_owner.status_code,303)
        ticket=with_owner.headers['location'].split('#')[1]
        self.assertEqual((await self.api.get('/paseo/materials/review',headers={'Authorization':'Review '+ticket})).json()['phone'],PHONE)
        send={'invitation_id':prep['invitation_id'],'confirm':'нет'}
        self.assertEqual((await self.api.post(base+'send',headers=self.internal,json=send)).status_code,409)
        send['confirm']=prep['confirm_text']
        for _ in range(2):
            self.assertEqual((await self.api.post(base+'send',headers=self.internal,json=send)).json()['status'],'waiting')
        self.assertEqual(len(self.sms_calls),1)
        self.start(TELEGRAM,self.payload)
        self.assertTrue(await flow.deliver_one(self.store))
        self.assertEqual((await self.api.post(base+'send',headers=self.internal,json=send)).json()['status'],'sent')
