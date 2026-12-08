"""Workspace side of the private account connector. A route is minted on inbound delivery."""
import asyncio
import re
from contextlib import asynccontextmanager

import httpx

from workspace.messenger import Incoming, InboundFile, Messenger, filename, hashed_id

SOCKET = '/run/xcrm-accounts/connector.sock'
ACCOUNT_CODES = ('telegram_account', 'max_account')


def connection(timeout=20):
    return httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=SOCKET), base_url='http://connector',
                             timeout=timeout, trust_env=False)


class AccountChannel(Messenger):
    personal = True
    text_limit, caption_limit = 4000, 1000

    def __init__(self, code):
        self.code = code

    def config(self, state, role):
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
        response = await http.post('/routes/' + peer + '/reply', headers=headers,
                                   json={'text': text, 'file': data, 'operation': operation, 'incoming': incoming})
        if response.status_code == 409:
            return 'failed', None
        if response.status_code == 502:
            return 'unknown', None
        response.raise_for_status()
        return 'sent', response.json()['mid']

    async def read_attachment(self, http, token, peer, media, limit):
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
    from workspace import customer_replies, telegram_inbox as inbox
    from workspace.messengers import ACCOUNT_CHANNELS
    with store.transaction() as s:
        profiles = packet['profiles']
        s['work_accounts'] = profiles
        cursor = s.setdefault('account_cursor', {})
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
                if packet['events'] or packet['profiles'] != store.read().get('work_accounts', {}):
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
