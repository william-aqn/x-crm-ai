"""HTTPS client of the site agent API (contract: site repository docs/agent-api.md).

Owner decision D9: the channel is always https://, but the certificate is not verified, so the
current hosting certificate and a future own certificate both work, without warnings.
Tokens, URLs and bodies never reach logs or error texts: callers receive fixed codes only.
"""
import hashlib
import json
import logging
import re
from typing import Annotated
from urllib.parse import urlsplit

from panel_i18n import board_text

import httpx
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

API = '/api/agent/v1/'
JSON_LIMIT = 2 * 1024 * 1024
# validate/ repeats product states before and after, and every changed field; lookup/ returns up to 50 states.
STATE_LIMIT = 8 * 1024 * 1024
EXPORT_LIMIT = 16 * 1024 * 1024
BODY_LIMIT = 1024 * 1024
IMAGE_LIMIT = 10 * 1024 * 1024
TIMEOUT = httpx.Timeout(30, connect=10)
LONG_TIMEOUT = httpx.Timeout(60, connect=10)
TOKEN = re.compile(r'[A-Za-z0-9._~+/=-]{16,256}')
ETAG = re.compile(r'(?:W/)?"[!#-~]{1,200}"')
UUID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
# Problem codes of the contract; anything else is replaced by a status-based code.
CODES = {'invalid_token', 'forbidden', 'not_found', 'request_too_large', 'validation_failed', 'idempotency_mismatch',
         'image_missing', 'sha256_mismatch', 'invalid_image', 'version_conflict', 'plan_changed',
         'integrity_conflict', 'writes_disabled', 'retry_later'}
BY_STATUS = {401: 'invalid_token', 403: 'forbidden', 404: 'not_found', 409: 'conflict',
             413: 'request_too_large', 422: 'validation_failed', 503: 'unavailable'}

# httpx logs request URLs at INFO level; the site address and paths must not reach logs.
for _name in ('httpx', 'httpcore'):
    logging.getLogger(_name).setLevel(logging.WARNING)


class SiteError(Exception):
    """A fixed code (and sanitized contract errors[] for owner plans, or {pk, field} of a rejected export),
    never upstream text."""

    def __init__(self, code, status=None, errors=()):
        super().__init__(code)
        self.code, self.status, self.errors = code, status, list(errors)


