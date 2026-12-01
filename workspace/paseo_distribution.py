"""Public distribution of the Paseo plugin, backed by a dedicated, fetch-only Git repository."""
import fcntl
import gzip
import io
import os
import subprocess
import tempfile
import threading
import zipfile
import zlib
from functools import lru_cache
from html import escape
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, Response
from panel_i18n import catalog
from panel_i18n.web import COOKIE, preferred_language

SOURCE = Path(__file__).resolve().parent.parent / 'paseo/telegram-inbox'
NAME = 'topclimat-office.git'
URL = '/paseo/xcrm-office.git'
LEGACY_URL = '/paseo/' + NAME
REQUIRED = ('paseo-plugin.json', 'package.json', 'tsconfig.json', 'OVERVIEW.md', 'OVERVIEW.ru.md', 'index.client.tsx', 'index.server.ts')
MODULES = ('server/*.ts', 'server/bcrypt.js', 'shared/*.ts', 'client/*.ts', 'client/*.tsx', 'client/qrcode.js', 'client/relay-link.js')
MAX_REQUEST = 64 * 1024
READERS = threading.BoundedSemaphore(4)


def public_files(source):
    names = list(REQUIRED)
    for pattern in MODULES:
        names.extend(p.relative_to(source).as_posix() for p in sorted(source.glob(pattern)))
    for name in names:
        path = source / name
        if not path.is_file() or path.resolve() != path:
            raise OSError('Plugin source unavailable')
    return names


def package():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name in public_files(SOURCE):
            archive.write(SOURCE / name, name)
    return buf.getvalue()


def git(args, *, env=None, data=None, check=True):
    # Only the generated repository and the release's public source tree are inputs to Git.
    clean = {'PATH': os.defpath, 'LC_ALL': 'C', 'GIT_CONFIG_NOSYSTEM': '1',
             'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_TERMINAL_PROMPT': '0', **(env or {})}
    return subprocess.run(['git', '-c', 'core.hooksPath=' + os.devnull, *args], input=data or b'',
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=clean, timeout=20, check=check)


