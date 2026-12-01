"""Immutable file versions in a dialog. Stage accepted bytes until Hindsight confirms storage."""
import asyncio
import hashlib
import os
import re
import secrets
import time
from pathlib import Path

import httpx

from workspace import paseo_access as access, paseo_jobs as jobs
from workspace.state import now

BASE = 'http://hindsight:8888/ext/internal/paseo/'
HASH = re.compile(r'[a-f0-9]{64}')
KINDS = ('dwg', 'pdf')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def targets(s):
    p = access.registry(s)
    yield from p['jobs'].values()
    yield from p.get('file_workspaces', {}).values()


def open_workspace(s, who, device, dialog, workspace=None):
    access.visible_lead(s, who, dialog)
    if workspace is not None and (not isinstance(workspace, str) or not HASH.fullmatch(workspace)):
        access.fail(400, 'invalid_workspace')
    key = access.digest('order-workspace:' + device['id'] + ':' + dialog + (':' + workspace if workspace else ''))[:24]
    workspaces = access.registry(s).setdefault('file_workspaces', {})
    workspaces.setdefault(key, {'id': key, 'dialog': dialog, 'device': device['id'], 'kind': 'workspace',
                                'creator': who['id'], 'test': False, 'status': 'workspace'})
    return {'id': key}


def target_for(s, who, key):
    entry = access.registry(s).get('file_workspaces', {}).get(key)
    if entry:
        access.visible_lead(s, who, entry['dialog'])
        return entry
    return jobs.job_for(s, who, key)


def worker_job(s, who, device, job_id):
    job = target_for(s, who, job_id)
    if job['test'] or not job['dialog'] or device['id'] != job['device'] or (
            job['kind'] != 'workspace' and not jobs.permits(device['profile'], job['kind'])):
        access.fail(403, 'file_access_denied')
    return job


def reserve(s, job, series, name, pdf, dwg=None):
    if not all(isinstance(key, str) and HASH.fullmatch(key) for key in (series, pdf)):
        access.fail(400, 'invalid_version')
    if dwg is not None and not (isinstance(dwg, str) and HASH.fullmatch(dwg)):
        access.fail(400, 'invalid_version')
    if not isinstance(name, str) or not 0 < len(name) <= 160 or re.search(r'[\x00-\x1f/\\]', name):
        access.fail(400, 'invalid_filename')
    parts = {'pdf': pdf}
    if dwg:
        parts['dwg'] = dwg
    if dwg and job.get('source') and series == digest(('input-' + job['id'] + '.dwg').encode()):
        source = job['source']
        series = digest((source.get('channel', 'telegram') + '-drawing:' + source['file']).encode())
        name = 'Проект.dwg'
    elif job['kind'] != 'workspace' and series == digest(b'result.pdf'):
        series = digest((job['kind'] + '/result.pdf').encode())
    key = digest((series + ':' + (dwg or pdf)).encode())
    versions = job.setdefault('versions', {})
    version = 1
    for other in targets(s):
        if other['dialog'] != job['dialog']:
            continue
        for v in other.get('versions', {}).values():
            if v['id'] == key:
                if other['id'] != job['id']:
                    job.setdefault('version_owners', {})[key] = other['id']
                return v
            if v['series'] == series:
                version = max(version, v['number'] + 1)
    item = {'id': key, 'series': series, 'name': name, 'number': version, 'at': now(),
            'parts': parts, 'received': [], 'originals': {}, 'state': 'receiving'}
    lead = s.get('leads', {}).get(job['dialog'], {})
    project = access.registry(s).get('memory_projects', {}).get(lead.get('paseo_project'))
    if project and project['client'] == lead.get('paseo_client'):
        item['memory_project'] = project['id']
    versions[key] = item
    return item


def version_owner(s, job, key):
    other = job.get('version_owners', {}).get(key)
    if not other:
        return job
    return next(j for j in targets(s) if j['dialog'] == job['dialog'] and j['id'] == other)


def version_for(job, key, kind=None):
    v = job.get('versions', {}).get(key) if isinstance(key, str) else None
    if not v or (kind is not None and kind not in v['parts']):
        access.fail(404, 'version_missing')
    return v


def public(job, v):
    return {k: v[k] for k in ('id', 'name', 'number', 'at', 'state')} | {
        'job': job['id'], 'drawing': 'dwg' in v['parts']}


def by_dialog(s, lead_id):
    return sorted((public(job, v) for job in targets(s) if job['dialog'] == lead_id
                   for v in job.get('versions', {}).values()), key=lambda row: row['at'])


def stage_path(store, job_id, sha):
    return store.root / 'paseo-files' / job_id / sha