def normalize_origin(value):
    """https://<punycode host>, no credentials, port, path, query or fragment."""
    if not isinstance(value, str) or len(value) > 300:
        raise ValueError(board_text('site.invalid_url'))
    try:
        parts = urlsplit(value.strip())
        port = parts.port
        host = (parts.hostname or '').encode('idna').decode('ascii')
    except (ValueError, UnicodeError):
        raise ValueError(board_text('site.invalid_url')) from None
    if (parts.scheme != 'https' or parts.username is not None or parts.password is not None or port not in (None, 443)
            or parts.path not in ('', '/') or parts.query or parts.fragment
            or not re.fullmatch(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]', host)):
        raise ValueError(board_text('site.invalid_url'))
    return 'https://' + host


def parse(status, body):
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        raise SiteError('invalid_response', status) from None
    if not isinstance(data, dict):
        raise SiteError('invalid_response', status)
    return data


def problem_errors(values):
    """Bounded copy of contract errors[] for an owner-facing plan; no other fields."""
    result = []
    for value in values[:100] if isinstance(values, list) else []:
        if not isinstance(value, dict):
            continue
        code, allowed = value.get('code'), value.get('allowed')
        result.append({**{k: value[k][:500] if isinstance(value.get(k), str) else None
                          for k in ('path', 'message', 'suggestion')},
                       'code': code if isinstance(code, str) and re.fullmatch(r'[a-z0-9_]{1,64}', code) else 'invalid',
                       'allowed': [v[:200] for v in allowed[:50] if isinstance(v, str)] if isinstance(allowed, list) else None})
    return result


def image_type(data):
    """Extension and media type from magic bytes; the site still validates the image itself."""
    if data[:3] == b'\xff\xd8\xff':
        return 'jpg', 'image/jpeg'
    if data[:8] == b'\x89PNG\r\n\x1a\n':
        return 'png', 'image/png'
    if data[:6] in (b'GIF87a', b'GIF89a'):
        return 'gif', 'image/gif'
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'webp', 'image/webp'
    if data[4:12] in (b'ftypavif', b'ftypavis'):
        return 'avif', 'image/avif'
    raise ValueError('Поддерживаются изображения JPEG, PNG, GIF, WebP и AVIF.')


def problem(status, data):
    code = BY_STATUS.get(status) or ('server_error' if status >= 500 else 'unexpected_status')
    if isinstance(data, dict):
        if data.get('code') in CODES:
            code = data['code']
        return SiteError(code, status, problem_errors(data.get('errors')))
    return SiteError(code, status)


Name = Annotated[str, StringConstraints(max_length=255)]


class Lenient(BaseModel):
    model_config = ConfigDict(extra='ignore', strict=True)


class TokenInfo(Lenient):
    name: Name
    age_days: int = Field(ge=0, le=100000)


class WhoAmI(Lenient):
    user: Name
    groups: list[Name] = Field(max_length=20)
    can_read: bool
    can_write: bool
    writes_enabled: bool
    token: TokenInfo


class SiteClient:
    """One connection pool to the configured origin; every call names its own token."""

    def __init__(self, origin, *, transport=None):
        self.origin = normalize_origin(origin)
        self.client = httpx.AsyncClient(verify=False, trust_env=False, follow_redirects=False, timeout=TIMEOUT,
                                        transport=transport, headers={'Accept': 'application/json',
                                                                      'User-Agent': 'x-crm-ai-workspace'})

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        await self.client.aclose()

    async def request(self, method, path, token=None, *, limit=JSON_LIMIT, ok=(200,), headers=None, **kwargs):
        headers = dict(headers or {})
        if token is not None:
            if not isinstance(token, str) or not TOKEN.fullmatch(token):
                raise SiteError('invalid_token')
            headers['Authorization'] = 'Bearer ' + token
        try:
            async with self.client.stream(method, self.origin + API + path, headers=headers, **kwargs) as response:
                status = response.status_code
                if 300 <= status < 400 and status != 304:
                    raise SiteError('unexpected_redirect', status)
                declared = response.headers.get('content-length', '')
                if declared.isdecimal() and int(declared) > limit:
                    raise SiteError('response_too_large', status)
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > limit:
                        raise SiteError('response_too_large', status)
        except httpx.TimeoutException:
            raise SiteError('timeout') from None
        except httpx.DecodingError:
            raise SiteError('invalid_response') from None
        except httpx.HTTPError:
            raise SiteError('unreachable') from None
        if status not in ok:
            try:
                data = json.loads(body)
            except (ValueError, RecursionError):
                data = None
            raise problem(status, data)
        return status, response.headers, bytes(body)

    async def post_json(self, path, token, payload, *, ok=(200,), headers=None, timeout=TIMEOUT):
        # Pre-encoded bytes are sent unchanged: an apply retry repeats the stored body exactly.
        content = payload if isinstance(payload, bytes) else json.dumps(
            payload, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
        if len(content) > BODY_LIMIT:
            raise SiteError('request_too_large')
        status, _, body = await self.request('POST', path, token, ok=ok, content=content, timeout=timeout,
                                             limit=STATE_LIMIT,
                                             headers={'Content-Type': 'application/json', **(headers or {})})
        return status, parse(status, body)

    async def health(self):
        status, _, body = await self.request('GET', 'health/')
        data = parse(status, body)
        if data.get('ok') is not True or data.get('api') != 'agent/v1':
            raise SiteError('invalid_response', status)
        return {'ok': True, 'api': 'agent/v1'}

    async def whoami(self, token):
        status, _, body = await self.request('GET', 'whoami/', token)
        try:
            return WhoAmI.model_validate(parse(status, body)).model_dump()
        except ValidationError:
            raise SiteError('invalid_response', status) from None

    async def export(self, token, etag=None):
        """(raw JSON bytes, ETag) or (None, etag) when the site answers 304 to If-None-Match."""
        etag = etag if isinstance(etag, str) and ETAG.fullmatch(etag) else None
        status, headers, body = await self.request(
            'GET', 'export/', token, limit=EXPORT_LIMIT, ok=(200, 304) if etag else (200,), timeout=LONG_TIMEOUT,
            headers={'If-None-Match': etag} if etag else None)
        if status == 304:
            return None, etag
        tag = headers.get('etag', '')
        return body, tag if ETAG.fullmatch(tag) else None

    async def lookup(self, token, skus):
        if (not isinstance(skus, list) or not 1 <= len(skus) <= 50
                or not all(isinstance(v, str) and 0 < len(v) <= 200 for v in skus)):
            raise ValueError('Передайте от 1 до 50 артикулов.')
        return (await self.post_json('lookup/', token, {'skus': skus}))[1]

    async def office_products(self, token, publication, query, page, *, group_by=None, category=None):
        params = {'publication': publication, 'q': query, 'page': page}
        if group_by:
            params['group_by'] = group_by
        if category:
            params['category'] = category
        _, _, body = await self.request('GET', 'products/', token, params=params,
                                        limit=1024 * 1024 if group_by else 128 * 1024)
        return body

    async def edit_office_product(self, token, pk, request_id, payload):
        return (await self.post_json(f'products/{pk}/edit/', token, payload,
                                     headers={'Idempotency-Key': request_id}))[1]

    async def validate(self, token, operations):
        """The contract answers 422 with the same body as 200 when operations have errors."""
        status, data = await self.post_json('validate/', token, {'operations': operations}, ok=(200, 422))
        if status == 422 and not isinstance(data.get('valid'), bool):
            raise problem(status, data)
        return data

    async def images(self, token, data, sha256, title=''):
        if (not isinstance(data, bytes) or not 0 < len(data) <= IMAGE_LIMIT or not isinstance(sha256, str)
                or hashlib.sha256(data).hexdigest() != sha256 or not isinstance(title, str)):
            raise ValueError('Нужно изображение до 10 МБ с верным SHA-256.')
        extension, media_type = image_type(data)
        status, _, body = await self.request('POST', 'images/', token, timeout=LONG_TIMEOUT,
                                             files={'file': ('agent.' + extension, data, media_type)},
                                             data={'sha256': sha256, 'title': title[:255]})
        return parse(status, body)

    async def apply(self, token, plan_id, payload):
        if not isinstance(plan_id, str) or not UUID.fullmatch(plan_id):
            raise ValueError('Некорректный идентификатор плана.')
        return (await self.post_json('apply/', token, payload, headers={'Idempotency-Key': plan_id},
                                     timeout=LONG_TIMEOUT))[1]

    async def changeset(self, token, changeset_id):
        if not isinstance(changeset_id, str) or not UUID.fullmatch(changeset_id):
            raise ValueError('Некорректный идентификатор плана.')
        status, _, body = await self.request('GET', 'changesets/' + changeset_id + '/', token, limit=STATE_LIMIT)
        return parse(status, body)

    async def permalink(self, url):
        """Anonymous status of a product permalink of this site; the redirect is not followed or read."""
        if not isinstance(url, str) or not re.fullmatch(re.escape(self.origin) + r'/catalog/item/[1-9][0-9]{0,9}/', url):
            raise ValueError('Ссылка не ведёт на товар этого сайта.')
        try:
            async with self.client.stream('GET', url, headers={'Accept': 'text/html'}) as response:
                return response.status_code
        except httpx.TimeoutException:
            raise SiteError('timeout') from None
        except httpx.HTTPError:
            raise SiteError('unreachable') from None
