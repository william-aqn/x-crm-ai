"""Private bridge for the workstation API and corporate Hindsight originals."""
import asyncio
import hashlib
import hmac
import json
import re
import io
import unicodedata
import zipfile
from datetime import datetime
from pathlib import Path, PureWindowsPath
from urllib.parse import unquote

import httpx
from fastapi import APIRouter, HTTPException, Request
from hindsight_api.engine.storage import bank_storage_prefix
from hindsight_api.models import RequestContext
from starlette.responses import Response

from maintenance_ui import MaintenanceClient
from bank_defaults import with_messenger_rule
from messenger_sources import SOURCE_NAMES
import telegram_guard as guard

PROJECT_ID = re.compile(r'workspace-paseo-([a-f0-9]{24})-([a-f0-9]{64})-(pdf|dwg)-([a-f0-9]{64})')
CHANNEL_PATTERN = '|'.join(map(re.escape, SOURCE_NAMES))
ATTACHMENT_ID = re.compile('workspace-(' + CHANNEL_PATTERN + r')-([a-f0-9]{24})-([a-f0-9]{32})-([a-f0-9]{64})')
MEDIA = {'pdf': 'application/pdf', 'dwg': 'application/octet-stream'}
ATTACHMENT_MEDIA = {'.pdf': 'application/pdf', '.txt': 'text/plain', '.csv': 'text/csv', '.md': 'text/markdown',
                    '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                    '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}
LIMIT = 8 * 1024 * 1024

# The stack uses native PostgreSQL FileStorage. A filename in retain metadata alone
# does not establish that the bytes exist or that the bank owns the storage key.
REGISTERED_ORIGINAL = """
 FROM public.documents d JOIN public.file_storage f ON f.storage_key = d.file_storage_key
 WHERE d.bank_id = $1 AND starts_with(f.storage_key, $2)
   AND d.file_original_name IS NOT NULL AND octet_length(f.data) BETWEEN 1 AND $3
"""


async def attachment_text(memory, data, name, mime):
    suffix = PureWindowsPath(name).suffix.lower()
    if suffix in ('.csv', '.md', '.txt'):
        return data[:160000].decode('utf-8-sig', errors='replace')[:40000]
    if suffix not in ('.pdf', '.docx', '.xlsx'):
        return ''
    try:
        if suffix == '.pdf' and b'%PDF-' not in data[:1024]:
            return ''
        if suffix != '.pdf':
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                entries = archive.infolist()
                if len(entries) > 2000 or sum(i.file_size for i in entries) > 24 * 1024 * 1024:
                    return ''
        result = await memory._parser_registry.convert_with_fallback(
            parsers=['markitdown'], file_data=data, filename=name, content_type=mime)
        return (result.content or '')[:40000]
    except Exception:
        # A scan, encrypted or unsupported document still has a searchable delivery record and original.
        return ''


