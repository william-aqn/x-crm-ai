"""Private message originals and thumbnails. Only transport identifiers go into the work queue."""
import asyncio
from io import BytesIO
import secrets
import time

import httpx
from PIL import Image, ImageOps

from workspace import dialog_attachments as files, paseo_access as access, paseo_files
from workspace.messenger import MEDIA_LIMIT
from workspace.messengers import for_lead

PLACEHOLDER = '[Вложение без текста]'
FORMATS = {'JPEG': ('jpg', 'image/jpeg'), 'PNG': ('png', 'image/png'), 'GIF': ('gif', 'image/gif'),
           'WEBP': ('webp', 'image/webp'), 'AVIF': ('avif', 'image/avif')}


def register(s, lead, seq, parts):
    if not parts:
        return
    index = access.registry(s).setdefault('received_media', {}).setdefault(lead['id'], {})
    if str(seq) in index:
        return
    ids = index[str(seq)] = []
    rows = files.table(s)
    for part in parts:
        key = secrets.token_hex(16)
        rows[key] = {'id': key, 'dialog': lead['id'], 'seq': seq, 'kind': part.kind, 'name': part.name,
                     'size': part.size, 'state': 'oversize' if (part.size or 0) > MEDIA_LIMIT else 'fetching'}
        if rows[key]['state'] == 'fetching':
            rows[key]['reference'] = part.reference
        ids.append(key)


def public(s, dialog, seq):
    ids = s.get('paseo', {}).get('received_media', {}).get(dialog, {}).get(str(seq), ())
    rows = (files.table(s)[key] for key in ids)
    return [{k: row[k] for k in ('id', 'kind', 'name', 'size', 'state', 'thumbnail') if k in row} for row in rows]


def thumbnail(data):
    try:
        with Image.open(BytesIO(data), formats=list(FORMATS)) as image:
            if image.width * image.height > 32_000_000:
                return None
            ext, mime = FORMATS[image.format]
            image.thumbnail((560, 420))
            oriented = ImageOps.exif_transpose(image).convert('RGBA')
            rgb = Image.new('RGB', oriented.size, 'white')
            rgb.paste(oriented, mask=oriented.getchannel('A'))
            output = BytesIO()
            rgb.save(output, 'JPEG', quality=82)
            return ext, mime, output.getvalue(), rgb.size
    except Exception:
        # Image plugins have format-specific decoding errors. Preserve the original even when previewing fails.
        return None


def retry(row):
    row['attempts'] = min(9, row.get('attempts', 0) + 1)
    row['retry_at'] = time.time() + min(300, 2 ** row['attempts'])


def permanent(error):
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code in (400, 404, 410)
    return isinstance(error, (ValueError, KeyError, TypeError, IndexError, AttributeError))


def commit(store, key, cfg, info, data=None, jpeg=None):
    with store.transaction() as s:
        row = files.table(s)[key]
        if row['state'] != 'fetching':
            return
        lead = s['leads'][row['dialog']]
        if not info or for_lead(lead).config(s, 'client') != cfg:
            retry(row)
            return
        if data is not None:
            # Serialize local publication with the registry. Concurrent fetches cannot overwrite a confirmed original.
            target = files.path(store, key)
            try:
                paseo_files.stage(target, data)
                if jpeg is not None:
                    paseo_files.stage(target.with_suffix('.jpg'), jpeg)
            except OSError:
                retry(row)
                return
        row.update(info)
        for field in ('reference', 'attempts', 'retry_at'):
            row.pop(field, None)


async def fetch_one(store):
    with store.transaction() as s:
        row = next((r for r in files.table(s).values() if r['state'] == 'fetching' and
                    r.get('retry_at', 0) <= time.time()), None)
        if not row:
            return False
        key = row['id']
        lead = s['leads'][row['dialog']]
        adapter = for_lead(lead)
        cfg = adapter.config(s, 'client')
        if not adapter.writable(lead, cfg):
            retry(row)
            return True
    try:
        async with asyncio.timeout(60), adapter.client(25) as http:
            data = await adapter.read_attachment(http, cfg['token'], lead['chat_id'], row, MEDIA_LIMIT)
        if row['kind'] == 'file' and row['size'] is not None and row['size'] != len(data):
            raise ValueError('media_size_mismatch')
        preview = await asyncio.to_thread(thumbnail, data)
        info = {'state': 'received', 'sha256': paseo_files.digest(data), 'size': len(data)}
        jpeg = None
        if preview:
            ext, mime, jpeg, dimensions = preview
            info.update(kind='image', mime=mime, thumbnail=dimensions, thumbnail_sha=paseo_files.digest(jpeg))
            if row['kind'] == 'image':
                info['name'] = 'photo.' + ext
        else:
            info['kind'] = 'file'
    except (httpx.HTTPError, TimeoutError, OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
        info = {}
        if permanent(error):
            info['state'] = 'oversize' if error.args == ('media_too_large',) else 'unavailable'
        data = jpeg = None
    await asyncio.to_thread(commit, store, key, cfg, info, data, jpeg)
    return True


def start_recovery(s):
    registry = access.registry(s)
    if 'media_history' in registry:
        return
    # Freeze the upper cursor once. New messages register their parts at intake.
    registry['media_history'] = {lid: {'after': 0, 'end': lead.get('message_seq', len(lead['messages']))}
                                 for lid, lead in s['leads'].items()
                                 if lead.get('chat_id') and for_lead(lead).recover_media}


async def recover_one(store):
    from workspace.correspondence import history
    with store.transaction() as s:
        jobs = access.registry(s).get('media_history', {})
        lid = next((k for k, v in jobs.items() if v.get('retry_at', 0) <= time.time()), None)
        if not lid:
            return False
        job, lead = jobs[lid], s['leads'][lid]
        adapter = for_lead(lead)
        cfg = adapter.config(s, 'client')
        if not adapter.writable(lead, cfg):
            retry(job)
            return True
        messages = history(store, lead, job['after'], job['end'], 40)
        row = next((m for m in messages if m['role'] == 'user' and m.get(adapter.code + '_message_id')), None)
        if not row:
            if messages and messages[-1]['seq'] < job['end']:
                job['after'] = messages[-1]['seq']
            else:
                del jobs[lid]
            return True
    try:
        async with asyncio.timeout(30), adapter.client() as http:
            parts = await adapter.recover_media(http, cfg['token'], row[adapter.code + '_message_id'], lead['chat_id'])
    except (httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
        parts = () if permanent(error) else None
    with store.transaction() as s:
        live = access.registry(s)['media_history'].get(lid)
        if live and live['after'] == job['after']:
            if parts is None or adapter.config(s, 'client') != cfg:
                retry(live)
            else:
                register(s, lead, row['seq'], parts)
                live.update(after=row['seq'], retry_at=0, attempts=0)
    return True


async def run(store):
    while True:
        if not await fetch_one(store) and not await recover_one(store):
            await asyncio.sleep(2)
