"""Telegram Bot API adapter. The staff profile uses the native Hermes gateway."""
import re

from panel_i18n import board_text
from workspace import telegram_status
from workspace.messenger import (MEDIA_LIMIT, InboundFile, Incoming, Messenger, file_size, filename,
                                 hashed_id, is_drawing, read_media, shared_contact)

API = 'https://api.telegram.org/bot'


def incoming_media(msg):
    doc = msg.get('document') or {}
    if isinstance(doc.get('file_id'), str) and doc['file_id']:
        return (InboundFile('file', filename(doc.get('file_name')) or 'document', file_size(doc.get('file_size')),
                            {'file_id': doc['file_id']}),)
    photos = [p for p in msg.get('photo') or [] if isinstance(p, dict) and isinstance(p.get('file_id'), str)
              and p['file_id'] and type(p.get('width')) is int and type(p.get('height')) is int]
    if not photos:
        return ()
    # Telegram sends alternative resolutions of one image, not separate attachments.
    within_limit = [p for p in photos if (file_size(p.get('file_size')) or 0) <= MEDIA_LIMIT]
    best = max(within_limit or photos, key=lambda p: p['width'] * p['height'])
    return (InboundFile('image', 'photo.jpg', file_size(best.get('file_size')), {'file_id': best['file_id']}),)


class Telegram(Messenger):
    code = 'telegram'
    link_origin = 'https://t.me'
    text_limit, caption_limit = 4096, 1024
    token_pattern = r'[0-9]{5,20}:[A-Za-z0-9_-]{20,100}'
    token_hint = 'telegram.paste_token'

    def config(self, state, role):
        return state['telegram' if role == 'staff' else 'client_telegram']

    def bot_id(self, cfg):
        prefix, sep, _ = cfg.get('token', '').partition(':')
        return prefix if sep and re.fullmatch(r'[0-9]{1,20}', prefix) else ''

    def dialog_id(self, leads, cfg, peer):
        bot = self.bot_id(cfg)
        if not bot:
            return hashed_id(cfg['username'], peer)
        canonical = hashed_id('bot:' + bot, peer)
        if canonical not in leads:
            # Keep the original Hermes session and transcript for a previously bound legacy dialog.
            for lead in leads.values():
                if lead.get('telegram_bot_id') == bot and lead.get('chat_id') == peer:
                    return lead['id']
        return canonical

    def public_name(self, cfg):
        return '@' + cfg['username'] if cfg.get('username') else ''

    async def identify(self, http, token):
        response = await http.get(API + token + '/getMe')
        if not response.is_success or not response.json().get('ok'):
            raise ValueError(board_text('telegram.token_rejected'))
        bot = response.json()['result']
        identity = self.bot_id({'token': token})
        if str(bot.get('id', identity)) != identity or bot.get('is_bot', True) is not True:
            raise ValueError(board_text('telegram.token_rejected'))
        return identity, bot['username']

    async def connect(self, http, cfg, before, role, origin):
        response = await http.get(API + cfg['token'] + '/getWebhookInfo')
        response.raise_for_status()
        if response.json()['result'].get('url'):
            raise ValueError(board_text('telegram.webhook_conflict'))

    def saved(self, state, role, before, cfg):
        if role == 'staff':
            state['hermes_revision'] += 1
        elif before.get('token') != cfg['token']:
            state['client_cursor'] = 0

    def normalize(self, update, cfg):
        msg = update.get('message') or {}
        chat, sender = msg.get('chat') or {}, msg.get('from') or {}
        if chat.get('type') != 'private' or not chat.get('id') or sender.get('is_bot'):
            return None
        doc = msg.get('document') or {}
        name = filename(doc.get('file_name'))
        mid = msg.get('message_id')
        card = msg.get('contact')
        contact = shared_contact(card.get('phone_number'), card.get('vcard')) if isinstance(card, dict) else ''
        text = str(msg.get('text') or msg.get('caption') or '')[:self.text_limit]
        start = re.fullmatch(r'/start(?:@(\w+))?\s+(call_\S*)\s*', text) if msg.get('text') else None
        payload = start[2] if start and (not start[1] or start[1].lower() == cfg.get('username', '').lower()) else ''
        return Incoming(str(chat['id']), sender.get('first_name'), '/start' if start else text,
                        mid if type(mid) is int else None, str(chat['id']), filename=name,
                        drawing=doc.get('file_id', '') if is_drawing(name, doc.get('file_size')) else '',
                        media=incoming_media(msg), contact=contact, start_payload=payload)

    def typing(self, http, token, chat, active):
        return telegram_status.typing(http, API + token, chat, active)

    async def send(self, http, token, peer, text, file=None, active=None):
        if active is not None and not active():
            return 'failed', None
        if file:
            response = await http.post(API + token + '/sendDocument', data={'chat_id': peer, 'caption': text},
                                       files={'document': file})
        else:
            response = await http.post(API + token + '/sendMessage', json={'chat_id': peer, 'text': text})
        receipt = response.json()
        if response.is_success and receipt.get('ok') is True:
            return 'sent', (receipt.get('result') or {}).get('message_id')
        return ('failed', None) if receipt.get('ok') is False else ('unknown', None)

    async def read_attachment(self, http, token, peer, media, limit):
        return await self.download_file(http, token, media['reference']['file_id'], limit)

    async def read_drawing(self, http, token, reference, peer, limit):
        return await self.download_file(http, token, reference, limit)

    @staticmethod
    async def download_file(http, token, reference, limit):
        response = await http.post(API + token + '/getFile', json={'file_id': reference})
        response.raise_for_status()
        doc = response.json()['result']
        path = doc['file_path']
        if (file_size(doc.get('file_size')) or 0) > limit:
            raise ValueError('media_too_large')
        if not re.fullmatch(r'(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_.-]+', path) or '..' in path:
            raise ValueError('invalid_telegram_media')
        return await read_media(http, 'https://api.telegram.org/file/bot' + token + '/' + path, limit)
