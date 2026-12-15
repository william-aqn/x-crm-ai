"""Workspace side of the private account connector. A route is minted on inbound delivery."""
import asyncio
import re
from contextlib import asynccontextmanager

import httpx

from workspace.account_login import binding_revision
from workspace import max_station
from workspace.messenger import Incoming, InboundFile, MaxSendBlocked, Messenger, filename, hashed_id

SOCKET = '/run/xcrm-accounts/connector.sock'
ACCOUNT_CODES = ('telegram_account', 'max_account')
LOGIN_ERRORS = {'invalid_input', 'invalid_chats', 'invalid_keys', 'invalid_phone', 'changed',
                'invalid_code', 'invalid_password', 'expired', 'rate_limited', 'login_failed'}


def connection(timeout=20):
    return httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=SOCKET), base_url='http://connector',
                             timeout=timeout, trust_env=False)


def guest_policy(state, code, registration):
    policy = state.get('work_account_guest_replies', {}).get(code, {})
    return policy if policy.get('registration') == registration else {}


def guest_replies_enabled(state, code, binding):
    return guest_policy(state, code, binding_revision(binding)).get('enabled', False)


def set_guest_replies(store, code, registration, data):
    from fastapi import HTTPException
    from panel_i18n import board_text
    from workspace import telegram_inbox as inbox

    if (not isinstance(data, dict) or set(data) != {'revision', 'guest_revision', 'enabled'}
            or type(data['enabled']) is not bool or type(data['guest_revision']) is not int):
        raise HTTPException(400, board_text('accounts.invalid_input'))
    with store.transaction() as s:
        cfg = AccountChannel(code).config(s, 'client')
        policy = guest_policy(s, code, registration)
        if (not cfg.get('token') or registration != binding_revision(cfg['token'])
                or data['revision'] != registration or data['guest_revision'] != policy.get('revision', 0)):
            raise HTTPException(409, board_text('accounts.changed'))
        enabled = data['enabled']
        if enabled != policy.get('enabled', False):
            policy = {'registration': registration, 'enabled': enabled, 'revision': data['guest_revision'] + 1}
            s.setdefault('work_account_guest_replies', {})[code] = policy
            for lead in s['leads'].values():
                if lead.get('channel') == code and lead.get('account_binding') == cfg['token']:
                    inbox.apply_guest_mode(lead, enabled)
        return policy


async def owner_accounts(store, platform=None, action=None, data=None):
    from fastapi import HTTPException
    from panel_i18n import board_text

    def view(row, policy):
        state = {k: row[k] for k in ('configured', 'online', 'revision', 'chats')}
        state.update(guest_replies=policy.get('enabled', False), guest_revision=policy.get('revision', 0))
        a = row.get('attempt')
        state['attempt'] = {k: a[k] for k in ('id', 'phase', 'issue')} if a else None
        if action == 'challenge':
            state['qr'] = row.get('qr')
        return state

    if platform is not None and (platform not in ('telegram', 'max') or action not in
            ('start', 'code', 'password', 'cancel', 'challenge', 'disconnect', 'guest-replies')):
        raise HTTPException(404)
    try:
        async with connection() as client:
            if platform is None or action == 'guest-replies':
                response = await client.get('/owner/accounts')
            else:
                response = await client.post(f'/owner/accounts/{platform}/{action}', json=data)
        if response.status_code in (400, 409, 413):
            reason = response.json().get('detail')
            key = reason if isinstance(reason, str) and reason in LOGIN_ERRORS else 'invalid_input'
            raise HTTPException(response.status_code, board_text('accounts.' + key))
        response.raise_for_status()
        body = response.json()
        if platform is None or action == 'guest-replies':
            with store.transaction() as s:
                if 'max_station' in s:
                    body['max'] = max_station.board_row(s)
        if action == 'guest-replies':
            row = body[platform]
            policy = set_guest_replies(store, platform + '_account', row['revision'], data)
            return view(row, policy)
        with store.transaction() as s:
            if platform is None:
                return {p: view(body[p], guest_policy(s, p + '_account', body[p]['revision']))
                        for p in ('telegram', 'max')}
            return view(body, guest_policy(s, platform + '_account', body['revision']))
    except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError):
        raise HTTPException(503, board_text('accounts.unavailable')) from None


