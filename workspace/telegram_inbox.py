"""Private operator inbox. The registry owns routing, mode and delivery reservations."""
import json
import re
import sqlite3
from contextlib import closing
from itertools import islice
import time

import httpx
from fastapi import HTTPException

from workspace.state import now
from workspace import dialog_attachments, dialog_queue, incoming_media, paseo_files
from workspace.messenger import MaxSendBlocked, hashed_id
from workspace.messengers import TELEGRAM, channel, for_lead
from workspace import paseo_access as access, paseo_jobs as jobs

TAIL_SIZE = 15
PAGE_SIZE = 40
WINDOW_TTL = 35
RECENT_LIMIT = 5


def client_config(state, lead):
    return for_lead(lead).config(state, 'client')


def initialize(store):
    with store.transaction() as s:
        config = s['client_telegram']
        current = TELEGRAM.bot_id(config)
        migrate = not s.get('telegram_inbox_initialized')
        migrate_memory = not s.get('correspondence_handoff_migrated')
        archived_operators = set()
        if migrate_memory and history_path(store).is_file():
            with closing(sqlite3.connect(history_path(store))) as db:
                archived_operators = {row[0] for row in db.execute("SELECT DISTINCT lead FROM messages WHERE role='operator'")}
        for lead in s['leads'].values():
            if (migrate_memory and lead.get('chat_id') and 'memory_ready_through' not in lead
                    and (lead.get('paseo_assignee') or lead.get('assigned_at') or lead.get('operator_request')
                         or lead.get('status') == 'manager' or lead['id'] in archived_operators
                         or any(m['role'] == 'operator' for m in lead.get('messages', [])))):
                dialog_queue.checkpoint(lead)
            if (migrate and current and lead.get('chat_id') and
                    lead['id'] == hashed_id(config['username'], lead['chat_id'])):
                lead.setdefault('telegram_bot_id', current)
            delivery = lead.get('operator_delivery', {})
            if delivery.get('status') == 'sending':
                if 'through' not in delivery and lead.get('inbox_revision') == delivery.get('revision', -2) + 1:
                    # Pre-window reservation with no later arrivals before the restart.
                    delivery['through'] = lead.get('pending_auto', {}).get('seq', 0)
                delivery.update(status='unknown', at=now())
                dialog_attachments.settle(s, lead, delivery, 'unknown')
                settle_incoming(lead, delivery)
                touch(lead)
            if lead.get('reply', {}).get('status') in ('sending', 'generating'):
                sending = lead['reply']['status'] == 'sending'
                pending = lead.pop('inflight_auto', None)
                if pending and not sending:
                    lead.setdefault('pending_auto', pending)
                lead['reply'].update(status='failed', reason='delivery_unknown' if sending else 'interrupted', at=now())
                touch(lead)
            expire_windows(lead, time.time())
        s['telegram_inbox_initialized'] = True
        s['correspondence_handoff_migrated'] = True
        incoming_media.start_recovery(s)


def touch(lead):
    lead['inbox_revision'] = lead.get('inbox_revision', 0) + 1
    lead['updated_at'] = now()


def history_path(store):
    return store.root / 'telegram-inbox' / 'history.sqlite3'


def append_message(store, lead, role, text, **metadata):
    messages = lead['messages']
    seq = lead.get('message_seq', len(messages))
    if len(messages) >= TAIL_SIZE:
        # Archive immutable rows before evicting them. A rolled-back registry transaction
        # leaves at most an overlapping row, excluded by the read cursor and safe to insert again.
        path = history_path(store)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS messages (lead TEXT, seq INTEGER, role TEXT, '
                       'text TEXT, at TEXT, meta TEXT, PRIMARY KEY (lead, seq))')
            count = len(messages) - TAIL_SIZE + 1
            db.executemany('INSERT OR IGNORE INTO messages VALUES (?, ?, ?, ?, ?, ?)', [
                (lead['id'], seq - len(messages) + i + 1, msg['role'], msg['text'], msg.get('at', ''),
                 json.dumps({k: msg[k] for k in ('author','author_id','department','job','version','attachment',
                                                  'incoming_file','media_only','shared_contact',channel(lead) + '_message_id','memory_scope') if k in msg}))
                for i, msg in enumerate(messages[:count])])
        del messages[:count]
    scope = {k: lead['paseo_' + k] for k in ('client', 'project') if lead.get('paseo_' + k)}
    messages.append({'role': role, 'text': text, 'at': now(), **metadata, **({'memory_scope': scope} if scope else {})})
    lead['message_seq'] = seq + 1
    if role == 'operator' and 'memory_ready_through' not in lead:
        dialog_queue.checkpoint(lead)
    if role == 'user':
        lead['last_incoming_seq'] = seq + 1
    touch(lead)


