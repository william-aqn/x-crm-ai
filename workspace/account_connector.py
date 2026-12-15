"""Account credentials and platform peer IDs live only on this side of a private Unix socket."""
import asyncio
import base64
import binascii
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response

from workspace.account_login import Logins, PLATFORMS, version
from workspace.account_transports import profile_dir, registration, save_registration

from workspace.messenger import MEDIA_LIMIT, MaxSendBlocked, filename

ROOT = Path('/accounts')
SOCKET = '/run/xcrm-accounts/connector.sock'
CHANNELS = ('telegram_account', 'max_account')


class Journal:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS metadata (id TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS routes (route TEXT PRIMARY KEY, channel TEXT, account TEXT, chat TEXT,
                remote_user TEXT, UNIQUE(channel,account,chat));
            CREATE TABLE IF NOT EXISTS messages (seq INTEGER PRIMARY KEY AUTOINCREMENT, route TEXT, mid TEXT,
                binding TEXT, direction TEXT, body TEXT, UNIQUE(route,mid));
            CREATE TABLE IF NOT EXISTS deliveries (route TEXT, binding TEXT, operation TEXT, receipt TEXT,
                PRIMARY KEY(route,binding,operation));
            CREATE TABLE IF NOT EXISTS rejected_deliveries (route TEXT, binding TEXT, operation TEXT, reason TEXT NOT NULL,
                PRIMARY KEY(route,binding,operation));
        ''')
        with self.db:
            row = self.db.execute('SELECT id FROM metadata').fetchone()
            self.id = row[0] if row else secrets.token_hex(16)
            if not row:
                self.db.execute('INSERT INTO metadata VALUES (?)', (self.id,))

    def record(self, channel, account, binding, chat, user, mid, content):
        # Identity, receipt and event become visible together. The same message can be replayed after restart.
        with self.db:
            row = self.db.execute('SELECT route,remote_user FROM routes WHERE channel=? AND account=? AND chat=?',
                                  (channel, account, chat)).fetchone()
            if row and row['remote_user'] != str(user):
                raise ValueError('account_peer_changed')
            route = row['route'] if row else secrets.token_hex(24)
            if not row:
                if content is None or content['outgoing']:
                    return
                self.db.execute('INSERT INTO routes VALUES (?,?,?,?,?)', (route, channel, account, chat, user))
            direction = 'operator' if content and content['outgoing'] else 'customer' if content else 'sent'
            self.db.execute('INSERT OR IGNORE INTO messages(route,mid,binding,direction,body) VALUES (?,?,?,?,?)',
                            (route, str(mid), binding, direction, json.dumps(content, ensure_ascii=False) if content else None))

    def events(self):
        rows = self.db.execute('''SELECT seq,channel,account,route,mid,binding,body FROM messages JOIN routes USING(route)
                                  WHERE body IS NOT NULL ORDER BY seq LIMIT 32''')
        return [{**{k: row[k] for k in row.keys() if k != 'body'}, **json.loads(row['body'])} for row in rows]

    def acknowledge(self, journal, seq):
        if self.id != journal or type(seq) is not int:
            raise HTTPException(409)
        with self.db:
            self.db.execute('UPDATE messages SET body=NULL WHERE seq<=? AND body IS NOT NULL', (seq,))


class Connector:
    def __init__(self, root, channels=CHANNELS):
        self.root = root
        self.channels = channels
        self.journal = Journal(root / 'delivery.sqlite3')
        self.live = {}
        self.locks = {c: asyncio.Lock() for c in CHANNELS}
        self.workers = {}
        self.logins = Logins(self)

    def start_worker(self, code):
        self.workers[code] = asyncio.create_task(self.serve_account(code))

    async def change_registration(self, code, revision, cfg, directory):
        async with self.locks[code]:
            old = registration(self.root, code)
            if version(old) != revision:
                raise HTTPException(409, 'changed')
            target = profile_dir(self.root, code, cfg['binding']) if cfg else None
            if target:
                target.mkdir(mode=0o700)
            try:
                if target:
                    shutil.copytree(directory, target, dirs_exist_ok=True)
                save_registration(self.root, code, cfg)
            except BaseException:
                if target and target.exists():
                    shutil.rmtree(target)
                raise
            # Finish any send already holding this lock before retiring its session.
            worker = self.workers.get(code)
            if worker:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
                self.start_worker(code)
            self.remove_retired(code)

    def remove_retired(self, code):
        path = self.root / (code + '.json')
        try:
            current = None
            if path.exists():
                cfg = registration(self.root, code)
                current = cfg.get('binding') if isinstance(cfg, dict) else None
                if not isinstance(current, str) or not re.fullmatch('[a-f0-9]{48}', current):
                    return
        except (OSError, ValueError):
            return
        for directory in self.root.glob(code + '-*'):
            binding = directory.name[len(code) + 1:]
            if (binding != current and re.fullmatch('[a-f0-9]{48}', binding)
                    and not directory.is_symlink() and directory.is_dir()):
                try:
                    shutil.rmtree(directory)
                except OSError:
                    logging.getLogger('accounts').warning('Could not remove retired session (%s)', code)

    def profiles(self):
        # A committed event remains valid during a reconnect. Only an explicit reconfiguration revokes it.
        profiles = {}
        for code in self.channels:
            path = self.root / (code + '.json')
            if path.is_file():
                cfg = json.loads(path.read_text())
                provider = self.live.get(code)
                online = bool(provider and provider.online and provider.binding == cfg['binding'] and provider.account == cfg['account'])
                if code == 'max_account' and (self.root / 'max-on-station').exists():
                    online = False
                profiles[code] = {'enabled': online, 'token': cfg['binding'], 'bot_id': cfg['account']}
        return profiles

    def route(self, handle, channel, binding):
        row = self.journal.db.execute('''SELECT * FROM routes WHERE route=? AND channel=? AND EXISTS
            (SELECT 1 FROM messages WHERE route=routes.route AND binding=? AND direction='customer')''',
            (handle, channel, binding)).fetchone()
        provider = self.live.get(channel)
        if not (row and provider and provider.online and self.profiles().get(channel, {}).get('token') == binding
                and row['account'] == provider.account
                and provider.binding == binding and provider.permitted(int(row['chat']))):
            raise HTTPException(409)
        return provider, row

    async def record(self, provider, chat, user, mid, content):
        # An outbound echo can arrive before send() returns its receipt. Serialize it with that receipt.
        async with self.locks[provider.code]:
            if self.live.get(provider.code) is provider and provider.permitted(chat):
                self.journal.record(provider.code, provider.account, provider.binding, str(chat), str(user), mid, content)

    async def serve_account(self, code):
        from workspace.account_transports import make_provider
        while True:
            if code == 'max_account' and (self.root / 'max-on-station').exists():
                return
            provider = None
            try:
                path = self.root / (code + '.json')
                if path.is_file():
                    cfg = json.loads(path.read_text())
                    def known_chats():
                        rows = self.journal.db.execute('SELECT chat FROM routes WHERE channel=? AND account=?',
                                                       (code, cfg['account']))
                        return (int(row['chat']) for row in rows)
                    provider = make_provider(self.root, code, cfg, self.record, known_chats)
                    self.live[code] = provider
                    await provider.run()
            except asyncio.CancelledError:
                raise
            except Exception:
                logging.getLogger('accounts').warning('Work account unavailable (%s)', code)
            finally:
                self.live.pop(code, None)
                if provider:
                    try:
                        await provider.close()
                    except Exception:
                        logging.getLogger('accounts').warning('Work account disconnected (%s)', code)
            await asyncio.sleep(5)


def application(root=ROOT, channels=CHANNELS):
    @asynccontextmanager
    async def lifespan(app):
        bridge = app.state.bridge = Connector(root, channels)
        for code in channels:
            bridge.remove_retired(code)
            bridge.start_worker(code)
        try:
            yield
        finally:
            await bridge.logins.close()
            tasks = list(bridge.workers.values())
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            bridge.journal.db.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.get('/owner/accounts')
    async def owner_accounts():
        return {p: app.state.bridge.logins.status(p) for p in PLATFORMS}

    @app.post('/owner/accounts/{platform}/{action}')
    async def owner_command(platform: str, action: str, request: Request):
        if platform + '_account' not in channels or (platform == 'max' and (root / 'max-on-station').exists()):
            raise HTTPException(409, 'changed')
        body = await request.body()
        if len(body) > 8192:
            raise HTTPException(413)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise HTTPException(400, 'invalid_input') from None
        return await app.state.bridge.logins.command(platform, action, data)

    @app.post('/owner/retire-max')
    async def retire_max(request: Request):
        bridge = app.state.bridge
        body = await request.json()
        code = 'max_account'
        async with bridge.locks[code]:
            saved = registration(bridge.root, code)
            if version(saved) != body.get('revision'):
                raise HTTPException(409, 'changed')
            # Never run the same account on two hosts. A restart must also respect the handover.
            (bridge.root / 'max-on-station').touch(mode=0o600)
            worker = bridge.workers.pop(code, None)
            if worker:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
            if not saved or saved['account'] != body.get('account'):
                return {'routes': []}
            rows = bridge.journal.db.execute('''SELECT route,chat,remote_user,
                (SELECT mid FROM messages m WHERE m.route=r.route AND m.binding=?
                 AND direction='customer' ORDER BY seq DESC LIMIT 1) AS incoming
                FROM routes r WHERE channel=? AND account=?''', (saved['binding'], code, saved['account']))
            return {'routes': [dict(row) for row in rows if row['incoming']]}

    @app.get('/events')
    async def events():
        bridge = app.state.bridge
        return {'journal': bridge.journal.id, 'profiles': bridge.profiles(), 'events': bridge.journal.events()}

    @app.post('/ack')
    async def ack(request: Request):
        data = await request.json()
        app.state.bridge.journal.acknowledge(data['journal'], data['seq'])
        return {}

    @app.post('/routes/{handle}/reply')
    async def reply(handle: str, request: Request):
        bridge = app.state.bridge
        channel = request.headers.get('x-account-channel', '')
        if channel not in CHANNELS:
            raise HTTPException(409)
        body = await request.json()
        if (not isinstance(body, dict) or set(body) != {'text', 'file','operation','incoming'}
                or not isinstance(body['text'], str) or len(body['text']) > 4000
                or not isinstance(body['operation'], str) or not re.fullmatch(r'[a-z0-9:-]{1,120}', body['operation'])):
            raise HTTPException(400)
        attachment = None
        if body['file'] is not None:
            item = body['file']
            if (not isinstance(item, dict) or set(item) != {'name', 'bytes'}
                    or not isinstance(item['name'], str) or not isinstance(item['bytes'], str)):
                raise HTTPException(400)
            if len(item['bytes']) > (MEDIA_LIMIT + 2) // 3 * 4:
                raise HTTPException(413)
            try:
                raw = base64.b64decode(item['bytes'], validate=True)
            except (binascii.Error, ValueError):
                raise HTTPException(400) from None
            if not 0 < len(raw) <= MEDIA_LIMIT:
                raise HTTPException(413)
            attachment = (filename(item['name']) or 'document', raw)
        async with bridge.locks[channel]:
            provider, row = bridge.route(handle, channel, request.headers.get('x-connection'))
            db = bridge.journal.db
            delivery = (handle, provider.binding, body['operation'])
            with db:
                previous = db.execute('''SELECT receipt,reason FROM deliveries LEFT JOIN rejected_deliveries
                                         USING(route,binding,operation) WHERE route=? AND binding=? AND operation=?''',
                                      delivery).fetchone()
                if previous:
                    if previous['reason'] == MaxSendBlocked.reason:
                        raise HTTPException(403, MaxSendBlocked.reason)
                    if previous[0] is None:
                        raise HTTPException(502, 'delivery_unknown')
                    return {'mid': previous[0]}
                if body['incoming'] is not None:
                    last = db.execute("SELECT mid,direction FROM messages WHERE route=? AND binding=? AND direction!='sent' "
                                      "ORDER BY seq DESC LIMIT 1", (handle, provider.binding)).fetchone()
                    if not last or tuple(last) != (body['incoming'], 'customer'):
                        raise HTTPException(409)
                db.execute('INSERT INTO deliveries VALUES (?,?,?,NULL)', delivery)
            try:
                mid = await provider.send(int(row['chat']), int(row['remote_user']), body['text'], attachment)
                bridge.journal.record(channel, provider.account, provider.binding, row['chat'], row['remote_user'], mid, None)
                with db:
                    db.execute('UPDATE deliveries SET receipt=? WHERE route=? AND binding=? AND operation=?',
                               (str(mid), *delivery))
                return {'mid': str(mid)}
            except MaxSendBlocked:
                with db:
                    db.execute('INSERT INTO rejected_deliveries VALUES (?,?,?,?)', (*delivery, MaxSendBlocked.reason))
                raise HTTPException(403, MaxSendBlocked.reason) from None
            except Exception:
                raise HTTPException(502, 'delivery_unknown') from None

    @app.post('/routes/{handle}/attachment')
    async def attachment(handle: str, request: Request):
        bridge = app.state.bridge
        provider, row = bridge.route(handle, request.headers.get('x-account-channel'), request.headers.get('x-connection'))
        data = await request.json()
        if (not isinstance(data, dict) or set(data) != {'mid', 'index'} or not re.fullmatch(r'-?[0-9]{1,20}', str(data['mid']))
                or type(data['index']) is not int or data['index'] < 0 or not bridge.journal.db.execute(
                    "SELECT 1 FROM messages WHERE route=? AND mid=? AND direction='customer'",
                    (handle, str(data['mid']))).fetchone()):
            raise HTTPException(404)
        try:
            blob = await provider.media(int(row['chat']), int(row['remote_user']), int(data['mid']), data['index'])
        except LookupError:
            raise HTTPException(404) from None
        except OverflowError:
            raise HTTPException(413) from None
        except Exception:
            raise HTTPException(503) from None
        return Response(blob, media_type='application/octet-stream')

    return app


if __name__ == '__main__':
    import fcntl
    os.umask(0o077)
    # One owner of the sessions, including interactive reconfiguration and account replacement.
    lock = (ROOT / 'connector.lock').open('a')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('Stop work-accounts before configuring a session.') from None
    if len(sys.argv) > 1:
        from workspace.account_transports import configure
        asyncio.run(configure(ROOT, sys.argv[1:]))
    else:
        import uvicorn
        # The socket volume is private to the connector and workspace.
        Path(SOCKET).unlink(missing_ok=True)
        uvicorn.run(application(), uds=SOCKET, access_log=False, log_level='critical')
