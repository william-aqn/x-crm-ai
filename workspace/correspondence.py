"""Mirror committed customer chat history to a private Hindsight bank, including the SQLite archive."""
import asyncio
from contextlib import closing
from datetime import datetime
import json
import sqlite3
import time
import uuid

import httpx

from workspace.messenger_sources import SOURCE_NAMES
from workspace import paseo_access as access, paseo_files, telegram_inbox as inbox

BANK = 'http://hindsight:8888/v1/default/banks/x-crm-ai-correspondence'
BATCH = 24
QUIET_SECONDS = 15 * 60
ARCHIVE_CONFIG = {'retain_extraction_mode': 'chunks', 'enable_observations': False}


def history(store, lead, after, end, limit):
    tail = lead['messages']
    first = lead.get('message_seq', len(tail)) - len(tail) + 1
    result = []
    path = inbox.history_path(store)
    if after + 1 < first and path.is_file():
        with closing(sqlite3.connect(path)) as db:
            for seq, role, text, at, meta in db.execute(
                    'SELECT seq, role, text, at, meta FROM messages WHERE lead=? AND seq>? AND seq<=? '
                    'ORDER BY seq LIMIT ?', (lead['id'], after, min(end, first-1), limit)):
                result.append(dict(seq=seq, role=role, text=text, at=at, **json.loads(meta)))
    result.extend(dict(m, seq=i) for i, m in enumerate(tail, first) if after < i <= end)
    return result[:limit]


def item(dialog, active, row):
    seq, role = row['seq'], row['role']
    scope = row.get('memory_scope', {})
    author = (active['name'] if role == 'user' else 'Hermes' if role == 'assistant' else row.get('author', 'Operator'))
    channel = active.get('channel', 'telegram')
    label = SOURCE_NAMES[channel]
    content = f"{label} · {role} · {author}\n{row['text']}"
    meta = {'source': channel + '-correspondence', 'dialog': dialog, 'seq': str(seq), 'role': role,
            'customer': active['name'], 'author': author, 'client': scope.get('client', ''), 'project': scope.get('project', '')}
    if row.get('author_id'):
        meta['actor_id'] = row['author_id']
    if row.get('department'):
        meta['department'] = row['department']
    message_key = channel + '_message_id'
    if row.get(message_key):
        meta[message_key] = str(row[message_key])
    attachment = row.get('attachment', {})
    if attachment:
        content += f'\nФайл отправлен в {label}: ' + attachment['name']
        meta.update(attachment=attachment['id'], filename=attachment['name'], delivery='sent')
    elif row.get('job'):
        content += '\nОтправлен PDF проекта.'
    elif row.get('incoming_file'):
        content += '\nВходящее вложение: ' + row['incoming_file']
    tags = ['xcrm-dialog:' + dialog]
    if scope.get('client'):
        tags.append('xcrm-client:' + scope['client'])
    if scope.get('project'):
        tags.append('xcrm-object:' + scope['project'])
    return {'document_id': f'workspace-{channel}-{dialog}-{seq}', 'tags': tags, 'content': content,
            'metadata': meta, **({'timestamp': row['at']} if row.get('at') else {})}


def next_batch(store, cursor_key='correspondence'):
    with store.transaction() as s:
        cursors = access.registry(s).setdefault(cursor_key, {})
        leads = (lead for lead in s['leads'].values() if lead.get('chat_id') and not inbox.for_lead(lead).personal)
        for lead in sorted(leads, key=lambda v: cursors.get(v['id'], {}).get('retry_at', 0)):
            cursor = cursors.get(lead['id'], {})
            after = cursor.get('through', 0)
            end = lead.get('memory_ready_through', 0)
            if not end:
                continue
            latest = lead.get('message_seq', len(lead['messages']))
            if latest > end and lead['messages']:
                try:
                    last = datetime.fromisoformat(lead['messages'][-1]['at']).timestamp()
                except (KeyError, ValueError, TypeError):
                    last = time.time()
                if last <= time.time() - QUIET_SECONDS:
                    # Publish this cutoff for both banks even if a new message arrives mid-transfer.
                    lead['memory_ready_through'] = end = latest
            if after >= end or cursor.get('retry_at', 0) > time.time():
                continue
            active = cursor.get('active')
            rows = history(store, lead, after, active['end'] if active else end, BATCH)
            if not rows:
                continue
            if not active:
                active = {'op': str(uuid.uuid4()), 'end': rows[-1]['seq'], 'name': lead['name'], 'channel': inbox.channel(lead)}
                cursors.setdefault(lead['id'], {})['active'] = active
            return lead['id'], active, rows


