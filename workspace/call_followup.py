"""One-time customer bot invitations and reviewed SMS and messenger delivery."""
import asyncio
import hmac
import logging
import re
import secrets
import time
import uuid

import httpx
from fastapi import HTTPException
from workspace import audio_share, dialog_attachments, parties, paseo_access as access, paseo_files, paseo_jobs, sms_settings
from workspace import telegram_inbox as inbox
from workspace.messengers import CHANNELS


DAY = 86400
MAX_FILES = 5
PREFIX = 'call_'
TOKEN = re.compile(r'call_[A-Za-z0-9_-]{32}')


def rows(s):
    return s.setdefault('call_followups', {})


def current_author(s, row):
    p = access.registry(s)
    if row['kind'] == 'chatgpt':
        return row['person'] == 'owner' and not p['people'].get('owner', {}).get('revoked')
    device = p['devices'].get(row['registration'], {})
    person = p['people'].get(row['person'], {})
    if (device.get('id') != row['device'] or device.get('person') != row['person'] or device.get('revoked')
            or device.get('pending_binding') or not person or person.get('revoked')):
        return False
    if row.get('client'):
        return (parties.settings(s)['revision'] == row['companies_revision'] and
                (person['role'] in access.FULL or any(l.get('paseo_client') == row['client'] and access.can_view(person, l)
                                                     for l in s.get('leads', {}).values())))
    return True


def open_review(s, auth, job, draft='', *, kind='audio', client='', customer='', chat='', phone='', channel=''):
    who, device = access.identity(s, auth)
    registration = access.digest(auth[7:])
    record = rows(s).get(job)
    if not record:
        if kind == 'audio':
            receipt = audio_share.bucket(s).get('chats', {}).get(job)
            if receipt is None:
                audio = audio_share.owned_job(s, job, device, {})
                if audio.get('agent') != job or audio['state'] != 'chat':
                    access.fail(409, 'recording_not_ready')
            elif (receipt.get('person'), receipt.get('device')) != (who['id'], device['id']):
                access.fail(404, 'recording_unavailable')
        record = rows(s)[job] = dict(id=job, person=who['id'], device=device['id'], registration=registration,
                                     kind=kind, client=client, customer=customer, chat=chat, phone=phone, channel=channel,
                                     companies_revision=parties.settings(s)['revision'], state='draft',
                                     revision=0, message='', files=[], until=time.time()+DAY)
    if (record['registration'] != registration or (record['kind'], record['client'], record['chat']) != (kind, client, chat)
            or not current_author(s, record) or record['until'] <= time.time()):
        access.fail(404, 'recording_unavailable')
    if record['state'] == 'draft' and not record['message'] and draft:
        record['message'] = draft[:3000]
        record['revision'] += 1
    return review_ticket(s, record, who, device)


def review_ticket(s, record, who, device):
    tickets = access.active_tickets(s)
    token = access.issue_ticket(tickets, who, device, followup=record['id'], registration=record['registration'])
    tickets[access.digest(token)]['until'] = time.time() + 1800
    return token


def authorized(s, token):
    owner = s.get('owner_invitation_tickets', {}).get(access.digest(token))
    if owner:
        if owner['until'] <= time.time():
            access.fail(403, 'review_expired')
        return owner_row(s, owner['job'])
    grant, _, _ = access.ticket_identity(s, token)
    row = rows(s).get(grant.get('followup'))
    if (not row or row['registration'] != grant.get('registration') or not current_author(s, row)
            or row['until'] <= time.time()):
        access.fail(403, 'review_expired')
    return row


def channel_ready(adapter, cfg):
    return bool(cfg.get('enabled') and cfg.get('token') and adapter.bot_id(cfg))


def view(s, row):
    return {**{k: row[k] for k in ('kind', 'customer', 'revision', 'message', 'state', 'channel', 'phone', 'next_part') if k in row},
            'files': [{k: f[k] for k in ('id', 'name', 'size')} for f in row['files']],
            'channels': [code for code, a in CHANNELS.items() if channel_ready(a, a.config(s, 'client'))],
            'sms_ready': bool(sms_settings.settings(s)['active'])}


def editable(row, revision):
    if row['state'] != 'draft' or type(revision) is not int or row['revision'] != revision:
        access.fail(409, 'review_changed')


def file_path(store, row, key):
    return store.root / 'call-materials' / row['id'] / key


