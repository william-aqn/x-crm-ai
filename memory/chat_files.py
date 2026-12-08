"""File tools on Hindsight's own MCP server. All durable content belongs to the bank."""

import base64
import hashlib
import hmac
import os
import re
import time
from pathlib import Path, PureWindowsPath
from urllib.parse import quote, urlsplit

import httpx
from fastapi import APIRouter, HTTPException
from fastmcp.tools.tool import ToolResult
from hindsight_api.api.mcp import get_current_bank_id
from hindsight_api.engine.storage import bank_storage_prefix
from hindsight_api.extensions.http import HttpExtension
from hindsight_api.extensions.mcp import MCPExtension
from hindsight_api.models import RequestContext
from mcp.types import BlobResourceContents, EmbeddedResource, ResourceLink, TextContent, ToolAnnotations
from pydantic import BaseModel
from starlette.responses import Response

from auth import auth_routes
from bank_admin import BANK, BankAdmin
from plan_ui import portal
from paseo_service import ATTACHMENT_ID, ATTACHMENT_MEDIA, PROJECT_ID, paseo_router

LIMIT = 64 * 1024 * 1024
INLINE_LIMIT = 256 * 1024
TICKET_LIFETIME = 600
MIMES = {".pdf": "application/pdf", ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
         ".txt": "text/plain", ".md": "text/markdown"}
FILE_ID = re.compile(r"file-([0-9a-f]{64})")
ORIGIN = os.environ["PUBLIC_ORIGIN"].rstrip("/")
DOWNLOAD_ORIGIN = "https://" + os.environ["MCP_PUBLIC_DOMAIN"] if os.getenv("MCP_PUBLIC_DOMAIN") else ORIGIN


class ChatFile(BaseModel):
    download_url: str
    file_id: str
    file_name: str = ""
    mime_type: str = ""


def check_bank():
    if get_current_bank_id() != BANK:
        raise ValueError("Выберите корпоративный банк памяти.")


def allowed_source(url):
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if parsed.scheme != "https" or parsed.username is not None or parsed.password is not None or parsed.port not in (None, 443):
        return False
    return (host == "files.oaiusercontent.com" or host.endswith(".oaiusercontent.com")
            or host in {"cdn.openai.com", "files.openai.com", "chatgpt.com"}
            or (host.startswith("oai") and host.endswith(".blob.core.windows.net"))
            or (parsed.netloc in {urlsplit(ORIGIN).netloc, urlsplit(DOWNLOAD_ORIGIN).netloc} and parsed.path.startswith("/files/")))


async def read_chat_file(file, limit=None):
    url = file.download_url
    limit = LIMIT if limit is None else limit
    too_large = f"Предел файла — {max(1, limit // (1024 * 1024))} МиБ."
    async with httpx.AsyncClient(timeout=35, trust_env=False) as client:
        for _ in range(4):
            if not allowed_source(url):
                raise ValueError("Нужна HTTPS-ссылка файла, прикреплённого в ChatGPT.")
            try:
                async with client.stream("GET", url) as response:
                    if response.is_redirect and response.headers.get("location"):
                        url = str(response.url.join(response.headers["location"]))
                        continue
                    if response.status_code != 200:
                        raise ValueError("Ссылка на вложение недоступна. Прикрепите файл в чат ещё раз.")
                    length = response.headers.get("content-length", "")
                    if length.isdecimal() and int(length) > limit:
                        raise ValueError(too_large)
                    data = bytearray()
                    async for chunk in response.aiter_bytes(65536):
                        if len(data) + len(chunk) > limit:
                            raise ValueError(too_large)
                        data.extend(chunk)
                    if not data:
                        raise ValueError("Файл пуст.")
                    return bytes(data)
            except httpx.HTTPError:
                raise ValueError("Не удалось получить вложение. Прикрепите его ещё раз.") from None
    raise ValueError("Слишком много перенаправлений при чтении вложения.")