def stage(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = path.with_name(secrets.token_hex(16) + '.tmp')
    try:
        with temp.open('xb') as f:
            os.chmod(temp, 0o600)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def receive(store, job, v, kind, data):
    if kind == 'pdf':
        valid = data.startswith(b'%PDF-') and b'%%EOF' in data[-1024:]
    else:
        valid = re.match(rb'AC10[0-9]{2}', data)
    if not valid or len(data) > jobs.MAX_FILE or digest(data) != v['parts'][kind]:
        access.fail(422, 'invalid_original')
    if kind not in v['received']:
        stage(stage_path(store, job['id'], v['parts'][kind]), data)
        v['received'].append(kind)
        if set(v['parts']) == set(v['received']):
            v['state'] = 'pending'
    return receipt(v)


def receipt(v):
    return {'id': v['id'], 'parts': v['parts'], 'missing': [k for k in v['parts'] if k not in v['received']]}


def register_result(store, s, job):
    if job['test'] or not job['dialog'] or job['status'] != 'ready':
        return
    # The native worker already registered its versioned PDF/DWG pair.
    if any(v['parts']['pdf'] == job['sha256'] for v in job.get('versions', {}).values()):
        return
    if job['kind'] == 'drawing_pdf' and job.get('version_owners'):
        return
    name = {'invoice_sample': 'Учебный счёт.pdf', 'drawing_pdf': 'Проект.pdf', 'sales_check': 'Результат.pdf'}[job['kind']]
    v = reserve(s, job, digest(b'result.pdf'), name, job['sha256'])
    if v['state'] == 'receiving':
        owner = version_owner(s, job, v['id'])
        if owner['id'] != job['id']:
            receive(store, owner, v, 'pdf', jobs.read_pdf(store, job))
        else:
            v['received'] = ['pdf']
            v['state'] = 'pending'


async def bridge(method, path, *, data=None, timeout=12, project='', extra_headers=None):
    key = Path(os.getenv('WORKSPACE_KEY_FILE', '/run/secrets/workspace_key')).read_text().strip()
    headers = {'Authorization': 'Bearer ' + key, **(extra_headers or {})}
    if project:
        headers['X-XCRM-Project'] = project
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
        response = await client.request(method, BASE + path, content=data, headers=headers)
        response.raise_for_status()
        return response


def document_id(order_id, v, kind):
    return f"workspace-paseo-{order_id}-{v['series']}-{kind}-{v['parts'][kind]}"


async def transfer_one(store):
    with store.transaction() as s:
        due = [(j['id'], j['dialog'], v) for j in targets(s) for v in j.get('versions', {}).values()
               if v['state'] == 'pending' and v.get('retry_at', 0) <= time.time()]
    if not due:
        return False
    job_id, order_id, v = min(due, key=lambda item: item[2].get('retry_at', 0))
    def target(s):
        p = access.registry(s)
        return p['jobs'].get(job_id) or p['file_workspaces'][job_id]
    try:
        for kind, sha in v['parts'].items():
            if kind in v['originals']:
                continue
            path = stage_path(store, job_id, sha)
            data = path.read_bytes()
            if digest(data) != sha:
                raise ValueError('staged_hash')
            doc_id = document_id(order_id, v, kind)
            opts = {'project': v['memory_project']} if v.get('memory_project') else {}
            saved = (await bridge('PUT', 'files/' + doc_id, data=data, timeout=150, **opts)).json()
            if saved != {'id': doc_id, 'sha256': sha}:
                raise ValueError('original_unconfirmed')
            with store.transaction() as s:
                live = target(s)['versions'][v['id']]
                live['originals'][kind] = doc_id
        with store.transaction() as s:
            j = target(s)
            j['versions'][v['id']]['state'] = 'ready'
            # Keep the initial job PDF available to legacy clients and Telegram.
            for sha in set(v['parts'].values()):
                if sha == j.get('sha256') or any(other['state'] != 'ready' and sha in other['parts'].values()
                                                  for other in j['versions'].values()):
                    continue
                stage_path(store, job_id, sha).unlink(missing_ok=True)
    except (httpx.HTTPError, OSError, ValueError, KeyError):
        with store.transaction() as s:
            live = target(s)['versions'][v['id']]
            if live['state'] != 'ready':
                live['attempts'] = min(8, live.get('attempts', 0) + 1)
                live['retry_at'] = time.time() + min(300, 2 ** live['attempts'])
    return True


async def run(store):
    from workspace import dialog_attachments
    with store.transaction() as s:
        for job in access.registry(s)['jobs'].values():
            register_result(store, s, job)
    while True:
        attachments = await dialog_attachments.archive_one(store)
        if not await transfer_one(store) and not attachments:
            await asyncio.sleep(3)


async def read_original(v, kind):
    if v['state'] != 'ready' or kind not in v['originals']:
        access.fail(409, 'original_pending')
    try:
        data = (await bridge('GET', 'files/' + v['originals'][kind], timeout=30)).content
        if len(data) > jobs.MAX_FILE or digest(data) != v['parts'][kind]:
            raise ValueError()
    except (httpx.HTTPError, OSError, ValueError):
        access.fail(503, 'original_unavailable')
    return data