def add_file(store, row, revision, name, data):
    name = dialog_attachments.filename(name)
    if not 0 < len(data) <= paseo_jobs.MAX_FILE:
        access.fail(413, 'file_too_large')
    key = paseo_files.digest(data)
    if row['state'] == 'draft' and any(f['id'] == key and f['name'] == name for f in row['files']):
        return
    editable(row, revision)
    if len(row['files']) >= MAX_FILES or any(f['id'] == key for f in row['files']):
        access.fail(409, 'file_limit')
    paseo_files.stage(file_path(store, row, key), data)
    row['files'].append(dict(id=key, name=name, size=len(data)))
    row['revision'] += 1


def remove_file(row, revision, key):
    editable(row, revision)
    if not any(f['id'] == key for f in row['files']):
        access.fail(404, 'file_missing')
    row['files'] = [f for f in row['files'] if f['id'] != key]
    row['revision'] += 1


def number(value):
    if not isinstance(value, str) or not re.fullmatch(r'\+?[0-9() -]{7,32}', value.strip()):
        access.fail(400, 'invalid_phone')
    digits = re.sub(r'[^0-9]', '', value)
    if not value.strip().startswith('+'):
        if len(digits) == 11 and digits.startswith('8'):
            digits = '7' + digits[1:]
        elif len(digits) == 10:
            digits = '7' + digits
        elif len(digits) != 11 or not digits.startswith('7'):
            access.fail(400, 'invalid_phone')
    if not re.fullmatch('[1-9][0-9]{6,14}', digits):
        access.fail(400, 'invalid_phone')
    return digits


def client_phone(s, client, who):
    """Suggest only an unambiguous phone explicitly shared in a linked, visible dialog."""
    phones = set()
    for lead in s['leads'].values():
        if lead.get('paseo_client') != client or not access.can_view(who, lead):
            continue
        for message in lead.get('messages', []):
            if message['role'] != 'user' or not message.get('shared_contact'):
                continue
            for value in re.findall(r'^Телефон для связи: ([+0-9 ()-]+)$', message['text'], re.MULTILINE):
                try:
                    phones.add(number(value))
                except HTTPException:
                    continue
    return phones.pop() if len(phones) == 1 else ''


async def submit(store, ticket, data, *, resolve=authorized):
    revision, source = data.get('revision'), data.get('channel')
    phone, message = number(data.get('phone')), data.get('message')
    if not isinstance(source, str) or source not in CHANNELS or not isinstance(message, str) or len(message) > 3000:
        access.fail(400, 'invalid_review')
    adapter, message = CHANNELS[source], message.strip()
    key = access.digest(f'{revision}\n{phone}\n{source}\n{message}')
    with store.transaction() as s:
        row = resolve(s, ticket)
        if row.get('submission') == key:
            return view(s, row)
        editable(row, revision)
        if not message and not row['files'] and row['kind'] == 'audio':
            access.fail(400, 'empty_materials')
        cfg = adapter.config(s, 'client')
        if not channel_ready(adapter, cfg):
            access.fail(409, 'bot_unavailable')
        sms_settings.active(s)
    payload = PREFIX + secrets.token_urlsafe(24)
    try:
        url = await adapter.start_link(cfg, payload)
    except (httpx.HTTPError, HTTPException, ValueError, TypeError, KeyError, AttributeError):
        access.fail(409, 'bot_unavailable')
    with store.transaction() as s:
        row = resolve(s, ticket)
        if row.get('submission') == key:
            return view(s, row)
        editable(row, revision)
        if adapter.config(s, 'client') != cfg:
            access.fail(409, 'bot_unavailable')
        provider, account = sms_settings.active(s)
        job = row['id']
        row.update(state='sms_sending', message=message, phone=phone, channel=source, bot=adapter.bot_id(cfg),
                   provider=provider.code, invite=access.digest(payload), submission=key, next_part=0,
                   revision=revision+1, until=time.time()+7*DAY)
    invitation = 'Материалы после звонка' if row['kind'] == 'audio' else 'Приглашение в чат компании'
    status, reference = 'unknown', ''
    try:
        result = await sms_settings.send(provider, account, phone, invitation + ': ' + url)
        status, reference = result.status, result.reference
    finally:
        with store.transaction() as s:
            row = rows(s)[job]
            # The customer may redeem the link before the provider acknowledges it or the caller disconnects.
            if row.get('submission') == key:
                row.update(sms_status=status, sms_reference=reference)
                if row['state'] == 'sms_sending':
                    row['state'] = {'accepted': 'waiting', 'failed': 'sms_failed', 'unknown': 'sms_unknown'}[status]
                    if status == 'failed':
                        row.pop('invite', None)
            snapshot = view(s, row)
    return snapshot


