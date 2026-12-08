"""MAX Bot API. Only the API host receives bot credentials."""
import asyncio
from contextlib import nullcontext
from functools import cache
import hashlib
from pathlib import Path
import secrets
import ssl
from urllib.parse import quote, urlsplit

import httpx

from fastapi import HTTPException
from panel_i18n import board_text
from workspace.messenger import (InboundFile, Incoming, Messenger, file_size, filename, is_drawing, read_media,
                                 shared_contact, while_typing)

API = 'https://platform-api2.max.ru'
TEXT_LIMIT = 4000


@cache
def tls_context():
    context = ssl.create_default_context()
    # Public Russian Trusted Root CA distributed by Gosuslugi. Scoped to MAX transport.
    context.load_verify_locations(Path(__file__).with_name('max-root-ca.crt'))
    return context


def client(timeout=15):
    return httpx.AsyncClient(verify=tls_context(), trust_env=False, follow_redirects=False, timeout=timeout)


def headers(token):
    return {'Authorization': token}


def typing(http, token, chat, active):
    if not chat:
        return nullcontext()
    return while_typing(lambda: http.post(f'{API}/chats/{chat}/actions', headers=headers(token),
                                          json={'action': 'typing_on'}, timeout=2), active)


def media_url(value):
    url = urlsplit(value)
    if (url.scheme != 'https' or url.username is not None or url.password is not None or url.port not in (443, None)
            or not (url.hostname or '').endswith(('.oneme.ru', '.okcdn.ru', '.max.ru'))):
        raise ValueError('invalid_max_media')
    return value


async def upload_file(http, token, file):
    ticket = await http.post(API + '/uploads', headers=headers(token), params={'type': 'file'})
    ticket.raise_for_status()
    url = media_url(ticket.json()['url'])
    uploaded = await http.post(url, files={'data': file})
    uploaded.raise_for_status()
    file_token = uploaded.json()['token']
    if not isinstance(file_token, str) or not file_token:
        raise ValueError('invalid_max_media')
    return {'type': 'file', 'payload': {'token': file_token}}


async def send(http, token, user, text, file=None, active=None):
    """Return a confirmed receipt or a definitive rejection. Never replay an ambiguous send."""
    body = {'text': text}
    if file:
        try:
            body['attachments'] = [await upload_file(http, token, file)]
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return 'failed', None  # The message has not been submitted.
    for delay in (0, 1, 3):
        if delay:
            await asyncio.sleep(delay)
        if active is not None and not active():
            return 'failed', None
        result = await http.post(API + '/messages', params={'user_id': user}, headers=headers(token), json=body)
        if result.is_success:
            mid = result.json().get('message', {}).get('body', {}).get('mid')
            return ('sent', mid) if isinstance(mid, str) and mid else ('unknown', None)
        if result.is_client_error:
            if file and result.json().get('code') == 'attachment.not.ready':
                continue
            return 'failed', None
        return 'unknown', None
    return 'failed', None


async def message_body(http, token, mid, user):
    if mid in ('.', '..'):
        raise ValueError('invalid_max_media')
    response = await http.get(API + '/messages/' + quote(mid, safe=''), headers=headers(token))
    response.raise_for_status()
    message = response.json()
    if (message['recipient']['chat_type'] != 'dialog' or str(message['sender']['user_id']) != user
            or message['body']['mid'] != mid):
        raise ValueError('invalid_max_media')
    return message['body']


def incoming_media(body):
    media = []
    for slot, item in enumerate(body.get('attachments') or []):
        if not isinstance(item, dict) or item.get('type') not in ('image', 'file'):
            continue
        kind = item['type']
        name = 'photo.jpg' if kind == 'image' else filename(item.get('filename')) or 'document'
        reference = {'mid': body['mid'], 'slot': slot}
        payload = item.get('payload') if isinstance(item.get('payload'), dict) else {}
        identity = payload.get('photo_id') if kind == 'image' else payload.get('fileId')
        if type(identity) is int:
            reference['id'] = identity
        elif isinstance(payload.get('token'), str) and payload['token']:
            reference['fingerprint'] = hashlib.sha256(payload['token'].encode()).hexdigest()
        media.append(InboundFile(kind, name, file_size(item.get('size')), reference))
    return tuple(media)


async def recover_media(http, token, mid, peer):
    return incoming_media(await message_body(http, token, mid, peer))


async def read_attachment(http, token, peer, media, limit):
    # Resolve a fresh CDN link for the same sender and part. Only the API host gets the bot token.
    ref = media['reference']
    body = await message_body(http, token, ref['mid'], peer)
    for actual in incoming_media(body):
        if (actual.reference == ref and actual.kind == media['kind'] and actual.name == media['name']
                and (media.get('size') is None or actual.size == media['size'])):
            if (actual.size or 0) > limit:
                raise ValueError('media_too_large')
            item = body['attachments'][ref['slot']]
            return await read_media(http, media_url(item['payload']['url']), limit, validate_redirect=media_url)
    raise ValueError('invalid_max_media')


async def read_drawing(http, token, mid, user, limit):
    body = await message_body(http, token, mid, user)
    for item in body.get('attachments') or []:
        if item.get('type') == 'file' and is_drawing(filename(item.get('filename')), item.get('size')) and item['size'] <= limit:
            return await read_media(http, media_url(item['payload']['url']), limit, validate_redirect=media_url)
    raise ValueError('invalid_max_media')


