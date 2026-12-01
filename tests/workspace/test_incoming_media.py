import json
import os
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx
from PIL import Image

os.environ.setdefault('WORKSPACE_DATA', tempfile.mkdtemp(prefix='media-tests-'))
from workspace import app, dialog_attachments, incoming_media as media, max_api, max_bots, paseo_access as access, telegram_bots
from workspace import telegram_inbox as inbox
from workspace.messenger import MEDIA_LIMIT, read_media
from workspace.messengers import MAX, TELEGRAM
from workspace.state import Store


class MediaTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store = Store(Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.store.initialize()
        self.enterContext(patch.object(app, 'store', self.store))
        key = 'a' * 64
        self.headers = {'Authorization': 'Bearer ' + key}
        self.api = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app),
                                                                  base_url=app.ORIGIN, headers=self.headers))
        self.tg = {'token': '12345:test', 'enabled': True, 'username': 'fixture'}
        self.mx = {'token': 'max-test', 'enabled': True, 'secret': 'secret-test', 'bot_id': '12345'}
        with self.store.transaction() as s:
            access.register_owner(s, access.digest(key), 'Desk', 'integrator')
            s['client_telegram'] = self.tg
            s['max_bots']['client'] = self.mx
        out = BytesIO()
        Image.new('RGB', (800, 400), 'green').save(out, 'PNG')
        self.photo = out.getvalue()
        self.doc = b'%PDF-1.6\nfixture\n%%EOF'

    def telegram(self, seq, peer=81, **message):
        return telegram_bots.capture(self.store, self.tg, {'update_id': seq, 'message': {
            'message_id': seq, 'chat': {'id': peer, 'type': 'private'}, **message}})

    def max_event(self, parts, caption=None):
        return {'update_type': 'message_created', 'message': {'recipient': {'chat_type': 'dialog', 'user_id': 12345},
                'sender': {'user_id': 81, 'is_bot': False}, 'body': {'mid': 'mid.1', 'text': caption, 'attachments': parts}}}

    def mocked(self, adapter, handler):
        return patch.object(adapter, 'client', lambda *args: httpx.AsyncClient(transport=httpx.MockTransport(handler)))

    def messages(self, lid, before=None):
        return inbox.detail(self.store, self.headers['Authorization'], lid, before)['messages']

    async def link(self, lid, file, preview=False):
        return await self.api.post('/paseo/api/attachment-link',
                                   json={'dialog': lid, 'attachment': file['id'], 'preview': preview})

    async def test_telegram_photo_and_document_are_durable_and_require_dialog_access(self):
        sizes = [{'file_id': 'thumb', 'width': 80, 'height': 40}, {'file_id': 'original', 'width': 800, 'height': 400}]
        lid = self.telegram(1, photo=sizes)
        name = 'Схема.pdf'
        self.telegram(2, document={'file_id': 'plan', 'file_name': name, 'file_size': len(self.doc)}, caption='Размеры')
        self.assertIsNone(self.telegram(2, photo=sizes))
        self.assertEqual(self.messages(lid)[0]['media'][0]['state'], 'fetching')
        def network(req):
            self.assertEqual(req.url.host, 'api.telegram.org')
            if req.url.path.endswith('/getFile'):
                ref = json.loads(req.content)['file_id']
                self.assertIn(ref, ('original', 'plan'))
                return httpx.Response(200, json={'ok': True, 'result': {'file_path': 'files/' + ref}})
            return httpx.Response(200, content=self.doc if req.url.path.endswith('/plan') else self.photo)
        with self.mocked(TELEGRAM, network):
            self.assertTrue(await media.fetch_one(Store(self.store.root)))
            self.assertTrue(await media.fetch_one(self.store))
            self.assertFalse(await media.fetch_one(self.store))
        with self.store.transaction() as s:
            for i in range(45):
                inbox.append_message(self.store, s['leads'][lid], 'assistant', str(i))
        photo, document = self.messages(lid, before=3)
        self.assertEqual((photo['text'], document['text']), ('', 'Размеры'))
        photo, document = photo['media'][0], document['media'][0]
        self.assertNotIn('reference', photo)
        self.assertEqual((photo['name'], photo['thumbnail'], photo['size']), ('photo.png', [560, 280], len(self.photo)))
        self.assertEqual((document['kind'], document['name']), ('file', name))
        path = (await self.link(lid, photo)).json()['path']
        original = await self.api.get(path)
        self.assertEqual((original.content, original.headers['content-type']), (self.photo, 'image/png'))
        thumb = await self.api.get((await self.link(lid, photo, True)).json()['path'])
        self.assertEqual(thumb.headers['content-type'], 'image/jpeg')
        with Image.open(BytesIO(thumb.content)) as im:
            self.assertEqual(im.size, (560, 280))
        downloaded = await self.api.get((await self.link(lid, document)).json()['path'])
        self.assertTrue(downloaded.headers['content-disposition'].startswith('attachment;'))
        self.assertIn('sandbox', downloaded.headers['content-security-policy'])
        self.assertEqual(downloaded.content, self.doc)
        other = self.telegram(3, peer=82, text='hello')
        self.assertEqual((await self.link(other, photo)).status_code, 404)
        self.assertEqual((await self.link(lid, document, True)).status_code, 404)
        with self.store.transaction() as s:
            next(iter(access.registry(s)['devices'].values()))['revoked'] = True
        self.assertEqual((await self.api.get(path)).status_code, 404)

    async def test_max_album_sender_binding_retry_and_size_limit(self):
        parts = [{'type': 'image', 'payload': {'url': 'https://i.oneme.ru/i?private', 'photo_id': 971}},
                 {'type': 'file', 'filename': 'plan.pdf', 'size': len(self.doc),
                  'payload': {'url': 'https://fd.oneme.ru/file?signed', 'token': 'file-token-private'}},
                 {'type': 'file', 'filename': 'large.zip', 'size': MEDIA_LIMIT + 1}]
        event = self.max_event(parts)
        for _ in range(2):
            max_bots.capture(self.store, 'client', '12345', 'secret-test', event)
        lid, = self.store.read()['leads']
        self.assertEqual(len(self.messages(lid)), 1)
        self.assertNotIn('file-token-private', self.store.path.read_text())
        self.assertNotIn('oneme.ru', self.store.path.read_text())
        def network(req):
            if req.url.host == 'platform-api2.max.ru':
                self.assertEqual(req.headers['authorization'], 'max-test')
                return httpx.Response(200, json=event['message'])
            self.assertNotIn('authorization', req.headers)
            self.assertIn(req.url.host, ('i.oneme.ru', 'fd.oneme.ru'))
            return httpx.Response(200, content=self.doc if req.url.host.startswith('fd.') else self.photo)
        with self.mocked(MAX, lambda req: httpx.Response(503)):
            self.assertTrue(await media.fetch_one(self.store))
        with self.store.transaction() as s:
            pending = next(iter(dialog_attachments.table(s).values()))
            self.assertGreater(pending.pop('retry_at'), 0)
        with self.mocked(MAX, network):
            self.assertTrue(await media.fetch_one(Store(self.store.root)))
            event['message']['sender']['user_id'] = 99
            self.assertTrue(await media.fetch_one(self.store))
            self.assertFalse(await media.fetch_one(self.store))
        items = self.messages(lid)[0]['media']
        self.assertEqual([f['state'] for f in items], ['received', 'unavailable', 'oversize'])
        self.assertEqual((await self.api.get((await self.link(lid, items[0])).json()['path'])).content, self.photo)
        self.assertEqual((await self.link(lid, items[1])).status_code, 404)

    async def test_recovers_max_captioned_archive_once_without_replaying_messages(self):
        event = self.max_event([{'type': 'file', 'filename': 'a.pdf', 'size': len(self.doc),
                                 'payload': {'url': 'https://fd.oneme.ru/a'}}], 'caption')
        empty = self.max_event([], 'caption')
        max_bots.capture(self.store, 'client', '12345', 'secret-test', empty)
        lid, = self.store.read()['leads']
        with self.store.transaction() as s:
            lead = s['leads'][lid]
            for i in range(44):
                inbox.append_message(self.store, lead, 'assistant', str(i))
            lead.pop('pending_auto')
        inbox.initialize(self.store)
        prior = self.store.read()['leads'][lid]
        def network(req):
            if req.url.host == 'platform-api2.max.ru':
                return httpx.Response(200, json=event['message'])
            return httpx.Response(200, content=self.doc)
        with self.mocked(MAX, network):
            while await media.recover_one(self.store):
                pass
            await media.fetch_one(self.store)
            inbox.initialize(self.store)
            self.assertFalse(await media.recover_one(self.store))
        msg, = self.messages(lid, before=2)
        self.assertEqual(msg['text'], 'caption')
        self.assertEqual(msg['media'][0]['state'], 'received')
        self.assertEqual(self.store.read()['leads'][lid], prior)
        tg = self.telegram(1, text=media.PLACEHOLDER)
        self.assertEqual(self.messages(tg)[0]['text'], media.PLACEHOLDER)
        with self.store.transaction() as s:
            inbox.append_message(self.store, s['leads'][tg], 'user', media.PLACEHOLDER)
        self.assertTrue(self.messages(tg)[1]['media_missing'])

    async def test_download_checks_redirects_stream_limit_and_active_content(self):
        requests = []
        class Chunks(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'1234'
                yield b'5678'
        def network(req):
            requests.append(req.url.host)
            if req.url.path == '/expired':
                return httpx.Response(302, headers={'location': 'https://other.invalid/private'})
            if req.url.path == '/image':
                return httpx.Response(302, headers={'location': 'https://i.oneme.ru/bytes'})
            return httpx.Response(200, stream=Chunks())
        async with httpx.AsyncClient(transport=httpx.MockTransport(network)) as http:
            with self.assertRaisesRegex(ValueError, 'invalid_max_media'):
                await read_media(http, 'https://fd.oneme.ru/expired', 8, validate_redirect=max_api.media_url)
            self.assertEqual(await read_media(http, 'https://fd.oneme.ru/image', 8, validate_redirect=max_api.media_url), b'12345678')
            with self.assertRaisesRegex(ValueError, 'media_too_large'):
                await read_media(http, 'https://fd.oneme.ru/bytes', 7)
        self.assertNotIn('other.invalid', requests)
        self.assertIsNone(media.thumbnail(b'<svg xmlns="http://www.w3.org/2000/svg"></svg>'))