def redeem(s, adapter, cfg, payload, dialog):
    if not TOKEN.fullmatch(payload):
        return None
    digest = access.digest(payload)
    for row in rows(s).values():
        if (row.get('channel') == adapter.code and row.get('bot') == adapter.bot_id(cfg)
                and hmac.compare_digest(row.get('invite', ''), digest) and row['until'] > time.time()
                and row['state'] in ('waiting', 'sms_sending', 'sms_unknown') and current_author(s, row)):
            row.pop('invite')
            lead = s.get('leads', {}).get(dialog)
            if lead:
                who = access.registry(s)['people'][row['person']]
                if (not access.can_view(who, lead) or
                        row['client'] and lead.get('paseo_client') not in ('', None, row['client'])):
                    row['state'] = 'link_conflict'
                    return None
            row.update(state='queued', dialog=dialog)
            if not row['message'] and not row['files']:
                row['message'] = 'Здравствуйте! Здесь можно продолжить общение с нашей командой.'
            return row
    return None


def control(row, revision, action):
    if type(revision) is not int or revision != row['revision']:
        access.fail(409, 'review_changed')
    if action == 'edit' and row['state'] == 'sms_failed':
        row.update(state='draft', submission='', until=time.time()+DAY)
    elif action == 'retry' and row['state'] == 'delivery_failed':
        row['state'] = 'queued'
    elif action == 'cancel' and row['state'] in ('draft', 'waiting', 'sms_unknown', 'queued', 'delivery_failed'):
        row.update(state='cancelled')
        row.pop('invite', None)
    else:
        access.fail(409, 'review_changed')
    row['revision'] += 1


def owner_row(s, job):
    row = rows(s).get(job)
    if not row or row['kind'] != 'chatgpt' or row['until'] <= time.time() or not current_author(s, row):
        access.fail(404, 'invitation_missing')
    return row


def owner_ticket(s, job):
    owner_row(s, job)
    token = secrets.token_urlsafe(32)
    s.setdefault('owner_invitation_tickets', {})[access.digest(token)] = {'job': job, 'until': time.time()+1800}
    return token


def owner_proposal(s, phone, channel, origin):
    phone = number(phone)
    options = [a.code for a in CHANNELS.values() if channel_ready(a, a.config(s, 'client'))]
    sms_settings.active(s)
    if not options:
        access.fail(409, 'bot_unavailable')
    if not channel and len(options) > 1:
        return {'status': 'choose_channel', 'channels': options}
    channel = channel or options[0]
    if channel not in options:
        access.fail(409, 'bot_unavailable')
    stamp = time.time()
    bot = CHANNELS[channel].bot_id(CHANNELS[channel].config(s, 'client'))
    row = next((v for v in rows(s).values() if v['kind'] == 'chatgpt' and v['state'] == 'draft' and v['preview_bot'] == bot
                and v['phone'] == phone and v['channel'] == channel and v['revision'] == 0 and v['until'] > stamp), None)
    if not row:
        job = str(uuid.uuid4())
        access.owner_person(s)
        row = rows(s)[job] = dict(id=job, kind='chatgpt', person='owner', device='', registration='', client='',
                                  customer='', chat='', phone=phone, channel=channel, state='draft', revision=0,
                                  message='', files=[], preview_bot=bot, until=stamp+1800)
    name = 'Telegram' if channel == 'telegram' else 'MAX'
    confirm = f'Отправить SMS на +{phone} с приглашением в {name}'
    row['owner_confirm'] = confirm
    row['owner_submission'] = access.digest(f'0\n{phone}\n{channel}\n')
    return {'status': 'draft', 'invitation_id': row['id'], 'confirm_text': confirm,
            'review_url': origin + '/board/invitations/' + row['id']}


async def owner_send(store, job, confirm):
    with store.transaction() as s:
        row = owner_row(s, job)
        if not isinstance(confirm, str) or confirm != row['owner_confirm']:
            access.fail(409, 'confirmation_mismatch')
        if row['state'] != 'draft':
            if row.get('submission') != row.get('owner_submission'):
                access.fail(409, 'review_changed')
            return {'status': row['state']}
        if row['revision'] != 0:
            access.fail(409, 'review_changed')
        channel = row['channel']
        data = dict(revision=0, phone='+'+row['phone'], channel=channel, message='')
    def confirmed(s, job):
        row = owner_row(s, job)
        if row['preview_bot'] != CHANNELS[channel].bot_id(CHANNELS[channel].config(s, 'client')):
            access.fail(409, 'bot_unavailable')
        return row
    result = await submit(store, job, data, resolve=confirmed)
    return {'status': result['state']}


