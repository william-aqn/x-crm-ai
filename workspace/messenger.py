"""Contract between a bot transport and the CRM. Credentials stay in the private registry."""
from abc import ABC, abstractmethod
import asyncio
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
import hashlib
import re

import httpx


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


def filename(value):
    return str(value or '').replace('\\', '/').rsplit('/', 1)[-1][:160]


def is_drawing(name, size):
    return name.lower().endswith('.dwg') and type(size) is int and 0 < size <= 8 * 1024 * 1024


async def read_media(http, url, limit):
    async with http.stream('GET', url) as response:
        response.raise_for_status()
        data = bytearray()
        async for chunk in response.aiter_bytes():
            if len(chunk) > limit - len(data):
                raise ValueError('media_too_large')
            data.extend(chunk)
    return data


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
    code: str
    text_limit: int
    caption_limit: int
    token_hint = 'bots.paste_token'
    token_pattern = r'[!-~]{1,512}'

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
