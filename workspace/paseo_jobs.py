"""Workstation queue. A job stays with its named station and its single immutable PDF."""
import hashlib
import re
import secrets
import time

from workspace import paseo_access as access
from workspace.state import now

TYPES = {'invoice_sample': 'accounting', 'drawing_pdf': 'design', 'sales_check': 'sales'}
MAX_FILE = 8 * 1024 * 1024
LEASE = 120


def permits(profile, kind):
    return profile in access.FULL or profile == TYPES[kind]


def visible(s, who, job):
    if job['test']:
        return who['role'] in access.FULL or job['creator'] == who['id']
    lead = s['leads'].get(job['dialog'])
    return bool(lead and access.can_view(who, lead))


def public(job):
    return {k: job[k] for k in ('id', 'device', 'dialog', 'kind', 'status', 'test', 'created_at', 'error')}


def job_for(s, who, job_id):
    job = access.registry(s)['jobs'].get(job_id)
    if not job or not visible(s, who, job):
        access.fail(404, 'job_missing')
    return job


def create(s, who, station, data):
    p = access.registry(s)
    kind, dialog, target = data.get('kind'), data.get('dialog'), data.get('device')
    if kind not in TYPES or not isinstance(dialog, str):
        access.fail(400, 'invalid_job')
    receipt = data.get('request')
    if not isinstance(receipt, str) or not re.fullmatch('[a-f0-9]{32}', receipt):
        access.fail(400, 'invalid_request')
    job_id = access.digest(who['id'] + ':' + receipt)[:24]
    if dialog:
        lead = access.visible_lead(s, who, dialog)
    if target != station['id'] and not dialog:
        access.admin(who)
    devices = [d for d in p['devices'].values() if d['id'] == target and not d.get('revoked') and not d.get('pending_binding')]
    if not devices or not permits(devices[0]['profile'], kind):
        access.fail(409, 'station_unavailable')
    worker = p['people'][devices[0]['person']]
    if worker.get('revoked') or (dialog and not access.can_view(worker, lead)):
        access.fail(409, 'station_unavailable')
    if not dialog and worker['id'] != who['id'] and worker['role'] not in access.FULL:
        access.fail(409, 'station_unavailable')
    source = None
    if kind == 'drawing_pdf' and dialog:
        source = lead.get('drawing')
        if not source:
            access.fail(409, 'dwg_required')
    if job_id in p['jobs']:
        old = job_for(s, who, job_id)
        if (old['kind'], old['dialog'], old['device']) != (kind, dialog, target):
            access.fail(409, 'job_conflict')
        return public(old)
    job = {'id': job_id, 'device': target, 'dialog': dialog, 'kind': kind, 'test': not dialog,
           'creator': who['id'], 'status': 'queued', 'created_at': now(), 'error': '', 'source': source}
    p['jobs'][job_id] = job
    return public(job)


def pulse(s, who, device, capabilities):
    if not isinstance(capabilities, list) or any(not isinstance(k, str) or k not in TYPES for k in capabilities):
        access.fail(400, 'invalid_capabilities')
    ready = sorted({k for k in capabilities if permits(device['profile'], k)})
    # Avoid rewriting the registry on every poll.
    current = time.time()
    access.record_heartbeat(device, current)
    if ready != device['capabilities']:
        device['capabilities'] = ready
    jobs = [j for j in access.registry(s)['jobs'].values() if j['device'] == device['id'] and visible(s, who, j)]
    for j in jobs:
        if j['status'] == 'running':
            if j['until'] > current:
                return {'job': None}
            j.update(status='queued', error='worker_interrupted')
    for j in jobs:
        if j['status'] == 'queued' and j['kind'] in ready and (j['test'] or j['kind'] in device['verified']):
            j.update(status='running', lease=secrets.token_hex(24), until=current + LEASE, error='')
            return {'job': {**public(j), 'lease': j['lease']}}
    return {'job': None}


def verify_worker(s, who, device, job_id, lease):
    job = job_for(s, who, job_id)
    if (job['device'] != device['id'] or not permits(device['profile'], job['kind'])
            or not lease or job.get('lease') != lease or job['status'] != 'running'):
        access.fail(409, 'job_conflict')
    return job


def artifact(store, job):
    return store.root / 'paseo-files' / job['id'] / job['sha256']


def complete(store, s, who, device, job_id, lease, pdf):
    job = verify_worker(s, who, device, job_id, lease)
    if not 0 < len(pdf) <= MAX_FILE or not pdf.startswith(b'%PDF-') or b'%%EOF' not in pdf[-1024:]:
        access.fail(400, 'invalid_pdf')
    job['sha256'] = hashlib.sha256(pdf).hexdigest()
    path = artifact(store, job)
    from workspace import paseo_files
    paseo_files.stage(path, pdf)
    job.update(status='ready', error='')
    paseo_files.register_result(store, s, job)
    if job['test'] and job['kind'] not in device['verified']:
        device['verified'].append(job['kind'])
    return public(job)


def read_pdf(store, job):
    if job['status'] != 'ready':
        access.fail(409, 'pdf_unavailable')
    try:
        data = artifact(store, job).read_bytes()
    except OSError:
        access.fail(409, 'pdf_unavailable')
    if hashlib.sha256(data).hexdigest() != job['sha256']:
        access.fail(409, 'pdf_unavailable')
    return data

