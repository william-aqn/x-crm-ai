import os
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

os.environ.setdefault('WORKSPACE_DATA', tempfile.mkdtemp(prefix='paseo-agenda-tests-'))
from panel_i18n import board_text
from workspace import app, paseo_access as access
from workspace.state import Store, manager_create


class AgendaTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store = Store(Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.store.initialize()
        self.enterContext(patch.object(app, 'store', self.store))
        self.dav = self.enterContext(patch.object(app, 'DAV')).return_value
        self.dav.events.return_value = []
        self.api = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app.app), base_url=app.ORIGIN))
        self.owner, self.staff = 'a' * 64, 'b' * 64
        with self.store.transaction() as s:
            access.register_owner(s, access.digest(self.owner), 'Desk', 'integrator')
            office = access.registry(s)
            person = {'id': 'employee', 'name': 'Test employee', 'role': 'sales'}
            office['people']['employee'] = person
            access.register_device(office, access.digest(self.staff), person, 'Desk 2', 'sales')
            self.personal = manager_create(s, 'Private calendar')['id']
            s['leads']['lead'] = {'id': 'lead', 'name': 'Synthetic customer', 'chat_id': 'synthetic-private-chat',
                                  'messages': [{'text': 'message'}], 'status': 'new', 'needs_attention': True,
                                  'reply': {'status': 'sent', 'private_test_key': 'secret'}, 'inbox_revision': 2}

    def headers(self, token):
        return {'Authorization': 'Bearer ' + token}

    async def read(self, token=None, **params):
        return await self.api.get('/paseo/api/agenda', params={'day': '2026-11-27', **params},
                                  headers=self.headers(token or self.owner))

    async def post(self, kind, data, token=None, key=None):
        return await self.api.post('/paseo/api/agenda/action', headers=self.headers(token or self.owner),
                                   json={'kind': kind, 'data': data, 'request_id': key or secrets.token_hex(16)})

    async def test_shared_records_dates_permissions_and_retries(self):
        self.assertEqual((await self.read('z' * 64)).status_code, 401)
        self.assertEqual((await self.read(days=3)).status_code, 400)
        self.assertEqual((await self.read(self.staff)).json()['managers'], [])
        self.assertEqual((await self.read(self.staff)).json()['leads'], [])
        self.assertEqual((await self.read(self.staff, manager='team')).status_code, 403)
        self.assertEqual((await self.post('calendar_link', {'person': 'employee', 'manager': self.personal},self.staff)).status_code, 403)
        self.assertEqual((await self.post('calendar_link', {'person': 'employee', 'manager': self.personal})).status_code, 200)
        task = {'manager': self.personal, 'title': 'New task', 'due': '2026-11-26T10:00:00+03:00'}
        key = secrets.token_hex(16)
        for _ in range(2):
            self.assertEqual((await self.post('task_create', task, self.staff, key)).status_code, 200)
        self.assertEqual((await self.post('task_create', {**task, 'title': 'Different'}, self.staff, key)).status_code, 409)
        self.assertEqual((await self.post('task_create', {**task,'manager':'team'}, self.staff)).status_code, 403)
        team = {**task, 'manager': 'team', 'title': 'Team only', 'due':'2026-11-28T00:00:00+03:00'}
        self.assertEqual((await self.post('task_create', team)).status_code, 200)
        personal = (await self.read(self.staff)).json()
        self.assertEqual([m['id'] for m in personal['managers']], [self.personal])
        self.assertIsNone(personal['memory_pending'])
        self.assertEqual([t['title'] for t in personal['tasks']], ['New task'])
        self.assertEqual(len((await self.read()).json()['tasks']),1)
        self.assertEqual(len((await self.read(days=7)).json()['tasks']),2)
        board = app.agenda('2026-11-27', 7)
        other = next(t for t in board['tasks'] if t['title']=='Team only')
        self.assertEqual((await self.post('task_complete',{'id':other['id']},self.staff)).status_code,404)
        self.assertEqual((await self.post('task_complete',{'id':personal['tasks'][0]['id']},self.staff)).status_code,200)
        self.assertEqual((await self.read(self.staff)).json()['tasks'], [])
        public = (await self.read()).json()
        self.assertNotIn('synthetic-private-chat', str(public))
        self.assertNotIn('private_test_key', str(public))
        self.assertEqual(set(public['managers'][0]), {'id','name','archived'})

    async def test_deal_conflict_handoff_and_assistant_scope(self):
        form = {'manager':'team','name':'Quote','stage':'new','client':'Customer','notes':'draft'}
        self.assertEqual((await self.post('deal_save', form)).status_code,200)
        old = (await self.read()).json()['deals'][0]
        updated = {**form, 'id':old['id'], 'revision':old['updated_at'], 'name':'Revised quote','stage':'quoted'}
        self.assertEqual((await self.post('deal_save', updated)).status_code,200)
        self.assertEqual((await self.post('deal_save', updated)).status_code,409)
        self.assertEqual(len(self.store.read()['deals']),1)
        self.assertEqual((await self.post('calendar_link', {'person':'employee','manager':self.personal})).status_code,200)
        self.assertEqual((await self.post('deal_save',{**updated,'manager':self.personal},self.staff)).status_code,404)
        self.assertEqual((await self.post('deal_save',{**form,'name':'Revised quote','manager':self.personal},self.staff)).status_code,409)
        self.assertEqual((await self.post('lead_seen',{'id':'lead','revision':2},self.staff)).status_code,404)
        op={'id':'lead','revision':2,'manager':self.personal,'person':'employee'}
        self.assertEqual((await self.post('lead_handoff',op)).status_code,200)
        self.assertEqual((await self.post('lead_handoff',op)).status_code,409)
        lead = (await self.read(self.staff)).json()['leads'][0]
        self.assertEqual((lead['id'],lead['status'],lead['assignee']),('lead','manager','employee'))
        self.assertEqual((await self.post('lead_seen',{'id':'lead','revision':lead['revision']},self.staff)).status_code,200)
        self.assertEqual((await self.api.post('/paseo/api/agenda/assistant',headers=self.headers(self.staff),json={})).status_code,403)
        self.assertEqual((await self.api.post('/paseo/api/agenda/assistant',headers=self.headers(self.owner),json={})).status_code,400)
        self.assertEqual((await self.post('manager_archive', {'name':'team'})).status_code,400)

    async def test_event_writes_keep_calendar_and_etag(self):
        data={'manager':self.personal,'title':'Review','start':'2026-11-27T13:00:00+03:00','end':'2026-11-27T14:00:00+03:00',
              'location':'','description':'','all_day':False}
        self.assertEqual((await self.post('event_save',data,self.staff)).status_code,403)
        key=secrets.token_hex(16)
        for _ in range(2):
            self.assertEqual((await self.post('event_save',data,key=key)).status_code,200)
        self.dav.save.assert_called_once()
        resource=self.dav.save.call_args.kwargs['create_resource']
        self.assertTrue(resource.endswith('.ics'))
        edit={**data,'resource':resource,'etag':'"v1"'}
        self.assertEqual((await self.post('event_save',edit)).status_code,200)
        self.assertEqual(self.dav.save.call_args.kwargs['etag'],'"v1"')
        self.assertEqual((await self.post('event_save',{**data,'resource':resource})).status_code,400)
        self.dav.save.side_effect = ValueError(board_text('calendar.conflict'))
        conflict = await self.post('event_save', edit)
        self.assertEqual((conflict.status_code, conflict.json()['detail']), (409, 'agenda_conflict'))
        delete={'manager':self.personal,'resource':resource,'etag':'"v1"'}
        self.assertEqual((await self.post('event_delete',delete)).status_code,200)
        self.assertEqual(self.dav.delete.call_args.kwargs,{'resource':resource,'etag':'"v1"','single_only':True})