def writable(lead, config):
    return for_lead(lead).writable(lead, config)


def read_positions(s, who):
    return access.registry(s).get('dialog_reads', {}).get(who['id'], {})


def is_unread(lead, positions):
    # History predating read tracking has no incoming cursor. Start counting with the next arrival.
    return lead.get('last_incoming_seq', 0) > positions.get(lead['id'], 0)


def unread_count(store, auth):
    with store.transaction() as s:
        who, _ = access.identity(s, auth)
        positions = read_positions(s, who)
        count = sum(is_unread(lead, positions) for lead in s['leads'].values()
                    if lead.get('chat_id') and access.can_view(who, lead))
    return {'count': count}


def mark_read(store, auth, lead_id, person, through, window=None):
    with store.transaction() as s:
        who, device = access.identity(s, auth)
        if who['id'] != person:
            access.fail(409, 'reader_changed')
        lead = readable_dialog(s, who, device, lead_id, window)
        if type(through) is not int or not 0 < through <= lead.get('message_seq', len(lead['messages'])):
            access.fail(400, 'invalid_cursor')
        seen = min(through, lead.get('last_incoming_seq', 0))
        if seen > read_positions(s, who).get(lead_id, 0):
            readers = access.registry(s).setdefault('dialog_reads', {})
            readers.setdefault(who['id'], {})[lead_id] = seen
        return {'unread': is_unread(lead, read_positions(s, who))}


def shortcuts(s, who):
    saved = access.registry(s).get('dialog_shortcuts', {}).get(who['id'], {})
    def rows(key):
        for lid in saved.get(key, []):
            lead = s['leads'].get(lid)
            if lead and lead.get('chat_id') and access.can_view(who, lead):
                yield {'id': lid, 'name': lead['name'], 'channel': channel(lead)}
    return {'pinned': list(rows('pinned')), 'recent': list(islice(rows('recent'), RECENT_LIMIT))}


def remember(s, who, lid, key, keep=True):
    saved = access.registry(s).setdefault('dialog_shortcuts', {}).setdefault(who['id'], {})
    previous = saved.get(key, [])
    if key == 'pinned' and keep == (lid in previous):
        return
    saved[key] = ([lid] if keep else []) + [other for other in previous if other != lid]


def pin_dialog(store, auth, lid, person, pinned):
    if type(pinned) is not bool:
        access.fail(400, 'invalid_request')
    with store.transaction() as s:
        who, _ = access.identity(s, auth)
        if person != who['id']:
            access.fail(409, 'reader_changed')
        access.visible_lead(s, who, lid)
        remember(s, who, lid, 'pinned', pinned)
        return shortcuts(s, who)


def summary(lead, config, positions):
    messages = lead.get('messages', [])
    return {'id': lead['id'], 'name': lead['name'], 'channel': channel(lead), 'mode': lead.get('inbox_mode', 'auto'),
            'revision': lead.get('inbox_revision', 0), 'updated_at': lead.get('updated_at', lead['created_at']),
            'needs_attention': bool(lead.get('needs_attention')), 'unread': is_unread(lead, positions),
            'writable': writable(lead, config),
            'assignee': lead.get('paseo_assignee', ''), 'operator': lead.get('operator_id', ''),
            'client': lead.get('paseo_client', ''), 'project': lead.get('paseo_project', ''), 'drawing': bool(lead.get('drawing')),
            'preview': (messages[-1]['text'] or messages[-1].get('incoming_file') or
                        messages[-1].get('attachment', {}).get('name', ''))[:120] if messages else ''}


def conversations(store, auth):
    with store.transaction() as s:
        who, _ = access.identity(s, auth)
        positions = read_positions(s, who)
        rows = [summary(lead, client_config(s, lead), positions) for lead in s['leads'].values()
                if lead.get('chat_id') and access.can_view(who, lead)]
    return sorted(rows, key=lambda row: (row['updated_at'], row['id']), reverse=True)


