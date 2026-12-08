"""Private Android shares, delivered only to the XCRM station which paired the phone."""
import asyncio
import hashlib
import hmac
import os
import re
import secrets
import tempfile
import time
from pathlib import Path
from urllib.parse import unquote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from workspace import paseo_access as access

BASE = '/paseo/audio'
API = '/paseo/api/audio'
STATIC = Path(__file__).with_name('static')
MAX_BYTES = 128 * 1024 * 1024
LIFETIME = 24 * 3600
LEASE = 120
MODES = ('local', 'attachment')
FORMATS = {'m4a': 'audio/mp4', 'mp3': 'audio/mpeg', 'wav': 'audio/wav', '3gp': 'video/3gpp'}
ID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}')
ERRORS = {'recognizer_missing', 'model_unavailable', 'decode_failed', 'too_long', 'no_speech', 'chat_failed'}
ASSETS = {'': ('audio.html', 'text/html'), 'app.js': ('audio-app.js', 'text/javascript'),
          'sw.js': ('audio-sw.js', 'text/javascript'), 'db.js': ('audio-db.js', 'text/javascript'),
          'style.css': ('audio.css', 'text/css'), 'manifest.webmanifest': ('audio.webmanifest', 'application/manifest+json'),
          **{f'icon-{size}.png': (f'audio-{size}.png', 'image/png') for size in (192, 512)}}


def fail(status, code):
    raise HTTPException(status, code)


def bucket(s):
    return s.setdefault('audio_share', {'stations': {}, 'jobs': {}})


def station(s, request):
    who, device = access.identity(s, request.headers.get('authorization', ''))
    return who, device, bucket(s)['stations'].setdefault(device['id'], {'mode': 'local'})


def current_registration(cfg, request):
    return cfg.get('registration') == access.digest(request.headers.get('authorization', '')[7:])


def phone(s, request):
    value = request.headers.get('authorization', '')
    if not re.fullmatch(r'Bearer [a-f0-9]{64}', value):
        fail(401, 'pair_required')
    key = access.digest(value[7:])
    for device_id, cfg in bucket(s)['stations'].items():
        if hmac.compare_digest(cfg.get('phone', ''), key):
            device = access.registry(s)['devices'].get(cfg.get('registration'))
            if device and device['id'] == device_id and not device.get('revoked') and not device.get('pending_binding'):
                who = access.registry(s)['people'].get(device['person'])
                if who and not who.get('revoked'):
                    return device, cfg
    fail(401, 'pair_required')


def directory(store):
    path = store.root / 'cache' / 'audio-share'
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def owned_job(s, key, device, cfg, *, mobile=False):
    row = bucket(s)['jobs'].get(key)
    if (not row or row['device'] != device['id'] or row['person'] != device['person']
            or row['expires'] <= time.time() or (mobile and row['phone'] != cfg['phone'])):
        fail(404, 'missing')
    return row


def view(row):
    return {k: row[k] for k in ('id', 'mode', 'state', 'error', 'server', 'agent') if k in row}


def remember_chat(s, row):
    if row.get('state') == 'chat' and row.get('agent') == row['id']:
        bucket(s).setdefault('chats', {})[row['id']] = {k: row[k] for k in ('person', 'device')}


def check_room(rows, owner):
    pending = [row for row in rows.values() if row['state'] != 'chat' and row['expires'] > time.time()]
    if len(pending) >= 32 or sum(row['phone'] == owner for row in pending) >= 6:
        fail(429, 'queue_full')


def valid_header(ext, data):
    if ext == 'wav':
        return data[:4] in (b'RIFF', b'RF64') and data[8:12] == b'WAVE'
    if ext == 'mp3':
        return data.startswith(b'ID3') or (len(data) >= 2 and data[0] == 255 and data[1] & 0xe0 == 0xe0)
    return data[4:8] == b'ftyp' and len(data) >= 12


