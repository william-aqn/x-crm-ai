"""Private, fixed-purpose extraction using the running Hindsight model, with no retrieval or tools."""
import asyncio
import hmac
import json
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from catalog_schema import Extraction, Review, EXTRACT_POLICY, REVIEW_POLICY


def catalog_router(memory, key_path=Path('/run/secrets/workspace_key')):
    router = APIRouter()
    slots = asyncio.Semaphore(2)

    @router.post('/internal/catalog/{phase}')
    async def process(phase: str, request: Request):
        if not hmac.compare_digest(request.headers.get('authorization', ''), 'Bearer ' + key_path.read_text().strip()):
            raise HTTPException(401)
        if phase not in ('extract', 'review'):
            raise HTTPException(404)
        body = await request.body()
        if len(body) > 180000:
            raise HTTPException(413)
        try:
            payload = json.loads(body)
            if not isinstance(payload, dict):
                raise ValueError()
        except (ValueError, TypeError):
            raise HTTPException(400, 'Invalid extraction request.') from None
        if memory._llm_config.provider == 'none':
            raise HTTPException(503, 'Connect the Hindsight model.')
        schema, policy = (Extraction, EXTRACT_POLICY) if phase == 'extract' else (Review, REVIEW_POLICY)
        try:
            async with slots, asyncio.timeout(240):
                result = await memory._llm_config.call(
                    messages=[{'role': 'system', 'content': policy},
                              {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)}],
                    response_format=schema, strict_schema=True, skip_validation=True,
                    max_completion_tokens=16000, max_retries=1, scope='customer_catalog')
            # Validate here, outside provider logging: validation errors can contain source text.
            content = result.content.model_dump() if hasattr(result.content, 'model_dump') else result.content
            return schema.model_validate(content).model_dump()
        except Exception:
            raise HTTPException(503, 'Document processing unavailable; retry later.') from None

    return router
