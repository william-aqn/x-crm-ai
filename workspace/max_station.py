"""Transport for the owner's MAX account, connected through a single Paseo workstation."""
import asyncio
import re
import secrets
import time
from dataclasses import dataclass, field

import httpx
from fastapi import APIRouter, HTTPException, Request

from workspace import paseo_access as access
from workspace.account_login import binding_revision
from workspace.messenger import MEDIA_LIMIT, MaxSendBlocked

CODE = 'max_account'
EVENT_LIMIT = 2 * 1024 * 1024
PART_LIMIT = 4 * 1024 * 1024
OFFLINE = 25
_change = asyncio.Lock()


def owner(state, request):
    auth = request.headers.get('authorization', '')
    person, device = access.identity(state, auth)
    if person['id'] != 'owner':
        access.fail(403, 'role_denied')
    return device, access.digest(auth[7:])


def current(state, request, data):
    device, key = owner(state, request)
    station = state.get('max_station', {})
    if (station.get('device') != device['id'] or station.get('registration') != key
            or station.get('revision') != data.get('revision') or not station.get('binding')):
        access.fail(409, 'station_conflict')
    return station


def profile(state):
    station = state.get('max_station', {})
    if not station.get('binding'):
        return {}
    registry = access.registry(state)
    device = registry['devices'].get(station['registration'], {})
    enabled = (station.get('online') and time.time() - station.get('seen', 0) < OFFLINE
               and device.get('id') == station['device'] and device.get('person') == 'owner'
               and not device.get('revoked') and not device.get('pending_binding')
               and not registry['people'].get('owner', {}).get('revoked'))
    return {'enabled': bool(enabled), 'token': 'pc:' + station['binding'], 'bot_id': station['account']}


def board_row(state):
    cfg = profile(state)
    return {'configured': bool(cfg), 'online': bool(cfg.get('enabled')), 'chats': state['max_station'].get('chats', []),
            'revision': binding_revision(cfg.get('token')), 'attempt': None}


def status(state, request):
    from workspace import account_channels
    device, key = owner(state, request)
    station = state.get('max_station', {})
    cfg = profile(state) if 'max_station' in state else state.get('work_accounts', {}).get(CODE, {})
    ours = station.get('device') == device['id'] and station.get('registration') == key
    return {'revision': station.get('revision', 'none'), 'here': ours,
            'session': binding_revision(station.get('binding')) if ours else 'none',
            'configured': bool(cfg), 'online': bool(cfg.get('enabled')),
            'guest': account_channels.guest_replies_enabled(state, CODE, cfg.get('token')),
            'chats': station.get('chats', []), 'local': 'max_station' in state}


def valid_number(value):
    return isinstance(value, str) and re.fullmatch(r'[1-9][0-9]{0,18}', value)


