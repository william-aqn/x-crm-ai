"""Short-lived, upload-only grants for a workstation's supplier workbook."""
import secrets
import tempfile
import time
from pathlib import Path

from fastapi.concurrency import run_in_threadpool

from workspace import paseo_access as access, price_workbook
from workspace.dialog_attachments import filename
from workspace.paseo_products import permitted, site_binding
from workspace.site_catalog import settings


def owner(state, person, device):
    cfg = settings(state)
    if not permitted(state, person):
        access.fail(403, 'role_denied')
    if not cfg['writes_enabled'] or not cfg['writer_token'] or not cfg['reader_token']:
        access.fail(409, 'import_disabled')
    return (person['id'], device['id'], site_binding(cfg)), cfg


def directory(store):
    return store.root / 'site' / 'cache' / 'import-workbooks'


def prune(store, state):
    rows = access.registry(state).setdefault('import_workbooks', {})
    for key in [k for k, r in rows.items() if r['until'] <= time.time()]:
        (directory(store) / key).unlink(missing_ok=True)
        del rows[key]
    return rows


def cleanup(store):
    with store.transaction() as state:
        prune(store, state)
        for path in directory(store).glob('upload-*'):
            try:
                if path.stat().st_mtime < time.time() - 3600:
                    path.unlink(missing_ok=True)
            except FileNotFoundError:
                pass


def begin(store, state, person, device):
    binding, _ = owner(state, person, device)
    rows = prune(store, state)
    if sum(r['owner'] == list(binding) for r in rows.values()) >= 6:
        access.fail(429, 'too_many_drafts')
    key = secrets.token_hex(16)
    rows[key] = {'owner': list(binding), 'until': time.time() + 3600, 'name': '', 'sheets': []}
    tickets = access.active_tickets(state)
    grant = access.issue_ticket(tickets, person, device, workbook=key)
    tickets[access.digest(grant)]['until'] = time.time() + 600
    return {'id': key, 'token': grant}


def owned(store, state, binding, key):
    row = prune(store, state).get(key)
    if not row or row['owner'] != list(binding):
        access.fail(404, 'workbook_expired')
    return row


def upload_grant(store, state, token):
    claims, person, device = access.ticket_identity(state, token)
    binding, _ = owner(state, person, device)
    key = claims.get('workbook', '')
    row = owned(store, state, binding, key)
    if row['name']:
        access.fail(409, 'import_changed')
    return key, row


async def receive(store, token, name, chunks):
    with store.transaction() as state:
        upload_grant(store, state, token)
    name = filename(name)
    if not name.lower().endswith('.xlsx'):
        access.fail(422, 'workbook_invalid')
    folder = directory(store)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=folder, prefix='upload-', delete=False) as tmp:
        path = Path(tmp.name)
    try:
        with path.open('wb') as out:
            async for chunk in chunks:
                if out.tell() + len(chunk) > price_workbook.MAX_BYTES:
                    access.fail(413, 'workbook_large')
                out.write(chunk)
        try:
            sheets = await run_in_threadpool(price_workbook.read, path)
        except price_workbook.WorkbookError as error:
            access.fail(422, str(error))
        with store.transaction() as state:
            key, row = upload_grant(store, state, token)
            path.replace(folder / key)
            row.update(name=name, sheets=sheets)
            del access.registry(state)['tickets'][access.digest(token)]
    finally:
        path.unlink(missing_ok=True)
