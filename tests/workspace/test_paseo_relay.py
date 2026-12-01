import base64
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx
from fastapi import HTTPException

os.environ.setdefault('WORKSPACE_DATA', tempfile.mkdtemp(prefix='relay-tests-'))
from workspace import app, paseo_relay as relay
from workspace.state import Store


class RelayTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.acl = set()
        self.killed = []
        self.run = patch.object(relay, 'command', side_effect=self.socket).start()
        self.addCleanup(patch.stopall)

    def socket(self, line):
        if line == 'show acl #100':
            return '\n'.join('0x1 ' + key for key in self.acl)
        if line == 'show stat':
            return '# pxname,svname,status,scur\n' + '\n'.join(f'slot_{p},relay,UP,2' for p in relay.PORTS)
        if line.startswith('add acl #100 '): self.acl.add(line.split()[-1])
        elif line.startswith('del acl #100 '): self.acl.remove(line.split()[-1])
        elif line.startswith('shutdown sessions server '): self.killed.append(line.split()[-1])
        else: raise AssertionError(line)
        return ''

    def slot(self, port=17443):
        return dict(port=port, revision=0, enabled=True, label='Test', server_id='srv_example',
                    public_key=base64.b64encode(bytes(range(32))).decode())

    def test_isolation_disable_and_restart(self):
        self.assertEqual(len(relay.control(self.root)['slots']),5)
        one = self.slot()
        two = dict(self.slot(17444), server_id='srv_second')
        relay.control(self.root, one)
        relay.control(self.root, two)
        self.acl.clear()  # A fresh HAProxy starts with no authorizations.
        self.assertTrue(relay.control(self.root)['synchronized'])
        self.assertEqual(self.acl, {'17443/srv_example','17444/srv_second'})
        changed = dict(one, revision=1, enabled=False)
        with patch.object(relay,'command',side_effect=OSError):
            self.assertFalse(relay.control(self.root,changed)['synchronized'])
        relay.control(self.root)
        self.assertEqual(self.killed, ['slot_17443/relay'])
        self.assertEqual(self.acl, {'17444/srv_second'})
        self.assertNotIn('password', (self.root/'paseo-relay.json').read_text())

    def test_conflicts_and_input_validation(self):
        one = self.slot()
        relay.control(self.root,one)
        for invalid, status in [(one,409),(self.slot(17444),409),(dict(one,port=4000),400),
                                (dict(one,revision=1,public_key='invalid'),400),
                                (dict(one,revision=1,password='never retained'),400)]:
            with self.subTest(status=status), self.assertRaises(HTTPException) as error:
                relay.control(self.root,invalid)
            self.assertEqual(error.exception.status_code,status)
        self.assertEqual(self.acl,{'17443/srv_example'})


class RelayRoutes(unittest.IsolatedAsyncioTestCase):
    async def test_only_owner_or_full_person(self):
        with tempfile.TemporaryDirectory() as temp:
            store=Store(Path(temp))
            store.initialize()
            with patch.object(app,'store',store), patch.object(relay,'command',side_effect=OSError):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url='https://test') as api:
                    self.assertEqual((await api.get('/board/api/relay')).status_code,401)
                    self.assertEqual((await api.get('/paseo/api/relay')).status_code,401)
                    headers={'Remote-User':app.OWNER,'X-Workspace-Proxy':store.read()['board_key']}
                    listing=await api.get('/board/api/relay',headers=headers)
                    self.assertEqual(len(listing.json()['slots']),5)
                    self.assertEqual((await api.post('/board/api/relay',headers=headers,json={})).status_code,403)
                    with patch.object(relay.paseo_access,'identity',return_value=({'role':'sales'},{})):
                        self.assertEqual((await api.get('/paseo/api/relay')).status_code,403)
                    slot=dict(port=17443,revision=0,label='Test PC',enabled=True,
                              server_id='srv_route_test',public_key=base64.b64encode(bytes(32)).decode())
                    with patch.object(relay.paseo_access,'identity',return_value=({'role':'director'},{})):
                        saved=await api.post('/paseo/api/relay',json=slot)
                    self.assertEqual(saved.status_code,200)
                    self.assertTrue(saved.json()['slots'][0]['enabled'])
                    saved=await api.post('/board/api/relay',headers={**headers,'Origin':app.ORIGIN},
                                         json={**slot,'revision':1,'enabled':False})
                    self.assertEqual(saved.status_code,200)
                    self.assertFalse(saved.json()['slots'][0]['enabled'])
