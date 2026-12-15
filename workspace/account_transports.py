"""Authorized user sessions. Only the connector imports the messenger libraries."""
import argparse
import asyncio
import getpass
import io
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import sys
import tempfile
import time

from workspace.messenger import MEDIA_LIMIT, MaxSendBlocked, filename


class UserAccount:
    def __init__(self, root, cfg, record, known_chats):
        self.record = record
        self.known_chats = known_chats
        self.account, self.binding = cfg['account'], cfg['binding']
        self.chats = frozenset(cfg['chats'])
        self.ready = False

    def permitted(self, chat):
        return not self.chats or chat in self.chats

    def verify(self, user_id):
        if str(user_id) != self.account:
            raise ValueError('account_changed')


def part(index, kind, name, size):
    return {'index': index, 'kind': kind, 'name': filename(name) or ('photo.jpg' if kind == 'image' else 'document'),
            'size': size if type(size) is int and size >= 0 else None}


class TelegramAccount(UserAccount):
    code = 'telegram_account'

    @property
    def online(self):
        return self.ready and self.client.is_connected()

    def __init__(self, root, cfg, record, known_chats):
        super().__init__(root, cfg, record, known_chats)
        from telethon import TelegramClient
        self.client = TelegramClient(str(root / 'telegram'), cfg['api_id'], cfg['api_hash'],
                                     sequential_updates=True, catch_up=True, request_retries=0)

    async def run(self):
        from telethon import events
        identified = asyncio.Event()
        async def receive(event):
            await identified.wait()
            if self.ready:
                await self.message(event)
        # Telethon can dispatch its offline backlog as soon as connect() returns.
        self.client.add_event_handler(receive, events.NewMessage())
        try:
            await self.client.connect()
            me = await self.client.get_me()
            if not me or me.bot:
                raise ValueError('login_required')
            self.verify(me.id)
            self.ready = True
            identified.set()
            await self.client.run_until_disconnected()
        finally:
            self.ready = False
            identified.set()

    async def message(self, event):
        from telethon.tl.types import User
        chat = event.chat_id
        if not self.ready or not event.is_private or not chat or not self.permitted(chat) or str(chat) == self.account:
            return
        user = await event.get_chat()
        if not isinstance(user, User) or user.id != chat or user.bot or user.support or user.deleted or chat == 777000:
            return
        msg = event.message
        if msg.sender_id != (int(self.account) if msg.out else chat):
            return
        media = []
        if msg.photo or msg.document:
            media.append(part(0, 'image' if msg.photo else 'file', msg.file.name, msg.file.size))
        if msg.message or media:
            await self.record(self, chat, user.id, msg.id, {'outgoing': bool(msg.out), 'name': user.first_name or '',
                              'text': msg.message or '', 'media': media})

    async def send(self, chat, user, text, file):
        from telethon.tl.types import PeerUser
        if chat != user or not self.permitted(chat):
            raise ValueError('account_peer_changed')
        target = PeerUser(user)
        if file:
            upload = io.BytesIO(file[1])
            upload.name = file[0]
            msg = await self.client.send_file(target, upload, caption=text, parse_mode=None)
        else:
            msg = await self.client.send_message(target, text, parse_mode=None, link_preview=False)
        if msg.chat_id != chat:
            raise ValueError('unexpected_receipt')
        return msg.id

    async def media(self, chat, user, mid, index):
        msg = await self.client.get_messages(chat, ids=mid)
        if not msg or msg.chat_id != chat or msg.sender_id != user or msg.out or index != 0 or not (msg.photo or msg.document):
            raise LookupError()
        if (msg.file.size or 0) > MEDIA_LIMIT:
            raise OverflowError()
        data = bytearray()
        async for chunk in self.client.iter_download(msg.media):
            if len(chunk) > MEDIA_LIMIT - len(data):
                raise OverflowError()
            data.extend(chunk)
        return bytes(data)

    async def close(self):
        self.ready = False
        await self.client.disconnect()