def get_lead(state, lead_id):
    lead = state['leads'].get(lead_id)
    if not lead or not lead.get('chat_id'):
        raise HTTPException(404, 'dialog_missing')
    return lead


def waiting_dialogs(store, auth, count_only=False):
    with store.transaction() as s:
        who, _ = access.identity(s, auth)
        enabled = who['role'] in dialog_queue.MANAGERS
        rows, count = [], 0
        stamp = time.time()
        if enabled:
            for lead in s['leads'].values():
                reason = dialog_queue.reason(lead)
                if (not reason or not writable(lead, client_config(s, lead)) or dialog_queue.holder(lead, stamp)
                        or lead.get('operator_delivery', {}).get('status') == 'sending'):
                    continue
                count += 1
                if not count_only:
                    rows.append({'id': lead['id'], 'name': lead['name'], 'channel': channel(lead), 'reason': reason,
                                 'through': lead.get('last_incoming_seq', 0),
                                 **({'qualified': True} if lead.get('qualified_request_at') else {}),
                                 'since': lead.get('operator_request', {}).get('at', lead.get('qualified_request_at', lead['created_at']))})
    rows.sort(key=lambda row: (row['reason'] != 'operator_request', not row.get('qualified'), row['since'], row['id']))
    return {'enabled': enabled, 'count': count, 'rows': rows}


def dismiss_waiting(s, who, lid, data):
    if who['role'] not in dialog_queue.MANAGERS:
        access.fail(403, 'role_denied')
    if data.get('person') != who['id']:
        access.fail(409, 'reader_changed')
    reason, through = data.get('reason'), data.get('through')
    if reason not in ('new', 'operator_request') or type(through) is not int or not 0 <= through < 2**53:
        access.fail(400, 'invalid_request')
    lead = get_lead(s, lid)
    if not writable(lead, client_config(s, lead)):
        access.fail(404, 'dialog_missing')
    if dialog_queue.holder(lead, time.time()) or lead.get('operator_delivery', {}).get('status') == 'sending':
        access.fail(409, 'queue_taken')
    current = dialog_queue.reason(lead)
    if lead.get('last_incoming_seq', 0) != through:
        access.fail(409, 'queue_changed')
    previous = lead.get('queue_dismissed', {})
    if current is None and (previous.get('reason'), previous.get('through')) == (reason, through):
        return {'ok': True}
    if current != reason:
        access.fail(409, 'queue_changed')

    if dialog_queue.pending_notice(lead, through):
        # A handoff that has not yet reached Telegram no longer needs an acknowledgement.
        lead.pop('pending_auto', None)
        lead.pop('unanswered_since', None)
        if lead.pop('inflight_auto', None):
            lead.update(mode_epoch=lead.get('mode_epoch', 0) + 1, hermes_context_seeded=False,
                        reply={'status': 'cancelled', 'at': now(), 'reason': 'request_closed'})
    lead.pop('operator_request', None)
    lead.pop('waiting_window', None)
    lead['queue_dismissed'] = {'through': through, 'reason': reason, 'person': who['id'], 'at': now()}
    lead['needs_attention'] = False
    touch(lead)
    return {'ok': True}


def readable_dialog(s, who, device, lid, window):
    lead = get_lead(s, lid)
    if access.can_view(who, lead):
        return lead
    if (window and who['role'] in dialog_queue.MANAGERS and dialog_queue.reason(lead)
            and writable(lead, client_config(s, lead)) and dialog_queue.holder(lead, time.time()) == window_key(device, window)):
        return lead
    access.fail(404, 'dialog_missing')


def operator_signature(department):
    return access.ROLES[department] + ' · ТопКлимат\n'


