import hashlib
import os
import tempfile
import time
import unittest
import uuid
from pathlib import Path

import httpx
from fastapi import FastAPI

os.environ.setdefault('WORKSPACE_DATA', tempfile.mkdtemp(prefix='workspace-tests-'))
from workspace import audio_share as audio, paseo_access as access
from workspace.app import body_limit, json_body
from workspace.state import Store


class AudioShareTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name))
        app = FastAPI()
        app.include_router(audio.router(lambda: self.store, json_body))
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://xcrm.test')
        self.addAsyncCleanup(self.client.aclose)
        self.station = {'Authorization': 'Bearer ' + '1'*64}
        self.other = {'Authorization': 'Bearer ' + '2'*64}
        self.phone = {'Authorization': 'Bearer ' + '3'*64}
        with self.store.transaction() as s:
            for value in ('1', '2'):
                access.register_owner(s, access.digest(value*64), 'station '+value, 'integrator')
        response = await self.client.post(audio.API + '/settings', headers=self.station, json={'action':'pair'})
        self.code = response.json()['code']
        self.assertEqual((await self.pair()).status_code, 200)

    def pair(self):
        return self.client.post(audio.BASE + '/pair', json={'code':self.code, 'secret':'3'*64})

    async def upload(self, key, body=b'RIFF0000WAVEdata', ext='wav', headers=None):
        return await self.client.put(audio.BASE+'/uploads/'+key, content=body,
            headers={**(self.phone if headers is None else headers), 'X-Audio-Format':ext})

    async def test_share_delivery_is_bound_retryable_and_mode_is_frozen(self):
        key, data = str(uuid.uuid4()), b'RIFF0000WAVE'+bytes(8*1024*1024)
        self.assertEqual((await self.pair()).status_code, 403)
        self.assertEqual((await self.upload(key, headers={})).status_code, 401)
        self.assertEqual((await self.upload(key, b'not audio')).status_code, 415)
        self.assertGreater(body_limit(audio.BASE+'/uploads/'+key), len(data))
        self.assertEqual((await self.upload(key,data)).json()['mode'], 'local')
        await self.client.post(audio.API+'/settings',headers=self.station,json={'action':'mode','mode':'attachment'})
        self.assertEqual((await self.upload(key,data)).json()['mode'],'local')
        self.assertEqual((await self.upload(str(uuid.uuid4()),b'0000ftyp3gp4', '3gp')).json()['mode'],'attachment')
        self.assertIsNone((await self.client.post(audio.API+'/claim',headers=self.other)).json()['job'])
        job = (await self.client.post(audio.API+'/claim',headers=self.station)).json()['job']
        self.assertEqual(job['id'], key)
        self.assertEqual(job['sha'], hashlib.sha256(data).hexdigest())
        path=audio.API+'/'+key
        lease={**self.station, 'X-Job-Lease':job['lease']}
        self.assertEqual((await self.client.get(path+'/file',headers={**self.other,'X-Job-Lease':job['lease']})).status_code,404)
        self.assertEqual((await self.client.get(path+'/file',headers=self.phone)).status_code,401)
        self.assertEqual((await self.client.get(path+'/file',headers=lease)).content,data)
        self.assertEqual((await self.client.post(path+'/update',headers=lease,json={'error':'no_speech'})).status_code,200)
        await self.client.post(audio.BASE+'/jobs/'+key+'/retry',headers=self.phone)
        next_job=(await self.client.post(audio.API+'/claim',headers=self.station)).json()['job']
        self.assertNotEqual(job['lease'],next_job['lease'])
        self.assertEqual((job['attempt'],next_job['attempt']), (0, 1))
        self.assertEqual((await self.client.post(path+'/update',headers=lease,json={'renew':True})).status_code,409)
        lease['X-Job-Lease']=next_job['lease']
        await self.client.post(path+'/update',headers=lease,json={'agent':key,'server':'station_a'})
        self.assertFalse((audio.directory(self.store)/key).exists())
        self.assertEqual((await self.upload(key,data)).json()['state'],'chat')

    async def test_revocation_limits_and_expiry(self):
        from unittest.mock import patch
        key=str(uuid.uuid4())
        with patch.object(audio,'MAX_BYTES',16):
            self.assertEqual((await self.upload(key,b'RIFF0000WAVE'+bytes(8))).status_code,413)
        self.assertEqual(list(audio.directory(self.store).iterdir()),[])
        await self.upload(key)
        await self.client.post(audio.API+'/settings',headers=self.station,json={'action':'revoke'})
        self.assertEqual((await self.client.get(audio.BASE+'/jobs/'+key,headers=self.phone)).status_code,401)
        self.assertIsNone((await self.client.post(audio.API+'/claim',headers=self.station)).json()['job'])
        with self.store.transaction() as s:
            audio.bucket(s)['jobs'][key]['expires']=time.time()-1
        audio.prune(self.store)
        self.assertFalse((audio.directory(self.store)/key).exists())

    async def test_installable_app_accepts_all_four_formats(self):
        manifest=(await self.client.get(audio.BASE+'/manifest.webmanifest')).json()
        target=manifest['share_target']
        self.assertEqual((target['method'],target['enctype']),('POST','multipart/form-data'))
        self.assertTrue({'.wav','.m4a','.3gp','.mp3'} <= set(target['params']['files'][0]['accept']))
        for asset in audio.ASSETS:
            self.assertEqual((await self.client.get(audio.BASE+'/'+asset)).status_code,200)
