"""Read-only access to the storefront's encrypted B2 snapshots."""
import hashlib
import json
import os
import re
import secrets
import subprocess
import tarfile
import tempfile
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import httpx
from fastapi import HTTPException

AUTH = 'https://api.backblazeb2.com/b2api/v4/b2_authorize_account'
READ_CAPS = frozenset('listBuckets listAllBucketNames readBuckets listFiles readFiles shareFiles listKeys '
                      'readBucketEncryption readBucketReplications readBucketRetentions readBucketNotifications '
                      'readBucketLogging readFileLegalHolds readFileRetentions'.split())
STAMP = re.compile(r'[0-9]{8}T[0-9]{6}Z')
NAME = re.compile(r'topclimat58-site-(' + STAMP.pattern + r')\.tar\.gpg')
HASH = re.compile(r'[0-9a-f]{64}')
PARTS = ('database.sql.gz', 'media.tar.gz')
CHUNK = 256 * 1024
RANGE_BYTES = 4 * 1024 * 1024
RANGE_WORKERS = 3
DEFAULT = {'bucket':'', 'prefix':'topclimat58-site/', 'key_id':'', 'key':'', 'passphrase':'', 'scope':'', 'revision':0}


def public(cfg):
    return {'configured':bool(cfg['scope']), 'bucket':cfg['bucket'], 'prefix':cfg['prefix'], 'revision':cfg['revision']}


def configure(store, data):
    old = store.read().get('site_editor_b2', DEFAULT)
    if not isinstance(data, dict) or set(data) - {'action', 'revision', 'bucket', 'prefix', 'key_id', 'key', 'passphrase'}:
        fail()
    if type(data.get('revision')) is not int or data['revision'] != old['revision']:
        raise HTTPException(409, 'editorSettingsChanged')
    action = data.get('action')
    if action == 'clear':
        new = dict(DEFAULT)
    elif action in ('save', 'check'):
        new = dict(old)
        for field in ('bucket', 'prefix', 'key_id', 'key', 'passphrase'):
            value = data.get(field, '')
            if not isinstance(value, str) or len(value.encode('utf-8')) > 1024 or any(ord(c)<32 for c in value):
                fail()
            if value or (field == 'prefix' and field in data):
                new[field] = value if field == 'passphrase' else value.strip()
        if not re.fullmatch(r'[A-Za-z0-9.-]{1,63}', new['bucket']):
            fail()
        if new['prefix']:
            parts = new['prefix'].rstrip('/').split('/')
            if any(not re.fullmatch(r'[A-Za-z0-9_.-]+', p) or p in ('.','..') for p in parts):
                fail()
            new['prefix'] = '/'.join(parts) + '/'
        if not new['key_id'] or not new['key']:
            fail('editorB2Fields')
        snapshot(new, required=False)
        if action == 'save' and not new['passphrase']:
            fail('editorB2Passphrase')
        if not old['scope'] or (new['bucket'], new['prefix'], new['key_id']) != (old['bucket'], old['prefix'], old['key_id']):
            new['scope'] = secrets.token_hex(16)
    else:
        fail()
    with store.transaction() as s:
        if s.get('site_editor_b2', DEFAULT)['revision'] != old['revision']:
            raise HTTPException(409, 'editorSettingsChanged')
        if action == 'check':
            return public(old)
        new['revision'] = old['revision'] + 1
        s['site_editor_b2'] = new
        return public(new)


def fail(code='editorB2'):
    raise HTTPException(422, code)


def client():
    return httpx.Client(timeout=httpx.Timeout(90, connect=10), trust_env=False, follow_redirects=False)


def info(http, url, **args):
    try:
        with http.stream('GET', url, **args) as r:
            if r.status_code in (408, 425, 429) or r.status_code >= 500:
                raise HTTPException(503, 'editorB2')
            if not r.is_success:
                fail()
            body = bytearray()
            for block in r.iter_bytes():
                if len(body) + len(block) > 4 * 1024 * 1024:
                    fail()
                body.extend(block)
            data = json.loads(body)
            if not isinstance(data, dict):
                fail()
            return data
    except httpx.TransportError:
        raise HTTPException(503, 'editorB2') from None
    except (httpx.HTTPError, ValueError):
        fail()