def paseo_router(memory, key_path=Path('/run/secrets/workspace_key')):
    from chat_files import BANK, FILE_ID, LIMIT as original_limit, original, storage_key
    from client_schema import Checks, EXTRACT, Findings, REVIEW
    router = APIRouter(prefix='/internal/paseo')
    directory_slots = asyncio.Semaphore(2)
    review_slots = asyncio.Semaphore(1)
    rules_installed = False

    async def ensure_messenger_rule(ctx):
        nonlocal rules_installed
        if not rules_installed:
            config = await memory.get_bank_config(BANK, request_context=ctx)
            current = config.config.get('retain_mission', '')
            updated = with_messenger_rule(current)
            if updated != current:
                await memory.update_bank_config(BANK, {'retain_mission': updated}, request_context=ctx)
            rules_installed = True

    def authorize(request):
        expected = 'Bearer ' + key_path.read_text().strip()
        if not hmac.compare_digest(request.headers.get('authorization', ''), expected):
            raise HTTPException(401)

    @router.get('/originals')
    async def originals(request: Request):
        authorize(request)
        pool = await memory._get_pool()
        rows = await pool.fetch("""SELECT d.id, d.file_original_name AS name, octet_length(f.data) AS size,
                                CASE WHEN d.id ~ '^file-[0-9a-f]{64}$' THEN right(d.id, 64)
                                     ELSE encode(sha256(f.data), 'hex') END AS sha256""" + REGISTERED_ORIGINAL,
                                BANK, bank_storage_prefix(BANK, schema='public'), original_limit)
        return [dict(r, name=PureWindowsPath(r['name']).name) for r in rows
                if r['name'] and not any(ord(ch) < 32 for ch in r['name'])]

    @router.post('/original')
    async def read_registered_original(request: Request):
        authorize(request)
        doc_id = (await request.body()).decode('utf-8', errors='replace')
        if not 1 <= len(doc_id) <= 2048:
            raise HTTPException(404)
        pool = await memory._get_pool()
        data = await pool.fetchval('SELECT f.data' + REGISTERED_ORIGINAL + ' AND d.id = $4',
                                   BANK, bank_storage_prefix(BANK, schema='public'), original_limit, doc_id)
        if not data or ((FILE_ID.fullmatch(doc_id) or PROJECT_ID.fullmatch(doc_id) or ATTACHMENT_ID.fullmatch(doc_id))
                        and hashlib.sha256(data).hexdigest() != doc_id.rsplit('-', 1)[1]):
            raise HTTPException(404, 'original_unavailable')
        return Response(data, media_type='application/octet-stream', headers={'Cache-Control': 'no-store'})

    @router.post('/directory/{phase}')
    async def directory(phase: str, request: Request):
        authorize(request)
        if phase not in ('extract', 'review'):
            raise HTTPException(404)
        body = await request.body()
        if len(body) > 240000:
            raise HTTPException(413)
        try:
            payload = json.loads(body)
            if not isinstance(payload, dict) or not isinstance(payload.get('items'), list):
                raise ValueError()
        except (TypeError, ValueError):
            raise HTTPException(400, 'invalid_sources') from None
        schema, policy = (Findings, EXTRACT) if phase == 'extract' else (Checks, REVIEW)
        try:
            async with directory_slots, asyncio.timeout(240):
                result = await memory._llm_config.call(
                    messages=[{'role':'system', 'content':policy},
                              {'role':'user', 'content':json.dumps(payload, ensure_ascii=False)}],
                    response_format=schema, strict_schema=True, skip_validation=True,
                    max_completion_tokens=12000, max_retries=1, scope='xcrm_directory')
            content = result.content.model_dump() if hasattr(result.content, 'model_dump') else result.content
            return schema.model_validate(content).model_dump()
        except Exception:
            raise HTTPException(503, 'directory_analysis_unavailable') from None

    @router.get('/resources')
    async def resources(request: Request):
        authorize(request)
        try:
            reply = await MaintenanceClient().request('GET', '/resources')
            reply.raise_for_status()
            info = reply.json()
            host = {k: info[k] for k in ('measured_at', 'cpu_count', 'cpu_percent', 'memory_total',
                                        'memory_used', 'disk_total', 'disk_free')}
            if 'containers' in info:
                rows = info['containers']
                host['containers'] = None
                if isinstance(rows, list):
                    fields = ('name', 'state', 'cpu_percent', 'memory_used', 'writable_bytes')
                    host['containers'] = [{k: row[k] for k in fields} for row in rows
                                          if isinstance(row, dict) and all(k in row for k in fields)]
            return host
        except (httpx.HTTPError, ValueError, KeyError):
            raise HTTPException(503, 'metrics_unavailable') from None

    @router.put('/files/{doc_id}')
    async def store_file(doc_id: str, request: Request):
        authorize(request)
        match = PROJECT_ID.fullmatch(doc_id)
        if not match:
            raise HTTPException(404)
        order, series, kind, sha = match.groups()
        project = request.headers.get('x-xcrm-project', '')
        if project and not re.fullmatch('[a-f0-9]{32}', project):
            raise HTTPException(400, 'invalid_project')
        project_tag = 'xcrm-object:' + project
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > LIMIT:
                raise HTTPException(413)
            data.extend(chunk)
        valid = (data.startswith(b'%PDF-') and b'%%EOF' in data[-1024:]
                 if kind == 'pdf' else re.match(rb'AC10[0-9]{2}', data))
        if not valid or hashlib.sha256(data).hexdigest() != sha:
            raise HTTPException(422, 'invalid_original')
        ctx = RequestContext()
        filename = f'{order}-{series[:8]}.{kind}'
        key, mime = storage_key(doc_id), MEDIA[kind]
        existing = await memory.get_document(doc_id, BANK, request_context=ctx)
        # Keep a completed native file idempotent. Restore its bytes on a retried PUT.
        await memory._file_storage.store(file_data=bytes(data), key=key, metadata={'content_type': mime})
        if not ((existing or {}).get('document_metadata') or {}).get('filename'):
            await memory.retain_batch_async(BANK, [{
                'document_id': doc_id, 'tags': ['workspace-paseo', 'project-file'] + ([project_tag] if project else []),
                **({'observation_scopes': [[project_tag]]} if project else {}),
                'content': f'Файл {kind.upper()} по заказу XCRM {order}. Оригинал {doc_id}.',
                'metadata': {'filename': filename, 'mime': mime, 'sha256': sha, 'order': order,
                             'series': series, 'bytes': str(len(data)), **({'xcrm_project': project} if project else {})},
            }], request_context=ctx)
        if not await memory.record_document_file(BANK, doc_id, storage_key=key, original_name=filename, content_type=mime):
            raise HTTPException(503, 'original_pending')
        return {'id': doc_id, 'sha256': sha}

    @router.put('/attachments/{doc_id}')
    async def store_attachment(doc_id: str, request: Request):
        authorize(request)
        match = ATTACHMENT_ID.fullmatch(doc_id)
        if not match:
            raise HTTPException(404)
        channel, order, _, sha = match.groups()
        label = SOURCE_NAMES[channel]
        try:
            meta = json.loads(unquote(request.headers.get('x-xcrm-delivery', '')))
            name, seq = meta['name'], meta['seq']
            if (not name or PureWindowsPath(name).name != name or len(name.encode()) > 240
                    or any(unicodedata.category(c) in ('Cc', 'Cf', 'Cs') for c in name)
                    or type(seq) is not int or seq < 1
                    or any(not isinstance(meta[k], str) or len(meta[k]) > 200
                           for k in ('client', 'project', 'at', 'department', 'person'))
                    or meta['project'] and not re.fullmatch('[a-f0-9]{32}', meta['project'])):
                raise ValueError()
            sent_at = guard.timestamp(meta['at'])
        except (TypeError, KeyError, ValueError, AttributeError):
            raise HTTPException(400, 'invalid_delivery') from None
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > LIMIT:
                raise HTTPException(413)
            data.extend(chunk)
        if not data or hashlib.sha256(data).hexdigest() != sha:
            raise HTTPException(422, 'invalid_original')
        ctx, key = RequestContext(), storage_key(doc_id)
        suffix = PureWindowsPath(name).suffix.lower()
        mime = ATTACHMENT_MEDIA.get(suffix, 'application/octet-stream')
        safe_name = f"{channel}-{order}-{seq}" + (suffix if suffix in ATTACHMENT_MEDIA else '.bin')
        existing = await memory.get_document(doc_id, BANK, request_context=ctx)
        if not ((existing or {}).get('document_metadata') or {}).get('filename'):
            tags = guard.scope(order, meta['client'], meta['project'], channel)
            try:
                async with review_slots:
                    await ensure_messenger_rule(ctx)
                    searchable = await attachment_text(memory, bytes(data), safe_name, mime)
                    facts, = await guard.reviewed(memory, [name + '\n' + searchable])
            except Exception:
                raise HTTPException(503, 'memory_review_pending') from None
            content = f"{label} подтвердил отправку файла. Диалог {order}, сообщение {seq}. Дата: {sent_at}."
            if facts:
                content += ' В документе упомянуты: ' + ', '.join(facts) + '.'
            actor = meta['person'] if re.fullmatch('owner|[a-f0-9]{24}', meta['person']) else ''
            department = meta['department'] if meta['department'] in ('integrator','director','sales','accounting','design') else ''
            await memory.retain_batch_async(BANK, [{'document_id': doc_id, 'content': content,
                'tags': tags + [channel + '-delivered'], 'observation_scopes': [[
                    'xcrm-object:' + meta['project'] if meta['project'] else 'xcrm-dialog:' + order]],
                'metadata': {'filename': safe_name, 'mime': mime, 'bytes': str(len(data)), 'sha256': sha,
                             'order': order, 'delivery': 'sent', 'seq': str(seq), 'xcrm_project': meta['project'],
                             'at': sent_at, 'actor_id': actor, 'department': department, 'policy': channel + '-fields-v1'}}],
                request_context=ctx)
        await memory._file_storage.store(file_data=bytes(data), key=key, metadata={'content_type': mime})
        if not await memory.record_document_file(BANK, doc_id, storage_key=key, original_name=safe_name, content_type=mime):
            raise HTTPException(503, 'original_pending')
        return {'id': doc_id, 'sha256': sha}

    @router.post('/correspondence/{dialog}')
    async def retain_correspondence(dialog: str, request: Request):
        authorize(request)
        if not re.fullmatch('[a-f0-9]{24}', dialog):
            raise HTTPException(404)
        body = bytearray()
        async for part in request.stream():
            if len(body) + len(part) > 512 * 1024:
                raise HTTPException(413)
            body.extend(part)
        roles = {'user':'клиент', 'assistant':'Hermes', 'operator':'сотрудник'}
        try:
            data = json.loads(body)
            channel = data.get('channel', 'telegram')
            if not isinstance(channel, str) or channel not in SOURCE_NAMES:
                raise ValueError()
            label = SOURCE_NAMES[channel]
            rows = data['messages']
            if not isinstance(rows, list) or not 1 <= len(rows) <= 24:
                raise ValueError()
            previous = 0
            for row in rows:
                if (type(row['seq']) is not int or not previous < row['seq'] < 2**53 or row['role'] not in roles
                        or not isinstance(row['text'], str) or len(row['text']) > 6400
                        or any(not isinstance(row.get(k, ''), str) or len(row.get(k, '')) > 160
                               for k in ('client', 'project', 'actor_id', 'department'))):
                    raise ValueError()
                previous = row['seq']
                row['at'] = guard.timestamp(row['at']) if row.get('at') else ''
        except (KeyError, ValueError, TypeError, AttributeError):
            raise HTTPException(400, 'invalid_transcript') from None
        ctx = RequestContext()
        pending = []
        for row in rows:
            doc_id = f"workspace-{channel}-dialog-{dialog}-{row['seq']}"
            existing = await memory.get_document(doc_id, BANK, request_context=ctx)
            if ((existing or {}).get('document_metadata') or {}).get('policy') != channel + '-fields-v1':
                pending.append((doc_id, row))
        if pending:
            try:
                async with review_slots:
                    await ensure_messenger_rule(ctx)
                    facts = await guard.reviewed(memory, [r['text'] for _, r in pending])
            except Exception:
                raise HTTPException(503, 'memory_review_pending') from None
            items = []
            for (doc_id, row), selected in zip(pending, facts, strict=True):
                project, actor, department = row.get('project', ''), row.get('actor_id', ''), row.get('department', '')
                tags = guard.scope(dialog, row.get('client', ''), project, channel)
                content = f"Переписка {label}. Диалог {dialog}, сообщение {row['seq']}. Автор: {roles[row['role']]}."
                if selected:
                    content += ' В реплике упомянуты: ' + ', '.join(selected) + '.'
                items.append({'document_id': doc_id, 'content': content, 'tags': tags,
                    'observation_scopes': [[next((t for t in tags if t.startswith('xcrm-object:')), 'xcrm-dialog:' + dialog)]],
                    **({'event_date': datetime.fromisoformat(row['at'])} if row['at'] else {}),
                    'metadata': {'order': dialog, 'seq': str(row['seq']), 'speaker': row['role'], 'at': row['at'],
                        'actor_id': actor if row['role'] == 'operator' and re.fullmatch('owner|[a-f0-9]{24}', actor) else '',
                        'department': department if row['role'] == 'operator' and department in
                            ('integrator', 'director', 'sales', 'accounting', 'design') else '',
                        'xcrm_project': project if re.fullmatch('[a-f0-9]{32}', project) else '',
                        'policy': channel + '-fields-v1'}})
            await memory.retain_batch_async(BANK, items, request_context=ctx)
        return {'through': rows[-1]['seq']}

    @router.get('/files/{doc_id}')
    async def read_file(doc_id: str, request: Request):
        authorize(request)
        if not PROJECT_ID.fullmatch(doc_id):
            raise HTTPException(404)
        try:
            meta, data = await original(memory, doc_id)
        except (KeyError, ValueError):
            raise HTTPException(404, 'original_unavailable') from None
        return Response(data, media_type=meta['mime'], headers={'Cache-Control': 'no-store'})

    return router

