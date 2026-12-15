"""Contract between a bot transport and the CRM. Credentials stay in the private registry."""
from abc import ABC, abstractmethod
import asyncio
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
import hashlib
import re
import unicodedata
from urllib.parse import urljoin

import httpx


MEDIA_LIMIT = 20 * 1024 * 1024
EMAIL_ADDRESS = re.compile(r'(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[^\W\d_]{2,}', re.I)


class MaxSendBlocked(ValueError):
    """MAX explicitly rejected this work-account send."""
    reason = 'max_send_blocked'


@dataclass(frozen=True)
class InboundFile:
    kind: str
    name: str
    size: int | None
    reference: dict  # Private transport identifiers. Never a URL or access token.


@dataclass(frozen=True)
class Incoming:
    peer: str
    name: str | None
    text: str
    message_id: str | int | None = None
    typing_chat: str | int | None = None
    filename: str = ''
    drawing: str = ''
    receipt: str = ''
    media: tuple[InboundFile, ...] = ()
    contact: str = ''
    start_payload: str = ''


def shared_contact(phone=None, vcard=None):
    """Extract only the phone and email supplied on a messenger contact card."""
    phones = [phone] if isinstance(phone, str) else []
    emails = []
    if isinstance(vcard, str):
        for line in re.sub(r'\r?\n[ \t]', '', vcard[:16384]).splitlines():
            field, _, value = line.partition(':')
            key = field.split(';', 1)[0].rsplit('.', 1)[-1].upper()
            if key == 'TEL':
                phones.append(re.sub(r'^tel:', '', value.strip(), flags=re.I))
            elif key == 'EMAIL':
                emails.append(re.sub(r'^mailto:', '', value.strip(), flags=re.I))
    values = []
    for number in phones:
        if re.fullmatch(r'\+?[0-9 ()-]{7,32}', number) and 7 <= len(re.findall(r'[0-9]', number)) <= 15:
            values.append('Телефон для связи: ' + number.strip())
            break
    for address in emails:
        if len(address) <= 254 and EMAIL_ADDRESS.fullmatch(address):
            values.append('Электронная почта: ' + address)
            break
    return '\n'.join(values)


def filename(value):
    name = str(value or '').replace('\\', '/').rsplit('/', 1)[-1]
    name = ''.join(c for c in name if unicodedata.category(c) not in ('Cc', 'Cf', 'Cs')).strip(' .')
    return name.encode('utf-8')[:220].decode('utf-8', 'ignore')


def file_size(value):
    return value if type(value) is int and value >= 0 else None


def is_drawing(name, size):
    return name.lower().endswith('.dwg') and type(size) is int and 0 < size <= 8 * 1024 * 1024


async def read_media(http, url, limit, *, validate_redirect=None):
    for _ in range(4):
        async with http.stream('GET', url, headers={'Accept-Encoding': 'identity'}, follow_redirects=False) as response:
            if response.is_redirect:
                target = response.headers.get('location')
                if not target or not validate_redirect:
                    raise ValueError('invalid_media_redirect')
                url = validate_redirect(urljoin(url, target))
                continue
            response.raise_for_status()
            if response.headers.get('content-encoding', 'identity').lower() != 'identity':
                raise ValueError('invalid_media')
            if int(response.headers.get('content-length', 0)) > limit:
                raise ValueError('media_too_large')
            data = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=65536):
                if len(chunk) > limit - len(data):
                    raise ValueError('media_too_large')
                data.extend(chunk)
            if not data:
                raise ValueError('empty_media')
            return data
    raise ValueError('invalid_media_redirect')


def hashed_id(namespace, peer):
    return hashlib.sha256((namespace + ':' + peer).encode()).hexdigest()[:24]


@asynccontextmanager
async def while_typing(send_status, active, interval=4):
    async def refresh():
        while True:
            try:
                if not active():
                    return
            except Exception:
                return  # Status is optional, including when settings cannot be read.
            started = asyncio.get_running_loop().time()
            try:
                # A slow/failed status request must never delay the actual answer.
                await asyncio.wait_for(send_status(), timeout=2)
            except (httpx.HTTPError, TimeoutError):
                pass
            await asyncio.sleep(max(0, interval - (asyncio.get_running_loop().time() - started)))

    task = asyncio.create_task(refresh())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


class Messenger(ABC):
    personal = False
    code: str
    text_limit: int
    caption_limit: int
    token_hint = 'bots.paste_token'
    token_pattern = r'[!-~]{1,512}'
    recover_media = None  # Transports that can reread old messages implement this.

    def config(self, state, role):
        return state.setdefault(self.code + '_bots', {}).setdefault(role, {})

    def bot_id(self, cfg):
        return cfg.get('bot_id', '')

    def dialog_id(self, leads, cfg, peer):
        return hashed_id(self.code + ':bot:' + self.bot_id(cfg), peer)

    def writable(self, lead, cfg):
        bot = self.bot_id(cfg)
        return bool(cfg.get('enabled') and bot and bot == lead.get(self.code + '_bot_id') and lead.get('chat_id'))

    def public_name(self, cfg):
        return cfg.get('username', '')

    def start_url(self, username, payload):
        if not isinstance(username, str) or not re.fullmatch(r'[A-Za-z0-9_]{1,64}', username):
            raise ValueError('bot_username_missing')
        return self.link_origin + '/' + username + '?start=' + payload

    async def start_link(self, cfg, payload):
        async with self.client() as http:
            bot, username = await self.identify(http, cfg['token'])
        if bot != self.bot_id(cfg):
            raise ValueError('bot_changed')
        return self.start_url(username, payload)

    def valid_user(self, value):
        return bool(re.fullmatch(r'[1-9][0-9]{0,19}', value))

    def client(self, timeout=15):
        return httpx.AsyncClient(timeout=timeout, trust_env=False, follow_redirects=False)

    @abstractmethod
    async def identify(self, http, token):
        raise NotImplementedError

    async def connect(self, http, cfg, before, role, origin):
        """Prepare a verified profile for delivery if the transport needs registration."""

    def saved(self, state, role, before, cfg):
        """Apply local transport-specific changes in the settings transaction."""

    async def disconnect(self, http, before, cfg):
        return True

    @abstractmethod
    def normalize(self, update, cfg):
        raise NotImplementedError

    @abstractmethod
    def typing(self, http, token, chat, active):
        raise NotImplementedError

    @abstractmethod
    async def send(self, http, token, peer, text, file=None, active=None):
        raise NotImplementedError

    @abstractmethod
    async def read_drawing(self, http, token, reference, peer, limit):
        raise NotImplementedError

    async def read_attachment(self, http, token, peer, media, limit):
        raise NotImplementedError