async def deliver_one(store):
    with store.transaction() as s:
        row = next((r for r in rows(s).values() if r['state'] == 'queued'), None)
        if not row:
            return False
        job, part = row['id'], row['next_part']
        lead = s.get('leads', {}).get(row['dialog'])
        adapter = CHANNELS[row['channel']]
        cfg = adapter.config(s, 'client')
        if lead and row['client'] and lead.get('paseo_client') != row['client']:
            row['state'] = 'link_conflict'
            return True
        if (row['until'] <= time.time() or not current_author(s, row) or not lead
                or not access.can_view(access.registry(s)['people'][row['person']], lead)
                or not adapter.writable(lead, cfg) or row['bot'] != adapter.bot_id(cfg)):
            row['state'] = 'delivery_failed'
            return True
        peer = lead['chat_id']
        is_text = bool(row['message']) and part == 0
        message = row['message'] if is_text else ''
        item = None if is_text else row['files'][part - bool(row['message'])]
        attachment = item.setdefault('attachment_id', secrets.token_hex(16)) if item else ''
        row['state'] = 'delivering'
    def active():
        state = store.read()
        target = state['leads'].get(row['dialog'])
        return (target is not None and row['until'] > time.time() and cfg == adapter.config(state, 'client')
                and current_author(state, row) and access.can_view(access.registry(state)['people'][row['person']], target)
                and (not row['client'] or target.get('paseo_client') == row['client']))
    status, file, mid = 'unknown', None, None
    try:
        if item:
            content = await asyncio.to_thread(file_path(store, row, item['id']).read_bytes)
            if len(content) != item['size'] or paseo_files.digest(content) != item['id']:
                raise OSError('file_changed')
            file = item['name'], content, 'application/octet-stream'
            await asyncio.to_thread(paseo_files.stage, dialog_attachments.path(store, attachment), content)
            with store.transaction() as s:
                dialog_attachments.table(s)[attachment] = dict(id=attachment, person=row['person'], device=row['device'],
                    dialog=row['dialog'], channel=row['channel'], name=item['name'], size=item['size'], sha256=item['id'],
                    state='unknown', until=row['until'])
        async with adapter.client(30) as http:
            status, mid = await adapter.send(http, cfg['token'], peer, message, file, active=active)
    except OSError:
        status = 'failed'
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        status = 'unknown'
    with store.transaction() as s:
        row = rows(s)[job]
        if status == 'sent':
            lead = s['leads'][row['dialog']]
            who = access.registry(s)['people'][row['person']]
            meta = {adapter.code + '_message_id': mid} if mid is not None else {}
            if attachment:
                meta['attachment'] = dialog_attachments.settle(s, lead, {'attachment': attachment, 'department': who['role']}, 'sent')
            inbox.append_message(store, lead, 'operator', message, author=who['name'],
                                 author_id=who['id'], department=who['role'], **meta)
            row['next_part'] += 1
            row['state'] = 'sent' if row['next_part'] == len(row['files']) + bool(row['message']) else 'queued'
        else:
            row['state'] = 'delivery_failed' if status == 'failed' else 'delivery_unknown'
    return True


def recover(store):
    with store.transaction() as s:
        for row in rows(s).values():
            if row['state'] == 'sms_sending':
                row['state'] = 'sms_unknown'
            elif row['state'] == 'delivering':
                row['state'] = 'delivery_unknown'


def prune(store):
    root = store.root / 'call-materials'
    with store.transaction() as s:
        tickets = s.get('owner_invitation_tickets', {})
        for key in [k for k, v in tickets.items() if v['until'] <= time.time()]:
            del tickets[key]
        entries = rows(s)
        for job, row in list(entries.items()):
            if row['until'] <= time.time() and row['state'] not in ('sms_sending', 'delivering'):
                del entries[job]
        if root.exists():
            for directory in root.iterdir():
                if directory.is_symlink() or not directory.is_dir() or not audio_share.ID.fullmatch(directory.name):
                    continue
                keep = {f['id'] for f in entries.get(directory.name, {}).get('files', [])}
                for path in directory.iterdir():
                    if path.name not in keep and (re.fullmatch(r'[a-f0-9]{64}|[a-f0-9]{32}\.tmp', path.name)):
                        path.unlink(missing_ok=True)
                if not any(directory.iterdir()):
                    directory.rmdir()


async def run(store, wake):
    recover(store)
    while True:
        wake.clear()
        try:
            if await deliver_one(store):
                continue
        except Exception as error:
            logging.getLogger('workspace').warning('Invitation delivery failed: %s', type(error).__name__)
            with store.transaction() as s:
                for row in rows(s).values():
                    if row['state'] == 'delivering':
                        row['state'] = 'delivery_unknown'
        try:
            await asyncio.wait_for(wake.wait(), 10)
        except TimeoutError:
            pass