def detail(store, auth, lead_id, before=None, window=None):
    with store.transaction() as s:
        who, device = access.identity(s, auth)
        lead = readable_dialog(s, who, device, lead_id, window)
        config = client_config(s, lead)
        result = summary(lead, config, read_positions(s, who))
        adapter = for_lead(lead)
        result['reply_limits'] = {role: {'text': adapter.text_limit - len(operator_signature(role)),
                                         'caption': adapter.caption_limit - len(operator_signature(role))}
                                  for role in access.ROLES}
        result['temporary_access'] = not access.can_view(who, lead)
        indexed = access.registry(s).get('correspondence', {}).get(lead_id, {}).get('through', 0)
        result['memory_stage'] = 'searchable' if indexed or adapter.personal else 'indexing' if lead.get('memory_ready_through') else 'collecting'
        result['waiting'] = dialog_queue.reason(lead) if writable(lead, config) else None
        result['files'] = [] if result['temporary_access'] else paseo_files.by_dialog(s, lead_id)
        delivery = lead.get('operator_delivery')
        last_send = max((delivery or {}, lead.get('reply', {})), key=lambda row: row.get('at', ''))
        result['send_blocked'] = last_send.get('reason') == MaxSendBlocked.reason
        result['delivery'] = {k: delivery[k] for k in ('status', 'at', 'revision')} if delivery else None
        if delivery:
            result['delivery']['mine'] = delivery.get('person') == who['id']
        messages = lead['messages']
        first = lead.get('message_seq', len(messages)) - len(messages) + 1
        page = [{'seq': i, **m, 'at': m.get('at', '')}
                for i, m in enumerate(messages, first) if before is None or i < before]
        ceiling = min(before, first) if before is not None else first
    path = history_path(store)
    if ceiling > 1 and path.is_file():
        with closing(sqlite3.connect(path)) as db:
            db.row_factory = sqlite3.Row
            older = db.execute('SELECT seq, role, text, at, meta FROM messages WHERE lead=? AND seq<? '
                               'ORDER BY seq DESC LIMIT ?', (lead_id, ceiling, PAGE_SIZE + 1 - len(page))).fetchall()
            page = [{k: row[k] for k in ('seq','role','text','at')} | json.loads(row['meta'])
                    for row in reversed(older)] + page
    return {**result, 'messages': [public_message(s, lead_id, m) for m in page[-PAGE_SIZE:]], 'has_more': len(page) > PAGE_SIZE}


def public_message(s, dialog, row):
    message = {k: v for k, v in row.items() if k not in ('memory_scope', 'author_id', 'media_only', 'shared_contact')}
    if row['role'] == 'user':
        media = incoming_media.public(s, dialog, row['seq'])
        if media:
            message['media'] = media
            message.setdefault('incoming_file', media[0]['name'])
        if row.get('text') == incoming_media.PLACEHOLDER and row.get('media_only', True):
            message['text'] = ''
            if not media:
                message['media_missing'] = True
        elif row.get('incoming_file') and not media:
            message['media_missing'] = True
    return message


def check_write(lead, config, revision):
    if not writable(lead, config):
        raise HTTPException(409, 'bot_unavailable')
    if lead.get('inbox_revision', 0) != revision:
        raise HTTPException(409, 'dialog_changed')
    if lead.get('operator_delivery', {}).get('status') == 'sending' or lead.get('reply', {}).get('status') == 'sending':
        raise HTTPException(409, 'send_in_progress')


def pause_account(lead):
    lead.pop('pending_auto', None)
    if lead.get('reply', {}).get('status') == 'generating':
        lead['reply'].update(status='cancelled', reason='operator_takeover', at=now())
    lead.update(account_auto=False, account_mode_override=True, inbox_mode='operator', mode_epoch=lead.get('mode_epoch', 0) + 1,
                hermes_context_seeded=False)
    touch(lead)


def follows_guest_mode(lead):
    if 'account_mode_override' in lead:
        return not lead['account_mode_override']
    # Older registrations paused at epoch 1 on their first incoming message.
    # A takeover, mode switch or native reply advanced the epoch.
    return (lead.get('mode_epoch') == 1 and lead.get('account_auto') is False
            and not lead.get('operator_id') and not lead.get('operator_delivery')
            and not lead.get('operator_windows') and not lead.get('paseo_assignee'))


def apply_guest_mode(lead, enabled):
    if not follows_guest_mode(lead):
        return
    lead['account_mode_override'] = False
    if lead['account_auto'] == enabled:
        return
    if not enabled and lead.get('reply', {}).get('status') == 'generating' and lead.get('inflight_auto'):
        lead.setdefault('pending_auto', lead['inflight_auto'])
    lead['account_auto'] = enabled
    if not lead.get('operator_windows'):
        switch_operator(lead, '')