async def sync_one(store, client):
    batch = next_batch(store)
    if not batch:
        return False
    dialog, active, rows = batch
    items = [item(dialog, active, row) for row in rows]
    outcome = 'retry'
    try:
        op = await client.get(BANK + '/operations/' + active['op'])
        if op.status_code == 404 or (op.is_success and op.json().get('status') == 'not_found'):
            bank = await client.get(BANK + '/config')
            if bank.status_code not in (200, 404):
                bank.raise_for_status()
            if bank.status_code == 404 or not all(bank.json()['config'].get(k) == v for k, v in ARCHIVE_CONFIG.items()):
                created = await client.put(BANK, json={'name': 'Client correspondence', **ARCHIVE_CONFIG})
                created.raise_for_status()
                bank = await client.get(BANK + '/config')
            bank.raise_for_status()
            if not all(bank.json()['config'].get(k) == v for k, v in ARCHIVE_CONFIG.items()):
                raise ValueError('archive_configuration_pending')
            started = await client.post(BANK + '/memories', json={'items': items, 'async': True,
                                                                  'operation_id': active['op']})
            started.raise_for_status()
            outcome = 'processing'
        else:
            op.raise_for_status()
            outcome = op.json()['status']
    except (httpx.HTTPError, ValueError, KeyError):
        pass
    with store.transaction() as s:
        cursor = access.registry(s)['correspondence'][dialog]
        if cursor.get('active', {}).get('op') != active['op']:
            return True
        if outcome == 'completed':
            cursor.update(through=active['end'], retry_at=time.time())
            cursor.pop('active')
            cursor.pop('attempts', None)
        else:
            if outcome in ('failed', 'cancelled'):
                cursor.pop('active')
            if outcome in ('retry', 'failed', 'cancelled'):
                cursor['attempts'] = min(9, cursor.get('attempts', 0) + 1)
                delay = min(300, 2 ** cursor['attempts'])
            else:
                delay = 4
            cursor['retry_at'] = time.time() + delay
    return True


async def project_one(store):
    batch = next_batch(store, 'corporate_correspondence')
    if not batch:
        return False
    dialog, active, rows = batch
    messages = []
    for row in rows:
        text = row['text']
        filename = row.get('attachment', {}).get('name') or row.get('incoming_file')
        if filename:
            text += '\n' + filename
        messages.append({'seq': row['seq'], 'at': row.get('at', ''), 'role': row['role'], 'text': text,
                         **row.get('memory_scope', {}), 'actor_id': row.get('author_id', ''),
                         'department': row.get('department', '')})
    data = json.dumps({'messages': messages, 'channel': active.get('channel', 'telegram')}, ensure_ascii=False).encode()
    try:
        response = await paseo_files.bridge('POST', 'correspondence/' + dialog, data=data, timeout=220)
        done = response.json() == {'through':active['end']}
    except (OSError, ValueError, httpx.HTTPError):
        done = False
    with store.transaction() as s:
        cursor = access.registry(s)['corporate_correspondence'][dialog]
        if cursor.get('active', {}).get('op') != active['op']:
            return True
        if done:
            cursor.update(through=active['end'], retry_at=time.time())
            cursor.pop('active')
            cursor.pop('attempts', None)
        else:
            cursor['attempts'] = min(9, cursor.get('attempts', 0) + 1)
            cursor['retry_at'] = time.time() + min(300, 2 ** cursor['attempts'])
    return True


async def run(store):
    async def corporate():
        while True:
            if not await project_one(store):
                await asyncio.sleep(4)
    async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(corporate())
            while True:
                if not await sync_one(store, client):
                    await asyncio.sleep(4)


async def search(store, auth, dialog, query):
    term = access.clean(query, 600)
    with store.transaction() as s:
        who, _ = access.identity(s, auth)
        lead = access.visible_lead(s, who, dialog)
        if inbox.for_lead(lead).personal:
            end = lead['message_seq']
            matches = []
            while end > 0 and len(matches) < 8:
                rows = history(store, lead, max(0, end-100), end, 100)
                matches.extend(row for row in reversed(rows) if term.casefold() in row['text'].casefold())
                end -= 100
            return {'messages': [inbox.public_message(s, dialog, row) for row in matches[:8]]}
        prefix = f'workspace-{inbox.channel(lead)}-{dialog}-'
    async with httpx.AsyncClient(timeout=45, trust_env=False) as client:
        response = await client.post(BANK + '/memories/recall', json={'query': term, 'budget': 'low',
            'max_tokens': 2500, 'tags': ['xcrm-dialog:' + dialog], 'tags_match': 'all_strict'})
        if response.status_code != 404:
            response.raise_for_status()
        hits = [] if response.status_code == 404 else response.json()['results']
    with store.transaction() as s:
        who, _ = access.identity(s, auth)
        lead = access.visible_lead(s, who, dialog)
        rows, seen = [], set()
        for hit in hits:
            doc = str(hit.get('document_id') or '')
            n = doc[len(prefix):]
            if not doc.startswith(prefix) or not n.isascii() or not n.isdecimal() or len(n) > 15 or n in seen:
                continue
            seen.add(n)
            rows.extend(history(store, lead, int(n)-1, int(n), 1))
            if len(rows) >= 8:
                break
        return {'messages': [inbox.public_message(s, dialog, row) for row in rows]}
