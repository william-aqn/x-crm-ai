"""Owner settings and station-scoped operations for the local storefront editor."""
import fcntl
import re
import secrets
import tempfile
from contextlib import contextmanager, nullcontext
from pathlib import Path

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask
from panel_i18n import board_text

from workspace import paseo_access as access, site_editor_git as git, site_editor_b2 as b2

ID = re.compile(r'[a-f0-9]{32}')
DEFAULT = {'repository': '', 'token': '', 'binding': '', 'revision': 0}
FINISHED = {'deployed', 'deployFailed'}
DISPATCHED = FINISHED | {'submitted', 'uncertain'}
BOARD_ERRORS = {'editorRepo':'site_git.invalid_repository', 'editorToken':'site_git.invalid_token',
                'editorSettingsChanged':'site_git.conflict', 'editorGit':'site_git.git_failed',
                'editorGithub':'site_git.github_failed', 'editorNotReady':'site_git.busy',
                'editorTokenRejected':'site_git.token_rejected', 'editorRepositoryAccess':'site_git.repository_access',
                'editorPushDenied':'site_git.push_denied', 'editorGithubLimit':'site_git.rate_limited',
                'editorWorkflowAccess':'site_git.workflow_access', 'editorWorkflowMissing':'site_git.workflow_missing',
                'editorWorkflowInactive':'site_git.workflow_inactive',
                'editorB2':'site_b2.unavailable', 'editorB2Rights':'site_b2.readonly_required',
                'editorB2Read':'site_b2.read_required', 'editorB2Fields':'site_b2.fields_required',
                'editorB2Passphrase':'site_b2.passphrase_required', 'editorB2Archive':'site_b2.invalid_archive'}


def public(cfg):
    return {'configured': bool(cfg['repository'] and cfg['token']), 'revision': cfg['revision']}


def configure(store, data):
    if not isinstance(data, dict) or set(data) - {'action', 'repository', 'token', 'revision'}:
        raise HTTPException(400, 'editorRepo')
    old = store.read().get('site_editor', DEFAULT)
    if type(data.get('revision')) is not int or data['revision'] != old['revision']:
        raise HTTPException(409, 'editorSettingsChanged')
    action = data.get('action')
    if action == 'clear':
        new = dict(DEFAULT)
    elif action in ('save', 'check'):
        source, token = data.get('repository', ''), data.get('token', '')
        if not isinstance(source, str) or not isinstance(token, str):
            raise HTTPException(400, 'editorRepo')
        slug = git.repository(source.strip()) if source.strip() else old['repository']
        if not slug:
            raise HTTPException(400, 'editorRepo')
        token = token.strip() or (old['token'] if slug == old['repository'] else '')
        if not re.fullmatch(r'[!-~]{1,512}', token):
            raise HTTPException(400, 'editorToken')
        new = {'repository': slug, 'token': token, 'binding':
               old['binding'] if slug == old['repository'] else secrets.token_hex(16)}
        git.head(new, check_workflow=True)
    else:
        raise HTTPException(400, 'editorRepo')
    lock = release_lock(store, old['binding']) if old['binding'] and action != 'check' else nullcontext()
    with lock, store.transaction() as s:
        if s.get('site_editor', DEFAULT)['revision'] != old['revision']:
            raise HTTPException(409, 'editorSettingsChanged')
        if action == 'check':
            return public(old)
        new['revision'] = old['revision'] + 1
        s['site_editor'] = new
        return public(new)


def actor(s, auth):
    who, device = access.identity(s, auth)
    access.admin(who)
    return {'person': who['id'], 'device': device['id']}


def config(s):
    cfg = s.get('site_editor', DEFAULT)
    if not cfg['binding']:
        raise HTTPException(409, 'editorSettings')
    return cfg


def owned(s, auth, key):
    owner = actor(s, auth)
    job = s.get('site_editor_jobs', {}).get(key)
    if not job or any(job[k] != v for k, v in owner.items()):
        raise HTTPException(404, 'editorMissing')
    cfg = config(s)
    if cfg['binding'] != job['binding']:
        raise HTTPException(409, 'editorTargetChanged')
    return cfg, job