def storage_key(doc_id):
    if not (FILE_ID.fullmatch(doc_id) or PROJECT_ID.fullmatch(doc_id) or ATTACHMENT_ID.fullmatch(doc_id)):
        raise ValueError("Нужен идентификатор file-… из save_file или recall.")
    return f"{bank_storage_prefix(BANK)}originals/{doc_id}"


def signature(doc_id, expires):
    key = Path("/run/secrets/pdf_ticket_key").read_bytes().strip()
    return hmac.digest(key, f"{BANK}/{doc_id}/{expires}".encode(), "sha256").hex()


def ticket(doc_id):
    expires = int(time.time()) + TICKET_LIFETIME
    return f"{DOWNLOAD_ORIGIN}/files/{doc_id}/{expires}/{signature(doc_id, expires)}"


async def save_original(memory, data, filename, title):
    if not data or len(data) > LIMIT:
        raise ValueError("Нужен непустой файл размером до 64 МиБ.")
    filename = PureWindowsPath(filename).name
    suffix = Path(filename).suffix.lower()
    if (suffix not in MIMES or len(filename.encode()) > 240 or any(ord(c) < 32 for c in filename)
            or not title.strip() or len(title) > 240):
        raise ValueError("Нужны название до 240 символов и файл PDF, DOCX, TXT или Markdown.")
    if suffix == ".pdf" and b"%PDF-" not in data[:1024]:
        raise ValueError("Файл не является PDF.")
    doc_id = "file-" + hashlib.sha256(data).hexdigest()
    key, mime = storage_key(doc_id), MIMES[suffix]
    ctx = RequestContext()
    existing = await memory.get_document(doc_id, BANK, request_context=ctx)
    if not existing or not (existing.get("document_metadata") or {}).get("filename"):
        if suffix in (".txt", ".md"):
            body = data.decode("utf-8-sig")
        else:
            try:
                parsed = await memory._parser_registry.convert_with_fallback(
                    parsers=["markitdown"], file_data=data, filename=filename, content_type=mime)
                body = parsed.content or ""
            except Exception:
                raise ValueError("Не удалось прочитать файл. Для защищённого PDF снимите пароль.") from None
        # Native FileStorage and record_document_file are the same backend and reference
        # Hindsight's files/retain worker uses. A retry writes the same content-addressed key.
        await memory._file_storage.store(file_data=data, key=key, metadata={"content_type": mime})
        await memory.retain_batch_async(BANK, [{"document_id": doc_id,
            "content": f"{title}\n{filename}\n\n{body}", "tags": ["corporate-file"],
            "metadata": {"filename": filename, "title": title, "mime": mime, "bytes": str(len(data))}}],
            request_context=ctx)
    else:
        meta = existing["document_metadata"]
        filename, mime = meta["filename"], meta["mime"]
    if not await memory.record_document_file(BANK, doc_id, storage_key=key, original_name=filename, content_type=mime):
        raise ValueError("Не удалось связать документ и оригинал. Повторите сохранение.")
    return {"id": doc_id, "filename": filename, "bytes": len(data), "sha256": doc_id[5:]}


async def original(memory, doc_id):
    key = storage_key(doc_id)
    ctx = RequestContext()
    doc = await memory.get_document(doc_id, BANK, request_context=ctx)
    meta = (doc or {}).get("document_metadata") or {}
    allowed_mimes = set(MIMES.values())
    if PROJECT_ID.fullmatch(doc_id):
        allowed_mimes.add("application/octet-stream")
    if ATTACHMENT_ID.fullmatch(doc_id):
        allowed_mimes.update([*ATTACHMENT_MEDIA.values(), "application/octet-stream"])
    if not meta.get("filename") or meta.get("mime") not in allowed_mimes:
        raise KeyError("Исходный файл не найден.")
    source = await memory.retrieve_bank_file_stream(BANK, key, ctx)
    if not source or (source.size is not None and source.size > LIMIT):
        raise KeyError("Исходный файл недоступен.")
    data = bytearray()
    async for chunk in source.stream:
        data.extend(chunk)
        if len(data) > LIMIT:
            raise ValueError("Превышен размер файла.")
    if hashlib.sha256(data).hexdigest() != doc_id.rsplit("-", 1)[-1]:
        raise ValueError("Нарушена целостность исходного файла.")
    return meta, bytes(data)