def bind_account(lead, binding, guest_replies):
    manual = bool(lead.get('account_binding') and not lead.get('account_auto') and not follows_guest_mode(lead))
    pause_account(lead)
    lead.update(account_binding=binding, account_mode_override=manual)
    apply_guest_mode(lead, guest_replies)


def switch_operator(lead, operator):
    mode = 'operator' if operator or lead.get('account_auto') is False else 'auto'
    if (mode, operator) == (lead.get('inbox_mode', 'auto'), lead.get('operator_id', '')):
        return
    if not operator and 'memory_ready_through' in lead:
        dialog_queue.checkpoint(lead)
    lead.update(inbox_mode=mode, operator_id=operator, mode_epoch=lead.get('mode_epoch', 0) + 1,
                hermes_context_seeded=False)
    lead.pop('unanswered_since', None)
    if lead.get('reply', {}).get('status') == 'generating':
        lead['reply'].update(status='cancelled', reason='operator_takeover', at=now())
        if operator and lead.get('inflight_auto'):
            lead.setdefault('pending_auto', lead['inflight_auto'])
    if operator and lead.get('pending_auto'):
        lead['unanswered_since'] = time.time()
    touch(lead)


def expire_windows(lead, stamp):
    viewers = lead.get('dialog_viewers', {})
    for key in [key for key, until in viewers.items() if until <= stamp]:
        del viewers[key]
    if not viewers:
        lead.pop('dialog_viewers', None)
    if lead.get('waiting_window') not in viewers:
        lead.pop('waiting_window', None)
    holders = lead.get('operator_windows')
    if holders is None:
        return
    # Older versions acquired on open and had no separate viewer registrations.
    # Only a window that has sent and is still present keeps the current operator.
    live = {key: viewers[key] for key in holders if key in viewers}
    if live or lead.get('operator_delivery', {}).get('status') == 'sending':
        lead['operator_windows'] = live
    else:
        del lead['operator_windows']
        switch_operator(lead, '')


def window_key(device, window):
    if not isinstance(window, str) or not re.fullmatch('[0-9a-f]{32}', window):
        access.fail(400, 'invalid_request')
    return device['id'] + ':' + window


def dialog_window(store, auth, lid, data):
    operation, window = data.get('operation'), data.get('window')
    if operation not in ('enter', 'claim', 'view', 'open', 'renew', 'close'):
        access.fail(400, 'invalid_request')
    with store.transaction() as s:
        who, device = access.identity(s, auth)
        if data.get('person') != who['id'] or data.get('device') != device['id']:
            access.fail(409, 'reader_changed')
        lead = get_lead(s, lid)
        key = window_key(device, window)
        stamp = time.time()
        expire_windows(lead, stamp)
        viewers = lead.get('dialog_viewers', {})
        regular = access.can_view(who, lead)
        available = writable(lead, client_config(s, lead))
        queued = available and dialog_queue.reason(lead) and who['role'] in dialog_queue.MANAGERS
        holder = dialog_queue.holder(lead, stamp)
        entering = operation in ('enter', 'claim')
        # A queue click may race another window or a confirmed reply. Do not give
        # the losing window a viewer lease or reveal the transcript on that click.
        if operation == 'claim' and not queued:
            return {'status': 'handled', 'revision': 0, 'operator': ''}
        if entering and queued:
            if holder not in (None, key) or lead.get('operator_delivery', {}).get('status') == 'sending':
                return {'status': 'taken', 'revision': 0, 'operator': ''}
            lead['waiting_window'] = key
        elif not regular and not (queued and holder == key):
            if operation == 'enter' and who['role'] in dialog_queue.MANAGERS:
                return {'status': 'handled', 'revision': 0, 'operator': ''}
            if operation == 'renew' and queued:
                return {'status': 'taken' if holder else 'expired', 'revision': 0, 'operator': ''}
            if operation in ('renew', 'close') and (key in viewers or who['role'] in dialog_queue.MANAGERS):
                viewers.pop(key, None)
                expire_windows(lead, stamp)
                return {'status': 'handled' if operation == 'renew' else 'closed', 'revision': 0, 'operator': ''}
            access.fail(404, 'dialog_missing')
        if operation == 'close':
            viewers.pop(key, None)
            expire_windows(lead, stamp)
            status = 'closed'
        elif not available:
            status = 'readonly'
        elif operation == 'renew' and key not in viewers:
            status = 'expired'
        else:
            if viewers.get(key, 0) <= stamp + WINDOW_TTL - 12:
                lead.setdefault('dialog_viewers', {})[key] = stamp + WINDOW_TTL
                if key in lead.get('operator_windows', {}):
                    lead['operator_windows'][key] = stamp + WINDOW_TTL
            status = 'active'
        return {'status': status, 'revision': lead.get('inbox_revision', 0),
                'operator': lead.get('operator_id', '')}