def publish(source, directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    repo = directory / NAME
    with (directory / '.publish.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not (repo / 'HEAD').is_file():
            git(['init', '--bare', '--template=', '--initial-branch=main', str(repo)])
        with tempfile.TemporaryDirectory() as temp:
            env = {'GIT_DIR': str(repo), 'GIT_WORK_TREE': str(source), 'GIT_INDEX_FILE': str(Path(temp) / 'index'),
                   'GIT_AUTHOR_NAME': 'XCRM', 'GIT_AUTHOR_EMAIL': 'releases@xcrm.invalid',
                   'GIT_COMMITTER_NAME': 'XCRM', 'GIT_COMMITTER_EMAIL': 'releases@xcrm.invalid'}
            names = public_files(source)
            git(['-C', str(source), '-c', 'core.autocrlf=false', 'add', '--force', '--', *names], env=env)
            git(['-C', str(source), 'update-index', '--chmod=-x', '--', *names], env=env)
            tree = git(['write-tree'], env=env).stdout.decode().strip()
            head = git(['rev-parse', '--verify', '--quiet', 'refs/heads/main'], env=env, check=False)
            if head.returncode not in (0, 1):
                raise OSError('Plugin revision unavailable')
            parent = head.stdout.decode().strip()
            if parent and git(['rev-parse', parent + '^{tree}'], env=env).stdout.decode().strip() == tree:
                return repo
            args = ['commit-tree', tree]
            if parent:
                args += ['-p', parent]
            commit = git([*args, '-m', 'Publish XCRM plugin'], env=env).stdout.decode().strip()
            git(['update-ref', 'refs/heads/main', commit, parent or '0' * 40], env=env)
    return repo


@lru_cache(maxsize=1)
def current_repository(directory):
    # Source files in a running release image are immutable. Recheck after each rollout.
    return publish(SOURCE, directory)


def git_response(directory, method, protocol, body):
    if not READERS.acquire(blocking=False):
        raise HTTPException(503, 'plugin_feed_busy', headers={'Retry-After': '2'})
    try:
        repo = current_repository(directory)
        advertise = method == 'GET'
        resource = 'info/refs' if advertise else 'git-upload-pack'
        env = {'GIT_PROJECT_ROOT': str(repo.parent), 'GIT_HTTP_EXPORT_ALL': '1',
               'PATH_INFO': '/' + NAME + '/' + resource, 'REQUEST_METHOD': method,
               'QUERY_STRING': 'service=git-upload-pack' if advertise else '',
               'CONTENT_TYPE': '' if advertise else 'application/x-git-upload-pack-request',
               'CONTENT_LENGTH': str(len(body))}
        if protocol in ('version=1', 'version=2'):
            env['HTTP_GIT_PROTOCOL'] = protocol
        reply = git(['-c', 'http.receivepack=false', 'http-backend'], env=env, data=body)
        headers, separator, payload = reply.stdout.partition(b'\r\n\r\n')
        expected = 'application/x-git-upload-pack-' + ('advertisement' if advertise else 'result')
        if not separator or ('content-type: ' + expected).encode() not in headers.lower().splitlines():
            raise HTTPException(503, 'plugin_feed_unavailable')
        return Response(payload, media_type=expected, headers={'Cache-Control': 'no-store', 'Vary': 'Git-Protocol'})
    except (OSError, subprocess.SubprocessError):
        raise HTTPException(503, 'plugin_feed_unavailable') from None
    finally:
        READERS.release()


def router(get_directory):
    r = APIRouter()

    @r.get('/paseo/plugin.zip')
    def download_zip():
        try:
            content = package()
        except OSError:
            raise HTTPException(503, 'package_missing') from None
        return Response(content, media_type='application/zip',
                        headers={'Content-Disposition':'attachment; filename="xcrm-paseo.zip"'})

    @r.get(LEGACY_URL, response_class=HTMLResponse, include_in_schema=False)
    @r.get(URL, response_class=HTMLResponse)
    def instructions(request: Request):
        locale = preferred_language(request.cookies.get(COOKIE), request.headers.get('accept-language', ''))
        strings = catalog('board', locale)
        title = escape(strings['paseo.install_title'])
        return HTMLResponse(
            f'<!doctype html><html lang="{locale}"><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width,initial-scale=1"><title>{title}</title><main><h1>{title}</h1>'
            f'<p>{escape(strings["paseo.install_steps"])}</p><p>{escape(strings["paseo.install_updates"])}</p></main></html>',
            headers={'Content-Language':locale, 'Vary':'Accept-Language, Cookie'})

    @r.get(LEGACY_URL + '/info/refs', include_in_schema=False)
    @r.get(URL + '/info/refs')
    def advertise(request: Request):
        if request.query_params.get('service') != 'git-upload-pack':
            raise HTTPException(403, 'read_only')
        return git_response(get_directory(), 'GET', request.headers.get('git-protocol'), b'')

    @r.post(LEGACY_URL + '/git-upload-pack', include_in_schema=False)
    @r.post(URL + '/git-upload-pack')
    async def fetch(request: Request):
        if request.headers.get('content-type', '').split(';', 1)[0].strip().lower() != 'application/x-git-upload-pack-request':
            raise HTTPException(415)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_REQUEST:
                raise HTTPException(413)
            body.extend(chunk)
        encoding = request.headers.get('content-encoding', 'identity').lower()
        if encoding == 'gzip':
            try:
                with gzip.GzipFile(fileobj=io.BytesIO(body)) as compressed:
                    body = compressed.read(MAX_REQUEST + 1)
                if len(body) > MAX_REQUEST:
                    raise HTTPException(413)
            except (OSError, EOFError, zlib.error):
                raise HTTPException(400) from None
        elif encoding != 'identity':
            raise HTTPException(415)
        return await run_in_threadpool(git_response, get_directory(), 'POST', request.headers.get('git-protocol'), body)

    return r