def prune(store):
    stamp = time.time()
    with store.transaction() as s:
        rows = bucket(s)['jobs']
        for key in list(rows):
            if rows[key]['expires'] <= stamp:
                remember_chat(s, rows[key])
                del rows[key]
        keep = {key for key, row in rows.items() if row['state'] in ('queued', 'processing', 'failed')}
        for path in directory(store).iterdir():
            # An upload writes a private tmp file outside the registry transaction.
            try:
                if (ID.fullmatch(path.name) and path.name not in keep) or (
                        path.name.startswith('upload-') and path.stat().st_mtime < stamp - LIFETIME):
                    path.unlink(missing_ok=True)
            except FileNotFoundError:
                continue


def router(get_store, json_body):
    r = APIRouter()
    # Bound simultaneous temporary bodies even if a phone sends no Content-Length.
    uploading = set()

    @r.get(BASE + '/')
    @r.get(BASE + '/{asset}')
    def assets(asset: str = ''):
        if asset not in ASSETS:
            fail(404, 'missing')
        name, mime = ASSETS[asset]
        return FileResponse(STATIC / name, media_type=mime)

    @r.post(API + '/settings')
    async def settings(request: Request):
        data = await json_body(request, 1024)
        if not isinstance(data, dict):
            fail(400, 'invalid_settings')
        with get_store().transaction() as s:
            _, _, cfg = station(s, request)
            action = data.get('action')
            reg = access.digest(request.headers['authorization'][7:])
            if action == 'pair':
                code = secrets.token_hex(16)
                cfg.update(pair=access.digest(code), pair_until=time.time() + 600, pair_registration=reg)
                return {'mode': cfg['mode'], 'paired': bool(cfg.get('phone') and current_registration(cfg, request)), 'code': code}
            if action == 'mode' and data.get('mode') in MODES:
                cfg['mode'] = data['mode']
            elif action == 'revoke':
                cfg.pop('phone', None)
                cfg.pop('pair', None)
            elif action != 'read':
                fail(400, 'invalid_settings')
            return {'mode': cfg['mode'], 'paired': bool(cfg.get('phone') and cfg.get('registration') == reg)}

    @r.post(BASE + '/pair')
    async def pair(request: Request):
        data = await json_body(request, 1024)
        if not isinstance(data, dict):
            fail(400, 'pair_invalid')
        code, secret = data.get('code'), data.get('secret')
        if not isinstance(code, str) or not re.fullmatch('[a-f0-9]{32}', code) or not isinstance(secret, str) or not re.fullmatch('[a-f0-9]{64}', secret):
            fail(400, 'pair_invalid')
        with get_store().transaction() as s:
            for cfg in bucket(s)['stations'].values():
                if cfg.get('pair') == access.digest(code) and cfg.get('pair_until', 0) > time.time():
                    dev = access.registry(s)['devices'].get(cfg['pair_registration'])
                    if not dev or dev.get('revoked') or dev.get('pending_binding') or access.registry(s)['people'][dev['person']].get('revoked'):
                        break
                    cfg.update(phone=access.digest(secret), registration=cfg['pair_registration'])
                    del cfg['pair']
                    return {'name': dev['name'], 'mode': cfg['mode']}
        fail(403, 'pair_invalid')

    @r.get(BASE + '/phone/status')
    def phone_status(request: Request):
        with get_store().transaction() as s:
            dev, cfg = phone(s, request)
            return {'name': dev['name'], 'mode': cfg['mode']}

    @r.put(BASE + '/uploads/{key}')
    async def upload(key: str, request: Request):
        ext = request.headers.get('x-audio-format', '')
        if not ID.fullmatch(key) or ext not in FORMATS:
            fail(400, 'format')
        store = get_store()
        with store.transaction() as s:
            dev, cfg = phone(s, request)
            if key in bucket(s)['jobs']:
                return view(owned_job(s, key, dev, cfg, mobile=True))
            owner, mode = cfg['phone'], cfg['mode']
            check_room(bucket(s)['jobs'], owner)
        if len(uploading) >= 4 or owner in uploading:
            fail(429, 'busy')
        uploading.add(owner)
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(dir=directory(store), prefix='upload-', delete=False) as out:
                tmp = Path(out.name)
                size, prefix, digest = 0, bytearray(), hashlib.sha256()
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > MAX_BYTES:
                        fail(413, 'size')
                    prefix.extend(chunk[:max(0, 16-len(prefix))])
                    digest.update(chunk)
                    await asyncio.to_thread(out.write, chunk)
            if not valid_header(ext, prefix):
                fail(415, 'format')
            with store.transaction() as s:
                dev, cfg = phone(s, request)
                rows = bucket(s)['jobs']
                if key in rows:
                    return view(owned_job(s, key, dev, cfg, mobile=True))
                check_room(rows, owner)
                os.replace(tmp, directory(store) / key)
                name = unquote(request.headers.get('x-audio-name', '')[:1024])
                name = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]', '_', name).strip(' .')[:100]
                if not name or not name.lower().endswith('.' + ext):
                    name = 'recording.' + ext
                row = rows[key] = dict(id=key, device=dev['id'], person=dev['person'], phone=owner, mode=mode, name=name,
                    ext=ext, size=size, sha=digest.hexdigest(), state='queued', expires=time.time()+LIFETIME)
                return view(row)
        finally:
            uploading.discard(owner)
            if tmp:
                tmp.unlink(missing_ok=True)

    @r.get(BASE + '/jobs/{key}')
    def status(key: str, request: Request):
        with get_store().transaction() as s:
            dev, cfg = phone(s, request)
            return view(owned_job(s, key, dev, cfg, mobile=True))

    @r.post(API + '/claim')
    def claim(request: Request):
        with get_store().transaction() as s:
            _, dev, cfg = station(s, request)
            if not current_registration(cfg, request):
                return {'job': None}
            stamp = time.time()
            rows = [j for j in bucket(s)['jobs'].values() if j['device'] == dev['id'] and j['person'] == dev['person']
                    and j['phone'] == cfg.get('phone') and j['expires'] > stamp]
            if any(j['state'] == 'processing' and j['until'] > stamp for j in rows):
                return {'job': None}
            for row in rows:
                if row['state'] in ('queued', 'processing'):
                    row.update(state='processing', lease=secrets.token_hex(24), until=stamp+LEASE)
                    return {'job': {**{k: row[k] for k in ('id', 'name', 'ext', 'size', 'sha', 'mode', 'lease')},
                                    'attempt': row.get('attempt', 0)}}
            return {'job': None}

    def leased(s, key, request):
        _, dev, cfg = station(s, request)
        row = owned_job(s, key, dev, cfg)
        if (not current_registration(cfg, request) or row['state'] != 'processing' or row['until'] <= time.time() or row['phone'] != cfg.get('phone')
                or not hmac.compare_digest(row.get('lease', ''), request.headers.get('x-job-lease', ''))):
            fail(409, 'lease_lost')
        return row

    @r.get(API + '/{key}/file')
    def download(key: str, request: Request):
        store = get_store()
        with store.transaction() as s:
            row = leased(s, key, request)
            return FileResponse(directory(store) / row['id'], media_type='application/octet-stream')

    @r.post(API + '/{key}/update')
    async def update(key: str, request: Request):
        data, store = await json_body(request, 1024), get_store()
        if not isinstance(data, dict):
            fail(400, 'invalid_result')
        with store.transaction() as s:
            row = leased(s, key, request)
            if data == {'renew': True}:
                row['until'] = time.time()+LEASE
            elif isinstance(data.get('error'), str) and data['error'] in ERRORS:
                row.update(state='failed', error=data['error'])
            elif (data.get('agent') == key and isinstance(data.get('server'), str)
                  and re.fullmatch(r'[A-Za-z0-9_-]{1,128}', data['server'])):
                row.update(state='chat', server=data['server'], agent=key)
                remember_chat(s, row)
            else:
                fail(400, 'invalid_result')
        if row['state'] == 'chat':
            (directory(store) / key).unlink(missing_ok=True)
        return {'ok': True}

    @r.post(BASE + '/jobs/{key}/retry')
    def retry(key: str, request: Request):
        with get_store().transaction() as s:
            dev, cfg = phone(s, request)
            row = owned_job(s, key, dev, cfg, mobile=True)
            if row['state'] == 'failed':
                row.update(state='queued', attempt=row.get('attempt', 0)+1)
                row.pop('error', None)
            return view(row)

    return r
