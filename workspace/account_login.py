"""Short-lived, owner-initiated user account registration in the connector."""
import asyncio
import base64
import hashlib
import io
from pathlib import Path
import re
import secrets
import tempfile
import time

from fastapi import HTTPException

from workspace.account_transports import registration, silence_sdk_logs


PLATFORMS = ('telegram', 'max')
TTL = 300


def binding_revision(binding):
    return hashlib.sha256(binding.encode()).hexdigest()[:24] if binding else 'none'


def version(cfg):
    return binding_revision(cfg['binding'] if cfg else '')


def credentials(platform, data, saved):
    fields = {'revision', 'chats'}
    if platform == 'telegram':
        fields.update(('api_id', 'api_hash', 'phone'))
    if set(data) != fields or not isinstance(data['chats'], list) or len(data['chats']) > 256:
        raise HTTPException(400, 'invalid_input')
    chats = set()
    for raw in data['chats']:
        if not isinstance(raw, str) or not re.fullmatch(r'-?[1-9][0-9]{0,18}', raw):
            raise HTTPException(400, 'invalid_chats')
        number = int(raw)
        if not -(2**63) <= number < 2**63 or (platform == 'telegram' and number < 0):
            raise HTTPException(400, 'invalid_chats')
        chats.add(number)
    cfg = {'chats': sorted(chats), 'binding': secrets.token_hex(24)}
    if platform == 'telegram':
        api_id, api_hash, phone = data['api_id'], data['api_hash'], data['phone']
        if not all(isinstance(s, str) for s in (api_id, api_hash, phone)):
            raise HTTPException(400, 'invalid_input')
        if not api_id and not api_hash and saved:
            api_id, api_hash = str(saved['api_id']), saved['api_hash']
        if (not re.fullmatch(r'[1-9][0-9]{0,9}', api_id) or int(api_id) >= 2**31
                or not re.fullmatch(r'[a-fA-F0-9]{32}', api_hash)):
            raise HTTPException(400, 'invalid_keys')
        if not re.fullmatch(r'\+[1-9][0-9]{5,14}', phone):
            raise HTTPException(400, 'invalid_phone')
        cfg.update(api_id=int(api_id), api_hash=api_hash)
    return cfg


class LoginFailure(Exception):
    """Only fixed, local error codes may cross the owner API."""


class Attempt:
    def __init__(self):
        self.id = secrets.token_hex(16)
        self.phase = 'starting'
        self.issue = ''
        self.qr = None
        self.reply = None
        self.task = None

    def state(self):
        return {'id': self.id, 'phase': self.phase, 'issue': self.issue}

    async def prompt(self, phase, issue=''):
        self.phase, self.issue, self.qr = phase, issue, None
        self.reply = asyncio.get_running_loop().create_future()
        try:
            return await self.reply
        finally:
            self.reply = None

    async def show_qr(self, url):
        import qrcode
        if not isinstance(url, str) or not 1 <= len(url) <= 2048:
            raise LoginFailure('login_failed')
        image = io.BytesIO()
        qrcode.make(url).save(image, format='PNG')
        self.phase, self.issue = 'qr', ''
        self.qr = base64.b64encode(image.getvalue()).decode('ascii')

    async def get_password(self, hint=None):
        # MAX invokes this callback again after a rejected password.
        return await self.prompt('password', 'invalid_password' if self.phase == 'checking' else '')


async def authenticate(directory, platform, cfg, phone, attempt):
    silence_sdk_logs()
    if platform == 'max':
        from max_mcp_server.adapter.pymax_adapter import login_qr
        from max_mcp_server.config import Settings
        me = await login_qr(Settings(state_dir=directory / 'max'), attempt, attempt, timeout=TTL)
        return str(me.id)

    from telethon import TelegramClient, errors
    # A new phone session can be redirected to its home data center on the first request.
    client = TelegramClient(str(directory / 'telegram'), cfg['api_id'], cfg['api_hash'],
                            receive_updates=False, flood_sleep_threshold=0)
    try:
        await client.connect()
        sent = await client.send_code_request(phone)
        if not await client.is_user_authorized():
            issue = ''
            for _ in range(3):
                code = await attempt.prompt('code', issue)
                try:
                    await client.sign_in(phone=phone, code=code, phone_code_hash=sent.phone_code_hash)
                    break
                except errors.PhoneCodeInvalidError:
                    issue = 'invalid_code'
                except errors.SessionPasswordNeededError:
                    for n in range(3):
                        password = await attempt.prompt('password', 'invalid_password' if n else '')
                        try:
                            await client.sign_in(password=password)
                            break
                        except errors.PasswordHashInvalidError:
                            continue
                    else:
                        raise LoginFailure('invalid_password')
                    break
            else:
                raise LoginFailure('invalid_code')
        me = await client.get_me()
        if not me or me.bot:
            raise LoginFailure('login_failed')
        return str(me.id)
    except errors.PhoneCodeExpiredError:
        raise LoginFailure('expired') from None
    except errors.ApiIdInvalidError:
        raise LoginFailure('invalid_keys') from None
    except (errors.PhoneNumberInvalidError, errors.PhoneNumberBannedError):
        raise LoginFailure('invalid_phone') from None
    except errors.FloodWaitError:
        raise LoginFailure('rate_limited') from None
    finally:
        await client.disconnect()