class AccountChannel(Messenger):
    personal = True
    text_limit, caption_limit = 4000, 1000

    def __init__(self, code):
        self.code = code

    def config(self, state, role):
        if self.code == 'max_account' and role == 'client' and 'max_station' in state:
            return max_station.profile(state)
        return state.get('work_accounts', {}).get(self.code, {}) if role == 'client' else {}

    def dialog_id(self, leads, cfg, peer):
        return hashed_id(self.code + ':' + cfg['bot_id'], peer)

    def writable(self, lead, cfg):
        return (super().writable(lead, cfg) and bool(re.fullmatch('[a-f0-9]{48}', lead['chat_id']))
                and lead.get('account_binding') == cfg.get('token')
                and lead['id'] == self.dialog_id(None, cfg, lead['chat_id']))

    def client(self, timeout=20):
        return connection(timeout)

    async def identify(self, http, token):
        raise ValueError('account_connector_only')

    def normalize(self, event, cfg):
        route = event['route']
        if not re.fullmatch('[a-f0-9]{48}', route) or event['account'] != cfg['bot_id']:
            raise ValueError('invalid_account_route')
        media = tuple(InboundFile(p['kind'], filename(p['name']), p['size'],
                                  {'mid': event['mid'], 'index': p['index']}) for p in event['media'])
        return Incoming(route, event['name'], event['text'], event['mid'], media=media)

    @asynccontextmanager
    async def typing(self, http, token, chat, active):
        yield

    async def send(self, http, token, peer, text, file=None, active=None, *, operation, incoming=None):
        if active and not active():
            return 'failed', None
        headers = {'X-Connection': token, 'X-Account-Channel': self.code}
        if file:
            import base64
            data = {'name': file[0], 'bytes': base64.b64encode(file[1]).decode('ascii')}
        else:
            data = None
        body = {'text': text, 'file': data, 'operation': operation, 'incoming': incoming}
        if self.code == 'max_account' and token.startswith('pc:'):
            response = await max_station.exchange(token, peer, 'reply', body, active)
        else:
            response = await http.post('/routes/' + peer + '/reply', headers=headers, json=body)
        if response.status_code == 403 and self.code == 'max_account' and response.json().get('detail') == MaxSendBlocked.reason:
            raise MaxSendBlocked()
        if response.status_code == 409:
            return 'failed', None
        if response.status_code == 502:
            return 'unknown', None
        response.raise_for_status()
        return 'sent', response.json()['mid']

    async def read_attachment(self, http, token, peer, media, limit):
        if self.code == 'max_account' and token.startswith('pc:'):
            r = await max_station.exchange(token, peer, 'attachment', media['reference'])
        else:
            r = await http.post('/routes/' + peer + '/attachment',
                                headers={'X-Connection': token, 'X-Account-Channel': self.code}, json=media['reference'])
        if r.status_code == 413:
            raise ValueError('media_too_large')
        if r.status_code == 404:
            raise ValueError('invalid_media')
        r.raise_for_status()
        if len(r.content) > limit:
            raise ValueError('media_too_large')
        return r.content

    async def read_drawing(self, http, token, reference, peer, limit):
        raise ValueError('invalid_media')


def ingest(store, packet):
    with store.transaction() as s:
        profiles = packet['profiles']
        if 'max_station' in s:
            profiles = {k: v for k, v in profiles.items() if k != 'max_account'}
        s['work_accounts'] = profiles
        cursor = s.setdefault('account_cursor', {})
        ingest_events(store, s, packet, profiles, cursor)


def ingest_events(store, s, packet, profiles, cursor):
    from workspace import customer_replies, telegram_inbox as inbox
    from workspace.messengers import ACCOUNT_CHANNELS

    for event in packet['events']:
        seq = event['seq']
        if cursor.get('journal') == packet['journal'] and seq <= cursor['seq']:
            continue
        adapter = ACCOUNT_CHANNELS[event['channel']]
        # Pending events from a revoked or replaced registration cannot start a job.
        cfg = profiles.get(adapter.code, {})
        if cfg.get('token') == event['binding']:
            incoming = adapter.normalize(event, cfg)
            if event['outgoing']:
                lid = adapter.dialog_id(s['leads'], cfg, incoming.peer)
                lead = s['leads'].get(lid)
                if lead:
                    inbox.pause_account(lead)
                    names = [p.name for p in incoming.media]
                    metadata = {'incoming_file': ', '.join(names)[:500]} if names else {}
                    inbox.append_message(store, lead, 'operator', incoming.text,
                                         **{adapter.code + '_message_id': incoming.message_id}, **metadata)
            else:
                customer_replies.receive(store, s, adapter, cfg, incoming)
        cursor.update(journal=packet['journal'], seq=seq)


async def poll(store, wake):
    async with connection() as client:
        while True:
            try:
                r = await client.get('/events')
                r.raise_for_status()
                packet = r.json()
                current = store.read()
                if 'max_station' in current:
                    packet['profiles'].pop('max_account', None)
                if packet['events'] or packet['profiles'] != current.get('work_accounts', {}):
                    ingest(store, packet)
                if packet['events']:
                    wake.set()
                    r = await client.post('/ack', json={'journal': packet['journal'], 'seq': packet['events'][-1]['seq']})
                    r.raise_for_status()
                    continue
            except (OSError, ValueError, httpx.HTTPError):
                if store.read().get('work_accounts'):
                    with store.transaction() as s:
                        s['work_accounts'] = {}
            await asyncio.sleep(2)