def begin(store, auth, key):
    def checkout(state):
        cfg, job = owned(state, auth, key)
        return {'base':job['base'], 'sourceScope':access.digest(cfg['binding'])}

    s = store.read()
    owner = actor(s, auth)
    if not ID.fullmatch(key):
        raise HTTPException(400, 'editorMissing')
    if key in s.get('site_editor_jobs', {}):
        return checkout(s)
    cfg = config(s)
    branch, base = git.head(cfg)
    with store.transaction() as s:
        if actor(s, auth) != owner or config(s)['binding'] != cfg['binding']:
            raise HTTPException(409, 'editorTargetChanged')
        s.setdefault('site_editor_jobs', {}).setdefault(key, {
            **owner, 'binding': cfg['binding'], 'branch': branch, 'base': base,
            'sha': '', 'stage': 'preview', 'run': None})
        return checkout(s)


def receipt(job):
    return {'stage': job['stage'], 'issue': 'editorDispatchUnknown' if job['stage'] == 'uncertain' else ''}


@contextmanager
def release_lock(store, binding):
    directory = store.root / 'cache' / 'site-editor'
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / binding).open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise HTTPException(409, 'editorNotReady') from None
        yield


def publish(store, auth, key, sha, bundle):
    cfg, _ = owned(store.read(), auth, key)
    with release_lock(store, cfg['binding']):
        cfg, job = owned(store.read(), auth, key)
        if job['sha']:
            if job['sha'] != sha:
                raise HTTPException(409, 'editorNotReady')
            return receipt(job)
        git.push(cfg, job, sha, bundle, lambda: owned(store.read(), auth, key))
        with store.transaction() as s:
            _, job = owned(s, auth, key)
            job.update(sha=sha, stage='pushed')
            return receipt(job)


def dispatch(store, auth, key, sha):
    cfg, _ = owned(store.read(), auth, key)
    with release_lock(store, cfg['binding']):
        cfg, job = owned(store.read(), auth, key)
        if job['sha'] != sha:
            raise HTTPException(409, 'editorNotReady')
        if job['stage'] in DISPATCHED:
            return receipt(job)
        label = 'refs/tags/' + git.tag(sha)
        if git.refs(cfg, label).get(label) != sha:
            raise HTTPException(409, 'editorBaseChanged')
        with store.transaction() as s:
            cfg, job = owned(s, auth, key)
            for other in s['site_editor_jobs'].values():
                if other['binding'] == cfg['binding'] and other['sha'] == sha and other['stage'] in DISPATCHED:
                    job.update(stage=other['stage'], run=other['run'])
                    return receipt(job)
            # A restart or a lost dispatch response must reconcile the tag before any further attempt.
            job['stage'] = 'uncertain'
        try:
            result = git.github(cfg, git.WORKFLOW + '/dispatches', ref=git.tag(sha))
            run = result.get('workflow_run_id')
            stage = 'submitted'
        except HTTPException as error:
            if error.detail == 'editorDispatchUnknown':
                return receipt(job)
            with store.transaction() as s:
                s['site_editor_jobs'][key]['stage'] = 'pushed'
            raise
        with store.transaction() as s:
            job = s['site_editor_jobs'][key]
            job.update(stage=stage, run=run if type(run) is int and run > 0 else None)
            return receipt(job)


def status(store, auth, key):
    cfg, job = owned(store.read(), auth, key)
    if job['stage'] not in ('submitted', 'uncertain'):
        return receipt(job)
    sha, label = job['sha'], git.tag(job['sha'])
    if job['run']:
        run = git.github(cfg, '/actions/runs/' + str(job['run']))
    else:
        runs = git.github(cfg, git.WORKFLOW + '/runs?event=workflow_dispatch&head_sha=' + sha)
        run = next((r for r in runs.get('workflow_runs', []) if r.get('head_branch') == label), {})
    if (run.get('event') != 'workflow_dispatch' or run.get('head_sha') != sha or
            type(run.get('id')) is not int or run['id'] < 1):
        return receipt(job)
    with store.transaction() as s:
        _, current = owned(s, auth, key)
        if current['stage'] not in FINISHED:
            stage = 'submitted'
            if run.get('status') == 'completed':
                stage = 'deployed' if run.get('conclusion') == 'success' else 'deployFailed'
            current.update(run=run['id'], stage=stage)
        return receipt(current)