class Logins:
    def __init__(self, bridge):
        self.bridge = bridge
        self.attempts = {}
        self.locks = {platform: asyncio.Lock() for platform in PLATFORMS}

    def status(self, platform):
        code = platform + '_account'
        cfg = registration(self.bridge.root, code)
        live = self.bridge.live.get(code)
        attempt = self.attempts.get(platform)
        return {'configured': bool(cfg), 'online': bool(live and live.binding == cfg.get('binding') and live.online),
                'revision': version(cfg), 'chats': [str(n) for n in cfg.get('chats', [])],
                'attempt': attempt.state() if attempt else None}

    async def run(self, platform, cfg, phone, attempt, revision):
        try:
            with tempfile.TemporaryDirectory(prefix='account-login-') as tmp:
                async with asyncio.timeout(TTL):
                    account = await authenticate(Path(tmp), platform, cfg, phone, attempt)
                if not re.fullmatch(r'[1-9][0-9]{0,18}', account):
                    raise LoginFailure('login_failed')
                attempt.phase, attempt.qr = 'activating', None
                cfg.update(account=account, connected_ms=int(time.time()*1000))
                await self.bridge.change_registration(platform + '_account', revision, cfg, Path(tmp))
                attempt.phase, attempt.issue = 'connected', ''
        except asyncio.CancelledError:
            attempt.phase, attempt.issue = 'cancelled', ''
            raise
        except (TimeoutError, LoginFailure) as exc:
            attempt.issue = 'expired' if isinstance(exc, TimeoutError) else str(exc)
            attempt.phase = 'expired' if attempt.issue == 'expired' else 'failed'
        except Exception:
            attempt.phase, attempt.issue = 'failed', 'login_failed'
        finally:
            attempt.qr = None

    async def command(self, platform, action, data):
        if platform not in PLATFORMS or action not in ('start', 'code', 'password', 'challenge', 'cancel', 'disconnect'):
            raise HTTPException(404)
        if not isinstance(data, dict):
            raise HTTPException(400, 'invalid_input')
        async with self.locks[platform]:
            code = platform + '_account'
            cfg = registration(self.bridge.root, code)
            attempt = self.attempts.get(platform)
            busy = bool(attempt and not attempt.task.done())
            if action in ('start', 'disconnect'):
                if busy or data.get('revision') != version(cfg):
                    raise HTTPException(409, 'changed')
                if action == 'start':
                    candidate = credentials(platform, data, cfg)
                    attempt = self.attempts[platform] = Attempt()
                    attempt.task = asyncio.create_task(self.run(platform, candidate, data.get('phone'), attempt, version(cfg)))
                else:
                    if set(data) != {'revision'} or not cfg:
                        raise HTTPException(409, 'changed')
                    await self.bridge.change_registration(code, version(cfg), None, None)
                    self.attempts.pop(platform, None)
            else:
                if not attempt or data.get('attempt') != attempt.id:
                    raise HTTPException(409, 'changed')
                if action in ('cancel', 'challenge'):
                    if set(data) != {'attempt'}:
                        raise HTTPException(400, 'invalid_input')
                    if action == 'challenge':
                        return {**self.status(platform), 'qr': attempt.qr if attempt.phase == 'qr' else None}
                    if not busy or attempt.phase == 'activating':
                        raise HTTPException(409, 'changed')
                    attempt.task.cancel()
                    await asyncio.gather(attempt.task, return_exceptions=True)
                    self.attempts.pop(platform, None)
                else:
                    if not busy or attempt.phase != action or not attempt.reply or attempt.reply.done():
                        raise HTTPException(409, 'changed')
                    value = data.get('value')
                    if (set(data) != {'attempt', 'value'} or not isinstance(value, str) or not 1 <= len(value) <= 256
                            or (action == 'code' and not re.fullmatch(r'[0-9]{1,12}', value))):
                        raise HTTPException(400, 'invalid_input')
                    attempt.phase, attempt.issue = 'checking', ''
                    attempt.reply.set_result(value)
            return self.status(platform)

    async def close(self):
        tasks = [a.task for a in self.attempts.values() if not a.task.done()]
        for attempt in self.attempts.values():
            if attempt.phase != 'activating' and not attempt.task.done():
                attempt.task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
