"""Private bridge for the workstation API and corporate Hindsight originals."""
import hashlib
import hmac
import re
from pathlib import Path

import httpx
from fastapi import APIRouter, HTTPException, Request
from hindsight_api.models import RequestContext
from starlette.responses import Response

from maintenance_ui import MaintenanceClient

PROJECT_ID = re.compile(r'workspace-paseo-([a-f0-9]{24})-([a-f0-9]{64})-(pdf|dwg)-([a-f0-9]{64})')
MEDIA = {'pdf': 'application/pdf', 'dwg': 'application/octet-stream'}
LIMIT = 8 * 1024 * 1024


def paseo_router(memory, key_path=Path('/run/secrets/workspace_key')):
    from chat_files import BANK, original, storage_key
    router = APIRouter(prefix='/internal/paseo')

    def authorize(request):
        expected = 'Bearer ' + key_path.read_text().strip()
        if not hmac.compare_digest(request.headers.get('authorization', ''), expected):
            raise HTTPException(401)

    @router.get('/resources')
    async def resources(request: Request):
        authorize(request)
        try:
            reply = await MaintenanceClient().request('GET', '/resources')
            reply.raise_for_status()
            info = reply.json()
            return {k: info[k] for k in ('measured_at', 'cpu_count', 'cpu_percent', 'memory_total',
                                          'memory_used', 'disk_total', 'disk_free')}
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

