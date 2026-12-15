"""Paseo's private MAX process. Only its parent can issue commands via stdin/stdout."""
import asyncio
import base64
import fcntl
import json
import logging
import os
import re
import sys
from pathlib import Path

import httpx
from fastapi import HTTPException

from workspace.account_connector import ROOT, application
from workspace.account_transports import registration

CODE = 'max_account'


def seed(bridge, cfg, rows):
    """Reuse the existing CRM handles only for this account and approved peers."""
    db = bridge.journal.db
    with db:
        for row in rows:
            chat = row['chat']
            if (not re.fullmatch('[a-f0-9]{48}', row['route']) or not re.fullmatch('-?[0-9]{1,20}', chat)
                    or not re.fullmatch('[0-9]{1,19}', row['remote_user'])
                    or not re.fullmatch('-?[0-9]{1,20}', row['incoming'])
                    or (cfg['chats'] and int(chat) not in cfg['chats'])):
                raise ValueError('bad_route')
            values = (row['route'], CODE, cfg['account'], chat, row['remote_user'])
            db.execute('INSERT OR IGNORE INTO routes VALUES (?,?,?,?,?)', values)
            saved = db.execute('SELECT * FROM routes WHERE route=?', (row['route'],)).fetchone()
            if not saved or tuple(saved) != values:
                raise ValueError('changed')
            # The transport separately verifies the live room, non-bot peer and sender before every send.
            db.execute("""INSERT INTO messages(route,mid,binding,direction) VALUES (?,?,?,'customer')
                ON CONFLICT(route,mid) DO UPDATE SET binding=excluded.binding
                WHERE direction='customer' AND body IS NULL""", (row['route'], row['incoming'], cfg['binding']))


async def command(bridge, http, action, data):
    if action == 'status':
        return bridge.logins.status('max')
    if action in ('start', 'password', 'challenge', 'cancel', 'disconnect'):
        return await bridge.logins.command('max', action, data)
    cfg = registration(bridge.root, CODE)
    profile = bridge.profiles().get(CODE, {})
    if not cfg:
        raise HTTPException(409)
    if action == 'profile':
        return {'binding':cfg['binding'], 'account':cfg['account'], 'online':profile['enabled'],
                'chats':[str(i) for i in cfg['chats']]}
    if cfg['binding'] != data.get('binding'):
        raise HTTPException(409)
    journal = bridge.journal
    if action == 'seed':
        seed(bridge, cfg, data['routes'])
        return {}
    if action == 'packet':
        events = []
        for event in journal.events():
            if event['binding'] == cfg['binding'] and event['account'] == cfg['account'] and event['channel'] == CODE:
                if not event['outgoing']:
                    event.update(journal.db.execute('SELECT chat,remote_user FROM routes WHERE route=?',
                                                    (event['route'],)).fetchone())
                if events and len(json.dumps([*events, event], ensure_ascii=False).encode()) > 1_900_000:
                    break
                events.append(event)
            elif not events:
                journal.acknowledge(journal.id, event['seq'])
        return {'binding': cfg['binding'], 'journal': journal.id, 'events': events, 'online': profile['enabled']}
    if action == 'ack':
        journal.acknowledge(data['journal'], data['seq'])
        return {}
    if action == 'task':
        task = data['task']
        if task['kind'] not in ('reply', 'attachment') or not re.fullmatch('[a-f0-9]{48}', task['route']):
            raise HTTPException(400)
        r = await http.post('/routes/' + task['route'] + '/' + task['kind'], json=task['body'],
                            headers={'X-Connection': cfg['binding'], 'X-Account-Channel': CODE})
        return {'status':r.status_code, 'bytes':base64.b64encode(r.content).decode('ascii')}
    raise HTTPException(404)


async def serve():
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    writer = sys.stdout.buffer
    sys.stdout = sys.stderr
    app = application(ROOT, (CODE,))
    with (ROOT / 'connector.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        async with app.router.lifespan_context(app), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url='http://connector', trust_env=False) as http:
            while line := await asyncio.to_thread(sys.stdin.buffer.readline, 32 * 1024 * 1024):
                message = {}
                try:
                    message = json.loads(line)
                    result = await command(app.state.bridge, http, message['action'], message['data'])
                    response = {'result': result}
                except HTTPException as exc:
                    response = {'error': 'invalid_chats' if exc.detail == 'invalid_chats' else 'changed'}
                except Exception:
                    response = {'error': 'unavailable'}
                writer.write((json.dumps({'id': message.get('id'), **response}, ensure_ascii=False) + '\n').encode())
                writer.flush()


if __name__ == '__main__':
    if sys.argv[1:] == ['--package']:
        # Bundle the exact audited Python sources in the public Git and ZIP releases.
        root = Path(__file__).parent
        names = ('account_connector', 'account_transports', 'account_login', 'messenger', 'max_local')
        sources = {n+'.py': (root/(n+'.py')).read_text(encoding='utf-8') for n in names}
        (root.parent/'paseo/telegram-inbox/server/max-source.ts').write_text(
            'export const maxSources = () => ' + '(' + json.dumps(sources, ensure_ascii=False) + ')\n', encoding='utf-8')
    else:
        asyncio.run(serve())