class MaxAccount(UserAccount):
    code = 'max_account'

    @property
    def online(self):
        return self.ready and self.client.state == 'ready'

    def __init__(self, root, cfg, record, known_chats):
        super().__init__(root, cfg, record, known_chats)
        from max_mcp_server.adapter.pymax_adapter import PyMaxAdapter
        from max_mcp_server.config import Settings
        self.client = PyMaxAdapter(Settings(state_dir=root / 'max', download_max_bytes=MEDIA_LIMIT))
        self.client.events().set_filter(lambda c: type(c) is int and self.permitted(c))
        self.checkpoint = root / 'received-through'
        self.since = int(self.checkpoint.read_text()) if self.checkpoint.exists() else cfg['connected_ms']

    def advance(self, stamp):
        if stamp > self.since:
            temp = self.checkpoint.with_suffix('.new')
            temp.write_text(str(stamp))
            temp.replace(self.checkpoint)
            self.since = stamp

    async def recover(self, through):
        from max_mcp_server.tools.history import walk
        # A registered peer or an explicit owner selection is required even for offline reconciliation.
        for chat in self.chats or self.known_chats():
            peer = await self.peer(chat)
            if not peer:
                continue
            room, user = peer
            if room.last_event_at and room.last_event_at < self.since:
                continue
            after = (self.since, -1)
            while True:
                batch = await walk(self.client, chat, direction='fwd', after=after, from_ms=self.since,
                                   to_ms=through, want=100)
                for msg in batch.items:
                    if msg.chat_id == chat:
                        await self.accept(room, user, msg)
                if batch.exhausted or not batch.items:
                    break
                after = batch.last_key

    async def run(self):
        await self.client.start()
        self.verify((await self.client.me()).id)
        await self.recover(int(time.time() * 1000))
        cursor = 0
        while self.client.state == 'ready':
            start = int(time.time() * 1000)
            batch = await self.client.events().wait(cursor, timeout=10, types=['message'])
            if self.client.state != 'ready':
                break
            if batch.gap:
                self.ready = False
                await self.recover(start)
            for event in batch.events:
                msg = event.message
                if msg and event.chat_id == msg.chat_id and self.permitted(msg.chat_id):
                    await self.message(msg)
            cursor = batch.cursor
            if cursor >= self.client.events().last_seq:
                self.ready = True
                # Lag the watermark slightly to tolerate messenger timestamps and a just-disconnected device.
                if start - self.since >= 120_000:
                    self.advance(start - 60_000)

    async def peer(self, chat):
        if not self.permitted(chat):
            return None
        rooms = await self.client.get_chats([chat])
        room = next((r for r in rooms if r.id == chat and r.type == 'dialog'), None)
        if not room or not room.peer_user_id or str(room.peer_user_id) == self.account:
            return None
        users = await self.client.users([room.peer_user_id])
        user = next((u for u in users if u.id == room.peer_user_id and not u.is_bot), None)
        return (room, user) if user else None

    async def message(self, msg):
        peer = await self.peer(msg.chat_id)
        if peer:
            await self.accept(*peer, msg)

    async def accept(self, room, user, msg):
        outgoing = str(msg.sender_id) == self.account
        if msg.deleted or msg.chat_id != room.id or (not outgoing and msg.sender_id != user.id):
            return
        media = [part(a.index, 'image' if a.kind == 'photo' else 'file', a.name, a.size)
                 for a in msg.attachments if a.downloadable and a.kind in ('photo', 'file')]
        if msg.text or media:
            await self.record(self, room.id, user.id, msg.id, {'outgoing': outgoing, 'name': user.name,
                              'text': msg.text or '', 'media': media})

    async def send(self, chat, user, text, file):
        from max_mcp_server.adapter.base import OutgoingFile
        from max_mcp_server.errors import MaxMcpError
        from pymax.exceptions import ApiError
        peer = await self.peer(chat)
        if not peer or peer[1].id != user:
            raise ValueError('account_peer_changed')
        try:
            msg = await self.client.send(chat, text, files=[OutgoingFile(*file)] if file else [], markdown=False)
        except MaxMcpError as exc:
            if isinstance(exc.__cause__, ApiError) and exc.__cause__.error == 'error.user.blocked.send':
                raise MaxSendBlocked() from None
            raise
        if msg.chat_id != chat:
            raise ValueError('unexpected_receipt')
        return msg.id

    async def media(self, chat, user, mid, index):
        peer = await self.peer(chat)
        if not peer or peer[1].id != user:
            raise LookupError()
        msgs = await self.client.get_messages(chat, [mid])
        msg = next((m for m in msgs if m.id == mid and m.chat_id == chat and m.sender_id == user and not m.deleted), None)
        att = next((a for a in msg.attachments if a.index == index and a.downloadable
                    and a.kind in ('photo','file')), None) if msg else None
        if not att:
            raise LookupError()
        if (att.size or 0) > MEDIA_LIMIT:
            raise OverflowError()
        url = await self.client.media_url(chat, mid, att)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'media'
            blob = await self.client.download(url, path, max_bytes=MEDIA_LIMIT)
            if blob.size > MEDIA_LIMIT or path.stat().st_size > MEDIA_LIMIT:
                raise OverflowError()
            return path.read_bytes()

    async def close(self):
        self.ready = False
        await self.client.stop()