class ChatFiles(MCPExtension):
    def register_tools(self, mcp, memory):
        from business_tools import register_business_tools
        # Site write tools exist only on this owner (ChatGPT OAuth) surface, never in the Hermes stdio server.
        from site_owner_tools import register_site_owner_tools
        from invitation_tools import register_invitation_tools
        register_business_tools(mcp)
        register_site_owner_tools(mcp)
        register_invitation_tools(mcp)
        @mcp.tool(meta={"openai/fileParams": ["file"]},
                  annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True))
        async def save_file(file: ChatFile, title: str) -> dict:
            """Сохранить прикреплённый PDF, DOCX, TXT или Markdown до 64 МиБ в Hindsight. Передай настоящее вложение ChatGPT."""
            check_bank()
            data = await read_chat_file(file)
            name = file.file_name or ("document" + next((s for s, m in MIMES.items() if m == file.mime_type), ""))
            if not Path(name).suffix and b"%PDF-" in data[:1024]:
                name += ".pdf"
            return await save_original(memory, data, name, title)

        @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
        async def get_file(id: str, inline: bool = False) -> ToolResult:
            """Получить исходный файл для заполнения или редактирования. Возьми file-ID из recall или list_documents.
            Используй PDF по возвращённой ссылке или вложенному ресурсу, чтобы создать заполненную копию. При необходимости запроси все байты с inline=true."""
            check_bank()
            meta, data = await original(memory, id)
            url = ticket(id)
            blocks = [TextContent(type="text", text=f"{meta['filename']} · {len(data)} байт. "
                      f"Скачать оригинал для заполнения (10 минут): {url}"),
                      ResourceLink(type="resource_link", uri=url, name=meta["filename"], mimeType=meta["mime"], size=len(data))]
            if inline or (not ATTACHMENT_ID.fullmatch(id) and len(data) <= INLINE_LIMIT):
                blocks.append(EmbeddedResource(type="resource", resource=BlobResourceContents(
                    uri=url, mimeType=meta["mime"], blob=base64.b64encode(data).decode())))
            return ToolResult(content=blocks)


class FileDownloads(HttpExtension):
    def get_router(self, memory):
        router = APIRouter()
        router.include_router(auth_routes(ORIGIN, Path("/etc/x-crm-ai-mcp/issuer.pub")))
        router.include_router(portal(ORIGIN, BankAdmin(memory)))
        from catalog_llm import catalog_router
        router.include_router(catalog_router(memory))
        router.include_router(paseo_router(memory))

        @router.api_route("/files/{doc_id}/{expires}/{mac}", methods=["GET", "HEAD"])
        async def download(doc_id: str, expires: int, mac: str):
            now = int(time.time())
            if (not (FILE_ID.fullmatch(doc_id) or PROJECT_ID.fullmatch(doc_id) or ATTACHMENT_ID.fullmatch(doc_id)) or not re.fullmatch("[a-f0-9]{64}", mac)
                    or not now < expires <= now + TICKET_LIFETIME
                    or not hmac.compare_digest(signature(doc_id, expires), mac)):
                raise HTTPException(404)
            try:
                meta, data = await original(memory, doc_id)
            except (KeyError, ValueError):
                raise HTTPException(404) from None
            return Response(data, media_type=meta["mime"], headers={"Cache-Control": "private, no-store",
                "Content-Disposition": "attachment; filename*=UTF-8''" + quote(meta["filename"], safe=""),
                "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"})
        return router