def active_sender_window(lead, device, window, stamp, *, taking=True):
    key = window_key(device, window)
    if key not in lead.get('dialog_viewers', {}):
        access.fail(409, 'takeover_required')
    if taking and dialog_queue.holder(lead, stamp) not in (None, key):
        access.fail(409, 'queue_taken')
    return key


def take_operator_window(s, lead, who, key, stamp):
    # Sending from an open window temporarily suspends replies. Only a deliberate
    # mode change (or a native messenger reply) changes the account preference.
    if lead.get('operator_id') != who['id']:
        lead['operator_windows'] = {}
    switch_operator(lead, who['id'])
    holders = lead.setdefault('operator_windows', {})
    if key not in holders:
        remember(s, who, lead['id'], 'recent')
    holders[key] = lead['dialog_viewers'][key] = stamp + WINDOW_TTL


def set_mode(store, auth, lead_id, revision, mode, window=None):
    with store.transaction() as s:
        who, device = access.identity(s, auth)
        lead = readable_dialog(s, who, device, lead_id, window)
        personal = for_lead(lead).personal
        if window is None and (mode == 'operator' or personal):
            access.fail(409, 'send_to_takeover')
        stamp = time.time()
        expire_windows(lead, stamp)
        config = client_config(s, lead)
        check_write(lead, config, revision)
        permission_changed = personal and lead.get('account_auto') != (mode == 'auto')
        if personal:
            lead.update(account_auto=mode == 'auto', account_mode_override=True)
        if window is not None:
            key = active_sender_window(lead, device, window, stamp, taking=mode == 'operator')
            if mode == 'operator':
                take_operator_window(s, lead, who, key, stamp)
                dialog_queue.checkpoint(lead)
            else:
                if lead.get('operator_id') != who['id'] and not (
                        personal and not lead.get('operator_id') and lead.get('inbox_mode') == 'operator'
                        and not lead.get('operator_windows') and dialog_queue.holder(lead, stamp) in (None, key)):
                    access.fail(409, 'dialog_taken')
                lead.pop('operator_windows', None)
                switch_operator(lead, '')
        else:
            if (lead.get('operator_windows') or
                    (lead.get('operator_id') not in (None, '', who['id']) and who['role'] not in access.FULL)):
                access.fail(409, 'dialog_taken')
            switch_operator(lead, '')
        if permission_changed and lead.get('inbox_revision', 0) == revision:
            touch(lead)
        return summary(lead, config, read_positions(s, who))


def settle_incoming(lead, delivery):
    pending = lead.get('pending_auto')
    if pending and pending['seq'] <= delivery.get('through', 0):
        lead.pop('pending_auto')
        lead.pop('unanswered_since', None)