async def source(request, cfg, advertise):
    service = 'git-upload-pack'
    headers = {'Authorization': git.credentials(cfg), 'Accept-Encoding': 'identity'}
    protocol = request.headers.get('git-protocol')
    if protocol in ('version=1', 'version=2'):
        headers['Git-Protocol'] = protocol
    data = bytearray()
    if advertise:
        if request.query_params.get('service') != service:
            raise HTTPException(403, 'role_denied')
        suffix, kind = '/info/refs?service=' + service, 'advertisement'
    else:
        suffix, kind = '/' + service, 'result'
        headers['Content-Type'] = 'application/x-git-upload-pack-request'
        if request.headers.get('content-type') != headers['Content-Type']:
            raise HTTPException(415, 'editorGit')
        encoding = request.headers.get('content-encoding', 'identity')
        if encoding not in ('identity', 'gzip'):
            raise HTTPException(415, 'editorGit')
        headers['Content-Encoding'] = encoding
        async for part in request.stream():
            if len(data) + len(part) > 65536:
                raise HTTPException(413, 'editorGit')
            data.extend(part)
    mime = 'application/x-git-upload-pack-' + kind
    client = httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=httpx.Timeout(120, connect=10))
    try:
        req = client.build_request(request.method, git.remote(cfg) + suffix, headers=headers,
                                   content=bytes(data) if not advertise else None)
        upstream = await client.send(req, stream=True)
        if upstream.status_code != 200 or upstream.headers.get('content-type') != mime:
            if upstream.status_code in (401, 403, 404) and git.connection_error(upstream, 'editorGithub') != 'editorGithubLimit':
                raise HTTPException(403, 'editorGithub')
            raise HTTPException(502, 'editorGit')
    except HTTPException:
        await client.aclose()
        raise
    except httpx.HTTPError:
        await client.aclose()
        raise HTTPException(502, 'editorGit') from None

    async def chunks():
        try:
            async for chunk in upstream.aiter_bytes():
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()
    return StreamingResponse(chunks(), media_type=mime)