def authorize(http, cfg):
    answer = info(http, AUTH, auth=(cfg['key_id'], cfg['key']))
    apis = answer.get('apiInfo')
    if not isinstance(apis, dict) or not all(isinstance(value, dict) for value in apis.values()):
        fail('editorB2Rights')
    storage = apis.get('storageApi', {})
    allowed = storage.get('allowed')
    if not isinstance(allowed, dict):
        fail('editorB2Rights')
    caps = allowed.get('capabilities')
    if not isinstance(caps, list) or not all(isinstance(cap, str) for cap in caps):
        fail('editorB2Rights')
    if not set(caps) <= READ_CAPS or any(value.get('capabilities') for suite, value in apis.items() if suite != 'storageApi'):
        fail('editorB2Rights')
    if not {'listFiles', 'readFiles'} <= set(caps):
        fail('editorB2Read')
    for field in ('apiUrl', 'downloadUrl'):
        if not re.fullmatch(r'https://[a-z0-9-]+\.backblazeb2\.com', str(storage.get(field, ''))):
            fail()
    token, allowed_prefix = answer.get('authorizationToken'), allowed.get('namePrefix') or ''
    if not isinstance(token, str) or not token or not isinstance(allowed_prefix, str):
        fail()
    if not (cfg['prefix'] + 'topclimat58-site-').startswith(allowed_prefix):
        fail()
    headers = {'Authorization':token, 'Accept-Encoding':'identity'}
    buckets = allowed.get('buckets') or []
    if not isinstance(buckets, list) or not all(isinstance(b, dict) for b in buckets):
        fail()
    bucket = next((b.get('id') for b in buckets if b.get('name') == cfg['bucket']), None)
    if not bucket and ('listBuckets' in caps or 'readBuckets' in caps):
        found = info(http, storage['apiUrl'] + '/b2api/v4/b2_list_buckets', headers=headers,
                     params={'accountId':answer.get('accountId',''), 'bucketName':cfg['bucket']})
        entries = found.get('buckets')
        if not isinstance(entries, list):
            fail()
        bucket = next((b.get('bucketId') for b in entries if isinstance(b, dict) and b.get('bucketName') == cfg['bucket']), None)
    if not bucket or (buckets and bucket not in {b.get('id') for b in buckets}):
        fail()
    return storage, headers, bucket


def inventory(cfg):
    with client() as http:
        storage, headers, bucket = authorize(http, cfg)
        prefix = cfg['prefix']
        query = {'bucketId':bucket, 'prefix':prefix + 'topclimat58-site-', 'maxFileCount':200}
        items = {}
        while True:
            page = info(http, storage['apiUrl'] + '/b2api/v4/b2_list_file_names', headers=headers, params=query)
            if not isinstance(page.get('files'), list) or not all(isinstance(item, dict) for item in page['files']):
                fail()
            for item in page['files']:
                full = item.get('fileName', '')
                match = NAME.fullmatch(full[len(prefix):]) if isinstance(full, str) and full.startswith(prefix) else None
                if match and item.get('action') == 'upload' and item.get('bucketId', bucket) == bucket:
                    details = item.get('fileInfo')
                    digest = details.get('sha256') if isinstance(details, dict) else None
                    size, file_id = item.get('contentLength'), item.get('fileId')
                    # Remember an invalid newest entry so "latest" cannot silently use an older one.
                    items[match[1]] = None
                    if (isinstance(digest, str) and HASH.fullmatch(digest) and type(size) is int and size > 0
                            and isinstance(file_id, str) and file_id):
                        items[match[1]] = {'version':digest, 'stamp':match[1], 'name':full[len(prefix):],
                                           'size':size, 'id':file_id, 'headers':headers,
                                           'url':storage['downloadUrl'] + '/b2api/v4/b2_download_file_by_id'}
            cursor = page.get('nextFileName')
            if not cursor:
                break
            if not isinstance(cursor, str) or cursor <= query.get('startFileName', '') or not cursor.startswith(query['prefix']):
                fail()
            query['startFileName'] = cursor
        return items


def snapshot(cfg, stamp=None, *, required=True):
    if stamp is not None and not STAMP.fullmatch(stamp):
        raise HTTPException(409, 'editorB2Unavailable')
    items = inventory(cfg)
    if stamp is None:
        if not items:
            if required:
                fail('editorB2Empty')
            return None
        stamp = max(items)
    if stamp not in items:
        raise HTTPException(409, 'editorB2Unavailable')
    if items[stamp] is None:
        fail('editorB2Archive')
    return items[stamp]


def tar_header(name, size):
    member = tarfile.TarInfo(name)
    member.size, member.mode = size, 0o600
    return member.tobuf(format=tarfile.GNU_FORMAT)