async def activate(store, request, data):
    from workspace import account_channels, customer_replies, telegram_inbox as inbox
    binding, account, chats = (data.get(k) for k in ('binding', 'account', 'chats'))
    if (not isinstance(binding, str) or not re.fullmatch('[a-f0-9]{48}', binding)
            or not valid_number(account) or not isinstance(chats, list) or len(chats) > 256
            or not all(isinstance(v, str) and re.fullmatch(r'-?[1-9][0-9]{0,18}', v) for v in chats)):
        access.fail(400, 'invalid_request')
    async with _change:
        state = store.read()
        info = status(state, request)
        old = state.get('max_station', {})
        if data.get('revision') != info['revision']:
            access.fail(409, 'station_conflict')
        if info['here'] and old.get('binding') == binding and old.get('account') == account:
            return {**info, 'routes': old.get('seeds', [])}
        # A failed QR attempt cannot reach this step. Only a verified, ready local session
        # may retire the server-side reader, including across container restarts.
        seeds = []
        if 'max_station' not in state:
            async with account_channels.connection() as client:
                legacy = (await client.get('/owner/accounts')).raise_for_status().json()['max']
                if data.get('previous') != legacy['revision']:
                    access.fail(409, 'station_conflict')
                response = await client.post('/owner/retire-max', json={'revision': legacy['revision'], 'account':account})
                seeds = response.raise_for_status().json()['routes']
        elif old.get('account') == account:
            seeds = old.get('seeds', [])
        if chats:
            seeds = [r for r in seeds if r['chat'] in chats]
        with store.transaction() as s:
            device, key = owner(s, request)
            if status(s, request)['revision'] != info['revision']:
                access.fail(409, 'station_conflict')
            previous = profile(s) if 'max_station' in s else s.get('work_accounts', {}).get(CODE, {})
            same = previous.get('bot_id') == account
            guest = same and account_channels.guest_replies_enabled(s, CODE, previous.get('token'))
            s['max_station'] = {'revision': secrets.token_hex(16), 'binding':binding, 'account':account,
                                'device':device['id'], 'registration':key, 'chats':chats, 'seeds':seeds,
                                'cursor':{}, 'online':False, 'seen':0}
            cfg = profile(s)
            s.setdefault('work_accounts', {}).pop(CODE, None)
            s.setdefault('work_account_guest_replies', {})[CODE] = {
                'registration':binding_revision(cfg['token']), 'enabled':guest, 'revision':0}
            handles = {row['route'] for row in seeds}
            for lead in s.get('leads', {}).values():
                if (same and lead.get('channel') == CODE and lead.get('chat_id') in handles
                        and lead.get('account_binding') == previous.get('token')):
                    lead['account_binding'] = cfg['token']
                    if lead.get('pending_auto'):
                        lead['pending_auto']['bot'] = customer_replies.fingerprint(cfg)
                    inbox.touch(lead)
            return {**status(s, request), 'routes':seeds}


@dataclass
class Transfer:
    token: str
    payload: dict
    future: asyncio.Future
    active: object
    claimed: bool = False
    content: bytearray = field(default_factory=bytearray)


# The application runs one event loop. The durable message and receipt journals live
# at the two endpoints. An interrupted HTTP exchange never reissues a send.
_pending: dict[str, Transfer] = {}


async def exchange(token, route, kind, body, active=None):
    key = secrets.token_hex(16)
    future = asyncio.get_running_loop().create_future()
    payload = {'id':key, 'route':route, 'kind':kind, 'body':body}
    _pending[key] = Transfer(token, payload, future, active)
    try:
        return await asyncio.wait_for(future, 50 if kind == 'attachment' else 35)
    except TimeoutError:
        raise httpx.ReadTimeout('station_unavailable') from None
    finally:
        _pending.pop(key, None)


def claim(cfg):
    if not cfg.get('enabled'):
        return None
    for task in _pending.values():
        if task.claimed or task.future.done() or task.token != cfg['token']:
            continue
        if task.active and not task.active():
            task.future.set_result(httpx.Response(409))
            continue
        task.claimed = True
        return task.payload
    return None


def check_event(event):
    if (not isinstance(event, dict) or type(event.get('seq')) is not int or event['seq'] <= 0
            or event.get('channel') != CODE or not isinstance(event.get('route'), str)
            or not re.fullmatch('[a-f0-9]{48}', event['route']) or type(event.get('outgoing')) is not bool
            or not isinstance(event.get('text'), str) or len(event['text']) > 64000
            or not isinstance(event.get('name'), (str, type(None)))
            or not isinstance(event.get('mid'), str) or not re.fullmatch('-?[0-9]{1,20}', event['mid'])
            or not isinstance(event.get('media'), list) or len(event['media']) > 100):
        access.fail(400, 'invalid_request')
    for part in event['media']:
        if (not isinstance(part, dict) or part.get('kind') not in ('image','file')
                or not isinstance(part.get('name'), str) or type(part.get('index')) is not int
                or part['index'] < 0 or 'size' not in part
                or (part['size'] is not None and type(part['size']) is not int)):
            access.fail(400, 'invalid_request')