async def operator_reply(store, auth, lead_id, revision, text, department, job_id='', file_version='', window=None,
                         attachment=''):
    department = access.role(department)
    pdf = None
    upload = None
    if attachment and (job_id or file_version or not window):
        access.fail(400, 'invalid_request')
    def drawing(s, who):
        job = paseo_files.target_for(s, who, job_id)
        if job['dialog'] != lead_id or job['test']:
            access.fail(409, 'artifact_not_sendable')
        v = paseo_files.version_for(paseo_files.version_owner(s, job, file_version), file_version, 'dwg')
        if v['state'] != 'ready':
            access.fail(409, 'original_pending')
        return v

    # Read native storage outside the registry lock and recheck permissions and the draft before sending.
    if file_version:
        with store.transaction() as s:
            who, _ = access.identity(s, auth)
            v = drawing(s, who)
        pdf = await paseo_files.read_original(v, 'pdf')
    with store.transaction() as s:
        who, device = access.identity(s, auth)
        lead = readable_dialog(s, who, device, lead_id, window)
        if who['role'] not in access.FULL and who['role'] != department:
            access.fail(403, 'role_denied')
        parts = [who['id'], text, department, job_id] + ([file_version] if file_version else [])
        if attachment:
            parts.append({'attachment': attachment})
        digest = access.digest(json.dumps(parts))
        previous = lead.get('operator_delivery', {})
        # The reviewed revision identifies this send. Even after later sends, replaying an
        # older revision can only conflict. No Telegram call is retried on an ambiguous result.
        if previous.get('revision') == revision and previous.get('digest') == digest:
            return {'status': previous['status']}
        config = client_config(s, lead)
        check_write(lead, config, revision)
        stamp = time.time()
        expire_windows(lead, stamp)
        key = None
        if window is not None:
            key = active_sender_window(lead, device, window, stamp)
        elif 'operator_windows' in lead or lead.get('operator_id') != who['id'] or lead.get('inbox_mode') != 'operator':
            access.fail(409, 'takeover_required')
        if key is None and dialog_queue.holder(lead, stamp):
            access.fail(409, 'queue_taken')
        if file_version:
            drawing(s, who)
        elif job_id:
            job = jobs.job_for(s, who, job_id)
            if job['dialog'] != lead_id or job['test'] or job['kind'] != 'drawing_pdf':
                access.fail(409, 'artifact_not_sendable')
            pdf = jobs.read_pdf(store, job)
        signed = (operator_signature(department) + text).rstrip()
        adapter = for_lead(lead)
        limit = adapter.caption_limit if pdf or attachment else adapter.text_limit
        if len(signed) > limit:
            access.fail(400, 'invalid_text')
        if attachment:
            upload = dialog_attachments.reserve_send(store, s, who, device, lead, attachment)
        first_reply = lead.get('operator_id') != who['id']
        # Claim only after every send precondition passed, under the same lock as the
        # Telegram reservation. A displaced person's open windows stay ordinary readers.
        if key is not None:
            take_operator_window(s, lead, who, key, stamp)
        token, chat_id = config['token'], lead['chat_id']
        through = max(lead.get('last_incoming_seq', 0), lead.get('pending_auto', {}).get('seq', 0))
        was_waiting = bool(dialog_queue.reason(lead))
        lead['operator_delivery'] = {'revision': revision, 'digest': digest, 'status': 'sending', 'at': now(),
                                     'through': through, 'person': who['id']}
        if attachment:
            lead['operator_delivery'].update(attachment=attachment, department=department)
        touch(lead)
        reserved_revision = lead['inbox_revision']

    status, message_id = 'unknown', None
    send_reason = None
    try:
        async with adapter.client(15) as client:
            file = upload or (('project.pdf', pdf, 'application/pdf') if pdf else None)
            # MAX uploads precede delivery. A disconnect during an upload revokes the final send.
            options = {'operation': 'operator:' + str(revision) + ':' + digest} if adapter.personal else {}
            status, message_id = await adapter.send(client, token, chat_id, signed, file,
                                               active=lambda: client_config(store.read(), lead) == config, **options)
    except MaxSendBlocked:
        status, send_reason = 'failed', MaxSendBlocked.reason
    except (httpx.HTTPError, ValueError, AttributeError):
        pass
    finally:
        with store.transaction() as s:
            lead = get_lead(s, lead_id)
            attached = dialog_attachments.settle(s, lead, lead['operator_delivery'], status)
            if status == 'sent':
                if was_waiting and not access.registry(s)['people'][who['id']].get('revoked'):
                    dialog_queue.answered(lead, who, through)
                if lead['inbox_revision'] == reserved_revision:
                    lead['needs_attention'] = False
                meta = {'version': file_version} if file_version else {}
                if attached:
                    meta['attachment'] = attached
                if message_id:
                    meta[adapter.code + '_message_id'] = message_id
                append_message(store, lead, 'operator', text, author=who['name'], author_id=who['id'],
                               department=department, job=job_id, **meta)
                if first_reply:
                    dialog_queue.checkpoint(lead)
            else:
                lead['needs_attention'] = True
                touch(lead)
            lead['operator_delivery'].update(status=status, at=now())
            if send_reason:
                lead['operator_delivery']['reason'] = send_reason
            if status in ('sent', 'unknown'):
                settle_incoming(lead, lead['operator_delivery'])
            expire_windows(lead, time.time())
    return {'status': status}