def filtered_tar(ciphertext, snapshot, passphrase, cancel=None):
    """Decrypt through pipes. Only the two compressed restore inputs leave XCRM.

    The final checksum manifest is emitted only after the encrypted object, GPG integrity
    check and the original backup manifest all agree. An interrupted stream cannot activate.
    """
    with tempfile.TemporaryDirectory(prefix='site-gpg-') as gpg_home:
        secret_in, secret_out = os.pipe()
        try:
            with os.fdopen(secret_out, 'wb') as secret:
                secret.write(passphrase.encode() + b'\n')
            proc = subprocess.Popen(['gpg', '--homedir', gpg_home, '--no-options', '--no-autostart', '--batch', '--quiet', '--no-tty',
                                     '--no-symkey-cache', '--pinentry-mode', 'loopback', '--passphrase-fd', str(secret_in),
                                     '--decrypt'], pass_fds=(secret_in,), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL)
        finally:
            os.close(secret_in)
        verified = threading.Event()
        def feed():
            try:
                with proc.stdin:
                    digest, size = hashlib.sha256(), 0
                    for block in ciphertext:
                        size += len(block)
                        if size > snapshot['size']:
                            return
                        digest.update(block)
                        proc.stdin.write(block)
                    if size == snapshot['size'] and digest.hexdigest() == snapshot['version']:
                        verified.set()
            except (OSError, EOFError, ValueError, httpx.HTTPError):
                pass
        feeder = threading.Thread(target=feed, daemon=True)
        feeder.start()
        try:
            root = snapshot['name'].removesuffix('.tar.gpg') + '/'
            hashes, manifest = {}, None
            with tarfile.open(fileobj=proc.stdout, mode='r|', bufsize=CHUNK) as archive:
                for member in archive:
                    name = member.name.removeprefix(root) if member.name.startswith(root) else ''
                    if name not in (*PARTS, 'SHA256SUMS'):
                        continue
                    if not member.isfile() or member.size < 1 or name in hashes:
                        fail('editorB2Archive')
                    data = archive.extractfile(member)
                    if name == 'SHA256SUMS':
                        if manifest is not None or member.size > 8192:
                            fail('editorB2Archive')
                        manifest = data.read().decode('ascii')
                        continue
                    yield tar_header(name, member.size)
                    h = hashlib.sha256()
                    while block := data.read(CHUNK):
                        h.update(block)
                        yield block
                    hashes[name] = h.hexdigest()
                    yield bytes(-member.size % 512)
            while proc.stdout.read(CHUNK):
                pass
            feeder.join()
            if proc.wait() or not verified.is_set() or not manifest or set(hashes) != set(PARTS):
                fail('editorB2Archive')
            for name in PARTS:
                lines = [line for line in manifest.splitlines() if line[66:] == name]
                if lines != [hashes[name] + '  ' + name]:
                    fail('editorB2Archive')
            sums = ''.join(hashes[name] + '  ' + name + '\n' for name in PARTS).encode()
            yield tar_header('SHA256SUMS', len(sums)) + sums + bytes(-len(sums) % 512) + bytes(1024)
        finally:
            if cancel:
                cancel()
            if proc.poll() is None:
                proc.kill()
            proc.stdout.close()
            proc.wait()
            feeder.join(timeout=95)


def read_range(http, snapshot, start, stopped=None):
    size = snapshot['size']
    end = min(start + RANGE_BYTES, size) - 1
    expected = end - start + 1
    partial = expected != size
    headers = dict(snapshot['headers'])
    if partial:
        headers['Range'] = f'bytes={start}-{end}'
    for attempt in range(3):
        if stopped and stopped.is_set():
            raise InterruptedError()
        try:
            with http.stream('GET', snapshot['url'], params={'fileId':snapshot['id']}, headers=headers) as reply:
                if reply.status_code in (408, 425, 429) or reply.status_code >= 500:
                    raise ConnectionError('backup_read_interrupted')
                if (reply.status_code != (206 if partial else 200) or reply.headers.get('x-bz-file-id') != snapshot['id']
                        or reply.headers.get('content-encoding', 'identity') != 'identity'
                        or (partial and reply.headers.get('content-range') != f'bytes {start}-{end}/{size}')):
                    raise ValueError('invalid_backup_range')
                data = bytearray()
                for block in reply.iter_bytes(CHUNK):
                    if stopped and stopped.is_set():
                        raise InterruptedError()
                    if len(data) + len(block) > expected:
                        raise ValueError('invalid_backup_range')
                    data.extend(block)
                if len(data) != expected:
                    raise EOFError()
                return data
        except (httpx.TransportError, EOFError, ConnectionError):
            if attempt == 2:
                raise


def ordered_ranges(http, snapshot, pool, stopped):
    starts = iter(range(0, snapshot['size'], RANGE_BYTES))
    pending = deque()

    def submit():
        start = next(starts, None)
        if start is not None and not stopped.is_set():
            pending.append(pool.submit(read_range, http, snapshot, start, stopped))

    try:
        for _ in range(RANGE_WORKERS):
            submit()
        while pending:
            yield pending.popleft().result()
            submit()
    finally:
        stopped.set()
        for future in pending:
            future.cancel()


def download(snapshot, passphrase, offset=0):
    interrupted = threading.Event()
    try:
        stopped = threading.Event()
        with client() as http, ThreadPoolExecutor(max_workers=RANGE_WORKERS) as pool:
            # Each range closes its HTTP response before the ordered bytes enter the GPG pipe.
            def parts():
                try:
                    yield from ordered_ranges(http, snapshot, pool, stopped)
                except (httpx.TransportError, EOFError, ConnectionError):
                    interrupted.set()
            # GPG and both manifests still verify the whole immutable object on a resumed read.
            with closing(filtered_tar(parts(), snapshot, passphrase, cancel=stopped.set)) as stream:
                for block in stream:
                    if offset >= len(block):
                        offset -= len(block)
                        continue
                    yield block[offset:]
                    offset = 0
    except (OSError, EOFError, ValueError, tarfile.TarError, httpx.HTTPError, HTTPException, subprocess.SubprocessError):
        # A partial archive lacks the final validated manifest. Never surface GPG output or B2 URLs.
        pass
    if interrupted.is_set():
        # A broken chunked response lets the station keep its prefix. A completed invalid tar instead
        # triggers a clean integrity retry. No provider error text reaches either side.
        raise ConnectionError('backup_read_interrupted') from None