def sync(store, request, data):
    from workspace import account_channels
    events, journal = data.get('events'), data.get('journal')
    if (not isinstance(events, list) or len(events) > 32 or not isinstance(journal, str)
            or not re.fullmatch('[a-f0-9]{32}', journal) or type(data.get('online')) is not bool):
        access.fail(400, 'invalid_request')
    with store.transaction() as s:
        station = current(s, request, data)
        if station['binding'] != data.get('binding'):
            access.fail(409, 'station_conflict')
        stamp = time.time()
        changed = station['online'] != data['online'] or stamp - station['seen'] >= OFFLINE
        if changed or stamp - station['seen'] >= 8:
            station.update(online=data['online'], seen=stamp)
        cfg = profile(s)
        last = 0
        for event in events:
            check_event(event)
            if (event['seq'] <= last or event.get('binding') != station['binding']
                    or event.get('account') != station['account']):
                access.fail(409, 'station_conflict')
            event['binding'] = cfg['token']
            if not event['outgoing']:
                chat, user = event.get('chat'), event.get('remote_user')
                if (not valid_number(user) or not isinstance(chat, str) or not re.fullmatch('-?[0-9]{1,20}', chat)
                        or station['chats'] and chat not in station['chats']):
                    access.fail(400, 'invalid_request')
                seeds = station['seeds']
                route = next((r for r in seeds if r['route'] == event['route'] or r['chat'] == chat), None)
                details = {'route':event['route'], 'chat':chat, 'remote_user':user}
                if route is None:
                    seeds.append({**details, 'incoming':event['mid']})
                elif any(route[k] != v for k,v in details.items()):
                    access.fail(409, 'station_conflict')
                elif station['cursor'].get('journal') != journal or event['seq'] > station['cursor'].get('seq', 0):
                    route['incoming'] = event['mid']
            last = event['seq']
        account_channels.ingest_events(store, s, data, {CODE:cfg}, station['cursor'])
    if changed or events:
        wake = getattr(request.app.state, 'customer_wake', None)
        if wake:
            wake.set()
    return {'ack':last, 'task':claim(cfg)}


async def finish(store, request):
    data = request.headers
    with store.transaction() as s:
        current(s, request, {'revision':data.get('x-max-revision')})
        token = profile(s)['token']
    key = data.get('x-max-transfer', '')
    task = _pending.get(key)
    if not task or not task.claimed or task.token != token or task.future.done():
        access.fail(409, 'station_conflict')
    offset = data.get('x-max-offset', '')
    status_code = data.get('x-max-status')
    if status_code not in ('200','403','404','409','413','502') or not re.fullmatch('[0-9]{1,8}', offset):
        access.fail(400, 'invalid_request')
    part = bytearray()
    async for chunk in request.stream():
        if len(part) + len(chunk) > PART_LIMIT:
            access.fail(413, 'file_too_large')
        part.extend(chunk)
    with store.transaction() as s:
        current(s, request, {'revision':data.get('x-max-revision')})
    if task.future.done() or int(offset) != len(task.content):
        access.fail(409, 'station_conflict')
    if len(task.content) + len(part) > MEDIA_LIMIT:
        access.fail(413, 'file_too_large')
    task.content.extend(part)
    if data.get('x-max-final') == '1':
        status_code = int(status_code)
        url = httpx.Request('POST', 'http://station/')
        if status_code == 403:
            result = httpx.Response(403, request=url, json={'detail': MaxSendBlocked.reason})
        else:
            result = httpx.Response(status_code, request=url, content=bytes(task.content))
        task.future.set_result(result)
    return {}


def router(get_store, json_body):
    api = APIRouter(prefix='/paseo/api/local-max')

    @api.get('/status')
    async def read(request: Request):
        from workspace import account_channels
        with get_store().transaction() as s:
            info = status(s, request)
        if not info['local']:
            async with account_channels.connection() as client:
                legacy = (await client.get('/owner/accounts')).raise_for_status().json()['max']
                info.update(previous=legacy['revision'], chats=legacy['chats'])
        return info

    @api.post('/result')
    async def result(request: Request):
        return await finish(get_store(), request)

    @api.post('/{action}')
    async def change(action: str, request: Request):
        store = get_store()
        with store.transaction() as s:
            owner(s, request)
        data = await json_body(request, EVENT_LIMIT if action == 'sync' else 8192)
        if not isinstance(data, dict):
            access.fail(400, 'invalid_request')
        if action == 'activate':
            return await activate(store, request, data)
        if action == 'sync':
            return sync(store, request, data)
        if action == 'disconnect':
            with store.transaction() as s:
                current(s, request, data)
                s['max_station'] = {'revision':secrets.token_hex(16)}
                return status(s, request)
        raise HTTPException(404)
    return api
