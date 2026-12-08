"""Private drafts selected on an operator's device, followed by confirmed Telegram originals."""
import json
import secrets
import time
import unicodedata
from urllib.parse import quote

import httpx
from fastapi import HTTPException

from workspace import dialog_queue, paseo_access as access, paseo_files as files, paseo_jobs as jobs
from workspace.state import now

DRAFT_TTL = 3600
UPLOAD_TTL = 600


def table(s):
    return access.registry(s).setdefault('dialog_attachments', {})


def path(store, key):
    return store.root / 'telegram-inbox' / 'attachments' / key


def prune(store, s):
    rows = table(s)
    for key in [k for k, v in rows.items() if v['state'] in ('empty', 'ready', 'unknown')
                and v['until'] <= time.time()]:
        path(store, key).unlink(missing_ok=True)
        del rows[key]


def begin(store, s, who, device, lead, window):
    from workspace import telegram_inbox as inbox
    inbox.expire_windows(lead, time.time())
    inbox.active_sender_window(lead, device, window, time.time())
    if not inbox.writable(lead, inbox.client_config(s, lead)):
        access.fail(409, 'bot_unavailable')
    prune(store, s)
    rows = table(s)
    if sum(v['state'] in ('empty', 'ready') and v['device'] == device['id'] for v in rows.values()) >= 12:
        access.fail(429, 'too_many_drafts')
    key = secrets.token_hex(16)
    rows[key] = {'id': key, 'dialog': lead['id'], 'person': who['id'], 'device': device['id'],
                 'channel': inbox.channel(lead), 'state': 'empty', 'until': time.time() + DRAFT_TTL}
    tickets = access.active_tickets(s)
    token = access.issue_ticket(tickets, who, device, upload=key, window=window)
    tickets[access.digest(token)]['until'] = time.time() + UPLOAD_TTL
    return {'id': key, 'token': token}


def own(s, who, device, dialog, key):
    row = table(s).get(key)
    if not row or (row.get('person'), row.get('device'), row['dialog']) != (who['id'], device['id'], dialog):
        access.fail(404, 'attachment_unavailable')
    return row


def status(row):
    return {'state': row['state'], 'name': row.get('name', ''), 'size': row.get('size', 0)}


def upload_grant(s, token):
    from workspace import telegram_inbox as inbox
    grant, who, device = access.ticket_identity(s, token)
    row = table(s).get(grant.get('upload'))
    if not row or row['state'] != 'empty':
        access.fail(409, 'attachment_unavailable')
    lead = inbox.get_lead(s, row['dialog'])
    holder = dialog_queue.holder(lead, time.time())
    if not inbox.writable(lead, inbox.client_config(s, lead)) or not (access.can_view(who, lead) or
            (who['role'] in dialog_queue.MANAGERS and dialog_queue.reason(lead) and
             holder in (None, inbox.window_key(device, grant['window'])))):
        access.fail(403, 'file_access_denied')
    return row


def filename(name):
    if not isinstance(name, str) or not name.strip() or name.strip() in ('.', '..') or len(name.encode('utf-8')) > 240 or any(
            c in '/\\' or unicodedata.category(c) in ('Cc', 'Cf', 'Cs') for c in name):
        access.fail(400, 'invalid_filename')
    return name.strip()


def receive(store, s, token, name, data):
    row = upload_grant(s, token)
    name = filename(name)
    if not 0 < len(data) <= jobs.MAX_FILE:
        access.fail(413, 'attachment_size')
    files.stage(path(store, row['id']), data)
    row.update(state='ready', name=name, size=len(data), sha256=files.digest(data))
    del access.registry(s)['tickets'][access.digest(token)]
    return status(row)


def staged(store, row):
    try:
        data = path(store, row['id']).read_bytes()
    except OSError:
        access.fail(503, 'original_unavailable')
    if len(data) != row['size'] or files.digest(data) != row['sha256']:
        access.fail(503, 'original_unavailable')
    return data


def reserve_send(store, s, who, device, lead, key):
    row = own(s, who, device, lead['id'], key)
    if row['state'] != 'ready' or row['until'] <= time.time():
        access.fail(409, 'attachment_unavailable')
    data = staged(store, row)
    row['state'] = 'sending'
    return row['name'], data, 'application/octet-stream'


def settle(s, lead, delivery, outcome):
    key = delivery.get('attachment')
    if not key:
        return None
    row = table(s)[key]
    if outcome == 'sent':
        from workspace.account_channels import ACCOUNT_CODES
        row.update(state='received' if row.get('channel') in ACCOUNT_CODES else 'pending',
                   at=now(), seq=lead.get('message_seq', len(lead['messages'])) + 1,
                   client=lead.get('paseo_client', ''), project=lead.get('paseo_project', ''),
                   department=delivery['department'])
    else:
        row.update(state='ready' if outcome == 'failed' else 'unknown', until=time.time() + DRAFT_TTL)
    return {k: row[k] for k in ('id', 'name', 'size')}


def document(row):
    return 'workspace-' + row.get('channel', 'telegram') + '-' + row['dialog'] + '-' + row['id'] + '-' + row['sha256']


def available(s, key, preview):
    row = table(s).get(key)
    if not row or row['state'] not in ('received', 'pending', 'archived') or (preview and not row.get('thumbnail')):
        access.fail(404, 'attachment_unavailable')
    return row


async def archive_one(store):
    with store.transaction() as s:
        prune(store, s)
        row = next((v for v in table(s).values() if v['state'] == 'pending' and
                    v.get('retry_at', 0) <= time.time()), None)
    if not row:
        return False
    try:
        data = path(store, row['id']).read_bytes()
        if files.digest(data) != row['sha256']:
            raise ValueError('original_unavailable')
        metadata = {k: row[k] for k in ('name', 'seq', 'client', 'project', 'at', 'person', 'department')}
        headers = {'X-XCRM-Delivery': quote(json.dumps(metadata, ensure_ascii=False), safe='')}
        doc_id = document(row)
        saved = (await files.bridge('PUT', 'attachments/' + doc_id, data=data, timeout=160, extra_headers=headers)).json()
        if saved != {'id': doc_id, 'sha256': row['sha256']}:
            raise ValueError('original_unconfirmed')
        with store.transaction() as s:
            table(s)[row['id']]['state'] = 'archived'
        path(store, row['id']).unlink(missing_ok=True)
    except (OSError, ValueError, httpx.HTTPError):
        with store.transaction() as s:
            live = table(s)[row['id']]
            if live['state'] == 'pending':
                live['attempts'] = min(9, live.get('attempts', 0) + 1)
                live['retry_at'] = time.time() + min(300, 2 ** live['attempts'])
    return True


async def original(store, row, preview=False):
    if preview:
        try:
            data = path(store, row['id']).with_suffix('.jpg').read_bytes()
        except OSError:
            access.fail(503, 'original_unavailable')
        if files.digest(data) != row['thumbnail_sha']:
            access.fail(503, 'original_unavailable')
        return data
    if row['state'] == 'received':
        return staged(store, row)
    if row['state'] == 'pending':
        try:
            return staged(store, row)
        except HTTPException:
            # The archival worker can finish and remove staging during a download.
            if path(store, row['id']).exists():
                raise
    response = await files.bridge('POST', 'original', data=document(row).encode(), timeout=45)
    if files.digest(response.content) != row['sha256']:
        access.fail(503, 'original_unavailable')
    return response.content