EVENTS = ['message_created', 'bot_started']


def user_id(value):
    return str(value) if type(value) is int and 0 < value < 2**63 else ''


def api_result(response):
    response.raise_for_status()
    try:
        value = response.json()
    except ValueError:
        value = None
    if not isinstance(value, dict):
        raise HTTPException(502, board_text('api.unavailable'))
    return value


async def identify(http, token):
    response = await http.get(API + '/me', headers=headers(token))
    if response.status_code in (401, 403):
        raise ValueError(board_text('max.token_rejected'))
    bot = api_result(response)
    identifier = user_id(bot.get('user_id'))
    if not identifier or bot.get('is_bot') is not True:
        raise ValueError(board_text('max.token_rejected'))
    return identifier, str(bot.get('username') or bot.get('first_name') or identifier)[:120]


async def subscribe(http, cfg, *, refresh=True, previous_url=None):
    auth = headers(cfg['token'])
    response = await http.get(API + '/subscriptions', headers=auth)
    subscriptions = api_result(response).get('subscriptions')
    if not isinstance(subscriptions, list) or not all(isinstance(row, dict) for row in subscriptions):
        raise HTTPException(502, board_text('api.unavailable'))
    if any(not row.get('url') or row['url'] not in (cfg['url'], previous_url) for row in subscriptions):
        raise ValueError(board_text('max.webhook_conflict'))
    if not refresh and any(row.get('update_types') is None or set(EVENTS) == set(row['update_types'])
                           for row in subscriptions):
        return
    response = await http.post(API + '/subscriptions', headers=auth,
        json={'url': cfg['url'], 'update_types': EVENTS, 'secret': cfg['secret']})
    if api_result(response).get('success') is not True:
        raise ValueError(board_text('max.subscription_failed'))


def normalize(update, cfg):
    bot = cfg['bot_id']
    kind = update.get('update_type')
    contact = ''
    payload = ''
    if kind == 'bot_started':
        sender, chat, stamp = update['user'], update.get('chat_id'), update['timestamp']
        if type(stamp) is not int:
            return None
        key, text, media = f'start:{stamp}', '/start', ()
        value = update.get('payload')
        if isinstance(value, str) and value.startswith('call_'):
            payload = value[:128]
    elif kind == 'message_created':
        msg = update['message']
        recipient, sender, body = msg['recipient'], msg.get('sender') or {}, msg.get('body') or {}
        if recipient.get('chat_type') != 'dialog' or recipient.get('user_id') not in (None, int(bot)):
            return None
        key, text, chat = body.get('mid'), body.get('text') or '', recipient.get('chat_id')
        if not isinstance(text, str) or not isinstance(key, str) or not 1 <= len(key) <= 256 or not key.isprintable():
            return None
        media = incoming_media(body)
        for item in body.get('attachments') or []:
            if isinstance(item, dict) and item.get('type') == 'contact' and isinstance(item.get('payload'), dict):
                contact = shared_contact(vcard=item['payload'].get('vcf_info'))
                if contact:
                    break
    else:
        return None
    user = user_id(sender.get('user_id'))
    if not user or sender.get('is_bot') is not False:
        return None
    files = [f for f in media if f.kind == 'file']
    drawing = key if any(is_drawing(f.name, f.size) for f in files) else ''
    return Incoming(user, sender.get('first_name') or sender.get('name'), text[:TEXT_LIMIT],
                    key if kind == 'message_created' else None, chat if type(chat) is int else None,
                    files[0].name if files else '', drawing, receipt=key, media=media, contact=contact, start_payload=payload)


class Max(Messenger):
    code = 'max'
    link_origin = 'https://max.ru'
    token_hint = 'max.paste_token'
    text_limit = caption_limit = TEXT_LIMIT
    identify = staticmethod(identify)
    client = staticmethod(client)
    normalize = staticmethod(normalize)
    typing = staticmethod(typing)
    send = staticmethod(send)
    read_drawing = staticmethod(read_drawing)
    read_attachment = staticmethod(read_attachment)
    recover_media = staticmethod(recover_media)

    def valid_user(self, value):
        return super().valid_user(value) and bool(user_id(int(value)))

    async def start_link(self, cfg, payload):
        # Older profiles may store the display name when the bot did not have a username.
        async with self.client() as http:
            bot = api_result(await http.get(API + '/me', headers=headers(cfg['token'])))
        if bot.get('is_bot') is not True or user_id(bot.get('user_id')) != self.bot_id(cfg):
            raise ValueError('bot_changed')
        return self.start_url(bot.get('username'), payload)

    async def connect(self, http, cfg, before, role, origin):
        if not cfg['enabled']:
            return
        cfg['url'] = f"{origin}/hooks/max/{role}/{cfg['bot_id']}"
        same_url = before.get('url') == cfg['url']
        cfg['secret'] = (before.get('secret') if same_url and before.get('token') == cfg['token'] else None) or secrets.token_urlsafe(32)
        await subscribe(http, cfg, previous_url=before.get('url') if before.get('bot_id') == cfg['bot_id'] else None)

    async def disconnect(self, http, before, cfg):
        if not before.get('url') or before['url'] == cfg.get('url'):
            return True
        result = await http.delete(API + '/subscriptions', headers=headers(before['token']), params={'url': before['url']})
        return result.is_success and result.json().get('success') is True