def silence_sdk_logs():
    for name in ('telethon', 'pymax', 'max_mcp_server'):
        logger = logging.getLogger(name)
        logger.handlers = [logging.NullHandler()]
        logger.propagate = False


def make_provider(root, code, cfg, record, known_chats):
    silence_sdk_logs()
    directory = profile_dir(root, code, cfg['binding'])
    return {'telegram_account': TelegramAccount, 'max_account': MaxAccount}[code](directory, cfg, record, known_chats)


def profile_dir(root, code, binding):
    if code not in ('telegram_account', 'max_account') or not re.fullmatch('[0-9a-f]{48}', binding):
        raise ValueError('invalid_registration')
    return root / (code + '-' + binding)


def registration(root, code):
    path = root / (code + '.json')
    return json.loads(path.read_text()) if path.is_file() else {}


def save_registration(root, code, cfg):
    path = root / (code + '.json')
    if not cfg:
        path.unlink(missing_ok=True)
        return
    temp = path.with_suffix('.new')
    temp.write_text(json.dumps(cfg))
    temp.chmod(0o600)
    temp.replace(path)


async def configure(root, args):
    parser = argparse.ArgumentParser(description='Connect a work account on its private volume.')
    parser.add_argument('action', choices=('login', 'disable'))
    parser.add_argument('platform', choices=('telegram', 'max'))
    parser.add_argument('--chat', type=int, action='append', default=[])
    options = parser.parse_args(args)
    code = options.platform + '_account'
    previous = registration(root, code)
    old = profile_dir(root, code, previous['binding']) if previous else None
    if options.action == 'disable':
        save_registration(root, code, None)
        if old and old.is_dir():
            shutil.rmtree(old)
        return
    cfg = {'binding': secrets.token_hex(24), 'chats': sorted(set(options.chat))}
    directory = profile_dir(root, code, cfg['binding'])
    directory.mkdir(mode=0o700)
    try:
        cfg['account'] = await authorize(directory, options.platform, cfg)
        cfg['connected_ms'] = int(time.time() * 1000)
        save_registration(root, code, cfg)
    except BaseException:
        if registration(root, code).get('binding') != cfg['binding']:
            shutil.rmtree(directory)
        raise
    if old and old.is_dir():
        shutil.rmtree(old)


async def authorize(root, platform, cfg):
    if platform == 'telegram':
        from telethon import TelegramClient
        cfg.update(api_id=int(input('Telegram api_id: ')), api_hash=getpass.getpass('Telegram api_hash: '))
        client = TelegramClient(str(root / 'telegram'), cfg['api_id'], cfg['api_hash'])
        try:
            await client.start(phone=lambda: getpass.getpass('Phone: '), code_callback=lambda: getpass.getpass('Login code: '))
            me = await client.get_me()
            if me.bot:
                raise ValueError('user_account_required')
            return str(me.id)
        finally:
            await client.disconnect()
    else:
        env = {**os.environ, 'MAX_STATE_DIR': str(root / 'max')}
        proc = await asyncio.create_subprocess_exec(sys.executable, '-m', 'max_mcp_server', 'login', 'qr', env=env)
        if await proc.wait():
            raise SystemExit('MAX login failed')
        from max_mcp_server.adapter.pymax_adapter import PyMaxAdapter
        from max_mcp_server.config import Settings
        client = PyMaxAdapter(Settings(state_dir=root / 'max'))
        try:
            await client.start()
            return str((await client.me()).id)
        finally:
            await client.stop()