def router(get_store, require_owner, json_body):
    routes = APIRouter()
    owner_path = '/board/api/site/editor'
    prefix = '/paseo/api/site-editor/{key}'

    @routes.get(owner_path)
    def owner_state(request: Request):
        require_owner(request)
        return public(get_store().read().get('site_editor', DEFAULT))

    @routes.post(owner_path)
    async def owner_write(request: Request):
        require_owner(request)
        data = await json_body(request, 4096)
        try:
            return await run_in_threadpool(configure, get_store(), data)
        except HTTPException as error:
            raise HTTPException(error.status_code, board_text(BOARD_ERRORS[error.detail])) from None

    def auth(request):
        return request.headers.get('authorization', '')

    @routes.get(owner_path + '/backup')
    def owner_backup(request: Request):
        require_owner(request)
        return b2.public(get_store().read().get('site_editor_b2', b2.DEFAULT))

    @routes.post(owner_path + '/backup')
    async def set_backup(request: Request):
        require_owner(request)
        try:
            return await run_in_threadpool(b2.configure, get_store(), await json_body(request, 8192))
        except HTTPException as error:
            if error.detail not in BOARD_ERRORS:
                raise
            raise HTTPException(error.status_code, board_text(BOARD_ERRORS[error.detail])) from None

    def backup_source(request, key=None):
        s = get_store().read()
        if key is None:
            actor(s, auth(request))
            site = config(s)
        else:
            site, _ = owned(s, auth(request), key)
        cfg = s.get('site_editor_b2', b2.DEFAULT)
        scope = access.digest(site['binding'] + cfg['scope']) if cfg['scope'] else ''
        return cfg, scope

    @routes.get('/paseo/api/site-editor/backups')
    def backup_list(request: Request):
        cfg, scope = backup_source(request)
        items = b2.inventory(cfg) if scope else {}
        if backup_source(request)[1] != scope:
            raise HTTPException(409, 'editorB2Changed')
        return {'scope':scope, 'latestStamp':max(items, default=''),
                'backups':[{'stamp':stamp, 'version':items[stamp]['version']}
                           for stamp in sorted(items, reverse=True) if items[stamp] is not None]}

    @routes.get(prefix + '/backup')
    def backup_info(key: str, request: Request, latest: bool = False, stamp: str | None = None):
        cfg, scope = backup_source(request, key)
        if not scope or (not latest and stamp is None):
            return {'scope':scope}
        item = b2.snapshot(cfg, stamp)
        if backup_source(request, key)[1] != scope:
            raise HTTPException(409, 'editorB2Changed')
        return {'scope':scope, 'version':item['version'], 'stamp':item['stamp']}

    @routes.get(prefix + '/backup/{scope}/{version}')
    def backup_stream(key: str, scope: str, version: str, request: Request, stamp: str | None = None):
        cfg, current_scope = backup_source(request, key)
        if current_scope != scope or not b2.HASH.fullmatch(version):
            raise HTTPException(409, 'editorB2Changed')
        item = b2.snapshot(cfg, stamp)
        if backup_source(request, key)[1] != scope:
            raise HTTPException(409, 'editorB2Changed')
        if item['version'] != version:
            raise HTTPException(409, 'editorB2Unavailable' if stamp is not None else 'editorB2Changed')
        # This is an offset in the filtered tar, whose length is unknown until GPG finishes.
        offset = request.headers.get('x-xcrm-backup-offset', '0')
        if not re.fullmatch(r'0|[1-9][0-9]{0,14}', offset):
            raise HTTPException(400, 'editorB2Archive')
        stream = b2.download(item, cfg['passphrase'], int(offset))
        headers = {'X-XCRM-Backup-Offset': offset, 'Cache-Control': 'private, no-store', 'Vary': 'X-XCRM-Backup-Offset'}
        return StreamingResponse(stream, media_type='application/x-tar', headers=headers, background=BackgroundTask(stream.close))

    @routes.post(prefix + '/begin')
    def start(key: str, request: Request):
        return begin(get_store(), auth(request), key)

    @routes.get(prefix + '/source.git/info/refs')
    async def advertise(key: str, request: Request):
        cfg, _ = owned(get_store().read(), auth(request), key)
        return await source(request, cfg, True)

    @routes.post(prefix + '/source.git/git-upload-pack')
    async def fetch(key: str, request: Request):
        cfg, _ = owned(get_store().read(), auth(request), key)
        return await source(request, cfg, False)

    @routes.put(prefix + '/{sha}/publish')
    async def upload(key: str, sha: str, request: Request):
        store, bearer = get_store(), auth(request)
        owned(store.read(), bearer, key)
        if not git.SHA.fullmatch(sha) or request.headers.get('content-type') != 'application/x-git-bundle':
            raise HTTPException(400, 'editorBundle')
        with tempfile.TemporaryDirectory(prefix='site-publish-') as tmp:
            bundle = Path(tmp) / 'candidate.bundle'
            with bundle.open('xb') as out:
                async for part in request.stream():
                    if out.tell() + len(part) > git.BUNDLE_LIMIT:
                        raise HTTPException(413, 'editorBundle')
                    out.write(part)
            return await run_in_threadpool(publish, store, bearer, key, sha, bundle)

    @routes.post(prefix + '/{sha}/dispatch')
    def release(key: str, sha: str, request: Request):
        if not git.SHA.fullmatch(sha):
            raise HTTPException(400, 'editorBundle')
        return dispatch(get_store(), auth(request), key, sha)

    @routes.get(prefix + '/status')
    def read_status(key: str, request: Request):
        return status(get_store(), auth(request), key)

    return routes
