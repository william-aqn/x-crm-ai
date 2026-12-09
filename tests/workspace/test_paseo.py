import asyncio
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx

os.environ.setdefault('WORKSPACE_DATA', tempfile.mkdtemp(prefix='workspace-tests-'))
from fastapi import HTTPException
from workspace import telegram_bots
from workspace import app, customer_replies, paseo_access as a, paseo_clients, paseo_files as files, paseo_jobs, telegram_inbox as inbox
from workspace.state import Store
from workspace import customer_contact, dialog_queue
from workspace import correspondence, dialog_attachments as attachments
from urllib.parse import quote


HANDOFF_WITH_CONTACT = {style: notice + '\n\n' + customer_contact.QUESTION
                        for style, notice in customer_replies.HANDOFF_NOTICES.items()}


class OfficeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store = Store(Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.store.initialize()
        self.enterContext(patch.object(app,'store',self.store))
        self.api = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app),
                                                                  base_url=app.ORIGIN))
        self.key = 'a'*64
        self.headers={'authorization':'Bearer '+self.key}
        self.auth=self.headers['authorization']
        self.cfg={'enabled':True,'username':'oldbot','token':'12345:synthetic'}
        with self.store.transaction() as s:
            self.station=a.register_owner(s,a.digest(self.key),'Lab','integrator')['id']
            s['client_telegram']=self.cfg
        inbox.initialize(self.store)
        self.lid=self.receive(1,'hello')
        self.staff='b'*64

    def receive(self,n,text,chat=456):
        return telegram_bots.capture(self.store,self.cfg,{'update_id':n,'message':{
            'chat':{'id':chat,'type':'private'},'text':text, 'from':{'first_name':'Test'}}})

    async def test_site_editor_checks_current_person_and_serves_both_skills(self):
        url = '/paseo/api/site-editor'
        self.assertEqual((await self.api.get(url)).status_code, 401)
        actor = (await self.api.get(url, headers=self.headers)).json()
        self.assertEqual(actor, {'person': 'owner', 'device': self.station, 'configured': False})
        context = (await self.api.get(url + '?skills=true', headers=self.headers)).json()
        self.assertIn('../topclimat58-site/SKILL.md', context['instructions'])
        self.assertIn('../topclimat58-site-code/SKILL.md', context['content_skill'])
        self.assertTrue(context['content_import'])
        with self.store.transaction() as s:
            s['paseo']['people']['owner']['role'] = 'sales'
        self.assertEqual((await self.api.get(url + '?skills=true', headers=self.headers)).status_code, 403)
        with self.store.transaction() as s:
            s['paseo']['devices'][a.digest(self.key)]['revoked'] = True
        self.assertEqual((await self.api.get(url, headers=self.headers)).status_code, 401)

    async def call(self,op,data,auth=None):
        return await self.api.post('/paseo/api/'+op,json=data,headers={'authorization':auth or self.auth})

    async def unread(self, auth=None):
        response = await self.api.get('/paseo/api/unread', headers={'authorization':auth or self.auth})
        self.assertEqual(response.status_code, 200)
        return response.json()['count']

    async def upload_invoice(self, data=b'INVOICE number 762', name='Счёт 762.txt'):
        await self.window(operation='enter')
        req = {'dialog': self.lid, 'window': '1' * 32}
        grant = (await self.call('dialog-attachments/begin', req)).json()
        headers = {'Authorization': 'Upload ' + grant['token'], 'X-Filename': quote(name)}
        response = await self.api.post('/paseo/attachment-upload', content=data, headers=headers)
        self.assertEqual(response.status_code, 204, response.text)
        self.assertEqual(response.headers['access-control-allow-origin'], '*')
        self.assertEqual((await self.api.post('/paseo/attachment-upload', content=b'again', headers=headers)).status_code, 404)
        return {**req, 'attachment': grant['id'], 'text': '', 'department': 'sales',
                'revision': self.store.read()['leads'][self.lid]['inbox_revision']}

    async def test_manual_file_only_sent_once_and_original_survives_history_rotation(self):
        body = await self.upload_invoice()
        before = self.store.read()['leads'][self.lid]
        self.assertEqual(before.get('inbox_mode', 'auto'), 'auto')
        self.assertNotIn('paseo_assignee', before)
        pre = await self.call('attachment-link', body)
        self.assertEqual(pre.status_code, 404)
        foreign = self.receive(2, 'other customer', chat=567)
        await self.window(foreign, operation='enter')
        rejected = await self.call('reply', {**body, 'dialog': foreign, 'revision': self.store.read()['leads'][foreign]['inbox_revision']})
        self.assertEqual(rejected.status_code, 404)
        requests = []
        def telegram(req):
            requests.append(req)
            self.assertTrue(req.url.path.endswith('/sendDocument'))
            for value in (b'INVOICE number 762', 'Счёт 762.txt'.encode(), b'name="chat_id"'):
                self.assertIn(value, req.content)
            return httpx.Response(200, json={'ok': True, 'result': {'message_id': 49}})
        client = httpx.AsyncClient
        with patch.object(httpx, 'AsyncClient', lambda **kw: client(transport=httpx.MockTransport(telegram))):
            for _ in range(2):
                self.assertEqual((await self.call('reply', body)).json(), {'status': 'sent'})
        self.assertEqual(len(requests), 1)
        lead = self.store.read()['leads'][self.lid]
        self.assertEqual(lead['paseo_assignee'], 'owner')
        row = lead['messages'][-1]
        self.assertEqual((row['text'],row['telegram_message_id'],row['attachment']['name']), ('',49,'Счёт 762.txt'))
        self.assertEqual(inbox.detail(self.store,self.auth,self.lid)['preview'], 'Счёт 762.txt')
        path = (await self.call('attachment-link', body)).json()['path']
        self.assertEqual((await self.api.get(path)).content, b'INVOICE number 762')
        with patch.object(files, 'bridge', side_effect=httpx.ConnectError('offline')):
            self.assertTrue(await attachments.archive_one(self.store))
        with self.store.transaction() as s:
            row = attachments.table(s)[body['attachment']]
            self.assertEqual(row['state'], 'pending')
            row['retry_at'] = 0
            doc, sha = attachments.document(row), row['sha256']
            for i in range(32):
                inbox.append_message(self.store, s['leads'][self.lid], 'user', str(i))
        archived = inbox.detail(self.store, self.auth, self.lid, before=5)['messages']
        self.assertEqual(archived[1]['attachment']['id'], body['attachment'])
        with patch.object(files, 'bridge', return_value=httpx.Response(200,json={'id':doc,'sha256':sha})) as transfer:
            await attachments.archive_one(Store(self.store.root))
            self.assertEqual(transfer.await_args.args, ('PUT','attachments/'+doc))
            self.assertEqual(transfer.await_args.kwargs['data'], b'INVOICE number 762')
        self.assertFalse(attachments.path(self.store, body['attachment']).exists())
        with patch.object(files,'bridge',return_value=httpx.Response(200,content=b'INVOICE number 762')):
            self.assertEqual((await self.api.get(path)).content, b'INVOICE number 762')

    async def test_attachment_unknown_receipt_or_rejection_never_publishes_invoice(self):
        body = await self.upload_invoice()
        client = httpx.AsyncClient
        calls = []
        def uncertain(req):
            calls.append(req)
            if len(calls) == 1:
                return httpx.Response(400, json={'ok': False})
            raise httpx.ReadTimeout('synthetic')
        with patch.object(httpx, 'AsyncClient', lambda **kw: client(transport=httpx.MockTransport(uncertain))):
            for outcome in ('failed', 'unknown', 'unknown'):
                self.assertEqual((await self.call('reply', body)).json(), {'status': outcome})
                if outcome == 'failed':
                    body['revision'] = self.store.read()['leads'][self.lid]['inbox_revision']
            body['revision'] = self.store.read()['leads'][self.lid]['inbox_revision']
            self.assertEqual((await self.call('reply', body)).status_code, 409)
        self.assertEqual(len(calls), 2)
        self.assertFalse(await attachments.archive_one(self.store))
        self.assertEqual(len(self.store.read()['leads'][self.lid]['messages']), 1)

    async def test_correspondence_replays_archived_history_with_stable_operations_and_scoped_recall(self):
        with self.store.transaction() as s:
            lead = s['leads'][self.lid]
            for i in range(35):
                inbox.append_message(self.store, lead, 'assistant' if i%2 else 'operator', 'sample '+str(i))
            dialog_queue.checkpoint(lead)
        submissions, completed = [], set()
        def memory(req):
            self.assertIn('/banks/x-crm-ai-correspondence/', req.url.path)
            if req.url.path.endswith('/config'):
                return httpx.Response(200, json={'config':correspondence.ARCHIVE_CONFIG})
            if req.url.path.endswith('/memories'):
                body = json.loads(req.content)
                submissions.append(body)
                return httpx.Response(200,json={'operation_id':body['operation_id']})
            if req.url.path.rsplit('/',1)[1] in completed:
                return httpx.Response(200,json={'status':'completed'})
            return httpx.Response(200, json={'status':'not_found'}) if submissions else httpx.Response(404)
        async with httpx.AsyncClient(transport=httpx.MockTransport(memory)) as client:
            for stage in range(5):
                if stage in (2,4): completed.add(submissions[-1]['operation_id'])
                with self.store.transaction() as s:
                    a.registry(s).setdefault('correspondence',{}).setdefault(self.lid,{})['retry_at']=0
                self.assertTrue(await correspondence.sync_one(Store(self.store.root), client))
        self.assertEqual(submissions[0],submissions[1])
        messages = submissions[0]['items'] + submissions[-1]['items']
        self.assertEqual([int(v['metadata']['seq']) for v in messages],list(range(1,37)))
        self.assertEqual(len({v['document_id'] for v in messages}),36)
        self.assertEqual(self.store.read()['paseo']['correspondence'][self.lid]['through'],36)
        other = self.receive(2, 'hidden', chat=1234)
        def recall(req):
            self.assertEqual(json.loads(req.content)['tags'], ['xcrm-dialog:'+self.lid])
            return httpx.Response(200,json={'results':[{'document_id':messages[0]['document_id']},
                {'document_id':'workspace-telegram-'+other+'-1'},{'document_id':messages[0]['document_id']}]})
        real = httpx.AsyncClient
        with patch.object(httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(recall))):
            result = await self.call('dialog-attachments/recall', {'dialog':self.lid,'query':'hello'})
            self.assertEqual([(v['seq'], v['text']) for v in result.json()['messages']],[(1,'hello')])

    async def seen(self, lid, through, person='owner', auth=None):
        return await self.call('mark-read', {'dialog':lid, 'person':person, 'through':through}, auth)

    async def test_intake_waits_for_real_handoff_and_batches_only_later_messages(self):
        await self.window(operation='enter')
        sent = []
        ready = False
        client = httpx.AsyncClient
        def responder(req):
            body = json.loads(req.content)
            if req.url.host == 'hermes-client':
                marker = customer_replies.READY_TOKEN.search(body['messages'][0]['content'])[0]
                answer = "Какая нужна модель?" if not ready else 'Передал заявку менеджеру.\n' + marker
                return httpx.Response(200, json={'choices':[{'message':{'content':answer}}]})
            if req.url.path.endswith('/sendMessage'):
                sent.append(body['text'])
            return httpx.Response(200, json={'ok':True})
        with patch.object(httpx, 'AsyncClient', lambda **kw: client(transport=httpx.MockTransport(responder))):
            await customer_replies.answer(self.store, self.lid)
            self.assertIsNone(correspondence.next_batch(self.store))
            self.assertIsNone(correspondence.next_batch(self.store, 'corporate_correspondence'))
            self.assertEqual(inbox.detail(self.store,self.auth,self.lid)['memory_stage'], 'collecting')
            self.receive(2, 'Нужен расчёт на два комплекта')
            ready = True
            await customer_replies.answer(self.store, self.lid)
        self.assertEqual(sent[-1], 'Передал заявку менеджеру.\n\n' + customer_contact.QUESTION)
        await self.window(operation='close')
        self.assertTrue((await self.waiting(self.auth))['rows'][0]['qualified'])
        self.assertEqual(inbox.detail(self.store,self.auth,self.lid)['memory_stage'], 'indexing')
        self.receive(3, 'Ещё уточнение')
        for key in ('corporate_correspondence','correspondence'):
            self.assertEqual([r['seq'] for r in correspondence.next_batch(self.store,key)[2]], [1,2,3,4])
            with self.store.transaction() as s:
                a.registry(s)[key][self.lid] = {'through':4}
            self.assertIsNone(correspondence.next_batch(self.store,key))
        with self.store.transaction() as s:
            s['leads'][self.lid]['messages'][-1]['at'] = '2020-01-01T00:00:00+00:00'
        self.assertEqual([r['seq'] for r in correspondence.next_batch(self.store)[2]], [5])
        self.assertEqual(inbox.detail(self.store,self.auth,self.lid)['memory_stage'], 'searchable')

    async def test_corporate_transcript_retries_and_uses_the_project_at_the_time_of_each_message(self):
        project = 'f' * 32
        with self.store.transaction() as s:
            lead = s['leads'][self.lid]
            lead['paseo_project'] = project
            inbox.append_message(self.store, lead, 'operator', 'sample', author_id='owner', department='sales')
            lead.pop('paseo_project')
            for _ in range(16):
                inbox.append_message(self.store, lead, 'assistant', 'sample')
            dialog_queue.checkpoint(lead)
        attempts = []
        async def submit(method, path, *, data, timeout):
            self.assertEqual((method, path), ('POST', 'correspondence/' + self.lid))
            attempts.append(json.loads(data)['messages'])
            if len(attempts) == 1:
                raise httpx.ReadTimeout('synthetic')
            return httpx.Response(200, json={'through':18})
        with patch.object(files, 'bridge', side_effect=submit):
            await correspondence.project_one(self.store)
            with self.store.transaction() as s:
                cursor = a.registry(s)['corporate_correspondence'][self.lid]
                self.assertNotIn('through', cursor)
                cursor['retry_at'] = 0
            await correspondence.project_one(Store(self.store.root))
        self.assertEqual(attempts[0], attempts[1])
        self.assertEqual([row.get('project') for row in attempts[0]], [None, project] + [None]*16)
        self.assertEqual(attempts[0][1]['actor_id'], 'owner')
        self.assertEqual(self.store.read()['paseo']['corporate_correspondence'][self.lid]['through'], 18)

    async def test_unread_counts_conversations_and_preserves_newer_arrivals(self):
        self.assertEqual(await self.unread(), 1)
        self.receive(2, 'another message')
        other = self.receive(3, 'second chat', chat=789)
        self.assertEqual(await self.unread(), 2)
        listing = await self.api.get('/paseo/api/dialogs', headers=self.headers)
        self.assertEqual({r['id'] for r in listing.json() if r['unread']}, {self.lid, other})
        page = inbox.detail(self.store, self.auth, self.lid)
        through = page['messages'][-1]['seq']
        self.receive(4, 'arrived while reading')
        self.assertEqual((await self.seen(self.lid, through)).json(), {'unread':True})
        self.assertEqual(await self.unread(), 2)
        with self.store.transaction() as s:
            lead = s['leads'][self.lid]
            lead['needs_attention'] = True
            for idx in range(inbox.PAGE_SIZE + 1):
                inbox.append_message(self.store, lead, 'assistant' if idx%2 else 'operator', 'answer')
            revision = lead['inbox_revision']
        page = inbox.detail(self.store, self.auth, self.lid)
        self.assertTrue(page['has_more'] and page['unread'])
        inbox.detail(self.store, self.auth, self.lid, page['messages'][0]['seq'])
        self.assertEqual(await self.unread(), 2)
        latest = page['messages'][-1]['seq']
        for invalid in (0, True, latest+1):
            self.assertEqual((await self.seen(self.lid, invalid)).status_code, 400)
        self.assertEqual((await self.seen(self.lid, latest, person='wrong')).status_code, 409)
        self.assertEqual((await self.seen(self.lid, latest)).json(), {'unread':False})
        self.assertEqual((await self.seen(self.lid, through)).json(), {'unread':False})
        state = self.store.read()
        self.assertEqual(state['leads'][self.lid]['inbox_revision'], revision)
        self.assertTrue(state['leads'][self.lid]['needs_attention'])
        self.assertEqual(inbox.unread_count(Store(self.store.root), self.auth), {'count':1})
        with self.store.transaction() as s:
            inbox.append_message(self.store, s['leads'][self.lid], 'assistant', 'reply')
        self.assertEqual(await self.unread(), 1)

    async def test_read_position_shared_by_person_and_scoped_by_assignment(self):
        with self.store.transaction() as s:
            a.register_owner(s, a.digest('c'*64), 'Second computer', 'design')
            lead = s['leads'][self.lid]
            lead.pop('last_incoming_seq')
            lead['needs_attention'] = True
        owner_two = 'Bearer ' + 'c'*64
        self.assertEqual(await self.unread(owner_two), 0)
        self.receive(2, 'new after upgrade')
        hidden = self.receive(3, 'other chat', chat=789)
        code = (await self.call('invite', {'name':'Staff','role':'sales'})).json()['code']
        await self.call('join', {'name':'Sales PC','proof':a.digest(self.staff),'code':code})
        staff_auth = 'Bearer ' + self.staff
        staff = (await self.api.get('/paseo/api/status', headers={'authorization':staff_auth})).json()['person']['id']
        self.assertEqual(await self.unread(staff_auth), 0)
        self.assertEqual((await self.seen(hidden, 1, staff, staff_auth)).status_code, 404)
        revision = inbox.detail(self.store, self.auth, self.lid)['revision']
        self.assertEqual((await self.call('assign', {'dialog':self.lid,'revision':revision,'person':staff})).status_code, 200)
        self.assertEqual(await self.unread(staff_auth), 1)
        self.assertEqual((await self.seen(self.lid, 2, auth=owner_two)).json(), {'unread':False})
        self.assertEqual(await self.unread(), 1)
        self.assertEqual(await self.unread(staff_auth), 1)
        self.assertEqual((await self.seen(self.lid, 2, staff, staff_auth)).json(), {'unread':False})
        self.assertEqual(await self.unread(staff_auth), 0)
        self.receive(4, 'another incoming')
        self.assertEqual(await self.unread(staff_auth), 1)
        self.assertEqual(await self.unread(owner_two), 2)
        await self.call('revoke', {'person':staff})
        self.assertEqual((await self.seen(self.lid, 3, staff, staff_auth)).status_code, 401)
        self.assertEqual((await self.api.get('/paseo/api/unread', headers={'authorization':staff_auth})).status_code, 401)

    def window(self, lid=None, key='1', operation='view', person='owner', device=None, auth=None):
        return self.call('dialog-window', {'dialog':lid or self.lid, 'window':key*32, 'operation':operation,
                                          'person':person, 'device':device or self.station}, auth)

    async def send(self, lid=None, key='1', auth=None, text='sample', department='sales', revision=None, upstream=None):
        lid = lid or self.lid
        if revision is None:
            revision = self.store.read()['leads'][lid]['inbox_revision']
        transport = httpx.MockTransport(upstream or (lambda request: httpx.Response(200, json={'ok':True})))
        original = httpx.AsyncClient
        with patch.object(httpx, 'AsyncClient', lambda **kw: original(transport=transport)):
            return await self.call('reply', {'dialog':lid, 'window':key*32, 'text':text, 'department':department,
                                             'revision':revision}, auth)

    async def shortcuts(self, auth=None):
        response = await self.api.get('/paseo/api/dialog-shortcuts', headers={'authorization':auth or self.auth})
        self.assertEqual(response.status_code, 200)
        return {key:[r['id'] for r in rows] for key, rows in response.json().items()}

    async def manager(self, key, role='sales'):
        code = (await self.call('invite', {'name':'QA ' + key, 'role':role})).json()['code']
        await self.call('join', {'name':'QA desk', 'proof':a.digest(key*64), 'code':code})
        auth = 'Bearer ' + key*64
        state = (await self.api.get('/paseo/api/status', headers={'authorization':auth})).json()
        return {'person':state['person']['id'], 'device':state['device_id'], 'auth':auth, 'key':key}

    async def waiting(self, auth=None, *, count_only=False):
        response = await self.api.get('/paseo/api/waiting', params={'count_only':count_only},
                                      headers={'authorization':auth or self.auth})
        self.assertEqual(response.status_code, 200)
        return response.json()

    async def dismiss(self, row, actor=None, **overrides):
        body = {'dialog':row['id'], 'reason':row['reason'], 'through':row['through'],
                'person':actor['person'] if actor else 'owner'}
        return await self.call('dismiss-waiting', body | overrides, actor and actor['auth'])

    async def test_dismiss_new_without_opening_preserves_bot_unread_and_assignment(self):
        staff = await self.manager('b')
        row = (await self.waiting(staff['auth']))['rows'][0]
        before = self.store.read()['leads'][self.lid]
        self.assertEqual((await self.dismiss(row, staff)).json(), {'ok':True})
        lead = self.store.read()['leads'][self.lid]
        self.assertEqual(lead['queue_dismissed']['person'], staff['person'])
        self.assertFalse(lead['needs_attention'])
        for field in ('messages','pending_auto','inbox_mode','operator_id','paseo_assignee','dialog_viewers'):
            self.assertEqual(lead.get(field), before.get(field))
        self.assertEqual(await self.unread(), 1)
        self.assertEqual((await self.dismiss(row)).json(), {'ok':True})
        self.assertEqual(self.store.read()['leads'][self.lid], lead)
        inbox.initialize(Store(self.store.root))
        self.assertEqual((await self.waiting(count_only=True))['count'], 0)
        self.assertEqual((await self.window(operation='claim', **staff)).json()['status'], 'handled')
        self.assertEqual((await self.api.get('/paseo/api/dialogs/'+self.lid, headers={'authorization':staff['auth']})).status_code, 404)
        self.receive(2, 'Спасибо')
        self.assertEqual((await self.waiting(staff['auth']))['rows'], [])
        self.receive(3, 'Оператор, пожалуйста')
        reopened = (await self.waiting())['rows'][0]
        self.assertEqual((reopened['id'], reopened['reason'], reopened['through']), (self.lid, 'operator_request', 3))
        self.assertEqual((await self.dismiss(row)).json()['detail'], 'queue_changed')
        self.assertEqual((await self.waiting(staff['auth'], count_only=True))['count'], 1)

    async def test_dismiss_assigned_request_cancels_notice_and_another_request_can_reopen(self):
        staff = await self.manager('b')
        await self.call('assign', {'dialog':self.lid,'revision':1,'person':'owner'})
        self.receive(2, 'Позови оператора')
        first = (await self.waiting())['rows'][0]
        self.receive(3, 'Мне удобнее вечером')
        self.assertEqual((await self.dismiss(first, staff)).json()['detail'], 'queue_changed')
        current = (await self.waiting())['rows'][0]
        self.assertEqual((await self.dismiss(current, staff)).status_code, 200)
        with patch.object(httpx, 'AsyncClient', side_effect=AssertionError('unexpected outbound request')):
            await customer_replies.answer(self.store, self.lid)
        lead = self.store.read()['leads'][self.lid]
        self.assertFalse(lead.get('operator_request'))
        self.assertEqual(lead['paseo_assignee'], 'owner')
        self.assertEqual([m['role'] for m in lead['messages']], ['user','user','user'])
        self.receive(4, 'Мне всё же нужен менеджер')
        self.assertEqual((await self.waiting(staff['auth']))['count'], 1)
        self.assertEqual((await self.dismiss(current, staff)).json()['detail'], 'queue_changed')
        self.assertEqual((await self.window(operation='claim', **staff)).json()['status'], 'active')

    async def test_dismiss_validates_role_cursor_and_active_claim(self):
        staff = await self.manager('b')
        other = await self.manager('c', 'accounting')
        # Leads created before read cursors were introduced have no last_incoming_seq.
        with self.store.transaction() as s:
            s['leads'][self.lid].pop('last_incoming_seq')
        row = (await self.waiting())['rows'][0]
        self.assertEqual(row['through'], 0)
        self.assertEqual((await self.dismiss(row, other)).status_code, 403)
        self.assertEqual((await self.dismiss(row, staff, person='owner')).json()['detail'], 'reader_changed')
        for change in ({'through':True}, {'through':-1}, {'through':2**53}, {'reason':'any'}):
            self.assertEqual((await self.dismiss(row, **change)).status_code, 400)
        self.assertEqual((await self.window(operation='claim', **staff)).json()['status'], 'active')
        self.assertEqual((await self.dismiss(row)).json()['detail'], 'queue_taken')
        await self.window(operation='close', **staff)
        self.assertEqual((await self.dismiss(row)).status_code, 200)
        self.assertEqual((await self.window(operation='claim', **staff)).json()['status'], 'handled')
        self.assertEqual((await self.waiting())['count'], 0)

    async def test_acknowledgement_does_not_stale_card_or_disable_later_hermes_replies(self):
        self.receive(2, 'Позови оператора')
        row = (await self.waiting())['rows'][0]
        sent = []
        def upstream(request):
            if request.url.host == 'hermes-client':
                return httpx.Response(200, json={'choices':[{'message':{'content':'Пришлите план комнаты.'}}]})
            if request.url.path.endswith('/sendMessage'):
                sent.append(json.loads(request.content)['text'])
            return httpx.Response(200, json={'ok':True})
        original = httpx.AsyncClient
        with patch.object(httpx, 'AsyncClient', lambda **kw:original(transport=httpx.MockTransport(upstream))):
            await customer_replies.answer(self.store, self.lid)
            self.assertEqual((await self.dismiss(row)).status_code, 200)
            await customer_replies.answer(self.store, self.lid)
            self.assertEqual(sent, [HANDOFF_WITH_CONTACT['brief']])
            self.receive(3, 'Могу сам прислать план комнаты?')
            await customer_replies.answer(self.store, self.lid)
        self.assertEqual(sent[-1], 'Пришлите план комнаты.')
        self.assertEqual((await self.waiting())['count'], 0)

    async def test_dismiss_during_generation_suppresses_obsolete_sales_reply(self):
        sent = []
        async def upstream(request):
            if request.url.host == 'hermes-client':
                self.receive(2, 'Позови оператора')
                row = (await self.waiting())['rows'][0]
                self.assertEqual((await self.dismiss(row)).status_code, 200)
                return httpx.Response(200, json={'choices':[{'message':{'content':'Какой цвет?'}}]})
            if request.url.path.endswith('/sendMessage'):
                sent.append(request)
            return httpx.Response(200, json={'ok':True})
        original = httpx.AsyncClient
        with patch.object(httpx, 'AsyncClient', lambda **kw:original(transport=httpx.MockTransport(upstream))):
            await customer_replies.answer(self.store, self.lid)
            inbox.initialize(Store(self.store.root))
            await customer_replies.answer(self.store, self.lid)
        self.assertEqual(sent, [])
        self.assertEqual((await self.waiting())['count'], 0)

    async def test_waiting_claim_is_exclusive_and_read_access_ends_on_close(self):
        first, second, designer = [await self.manager(key, role) for key,role in
                                   [('b','sales'),('c','sales'),('d','design')]]
        scoped = lambda person: {'authorization':person['auth']}
        path = '/paseo/api/dialogs/' + self.lid
        queue = await self.waiting(first['auth'])
        self.assertEqual(queue['count'], 1)
        self.assertEqual(set(queue['rows'][0]), {'id','name','channel','reason','since','through'})
        self.assertEqual(queue['rows'][0]['channel'], 'telegram')
        self.assertEqual(queue['rows'][0]['reason'], 'new')
        self.assertEqual(await self.waiting(second['auth'], count_only=True), {'enabled':True,'count':1,'rows':[]})
        self.assertEqual(await self.waiting(designer['auth']), {'enabled':False,'count':0,'rows':[]})
        self.assertEqual((await self.window(operation='claim', **designer)).json()['status'], 'handled')
        responses = await asyncio.gather(*(self.window(operation='claim', **person) for person in (first,second)))
        self.assertCountEqual([r.json()['status'] for r in responses], ['active','taken'])
        winner, other = (first, second) if responses[0].json()['status']=='active' else (second, first)
        win = winner['key']*32
        self.assertEqual((await self.waiting(other['auth']))['count'], 0)
        self.assertEqual((await self.window(operation='enter', **other)).json()['status'], 'taken')
        self.assertEqual((await self.api.get(path, headers=scoped(winner))).status_code, 404)
        for actor, token in [(other,win),(designer,win),(winner,'9'*32)]:
            self.assertEqual((await self.api.get(path, headers={**scoped(actor),'X-Dialog-Window':token})).status_code, 404)
        d = (await self.api.get(path, headers={**scoped(winner),'X-Dialog-Window':win})).json()
        self.assertTrue(d['temporary_access'])
        self.assertEqual((d['assignee'],d['mode'],d['operator']), ('','auto',''))
        self.assertEqual(d['messages'][0]['text'], 'hello')
        self.assertEqual((await self.call('mark-read', {'dialog':self.lid,'person':winner['person'],'through':1,'window':win},winner['auth'])).status_code,200)
        with patch.object(paseo_clients.directory,'rows',AsyncMock(return_value={'other':{'id':'other','name':'Other'}})):
            self.assertEqual((await self.api.get('/paseo/api/clients',headers=scoped(winner))).json(), [])
        await self.window(operation='close', **winner)
        self.assertEqual((await self.api.get(path, headers={**scoped(winner),'X-Dialog-Window':win})).status_code, 404)
        self.assertEqual((await self.waiting(other['auth']))['count'], 1)
        self.assertEqual((await self.window(operation='enter', **other)).json()['status'], 'active')
        await self.window(operation='close', **winner)
        self.assertEqual((await self.waiting())['count'], 0)
        with self.store.transaction() as s:
            lead = s['leads'][self.lid]
            lead['dialog_viewers'][lead['waiting_window']] = 0
        inbox.initialize(Store(self.store.root))
        self.assertEqual((await self.waiting())['count'], 1)
        self.assertFalse(self.store.read()['leads'][self.lid].get('paseo_assignee'))

    async def test_customer_request_reopens_assigned_dialog_and_only_delivered_reply_assigns(self):
        before, next_person = await self.manager('b'), await self.manager('c')
        await self.call('assign', {'dialog':self.lid,'person':before['person'],'revision':1})
        await self.window(operation='enter', **before)
        self.receive(2, 'Менеджер сказал, что цена прежняя')
        self.assertEqual((await self.waiting())['count'], 0)
        update = {'update_id':3,'message':{'chat':{'id':456,'type':'private'},'caption':'Соедините меня с живым человеком'}}
        telegram_bots.capture(self.store,self.cfg,update)
        telegram_bots.capture(self.store,self.cfg,update)
        self.assertEqual((await self.waiting(next_person['auth']))['rows'][0]['reason'], 'operator_request')
        await self.window(operation='claim', **next_person)
        self.assertEqual((await self.send(key='b',auth=before['auth'])).json()['detail'], 'queue_taken')
        for status in ('failed','unknown','sent'):
            def telegram(request):
                if status=='unknown':
                    raise httpx.ReadTimeout('synthetic')
                return httpx.Response(200 if status=='sent' else 400, json={'ok':status=='sent'})
            result=await self.send(key='c',auth=next_person['auth'],text=status,upstream=telegram)
            self.assertEqual(result.json()['status'], status)
            lead=self.store.read()['leads'][self.lid]
            self.assertEqual(lead['paseo_assignee'], next_person['person'] if status=='sent' else before['person'])
            if status!='sent':
                await self.window(operation='close', **next_person)
                self.assertEqual((await self.waiting())['count'], 1)
                await self.window(operation='claim', **next_person)
        self.assertEqual((await self.waiting())['count'], 0)
        self.assertEqual((await self.window(operation='claim', **before)).json()['status'],'handled')
        self.receive(4, 'Спасибо за информацию')
        self.assertEqual((await self.waiting())['count'], 0)
        self.receive(5, 'Оператора, пожалуйста')
        self.assertEqual((await self.waiting(before['auth']))['count'], 1)
        self.assertFalse(self.store.read()['memory_queue'])

    async def test_new_request_during_delivery_survives_and_hermes_cannot_drain_queue(self):
        who = await self.manager('b')
        self.receive(2, 'Позови оператора')
        await self.window(operation='claim', **who)
        async def telegram(request):
            self.receive(3, 'Мне нужен живой человек')
            await self.window(operation='close', **who)
            lead=self.store.read()['leads'][self.lid]
            assigned=await self.call('assign',{'dialog':self.lid,'person':'owner','revision':lead['inbox_revision']})
            self.assertEqual(assigned.json()['detail'],'send_in_progress')
            self.assertEqual((await self.waiting())['count'], 0)
            return httpx.Response(200,json={'ok':True})
        self.assertEqual((await self.send(key='b',auth=who['auth'],upstream=telegram)).json()['status'],'sent')
        lead=self.store.read()['leads'][self.lid]
        self.assertEqual(lead['paseo_assignee'],who['person'])
        self.assertEqual(lead['operator_request']['seq'],lead['last_incoming_seq'])
        self.assertEqual((await self.waiting())['rows'][0]['reason'],'operator_request')
        original=httpx.AsyncClient
        def auto(request):
            self.assertEqual(request.url.path.rsplit('/',1)[-1],'sendMessage')
            self.assertEqual(json.loads(request.content)['text'], HANDOFF_WITH_CONTACT['standard'])
            return httpx.Response(200,json={'ok':True})
        with patch.object(httpx,'AsyncClient',lambda **kw:original(transport=httpx.MockTransport(auto))):
            await customer_replies.answer(self.store,self.lid)
        self.assertEqual(self.store.read()['leads'][self.lid]['messages'][-1]['text'], HANDOFF_WITH_CONTACT['standard'])
        self.assertEqual((await self.waiting())['count'],1)

    async def test_handoff_notice_survives_burst_and_restart_then_followup_reaches_hermes(self):
        sent, prompts = [], []
        def upstream(request):
            body = json.loads(request.content)
            if request.url.host == 'hermes-client':
                prompts.append((request.headers['X-Hermes-Session-Id'], body['messages'][-1]['content']))
                reply = 'Здравствуйте!' if len(prompts) == 1 else 'Пришлите размеры комнаты.'
                return httpx.Response(200, json={'choices':[{'message':{'content':reply}}]})
            if request.url.path.endswith('/sendMessage'):
                sent.append(body['text'])
            return httpx.Response(200, json={'ok':True})
        original = httpx.AsyncClient
        with patch.object(httpx, 'AsyncClient', lambda **kw:original(transport=httpx.MockTransport(upstream))):
            await customer_replies.answer(self.store, self.lid)
            self.receive(2, 'Подскажите, пожалуйста, можно поговорить с оператором?')
            self.receive(3, 'Я буду на связи до вечера')
            store = Store(self.store.root)
            inbox.initialize(store)
            await customer_replies.answer(store, self.lid)
            await customer_replies.answer(store, self.lid)
            self.assertEqual(sent, ['Здравствуйте!', HANDOFF_WITH_CONTACT['standard']])
            self.assertEqual(len(prompts), 1)
            self.receive(4, 'Какие размеры прислать?')
            await customer_replies.answer(store, self.lid)
        self.assertEqual(sent, ['Здравствуйте!', HANDOFF_WITH_CONTACT['standard'], 'Пришлите размеры комнаты.'])
        self.assertEqual(len(prompts), 2)
        session, prompt = prompts[1]
        self.assertEqual(session, prompts[0][0])
        self.assertIn(customer_replies.HANDOFF_NOTICES['standard'], prompt)
        self.assertIn('Я буду на связи до вечера', prompt)
        self.assertEqual((await self.waiting())['rows'][0]['reason'], 'operator_request')

    async def test_new_handoff_supersedes_sales_reply_already_generating(self):
        sent = []
        def upstream(request):
            if request.url.host == 'hermes-client':
                self.receive(2, 'Позови оператора')
                return httpx.Response(200, json={'choices':[{'message':{'content':'Какой цвет выбрать?'}}]})
            if request.url.path.endswith('/sendMessage'):
                sent.append(json.loads(request.content)['text'])
            return httpx.Response(200, json={'ok':True})
        original = httpx.AsyncClient
        with patch.object(httpx, 'AsyncClient', lambda **kw:original(transport=httpx.MockTransport(upstream))):
            await customer_replies.answer(self.store, self.lid)
            self.assertEqual(sent, [])
            await customer_replies.answer(self.store, self.lid)
        self.assertEqual(sent, [HANDOFF_WITH_CONTACT['brief']])
        self.assertEqual((await self.waiting())['count'], 1)

    async def test_manager_reply_supersedes_unsent_handoff_notice(self):
        self.receive(2, 'Позови оператора')
        await self.window(operation='claim')
        self.assertEqual((await self.send(text='Я уже здесь.')).json()['status'], 'sent')
        await self.window(operation='close')
        with patch.object(httpx, 'AsyncClient', side_effect=AssertionError('Unexpected automatic reply')):
            await customer_replies.answer(self.store, self.lid)
        lead = self.store.read()['leads'][self.lid]
        self.assertEqual(lead['messages'][-1]['role'], 'operator')
        self.assertNotIn('operator_request', lead)
        self.assertEqual((await self.waiting())['count'], 0)

    async def test_handoff_delivery_unknown_is_not_retried_and_legacy_pending_uses_notice(self):
        self.receive(2, 'Позови оператора')
        with self.store.transaction() as state:
            lead = state['leads'][self.lid]
            del lead['operator_request']['notice']
            lead['pending_auto']['model'] = True
        sent = []
        def timeout(request):
            self.assertTrue(request.url.path.endswith('/sendMessage'))
            sent.append(json.loads(request.content)['text'])
            raise httpx.ReadTimeout('synthetic')
        original = httpx.AsyncClient
        with patch.object(httpx, 'AsyncClient', lambda **kw:original(transport=httpx.MockTransport(timeout))):
            await customer_replies.answer(self.store, self.lid)
            inbox.initialize(self.store)
            self.receive(2, 'Позови оператора')
            await customer_replies.answer(self.store, self.lid)
        self.assertEqual(sent, [HANDOFF_WITH_CONTACT['standard']])
        lead = self.store.read()['leads'][self.lid]
        self.assertTrue(lead['needs_attention'])
        self.assertEqual(lead['reply']['reason'], 'telegram_timeout')
        self.assertFalse(any(m['role']=='assistant' for m in lead['messages']))
        self.receive(3, 'Отправлю фото завтра')
        self.assertTrue(self.store.read()['leads'][self.lid]['pending_auto']['model'])
        self.assertEqual((await self.waiting())['count'], 1)

    async def test_explicit_switch_hands_control_back_without_sending_or_assigning(self):
        staff=await self.manager('b')
        args={'dialog':self.lid,'window':'b'*32}
        async def toggle(mode, revision=None):
            if revision is None:
                revision=self.store.read()['leads'][self.lid]['inbox_revision']
            return await self.call('mode',{**args,'mode':mode,'revision':revision},staff['auth'])
        await self.window(operation='claim', **staff)
        lead=self.store.read()['leads'][self.lid]
        original_revision=lead['inbox_revision']
        self.assertEqual((await toggle('operator')).json()['operator'],staff['person'])
        lead=self.store.read()['leads'][self.lid]
        self.assertEqual(lead['message_seq'],1)
        self.assertFalse(lead.get('paseo_assignee'))
        self.receive(2,'Новый вопрос')
        self.assertEqual((await toggle('auto',original_revision)).json()['detail'],'dialog_changed')
        self.assertEqual((await toggle('auto')).json()['mode'],'auto')
        lead=self.store.read()['leads'][self.lid]
        self.assertEqual(lead['pending_auto']['seq'],2)
        self.assertNotIn('operator_windows',lead)
        self.assertEqual((await self.window(operation='renew',**staff)).json()['operator'],'')
        self.assertEqual((await toggle('operator')).json()['mode'],'operator')
        await self.window(operation='close',**staff)
        self.assertEqual((await self.waiting())['count'],1)
        self.assertEqual(inbox.detail(self.store,self.auth,self.lid)['mode'],'auto')
        self.assertTrue(all(m['role']=='user' for m in self.store.read()['leads'][self.lid]['messages']))

    async def test_switch_during_generation_resumes_once_after_manual_return(self):
        window='1'*32
        await self.window(operation='enter')
        started, resume=asyncio.Event(),asyncio.Event()
        sent=[]
        async def upstream(request):
            if request.url.host=='hermes-client':
                started.set()
                await resume.wait()
                return httpx.Response(200,json={'choices':[{'message':{'content':'test reply'}}]})
            if request.url.path.endswith('/sendMessage'):
                sent.append(request)
            return httpx.Response(200,json={'ok':True})
        async def change(mode):
            lead=self.store.read()['leads'][self.lid]
            result=await self.call('mode',{'dialog':self.lid,'mode':mode,'window':window,'revision':lead['inbox_revision']})
            self.assertEqual(result.json()['mode'],mode)
        original=httpx.AsyncClient
        with patch.object(httpx,'AsyncClient',lambda **kw:original(transport=httpx.MockTransport(upstream))):
            generating=asyncio.create_task(customer_replies.answer(self.store,self.lid))
            try:
                await asyncio.wait_for(started.wait(),3)
                await change('operator')
                await change('auto')
            finally:
                resume.set()
                await generating
            self.assertEqual(sent,[])
            await customer_replies.answer(self.store,self.lid)
            await customer_replies.answer(self.store,self.lid)
        self.assertEqual(len(sent),1)
        self.assertEqual((await self.waiting())['count'],0)
        await self.window(operation='close')
        self.assertEqual((await self.waiting())['count'],1)

    def test_requests_for_an_operator(self):
        for phrase in ['Позови оператора','Оператор!', 'Живого человека, пожалуйста',
                       'А можно поговорить с человеком?', 'Соедините меня, пожалуйста, с менеджером',
                       'Не хочу общаться с ботом, позовите оператора', 'Переключите на специалиста',
                       'Кто-нибудь тут живой?', 'Хочу, чтобы мне ответил человек', 'Можно ли с консультантом?',
                       'Когда мне ответит менеджер?', 'Хочу поговорить с настоящим человеком', 'Есть живые люди?']:
            with self.subTest(phrase=phrase):
                self.assertTrue(dialog_queue.wants_person(phrase))
        for phrase in ['Менеджер сказал цену', 'Оператор уже ответил', 'Не нужен оператор',
                       'Не надо звать менеджера', 'Не хочу общаться с оператором', 'Можно купить кондиционер?',
                       'Датчик реагирует на живого человека', 'Позовите завтра за заказом', 'Не позовите оператора']:
            with self.subTest(phrase=phrase):
                self.assertFalse(dialog_queue.wants_person(phrase))

    async def test_passive_views_leave_hermes_answering(self):
        before = self.store.read()['leads'][self.lid]
        for operation in ('open', 'view', 'renew'):
            result = (await self.window(operation=operation)).json()
            self.assertEqual((result['operator'], result['revision']), ('', before['inbox_revision']))
        original = httpx.AsyncClient
        sent = []
        def upstream(request):
            if request.url.host == 'hermes-client':
                return httpx.Response(200, json={'choices':[{'message':{'content':'automatic answer'}}]})
            if request.url.path.endswith('/sendMessage'):
                sent.append(request)
            return httpx.Response(200, json={'ok':True})
        with patch.object(httpx,'AsyncClient',lambda **kw:original(transport=httpx.MockTransport(upstream))):
            await customer_replies.answer(self.store,self.lid)
        self.assertEqual(len(sent), 1)
        self.assertIn(b'automatic answer', sent[0].content)
        await self.window(operation='close')
        self.assertEqual((await self.shortcuts())['recent'], [])
        lead = self.store.read()['leads'][self.lid]
        self.assertEqual(lead.get('inbox_mode','auto'), 'auto')
        self.assertEqual(lead.get('mode_epoch',0), before.get('mode_epoch',0))
        self.assertNotIn('operator_windows', lead)

    async def test_colleague_send_transfers_control_and_only_sender_windows_keep_it(self):
        code = (await self.call('invite', {'name':'Manager','role':'sales'})).json()['code']
        await self.call('join', {'name':'Desk','proof':a.digest(self.staff),'code':code})
        auth = 'Bearer ' + self.staff
        with self.store.transaction() as s:
            who, device = a.identity(s, auth)
            person, station = who['id'], device['id']
            s['leads'][self.lid]['paseo_assignee'] = person
        view = {'auth':auth, 'person':person, 'device':station}
        await self.window(**view)
        await self.window()
        self.assertEqual((await self.send(text='first reply')).json()['status'],'sent')
        self.assertEqual((await self.window(operation='renew',**view)).json()['operator'],'owner')
        self.assertEqual((await self.send(auth=auth,department='director')).status_code,403)
        self.assertEqual((await self.send(auth=auth,text=' ')).status_code,400)
        bad_file = await self.call('reply', {'dialog':self.lid, 'revision':inbox.detail(self.store,auth,self.lid)['revision'],
                                   'window':'1'*32, 'text':'project', 'department':'sales', 'job':'missing'}, auth)
        self.assertEqual(bad_file.json()['detail'],'job_missing')
        self.assertEqual((await self.send(auth=auth,revision=1)).json()['detail'],'dialog_changed')
        self.assertEqual((await self.send(auth=auth,key='9')).json()['detail'],'takeover_required')
        self.assertEqual((await self.shortcuts(auth))['recent'],[])
        self.assertEqual(inbox.detail(self.store,self.auth,self.lid)['operator'],'owner')
        async def delivering(request):
            lead = self.store.read()['leads'][self.lid]
            self.assertEqual((lead['operator_id'], lead['operator_delivery']['status']), (person,'sending'))
            race = await self.call('reply', {'dialog':self.lid,'revision':lead['inbox_revision'],
                                   'window':'1'*32,'text':'simultaneous','department':'sales'})
            self.assertEqual(race.json()['detail'],'send_in_progress')
            return httpx.Response(200,json={'ok':True})
        review = self.store.read()['leads'][self.lid]['inbox_revision']
        self.assertEqual((await self.send(auth=auth,revision=review,text='manager reply',upstream=delivering)).json()['status'],'sent')
        self.assertEqual((await self.window(operation='renew')).json()['operator'],person)
        self.assertEqual((await self.window(operation='close')).json()['operator'],person)
        self.assertEqual((await self.window()).json()['operator'],person)
        self.assertEqual((await self.shortcuts(auth))['recent'],[self.lid])
        self.assertEqual((await self.send(text='owner replies again')).json()['status'],'sent')
        self.assertEqual((await self.send(auth=auth,revision=review,text='manager reply')).json()['detail'],'dialog_changed')
        self.assertEqual((await self.window(operation='renew',**view)).json()['operator'],'owner')
        self.assertEqual((await self.window(operation='close')).json()['operator'],'')
        self.assertEqual((await self.window(operation='renew',**view)).json()['operator'],'')
        log = inbox.detail(self.store,self.auth,self.lid)['messages']
        self.assertEqual([m['text'] for m in log if m['role']=='operator'],['first reply','manager reply','owner replies again'])

    async def test_preupgrade_auto_acquired_windows_return_to_hermes(self):
        with self.store.transaction() as s:
            lead = s['leads'][self.lid]
            inbox.switch_operator(lead, 'owner')
            lead['operator_windows'] = {self.station+':'+'1'*32:10**11}
        inbox.initialize(self.store)
        self.assertEqual((await self.window(operation='renew')).json()['status'],'expired')
        self.assertEqual((await self.window(operation='open')).json()['operator'],'')
        self.assertEqual((await self.shortcuts())['recent'],[])

    async def test_pins_and_five_recent_shared_only_within_person(self):
        with self.store.transaction() as s:
            second = a.register_owner(s, a.digest('c'*64), 'Second', 'design')['id']
        other_pc = 'Bearer ' + 'c'*64
        leads = [self.lid] + [self.receive(i, 'new', chat=800+i) for i in range(2, 8)]
        for lid in leads:
            self.assertEqual((await self.window(lid)).json()['status'], 'active')
            self.assertEqual((await self.send(lid)).json()['status'], 'sent')
            await self.window(lid, operation='close')
        expected = list(reversed(leads[-5:]))
        self.assertEqual(await self.shortcuts(other_pc), {'pinned':[], 'recent':expected})
        async def pin(lid, value, person='owner', auth=None):
            return await self.call('dialog-pin', {'dialog':lid,'person':person,'pinned':value}, auth)
        for _ in range(2):
            self.assertEqual((await pin(self.lid, True)).status_code, 200)
        await self.window(leads[-3], device=second, auth=other_pc)
        await self.window(leads[-1])
        self.assertEqual((await self.shortcuts())['recent'], expected)
        await self.send(leads[-3], auth=other_pc)
        await self.send(leads[-1])
        await self.window(leads[-3], operation='renew', device=second, auth=other_pc)
        self.assertEqual(await self.shortcuts(), {'pinned':[self.lid], 'recent':[leads[-1],leads[-3],leads[-2],leads[-4],leads[-5]]})
        self.assertEqual((await pin(self.lid, False, auth=other_pc)).json()['pinned'], [])
        code = (await self.call('invite', {'name':'Team','role':'sales'})).json()['code']
        await self.call('join', {'name':'Desk','proof':a.digest(self.staff),'code':code})
        auth = 'Bearer ' + self.staff
        with self.store.transaction() as s:
            who, device = a.identity(s, auth)
            person, station = who['id'], device['id']
            s['leads'][self.lid]['paseo_assignee'] = person
        self.assertEqual((await pin(leads[2], True, person, auth)).status_code, 404)
        self.assertEqual((await pin(self.lid, True, 'owner', auth)).status_code, 409)
        self.assertEqual((await pin(self.lid, True, person, auth)).status_code, 200)
        self.assertEqual((await self.window(person=person, device=station, auth=auth)).json()['status'], 'active')
        self.assertEqual((await self.shortcuts(auth))['recent'], [])
        self.assertEqual((await self.send(auth=auth)).json()['status'], 'sent')
        self.assertEqual((await self.window()).json()['operator'], person)
        self.assertNotIn(self.lid, (await self.shortcuts())['recent'])
        self.assertEqual(await self.shortcuts(auth), {'pinned':[self.lid], 'recent':[self.lid]})
        with self.store.transaction() as s:
            s['leads'][self.lid]['paseo_assignee'] = ''
        self.assertEqual(await self.shortcuts(auth), {'pinned':[], 'recent':[]})

    async def test_windows_release_only_last_and_resume_after_disconnect(self):
        opened = (await self.window()).json()
        with self.store.transaction() as s:
            second = a.register_owner(s, a.digest('c'*64), 'Second', 'design')['id']
        other_pc = 'Bearer ' + 'c'*64
        # Same window ID on two computers is two independent sessions.
        self.assertEqual((await self.window(device=second, auth=other_pc)).json(), opened)
        self.assertEqual((await self.window(operation='renew')).json(), opened)
        await self.send()
        await self.send(auth=other_pc)
        self.assertEqual((await self.window(operation='close', device=second)).status_code, 409)
        await self.window(operation='close')
        self.assertEqual((await self.window(operation='renew')).json()['status'], 'expired')
        self.assertEqual(inbox.detail(self.store,self.auth,self.lid)['mode'], 'operator')
        r = await self.send(text='stale window')
        self.assertEqual(r.json()['detail'], 'takeover_required')
        await self.window(key='2',device=second,auth=other_pc)
        await self.send(key='2', auth=other_pc)
        await self.window(operation='close',device=second,auth=other_pc)
        await self.window(key='3')
        self.receive(2, 'waiting for an answer')
        with self.store.transaction() as s:
            s['leads'][self.lid]['unanswered_since'] = 1
        answered, wake = asyncio.Event(), asyncio.Event()
        async def respond(store, lid):
            with store.transaction() as s:
                self.assertEqual(s['leads'][lid]['inbox_mode'], 'auto')
                del s['leads'][lid]['pending_auto']
            answered.set()
        with patch.object(customer_replies, 'answer', respond):
            dispatch = asyncio.create_task(customer_replies.dispatch(self.store, wake))
            try:
                await asyncio.sleep(.05)
                self.assertFalse(answered.is_set())
                with self.store.transaction() as s:
                    lead = s['leads'][self.lid]
                    self.assertEqual(len(lead['operator_windows']), 1)
                    key = next(iter(lead['operator_windows']))
                    self.assertEqual(lead['dialog_viewers'][key], lead['operator_windows'][key])
                    lead['dialog_viewers'][key] = 0
                wake.set()
                await asyncio.wait_for(answered.wait(), 3)
            finally:
                dispatch.cancel()
                await asyncio.gather(dispatch, return_exceptions=True)
        self.assertEqual((await self.window(key='2',operation='renew',device=second,auth=other_pc)).json()['status'], 'expired')
        self.assertEqual((await self.window(key='3',operation='renew')).json()['operator'], '')

    async def test_only_successfully_acquired_chats_enter_recent_and_legacy_interrupted_delivery_is_not_retried(self):
        with self.store.transaction() as s:
            s['client_telegram']['enabled'] = False
        self.assertEqual((await self.window()).json()['status'], 'readonly')
        with self.store.transaction() as s:
            s['client_telegram']['enabled'] = True
            s['leads'][self.lid]['reply'] = {'status':'sending'}
        self.assertEqual((await self.window()).json()['operator'], '')
        self.assertEqual((await self.send()).json()['detail'], 'send_in_progress')
        self.assertEqual((await self.shortcuts())['recent'], [])
        with self.store.transaction() as s:
            lead = s['leads'][self.lid]
            lead.pop('reply')
            lead.pop('last_incoming_seq')
            lead['operator_delivery'] = {'revision':lead['inbox_revision'], 'status':'sending'}
            inbox.touch(lead)
        inbox.initialize(self.store)
        lead = self.store.read()['leads'][self.lid]
        self.assertEqual(lead['operator_delivery']['status'], 'unknown')
        self.assertNotIn('pending_auto', lead)

    async def test_close_during_send_preserves_new_incoming_and_does_not_repeat_uncertain_reply(self):
        original = httpx.AsyncClient
        for i, status in enumerate(('unknown','sent')):
            if i:
                self.receive(3,'next question')
            revision = (await self.window()).json()['revision']
            async def telegram(request):
                self.assertEqual((await self.window(operation='close')).json()['status'], 'closed')
                self.assertEqual(inbox.detail(self.store,self.auth,self.lid)['mode'], 'operator')
                if status == 'sent':
                    self.receive(4,'arrived during delivery')
                    return httpx.Response(200,json={'ok':True})
                raise httpx.ReadTimeout('offline')
            with patch.object(httpx,'AsyncClient',lambda **kw:original(transport=httpx.MockTransport(telegram))):
                result = await inbox.operator_reply(self.store,self.auth,self.lid,revision,'sample','sales',window='1'*32)
            self.assertEqual(result['status'], status)
            lead = self.store.read()['leads'][self.lid]
            self.assertEqual(lead['inbox_mode'], 'auto')
            if status == 'unknown':
                self.assertNotIn('pending_auto', lead)
                self.assertTrue(lead['needs_attention'])
            else:
                self.assertEqual(lead['pending_auto']['seq'], lead['last_incoming_seq'])

    async def test_owner_browser_approval_and_replay(self):
        key = a.digest('f'*64)
        q={'device':key,'name':'Test','profile':'director','challenge':a.digest(key+':12345678')}
        s=self.store.read()
        proxy={'remote-user':app.OWNER,'x-workspace-proxy':s['board_key'],'origin':app.ORIGIN}
        url='/board/paseo/link'
        self.assertEqual((await self.api.get(url,params=q)).status_code,401)
        owner = {k: v for k, v in proxy.items() if k != 'origin'}
        form = await self.api.get(url, params=q, headers=owner)
        self.assertEqual(form.status_code, 200)
        self.assertIn('<meta name="referrer" content="strict-origin">', form.text)
        self.assertIn('no-store', form.headers['Cache-Control'])
        for invalid in ({}, {'origin': 'null'}, {'origin': 'https://else.test'}):
            r = await self.api.post(url, params=q, data={'code': '12345678'}, headers={**owner, **invalid})
            self.assertEqual(r.status_code, 403)
        alias = 'https://edge.example.test'
        with patch.object(app, 'ORIGINS', {app.ORIGIN, alias}):
            r = await self.api.post(url, params=q, data={'code': '12345678'}, headers={**owner, 'origin': alias})
            self.assertEqual(r.status_code, 200)
        self.assertEqual((await self.api.post(url,params=q,data={'code':'12345679'},headers=proxy)).status_code,403)
        self.assertEqual((await self.api.post(url,params=q,data={'code':'12345678'},headers=proxy)).status_code,200)
        for other in (None,s['board_key'],s['client_key']):
            r=await self.api.get('/paseo/api/dialogs',headers={'authorization':'Bearer '+str(other)})
            self.assertEqual(r.status_code,401)

    async def test_multiuser_scopes_revocation_and_director(self):
        r=await self.call('invite',{'name':'A','role':'sales'})
        code=r.json()['code']
        args={'name':'Work','proof':a.digest(self.staff),'code':code,'role':'director'}
        self.assertEqual((await self.call('join',args)).status_code,200)
        self.assertEqual((await self.call('join',args)).status_code,403)
        auth='Bearer '+self.staff
        state=(await self.api.get('/paseo/api/status',headers={'authorization':auth})).json()
        self.assertEqual(state['person']['role'],'sales')
        self.assertEqual((await self.call('invite',{'name':'B','role':'director'},auth)).status_code,403)
        self.assertEqual((await self.api.get('/paseo/api/dialogs',headers={'authorization':auth})).json(),[])
        self.assertEqual((await self.api.get('/paseo/api/dialogs/'+self.lid,headers={'authorization':auth})).status_code,404)
        self.assertEqual((await self.call('assign',{'dialog':self.lid,'person':state['person']['id'],'revision':1})).status_code,200)
        self.assertEqual((await self.call('mode',{'dialog':self.lid,'mode':'operator','revision':2},auth)).json()['detail'],'send_to_takeover')
        self.assertEqual((await self.call('reply',{'dialog':self.lid,'revision':3,'text':'test','department':'director'},auth)).status_code,403)
        self.assertEqual((await self.call('revoke',{'person':state['person']['id']})).status_code,200)
        self.assertEqual((await self.api.get('/paseo/api/status',headers={'authorization':auth})).status_code,401)
        director=(await self.call('invite',{'name':'Director','role':'director'})).json()['code']
        await self.call('join',{'name':'Office','proof':a.digest('c'*64),'code':director})
        self.assertEqual((await self.call('invite',{'name':'A2','role':'sales'},'Bearer '+'c'*64)).status_code,200)

    async def approve_station(self, credential, installation, name='Lab', profile='integrator'):
        key = a.digest(credential)
        query = {'device':key, 'name':name, 'profile':profile, 'challenge':a.digest(key + ':12345678'),
                 'binding':a.digest(installation + ':' + key)}
        proxy = {'remote-user':app.OWNER, 'x-workspace-proxy':self.store.read()['board_key'], 'origin':app.ORIGIN}
        response = await self.api.post('/board/paseo/link', params=query, data={'code':'12345678'}, headers=proxy)
        self.assertEqual(response.status_code, 200)
        return 'Bearer ' + credential

    async def test_relogin_preserves_work_and_retires_old_credential(self):
        installation = '7' * 64
        announce = {'installation':installation, 'with_state':True}
        old = (await self.call('presence', announce)).json()
        self.assertEqual(old['device_id'], self.station)
        data = {'kind':'invoice_sample', 'device':self.station, 'dialog':'', 'request':'1' * 32}
        job = (await self.call('job', data)).json()
        work = (await self.call('pulse', {'capabilities':['invoice_sample']})).json()['job']
        pdf_path = '/paseo/api/jobs/' + job['id'] + '/pdf'
        pdf = b'%PDF-1.4\nsample\n%%EOF'
        await self.api.put(pdf_path, content=pdf, headers={**self.headers, 'x-job-lease':work['lease']})
        ticket = (await self.call('pdf-link', {'job':job['id']})).json()['path']
        queued = (await self.call('job', {**data,'request':'2' * 32})).json()

        new_auth = await self.approve_station('d' * 64, installation, 'Renamed', 'accounting')
        self.assertEqual(len((await self.api.get('/paseo/api/status', headers=self.headers)).json()['devices']), 1)
        self.assertEqual((await self.api.get('/paseo/api/status',headers={'authorization':new_auth})).status_code,409)
        self.assertEqual((await self.call('presence', {'installation':'3' * 64}, new_auth)).status_code, 403)
        state = (await self.call('presence', announce, new_auth)).json()
        self.assertEqual(state['device_id'], self.station)
        self.assertEqual([(d['name'],d['profile'],d['verified']) for d in state['devices']],
                         [('Renamed','accounting',['invoice_sample'])])
        self.assertTrue(all(j['device'] == self.station for j in state['jobs']))
        self.assertEqual((await self.api.get(pdf_path, headers={'authorization':new_auth})).content, pdf)
        self.assertEqual((await self.api.get(ticket)).status_code, 404)
        self.assertEqual((await self.call('presence', announce)).status_code, 401)
        self.assertEqual((await self.call('job', data, new_auth)).json()['id'], job['id'])
        self.assertEqual((await self.call('presence', announce, new_auth)).json()['device_id'], self.station)
        self.assertEqual((await self.call('pulse', {'capabilities':['invoice_sample']}, new_auth)).json()['job']['id'],queued['id'])

    async def test_installations_accounts_and_revocation_are_independent(self):
        install = '7' * 64
        announce = {'installation':install,'with_state':True}
        await self.call('presence', announce)
        other = await self.approve_station('e' * 64, '8' * 64)
        distinct = (await self.call('presence', {**announce, 'installation':'8' * 64}, other)).json()
        self.assertNotEqual(distinct['device_id'], self.station)
        self.assertEqual([d['name'] for d in distinct['devices']], ['Lab', 'Lab'])
        invite = (await self.call('invite', {'name':'Sales','role':'sales'})).json()['code']
        def join_args(key, code):
            hashed = a.digest(key)
            return {'name':'Lab','code':code,'proof':hashed,'binding':a.digest(install + ':' + hashed)}
        await self.call('join', join_args(self.staff,invite))
        staff = (await self.call('presence',announce,'Bearer '+self.staff)).json()
        self.assertNotEqual(staff['device_id'], self.station)
        code = (await self.call('invite', {'person':staff['person']['id']})).json()['code']
        await self.call('join', join_args('5' * 64,code))
        staff_new = (await self.call('presence',announce,'Bearer '+'5' * 64)).json()
        self.assertEqual(staff['device_id'], staff_new['device_id'])
        self.assertEqual(staff_new['person']['role'], 'sales')
        older = await self.approve_station('3' * 64, install)
        newer = await self.approve_station('4' * 64, install)
        self.assertEqual((await self.call('presence',announce,newer)).json()['device_id'], self.station)
        self.assertEqual((await self.call('presence',announce,older)).status_code, 409)
        before_revoke = await self.approve_station('6' * 64, install)
        await self.call('revoke-device', {'device':self.station},newer)
        self.assertEqual((await self.call('presence',announce,before_revoke)).status_code, 409)
        after_revoke = await self.approve_station('9' * 64, install)
        self.assertEqual((await self.call('presence',announce,after_revoke)).json()['device_id'],self.station)

    async def test_presence_during_job_and_offline_queue(self):
        announce = {'installation':'7' * 64,'with_state':True}
        def station(state):
            return next(d for d in state['devices'] if d['id'] == self.station)
        def at(stamp):
            return patch('workspace.paseo_access.time.time', return_value=stamp)
        never = station((await self.api.get('/paseo/api/status',headers=self.headers)).json())
        self.assertEqual((never['online'], never['last_seen']), (False,None))
        data = {'device':self.station,'kind':'invoice_sample','dialog':'','request':'1'*32}
        job = (await self.call('job',data)).json()
        with at(1000):
            seen = station((await self.call('presence',announce)).json())
            lease = (await self.call('pulse',{'capabilities':['invoice_sample']})).json()['job']['lease']
        self.assertEqual((seen['online'], seen['last_seen']), (True,1000))
        with at(1089):
            active = (await self.call('presence',announce)).json()
        self.assertEqual(active['jobs'][0]['status'], 'running')
        with at(1178):
            self.assertTrue(station((await self.api.get('/paseo/api/status',headers=self.headers)).json())['online'])
        with at(1179):
            offline = station((await self.api.get('/paseo/api/status',headers=self.headers)).json())
        self.assertEqual((offline['online'],offline['last_seen']), (False,1089))
        self.assertEqual(self.store.read()['paseo']['jobs'][job['id']]['lease'],lease)

    async def test_ambiguous_reply_never_resends_and_archive_paginates(self):
        viewed = (await self.window()).json()
        original=httpx.AsyncClient
        calls=[]
        def telegram(request):
            calls.append(request);raise httpx.ReadTimeout('sensitive')
        args=[self.store,self.auth,self.lid,viewed['revision'],'answer','director']
        with patch.object(inbox.httpx,'AsyncClient',lambda **kw:original(transport=httpx.MockTransport(telegram))):
            self.assertEqual((await inbox.operator_reply(*args,window='1'*32))['status'],'unknown')
            self.assertEqual((await inbox.operator_reply(*args,window='1'*32))['status'],'unknown')
        self.assertEqual(len(calls),1)
        with self.store.transaction() as s:
            lead=s['leads'][self.lid]
            for i in range(100):
                inbox.append_message(self.store,lead,'operator',str(i),author='Somebody',department='sales')
        d=inbox.detail(self.store,self.auth,self.lid)
        p=inbox.detail(self.store,self.auth,self.lid,d['messages'][0]['seq'])
        self.assertEqual(len(d['messages']),40)
        self.assertTrue(p['has_more'])
        self.assertEqual(p['messages'][-1]['seq']+1,d['messages'][0]['seq'])
        self.assertEqual(p['messages'][0]['department'],'sales')

    async def test_takeover_during_model_and_fallback(self):
        original=httpx.AsyncClient
        deliveries=[]
        viewed=(await self.window()).json()
        async def upstream(r):
            if r.url.host=='hermes-client':
                await inbox.operator_reply(self.store,self.auth,self.lid,viewed['revision'],'from operator','sales',window='1'*32)
                return httpx.Response(200,json={'choices':[{'message':{'content':'late'}}]})
            if str(r.url).endswith('sendMessage'):
                deliveries.append(r)
            return httpx.Response(200,json={'ok':True})
        with patch.object(httpx,'AsyncClient',lambda **kw:original(transport=httpx.MockTransport(upstream))):
            await customer_replies.answer(self.store,self.lid)
        self.assertEqual(len(deliveries),1)
        self.assertIn(b'from operator',deliveries[0].content)
        deliveries.clear()
        await self.window(operation='close')
        self.receive(2,'next')
        async def unavailable(r):
            if r.url.host=='hermes-client':return httpx.Response(503)
            if str(r.url).endswith('sendMessage'):deliveries.append(r)
            return httpx.Response(200,json={'ok':True})
        with patch.object(httpx,'AsyncClient',lambda **kw:original(transport=httpx.MockTransport(unavailable))):
            await customer_replies.answer(self.store,self.lid)
        self.assertEqual(len(deliveries),1)
        self.assertEqual(inbox.detail(self.store,self.auth,self.lid)['messages'][-1]['text'],
                         customer_replies.ACK + '\n\n' + customer_contact.QUESTION)
        self.assertFalse(self.store.read()['memory_queue'])

    async def test_job_round_trip_and_ticket_revocation(self):
        data={'kind':'invoice_sample','device':self.station,'dialog':'','request':'1'*32}
        j=(await self.call('job',data)).json()
        self.assertEqual(j,(await self.call('job',data)).json())
        run=(await self.call('pulse',{'capabilities':['invoice_sample']})).json()['job']
        self.assertIsNone((await self.call('pulse',{'capabilities':['invoice_sample']})).json()['job'])
        path='/paseo/api/jobs/'+j['id']+'/pdf'
        pdf=b'%PDF-1.4\nsample\n%%EOF'
        self.assertEqual((await self.api.put(path,content=pdf,headers=self.headers)).status_code,409)
        self.assertEqual((await self.api.put(path,content=pdf,headers={**self.headers,'x-job-lease':run['lease']})).status_code,200)
        self.assertEqual((await self.api.get(path,headers=self.headers)).content,pdf)
        link=(await self.call('pdf-link',{'job':j['id']})).json()['path']
        self.assertEqual((await self.api.get(link)).content,pdf)
        await self.call('revoke-device',{'device':self.station})
        self.assertEqual((await self.api.get(link)).status_code,404)

    async def test_private_versions_survive_restart_and_recheck_access(self):
        output = {}
        def native(method, path, *, data=None, timeout=1):
            doc = path.split('/')[-1]
            self.assertTrue(doc.startswith('workspace-paseo-'))
            if method == 'PUT':
                output[doc] = bytes(data)
                return httpx.Response(200, json={'id':doc, 'sha256':files.digest(data)})
            return httpx.Response(200, content=output[doc])

        wid = (await self.call('open-workspace', {'dialog':self.lid})).json()['id']
        self.assertEqual((await self.call('open-workspace', {'dialog':self.lid})).json()['id'], wid)
        route = '/paseo/api/jobs/' + wid + '/versions'
        pdf, dwg = b'%PDF-1.4\nversion one\n%%EOF', b'AC1032original bytes'
        spec = {'series':'1'*64, 'name':'План.dwg', 'pdf':files.digest(pdf), 'dwg':files.digest(dwg)}
        async def reserve(body, auth=None):
            return await self.api.post(route, headers=auth or self.headers, json=body)
        first = (await reserve(spec)).json()['id']
        part = route + '/' + first + '/'
        self.assertEqual((await self.api.put(part+'pdf', headers=self.headers, content=b'changed')).status_code, 422)
        await self.api.put(part+'pdf', headers=self.headers, content=pdf)
        self.assertFalse(await files.transfer_one(self.store))
        self.assertEqual((await reserve(spec)).json()['missing'], ['dwg'])
        await self.api.put(part+'dwg', headers=self.headers, content=dwg)
        link = {'job':wid, 'version':first, 'format':'dwg'}
        self.assertEqual((await self.call('version-link', link)).status_code, 409)
        with patch.object(files, 'bridge', side_effect=httpx.ConnectError('offline')):
            self.assertTrue(await files.transfer_one(self.store))
        with self.store.transaction() as s:
            a.registry(s)['file_workspaces'][wid]['versions'][first]['retry_at'] = 0
        with patch.object(files, 'bridge', side_effect=native):
            await files.transfer_one(Store(self.store.root))
            self.assertEqual(len(output), 2)
            for kind, body in [('dwg',dwg), ('pdf',pdf)]:
                ticket = (await self.call('version-link', {**link,'format':kind})).json()['path']
                download = await self.api.get(ticket)
                self.assertEqual(download.content, body)
                self.assertIn('inline' if kind=='pdf' else 'attachment', download.headers['content-disposition'])
            self.assertEqual((await reserve(spec)).json()['missing'], [])
            other = (await self.call('open-workspace', {'dialog':self.lid,'workspace':'a'*64})).json()['id']
            duplicate = await self.api.post('/paseo/api/jobs/'+other+'/versions',headers=self.headers,json=spec)
            self.assertEqual(duplicate.json(), {'id':first, 'parts':{'pdf':spec['pdf'],'dwg':spec['dwg']}, 'missing':[]})
            self.assertEqual((await self.call('version-link',{**link,'job':other})).status_code,200)
            v2 = await reserve({**spec, 'dwg':files.digest(dwg+b'2')})
            self.assertNotEqual(v2.json()['id'], first)
        page = inbox.detail(self.store, self.auth, self.lid)
        self.assertEqual([(v['number'],v['state']) for v in page['files']], [(1,'ready'),(2,'receiving')])
        self.assertEqual(len(page['messages']), 1)
        self.assertEqual(await self.unread(), 1)
        from workspace.catalog import Catalog
        catalog = Catalog(self.store)
        with patch.object(catalog, 'request', new=AsyncMock(return_value={'items':[{'id':doc} for doc in output], 'total':2})):
            self.assertEqual(await catalog.sources(None), {})

        code = (await self.call('invite', {'name':'Staff','role':'sales'})).json()['code']
        await self.call('join', {'name':'Lab','proof':a.digest(self.staff),'code':code})
        staff = 'Bearer '+self.staff
        self.assertEqual((await self.call('version-link', link, staff)).status_code, 404)
        with self.store.transaction() as s:
            person, _ = a.identity(s, staff)
            s['leads'][self.lid]['paseo_assignee'] = person['id']
        self.assertEqual((await reserve(spec, {'authorization':staff})).status_code, 403)
        employee_ticket = (await self.call('version-link', link, staff)).json()['path']
        with self.store.transaction() as s:
            s['leads'][self.lid]['paseo_assignee'] = ''
        self.assertEqual((await self.api.get(employee_ticket)).status_code, 404)
        await self.call('revoke-device', {'device':self.station})
        self.assertEqual((await self.api.get(ticket)).status_code, 404)

    async def test_automatic_job_pdf_and_server_resources(self):
        with self.store.transaction() as s:
            _, device = a.identity(s,self.auth)
            device['verified'] = ['invoice_sample']
        job = (await self.call('job', {'kind':'invoice_sample','device':self.station,'dialog':self.lid,'request':'0'*32})).json()
        lease = (await self.call('pulse', {'capabilities':['invoice_sample']})).json()['job']['lease']
        sample = b'%PDF-1.4\ntraining\n%%EOF'
        result = await self.api.put('/paseo/api/jobs/'+job['id']+'/pdf',content=sample,headers={**self.headers,'x-job-lease':lease})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(inbox.detail(self.store,self.auth,self.lid)['files'][0]['state'], 'pending')
        result = await self.api.get('/paseo/api/resources')
        self.assertEqual(result.status_code, 401)
        with patch.object(files, 'bridge', side_effect=httpx.ConnectError('offline')):
            self.assertEqual((await self.api.get('/paseo/api/resources',headers=self.headers)).status_code,503)
        host = {'disk_total':1024,'disk_free':768,'measured_at':'2026-11-27T08:00:00Z',
                'containers':[{'name':'x-crm-ai-db-1','state':'exited','cpu_percent':None,'memory_used':None,'writable_bytes':32}]}
        with patch.object(files, 'bridge', return_value=httpx.Response(200,json=host)):
            self.assertEqual((await self.api.get('/paseo/api/resources',headers=self.headers)).json(),host)

    async def test_directory_uses_role_evidence_and_assignment(self):
        entities=[{'id':'1','canonical_name':'ООО «Ромашка»'},{'id':'2','canonical_name':'AutoCAD'}]
        facts=[{'id':'f','document_id':'d','text':'Заказчик: ООО «Ромашка». Проект подготовлен в AutoCAD.'}]
        rows=paseo_clients.from_evidence(entities,facts)
        self.assertIn('e-1',rows)
        self.assertNotIn('e-2',rows)
        from unittest.mock import AsyncMock
        with patch.object(paseo_clients.directory,'rows',AsyncMock(return_value=rows)):
            result=(await self.api.get('/paseo/api/clients',headers=self.headers)).json()
            self.assertIn('Проект',result[0]['summary'])
            overview=(await self.api.get('/paseo/api/clients?overview=true',headers=self.headers)).json()
            self.assertEqual(overview['cards'],result)
            self.assertEqual(set(overview['scan']),{'completed','total'})
            staff=await self.manager('b')
            restricted=(await self.api.get('/paseo/api/clients?overview=true',headers={'authorization':staff['auth']})).json()
            self.assertEqual(restricted,{'cards':[],'scan':None})
            r=await self.call('link-client',{'dialog':self.lid,'revision':1,'client':'e-1'})
            self.assertEqual(r.status_code,200)
            self.assertEqual(inbox.detail(self.store,self.auth,self.lid)['client'],'e-1')

    async def test_company_settings_permissions_aliases_and_revision(self):
        from workspace import parties
        path = '/paseo/api/companies'
        staff = await self.manager('b')
        director = await self.manager('c','director')
        self.assertEqual((await self.api.get(path)).status_code,401)
        config = (await self.api.get(path,headers=self.headers)).json()
        group = parties.Group(config)
        for name in ('ООО «ТопКлимат58»','Топ-Климат','TOPCLIMAT 58','ИП Борисов','Индивидуальный предприниматель Борисов'):
            self.assertTrue(group.own(name),name)
        for name in ('Борисов','ООО «Борисов»','ООО «ТопКлимат-Сервис»'):
            self.assertFalse(group.own(name),name)
        for method in ['get','post']:
            opts = {'json':config} if method=='post' else {}
            self.assertEqual((await getattr(self.api,method)(path,headers={'authorization':staff['auth']},**opts)).status_code,403)
        addition = {'name':'ООО «Сервис»','aliases':['Сервис Пензы'],'inn':'5801234567'}
        update = dict(config,companies=config['companies']+[addition])
        res = await self.api.post(path,headers={'authorization':director['auth']},json=update)
        self.assertEqual(res.status_code,200)
        saved = res.json()
        self.assertEqual(saved['revision'],config['revision']+1)
        self.assertEqual((await self.api.get(path,headers=self.headers)).json(),saved)
        self.assertEqual((await self.api.post(path,headers=self.headers,json=config)).status_code,409)
        self.assertEqual((await self.api.post(path,headers=self.headers,json=dict(saved,companies=[addition,addition]))).status_code,400)
        group = parties.Group(saved)
        self.assertTrue(group.own('Иное написание','5801234567'))
        self.assertFalse(group.own('ООО «Сервис»','5800000001'))
        for text,expected in [
                ('Заказчик: ООО «Сервис», Поставщик: ООО «Продавец»','purchase'),
                ('Покупатель: ООО «Внешнее»\nИсполнитель: Сервис Пензы','sale'),
                ('Заказчик: ИП Борисов; Поставщик: ТопКлимат58','internal'),
                ('Для ООО «ТопКлимат58» получен и проверен счет поставщика ООО «Пример».','purchase'),
                ('ПАО «Луч», филиал, — ключевой повторный клиент ООО «ТопКлимат58».','sale'),
                ('ООО «Луч» — поставщик ИП Борисов.','purchase'),
                ('ООО «Другая» не является клиентом ООО «Сервис».','unknown'),
                ('ООО «Сервис» является подрядчиком по договору.','sale'),
                ('Годовой отчёт. ТопКлимат — исполнитель и автор проекта.','sale'),
                ('Подготовлено КП от ООО «Сервис».','sale'),
                ('Подготовлено КП от ИП Борисов Иван Иванович.','unknown'),
                ('Нашли КП от ТопКлимат.pdf.','unknown'),
                ('Договор, поставщик ООО «Сервис», ИНН 5800000001.','unknown'),
                ('Счёт от ООО «Сервис». Для ИП Борисов получен счёт поставщика.','unknown'),
                ('В примечании встречаются ИП Борисов и ТопКлимат','unknown')]:
            self.assertEqual(parties.direction(group,parties.document_parties({},text),text),expected,text)
        self.assertEqual(parties.direction(group,parties.document_parties({'buyer_inn':'5801234567'},'')),'purchase')

    async def test_client_roles_exclude_files_group_and_reversed_relation(self):
        names=['PDF','XLSX','AutoCAD','ООО «ТОПКЛИМАТ58»','ИП Борисов','ПАО «Т Плюс»','ООО «Другая»','Алферьевка']
        entities=[{'id':str(i),'canonical_name':name} for i,name in enumerate(names)]
        texts=['Отправили заказчику PDF.','Заказчику XLSX-файл не отправлялся.','Клиент: AutoCAD.',
               'Проект/клиент Алферьевка','Заказчик: ООО «ТОПКЛИМАТ58».','Покупатель: ИП Борисов.',
               'ПАО «Т Плюс», Пензенский филиал, — ключевой повторный клиент ООО «ТОПКЛИМАТ58».',
               'ООО «Другая» — клиент ПАО «Т Плюс».']
        rows=paseo_clients.from_evidence(entities,[{'id':str(i),'text':t} for i,t in enumerate(texts)])
        self.assertEqual([r['name'] for r in rows.values()],['ПАО «Т Плюс»'])

    async def test_directory_checks_original_parties_and_refreshes_on_group_change(self):
        from workspace import parties
        names=['ООО «Луч»','ООО «Снабжение»','PDF','ИП Борисов','ООО «Неверная»']
        docs={
            'sale':('Покупатель: ООО «Луч»; Поставщик: ИП Борисов', {}),
            'purchase':('Покупатель: ТопКлимат58; Поставщик: ООО «Снабжение»', {'client':'ТопКлимат58'}),
            'bad':('Заказчику PDF передан в работу.',{'customer':'PDF','object':'работу'}),
            'hallucination':('Накладная передана для сверки.',{}),
        }
        async def upstream(req):
            path=req.url.path
            if path.endswith('/entities'):
                items=[{'id':str(i),'canonical_name':n} for i,n in enumerate(names)]
            elif path.endswith('/memories/list'):
                items=[{'id':k,'document_id':k,'text':'Клиент: ООО «Неверная»'} for k in docs]
            elif path.endswith('/documents'):
                items=[{'id':k,'document_metadata':meta} for k,(_,meta) in docs.items()]
            else:
                k=path.rsplit('/',1)[-1]
                raw,meta=docs[k]
                return httpx.Response(200,json={'id':k,'bank_id':'x-crm-ai','original_text':raw,'document_metadata':meta})
            return httpx.Response(200,json={'items':items,'total':len(items)})
        directory=paseo_clients.Directory()
        client_class=httpx.AsyncClient
        with patch.object(paseo_clients.httpx,'AsyncClient',side_effect=lambda **kw:client_class(transport=httpx.MockTransport(upstream))):
            config=parties.settings()
            self.assertEqual([r['name'] for r in (await directory.rows(config)).values()],['ООО «Луч»'])
            self.assertEqual(list(directory.references['e-0']),['sale'])
            updated=dict(config,companies=config['companies']+[{'name':'ООО «Луч»','inn':'','aliases':[]}])
            self.assertEqual(await directory.rows(updated),{})

    async def test_project_sources_dates_and_roles(self):
        from workspace import paseo_memory as memory
        staff = await self.manager('b')
        director = await self.manager('c', 'director')
        office, warehouse = '1'*32, '2'*32
        client = 'e-test'
        with self.store.transaction() as s:
            for pid, doc in [(office,'office'),(warehouse,'warehouse')]:
                memory.projects(s)[pid] = {'id':pid,'client':client,'name':doc,'documents':[doc]}
            s['leads'][self.lid].update(paseo_client=client,paseo_project=office,paseo_assignee=staff['person'])
        records = {}
        for num, (pid, doc, day, amount) in enumerate([
                (office,'office','10',100), (office,'office','14',110), (warehouse,'warehouse','14',900)],1):
            fid = f'00000000-0000-4000-8000-{num:012d}'
            records[fid] = {'id':fid,'document_id':doc,'chunk_id':doc+'-'+day,'type':'world',
                            'occurred_start':'2026-05-'+day,'tags':['xcrm-object:'+pid],
                            'text':f'Вентилятор M1 · {amount}'}
        async def upstream(req):
            path = req.url.path
            if path.endswith('/memories/recall'):
                body=json.loads(req.content)
                self.assertEqual(body['tags_match'],'all_strict')
                self.assertEqual(body['tags'],['xcrm-object:'+office])
                # Simulate extra results from other dates and even a faulty upstream tag filter.
                return httpx.Response(200,json={'results':list(records.values())})
            key=path.rsplit('/',1)[1]
            if '/memories/' in path:
                return httpx.Response(200,json=records[key])
            if '/documents/' in path:
                pid=office if key=='office' else warehouse
                return httpx.Response(200,json={'bank_id':'x-crm-ai','id':key,'tags':['xcrm-object:'+pid]})
            if '/chunks/' in path:
                fact=next(f for f in records.values() if f['chunk_id']==key)
                return httpx.Response(200,json={'chunk_id':key,'bank_id':'x-crm-ai','document_id':fact['document_id'],
                                                'chunk_text':'Исходный текст. '+fact['text'],'chunk_index':0})
            self.fail('unexpected test route')
        client_class=httpx.AsyncClient
        def connection(**kwargs):
            return client_class(transport=httpx.MockTransport(upstream),**kwargs)
        q={'client':client,'project':office,'mode':'recall','query':'Цена M1','from':'2026-05-12','to':'2026-05-15'}
        with patch.object(memory.httpx,'AsyncClient',side_effect=connection):
            for auth in (staff['auth'], director['auth']):
                res=await self.call('memory/query',q,auth)
                self.assertEqual(res.status_code,200)
                self.assertEqual([v['excerpt'] for v in res.json()['sources']],['Исходный текст. Вентилятор M1 · 110'])
            denied=await self.call('memory/query',dict(q,project=warehouse),staff['auth'])
            self.assertEqual(denied.status_code,404)
            self.assertEqual((await self.call('memory/query',dict(q,to='2026-05-01'),staff['auth'])).status_code,400)
            with self.store.transaction() as s:
                s['leads'][self.lid]['paseo_assignee']='owner'
            self.assertEqual((await self.call('memory/query',q,staff['auth'])).status_code,404)

    async def test_client_file_tickets_follow_evidence_and_current_order_permissions(self):
        from workspace import paseo_originals as originals
        from workspace import paseo_memory as memory
        staff = await self.manager('b')
        client, other, pid = 'c-one', 'c-two', '1'*32
        payloads = {}
        manifest = []
        def native(name, data):
            sha = files.digest(data)
            doc_id = 'file-'+sha
            manifest.append(dict(id=doc_id, name=name, size=len(data), sha256=sha))
            payloads[doc_id] = data
            return doc_id
        pdf = native('КП для «Офиса».pdf', b'%PDF-1.7\nreal fixture')
        sheet = native('Смета офиса.xlsx', b'PK\x03\x04workbook fixture')
        adjacent = native('Склад.pdf', b'%PDF-1.7\nother')
        direct = native('Договор.docx', b'PK\x03\x04direct')
        native('КП.pdf', b'%PDF-1.4\ncopy1')
        native('КП.pdf', b'%PDF-1.4\ncopy2')
        a_text, b_text = 'Заказчик Альфа', 'Заказчик Бета'
        text = f'1. {a_text}, «КП для «Офиса».pdf», {sheet}, «КП.pdf», «Утраченное КП.docx».\n2. {b_text}, {adjacent}.'
        docs = {'note': dict(original_text=text, content_hash='rev', id='note', bank_id=memory.BANK),
                direct: dict(original_text='Договор', content_hash='direct', id=direct, bank_id=memory.BANK),
                pdf: dict(original_text='КП', content_hash='project-rev', id=pdf, bank_id=memory.BANK,
                          tags=['xcrm-object:'+pid])}
        def note_ref(phrase):
            start = text.index(phrase)
            return dict(document_id='note', content_hash='rev', field='text', span=[start,start+len(phrase)], text=phrase)
        references = {client:{'note':note_ref(a_text), direct:dict(document_id=direct,content_hash='direct')},
                      other:{'note':note_ref(b_text)}}
        async def bridge(method, path, *, data=None, **kw):
            if (method,path) == ('GET','originals'):
                return httpx.Response(200,json=manifest)
            self.assertEqual((method,path),('POST','original'))
            return httpx.Response(200,content=payloads[data.decode()])
        self.enterContext(patch.object(originals.files,'bridge',side_effect=bridge))
        self.enterContext(patch.object(originals.directory,'for_state',AsyncMock(return_value={client:{},other:{}})))
        self.enterContext(patch.object(originals.directory,'references',references))
        self.enterContext(patch.object(originals.client_index,'original',AsyncMock(side_effect=lambda c,item:docs.get(item['id']))))
        with self.store.transaction() as s:
            memory.projects(s)[pid] = {'id':pid,'client':client,'documents':[pdf],'source_hashes':{pdf:'project-rev'}}
            s['leads'][self.lid].update(paseo_assignee=staff['person'],paseo_client=client,paseo_project=pid)
        async def listing(auth=self.auth, **scope):
            return await self.call('client-files',{'client':client,**scope},auth)
        self.assertEqual((await self.api.post('/paseo/api/client-files',json={'client':client})).status_code,401)
        page = (await listing()).json()
        paths = {r['name']:r['path'] for r in page['files']}
        self.assertEqual(set(paths), {'КП для «Офиса».pdf','Смета офиса.xlsx','Договор.docx'})
        self.assertEqual({m['name']:m['reason'] for m in page['mentions']},
                         {'КП.pdf':'ambiguous','Утраченное КП.docx':'missing'})
        for name, identifier in [('КП для «Офиса».pdf',pdf),('Смета офиса.xlsx',sheet),('Договор.docx',direct)]:
            read = await self.api.get(paths[name])
            self.assertEqual(read.content,payloads[identifier])
            self.assertIn('inline' if identifier==pdf else 'attachment',read.headers['content-disposition'])
            self.assertIn('no-store',read.headers['cache-control'])
        self.assertEqual((await self.api.get(paths['Договор.docx'].replace('/original/','/result/'))).status_code,404)
        second = (await listing(client=other)).json()
        self.assertEqual([r['name'] for r in second['files']],['Склад.pdf'])
        self.assertEqual((await listing(staff['auth'],client=other)).status_code,404)
        scoped = (await listing(staff['auth'],dialog=self.lid)).json()
        self.assertEqual([r['name'] for r in scoped['files']],['КП для «Офиса».pdf'])
        ticket = scoped['files'][0]['path']
        self.assertEqual((await self.api.get(ticket)).content,payloads[pdf])
        with self.store.transaction() as s:
            s['leads'][self.lid].pop('paseo_project')
        self.assertEqual((await self.api.get(ticket)).status_code,404)
        docs['note']['content_hash'] = 'revised'
        self.assertEqual((await self.api.get(paths['Смета офиса.xlsx'])).status_code,404)
        payloads[direct] = b'corrupt'
        self.assertEqual((await self.api.get(paths['Договор.docx'])).status_code,404)
        with self.store.transaction() as s:
            a.registry(s)['tickets'][a.digest(paths['КП для «Офиса».pdf'].split('/')[-1])]['until'] = 0
        self.assertEqual((await self.api.get(paths['КП для «Офиса».pdf'])).status_code,404)

    def test_distinct_recipient_rows_survive_merging_and_text_only_files_stay_unlinked(self):
        from workspace import paseo_originals as originals
        a_id, b_id, c_id = ('file-'+c*64 for c in 'abc')
        raw = f'1. Первая отправка {a_id}\n2. Новая отправка {b_id}\n3. Общая отправка {c_id}'
        doc = dict(id='mail', content_hash='rev', original_text=raw)
        manifest = [dict(id=k, name=n, size=100, sha256=k[5:]) for k,n in [
            (a_id,'Венткамера.pdf'),(b_id,'Замена оборудования.pdf'),(c_id,'Гостиница.pdf')]]
        matches = originals.Matches(manifest)
        def ref(word):
            start = raw.index(word)
            return dict(field='text', span=[start,start+len(word)], text=word, content_hash='rev')
        common = ref('Общая отправка')
        combined = paseo_clients.combine_locations(paseo_clients.combine_locations(ref('Первая'),ref('Новая')),common)
        matches.customer_source(doc,combined,[common['span']])
        self.assertEqual(set(matches.found), {a_id,b_id})
        lost = {'id':'file-'+'0'*64, 'content_hash':'rev', 'original_text':'«Гостиница.pdf»',
                'document_metadata':{'filename':'Гостиница.pdf'}}
        matches.customer_source(lost,{'content_hash':'rev'},[])
        self.assertNotIn(c_id,matches.found)
        self.assertEqual(matches.unresolved(),[{'name':'Гостиница.pdf','reason':'missing'}])

    async def test_summary_with_foreign_evidence_is_withheld(self):
        from workspace import paseo_memory as memory
        project={'id':'a'*32,'name':'Офис','client':'e-example','documents':['office']}
        ids=['00000000-0000-4000-8000-000000000001','00000000-0000-4000-8000-000000000002']
        model={'content':'A generated answer', 'last_refreshed_at':'2026-05-14T12:00:00Z',
               'tags':[memory.scope(project)],'trigger':{'tags_match':'all_strict'},
               'reflect_response':{'based_on':{'world':[{'id':i,'type':'world'} for i in ids]}}}
        good={'source':'s','page':1,'fact':'f','excerpt':'подлинная строка','date':'','title':'КП'}
        with patch.object(memory,'read',AsyncMock(return_value=model)), patch.object(memory,'evidence',AsyncMock(side_effect=[good,None])):
            result=await memory.project_summary(None,project)
            self.assertEqual((result['summary'],result['sources']),('',[]))

    async def test_signed_corporate_events_refresh_directory(self):
        from workspace import memory_events
        endpoint='/internal/paseo/memory-event'
        with patch.object(memory_events,'signing_key',return_value='synthetic-event-secret'):
            for bank, valid, expected in [('x-crm-ai',False,403),('x-crm-ai-client',True,200),('x-crm-ai',True,200)]:
                body=json.dumps({'bank_id':bank,'event':'retain.completed','status':'completed'}).encode()
                headers={'x-hindsight-signature':memory_events.signature(body) if valid else 'bad'}
                before=paseo_clients.directory.generation
                res=await self.api.post(endpoint,content=body,headers=headers)
                self.assertEqual(res.status_code,expected)
                self.assertEqual(paseo_clients.directory.generation-before,int(bank=='x-crm-ai' and valid))

    async def test_archive_keeps_unidentified_buyers_and_source_revisions_separate(self):
        from workspace import paseo_memory as memory
        staff = await self.manager('b')
        named, unnamed = '1'*32, '2'*32
        for pid, client, buyer in [(named, 'a-example', 'ООО «Пример»'), (unnamed, '', '')]:
            with self.store.transaction() as s:
                memory.projects(s)[pid] = {'id': pid, 'client': client, 'customer_name': buyer, 'name': 'Объект '+pid[0],
                                            'documents': ['doc'+pid[0]], 'source_hashes': {'doc'+pid[0]: 'rev-a'}}
        with self.store.transaction() as s:
            s['leads'][self.lid].update(paseo_assignee=staff['person'], paseo_client='', paseo_project=unnamed)
            unknown = memory.projects(s)[unnamed]
        row = {'source': 's', 'project': unnamed, 'title': 'КП', 'site': 'Объект 2', 'buyer': '',
               'reason': 'linked', 'private_field': 'internal'}
        (self.store.root/'project-reconciliation.json').write_text(json.dumps({'updated': '2026-05-14', 'documents': [row]}))
        self.assertEqual((await self.api.get('/paseo/api/archive')).status_code, 401)
        headers = {'authorization': staff['auth']}
        for path in ('/paseo/api/archive', '/paseo/api/archive/'+unnamed):
            self.assertEqual((await self.api.get(path,headers=headers)).status_code, 403)
        listed = (await self.api.get('/paseo/api/archive',headers=self.headers)).json()
        self.assertEqual([p['id'] for p in listed['projects']], [unnamed])
        self.assertNotIn('private_field', listed['documents'][0])
        with patch.object(paseo_clients.directory,'rows',AsyncMock(return_value={})):
            clients = (await self.api.get('/paseo/api/clients',headers=self.headers)).json()
            self.assertEqual([c['id'] for c in clients], ['a-example'])
            self.assertEqual((await self.api.get('/paseo/api/clients',headers=headers)).json(), [])
        query = {'client':'','project':unnamed,'mode':'recall','query':'Состояние'}
        self.assertEqual((await self.call('memory/query',query,staff['auth'])).status_code, 404)
        doc = {'id':'doc2','bank_id':memory.BANK,'tags':[memory.scope(unknown)],'content_hash':'rev-a'}
        self.assertTrue(memory.admitted(doc,unknown))
        self.assertFalse(memory.admitted(dict(doc,content_hash='rev-b'),unknown))

    async def test_only_verified_tag_edit_preserves_checked_catalog_revision(self):
        from workspace import catalog_revisions as revisions
        from workspace.catalog import Catalog
        catalog = Catalog(self.store)
        original = {'id':'source','bank_id':'x-crm-ai','updated_at':'2026-11-01T12:00:00Z','content_hash':'h','original_text':'Пример КП',
                    'document_metadata':{'type':'quote'}}
        tagged = dict(original, updated_at='2026-11-03T12:00:00+00:00', tags=['xcrm-object:abc'])
        async with revisions.source_lock(self.store, write=True):
            revisions.remember(self.store, original, tagged)
        async def current(doc):
            with patch.object(catalog,'request',AsyncMock(return_value={'items':[doc],'total':1})):
                return (await catalog.sources(None))['source']
        self.assertEqual(await current(tagged), revisions.native(original))
        other = dict(original, id='other', updated_at='2026-11-02T12:00:00Z')
        async def listing(doc):
            with patch.object(catalog,'request',AsyncMock(return_value={'items':[doc,other],'total':2})):
                return list(await catalog.sources(None))
        self.assertEqual(await listing(tagged), ['other','source'])
        later = dict(tagged, updated_at='2026-11-04T12:00:00Z')
        self.assertEqual(await current(later),revisions.native(later))
        self.assertEqual(await listing(later), ['source','other'])
        for different in [dict(later,original_text='Другое КП'),dict(later,document_metadata={}),dict(later,bank_id='other')]:
            revisions.remember(self.store, tagged, different)
            self.assertEqual(await current(different),revisions.native(different))

    async def test_archive_section_reads_only_reviewed_span_of_current_parent(self):
        from workspace import paseo_memory as memory
        section = {'parent':'combined','hash':'rev','span':[6,12]}
        parent = {'bank_id':memory.BANK,'content_hash':'rev','original_text':'first second third'}
        with patch.object(memory,'read',AsyncMock(return_value=parent)):
            self.assertEqual(await memory.archive_passage(None,section),'second')
            self.assertIsNone(await memory.archive_passage(None,dict(section,span=[6,400])))
            self.assertIsNone(await memory.archive_passage(None,dict(section,hash='old')))

