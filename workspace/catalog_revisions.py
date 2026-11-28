"""Keep a checked sales-catalog revision across an explicitly verified project tag edit."""
import asyncio
from contextlib import asynccontextmanager
import fcntl

from workspace.catalog_rules import digest


@asynccontextmanager
async def source_lock(store, *, write=False):
    # The archive import and the running catalog can operate in different processes.
    with (store.root / '.catalog-source.lock').open('a') as handle:
        mode = fcntl.LOCK_EX if write else fcntl.LOCK_SH
        while True:
            try:
                fcntl.flock(handle, mode | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                await asyncio.sleep(0.05)
        yield


def native(doc):
    return digest([doc.get('content_hash'), doc['updated_at']])


def source_version(doc, receipts):
    current = native(doc)
    receipt = receipts.get(doc['id'])
    if receipt and receipt['tagged'] == current:
        return receipt['catalog'], receipt.get('source_updated_at', doc['updated_at'])
    return current, doc['updated_at']


def revision(doc, receipts):
    return source_version(doc, receipts)[0]


def remember(store, before, after):
    if (before.get('bank_id') != 'x-crm-ai' or after.get('bank_id') != before['bank_id']
            or not before.get('id') or after.get('id') != before['id']
            or not before.get('content_hash') or before['content_hash'] != after.get('content_hash')
            or not isinstance(before.get('original_text'), str) or before['original_text'] != after.get('original_text')
            or before.get('document_metadata') != after.get('document_metadata')
            or not before.get('updated_at') or not after.get('updated_at')):
        return
    with store.transaction() as state:
        receipts = state.setdefault('catalog_project_revisions', {})
        catalog, stamp = source_version(before, receipts)
        receipts[before['id']] = {'tagged': native(after), 'catalog': catalog, 'source_updated_at': stamp}
