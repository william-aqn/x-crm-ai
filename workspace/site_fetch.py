"""Photo download and cache for owner site plans only (never for customers or the staff assistant).

SSRF rules: https on port 443 only, no credentials in links. Every hop (at most 3 redirects) resolves
DNS and is accepted only if all addresses are public; the connection goes to the vetted address with
SNI and Host of the name, so a rebinding resolver cannot lead into the Docker networks. Third-party
certificates are verified; only the configured company site follows owner decision D9.
Bodies are capped at 10 MB, never decoded (Accept-Encoding: identity) and accepted by magic bytes.
Files are content-addressed in /data/site/cache/images (the cache directory is excluded from backups)
within about 100 MB; files of live plans are never pruned.
"""
import asyncio
import hashlib
import ipaddress
import os
import re
import secrets
import socket
import time
from collections import deque
from urllib.parse import urlsplit

import httpx

from workspace.site_client import IMAGE_LIMIT, image_type

MAX_REDIRECTS = 3
DEADLINE = 20
CACHE_LIMIT = 100 * 1024 * 1024
UPLOAD_LIMIT = 12 * 1024 * 1024
RATE_LIMIT, RATE_WINDOW = 30, 600
URL_TTL = 1800
SHA = re.compile(r'[0-9a-f]{64}')
NAT64 = ipaddress.ip_network('64:ff9b::/96')
HEADERS = {'Accept': 'image/avif,image/webp,image/png,image/jpeg,image/gif', 'Accept-Encoding': 'identity',
           'User-Agent': 'Mozilla/5.0 (compatible; image-fetch/1.0)'}


class FetchError(ValueError):
    """Owner-facing fixed text; never upstream content, addresses or response bodies."""


def public(address):
    """Only globally routable unicast addresses; embedded IPv4 of mapped and NAT64 forms is checked too."""
    ip = ipaddress.ip_address(address)
    if ip.version == 6:
        if ip.ipv4_mapped:
            return public(ip.ipv4_mapped)
        if ip in NAT64:
            return public(ipaddress.IPv4Address(int(ip) & 0xffffffff))
        if ip.sixtofour or ip.teredo:
            return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_private or ip.is_loopback
                                 or ip.is_link_local or ip.is_unspecified)


async def resolve(host):
    infos = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(info[4][0] for info in infos))


async def destination(url, resolver):
    """(host name for SNI/Host, vetted address to connect to)."""
    try:
        parts = urlsplit(url)
        port = parts.port
        host = parts.hostname or ''
    except ValueError:
        raise FetchError('Некорректная ссылка на фото.') from None
    if (parts.scheme != 'https' or port not in (None, 443) or parts.username is not None
            or parts.password is not None or not host):
        raise FetchError('Фото скачиваются только по ссылкам https:// на стандартном порту, без логина в ссылке.')
    try:
        addresses = [str(ipaddress.ip_address(host))]
    except ValueError:
        try:
            host = host.encode('idna').decode('ascii')
            addresses = await resolver(host)
        except (OSError, UnicodeError):
            raise FetchError('Сервер из ссылки на фото не найден.') from None
    try:
        allowed = bool(addresses) and all(public(a) for a in addresses)
    except ValueError:
        allowed = False
    if not allowed:
        raise FetchError('Ссылка на фото ведёт во внутреннюю или служебную сеть.')
    ip = ipaddress.ip_address(addresses[0])
    return host, str(getattr(ip, 'ipv4_mapped', None) or ip)


async def download(url, *, resolver=resolve, transport=None, insecure=frozenset(), deadline=DEADLINE):
    """Image bytes from a public https URL. insecure: hosts of the company site only (D9)."""
    if not isinstance(url, str) or not 0 < len(url) <= 2048 or not re.fullmatch(r'[^\s\x00-\x1f\x7f]+', url):
        raise FetchError('Нужна полная https-ссылка на фото без пробелов.')
    try:
        async with asyncio.timeout(deadline):
            for hop in range(MAX_REDIRECTS + 1):
                host, ip = await destination(url, resolver)
                # A new client per hop: a pooled connection is never reused for another name.
                async with httpx.AsyncClient(verify=host not in insecure, trust_env=False, follow_redirects=False,
                                             timeout=httpx.Timeout(10), transport=transport) as client:
                    request = client.build_request('GET', httpx.URL(url).copy_with(host=ip),
                                                   headers={**HEADERS, 'Host': host}, extensions={'sni_hostname': host})
                    response = await client.send(request, stream=True)
                    try:
                        if response.status_code in (301, 302, 303, 307, 308):
                            location = response.headers.get('location', '')
                            if not location or hop == MAX_REDIRECTS:
                                raise FetchError('Слишком много перенаправлений по ссылке на фото.')
                            url = str(httpx.URL(url).join(location))
                            continue
                        if response.status_code != 200:
                            raise FetchError(f'Сервер с фото ответил кодом {response.status_code}.')
                        if response.headers.get('content-encoding', 'identity').strip().lower() not in ('', 'identity'):
                            raise FetchError('Сервер прислал сжатый ответ вместо файла изображения.')
                        length = response.headers.get('content-length', '')
                        if length.isdecimal() and int(length) > IMAGE_LIMIT:
                            raise FetchError('Фото больше 10 МБ.')
                        data = bytearray()
                        # Identity only (checked above), so these are the raw bytes; nothing is decompressed.
                        async for chunk in response.aiter_bytes():
                            data.extend(chunk)
                            if len(data) > IMAGE_LIMIT:
                                raise FetchError('Фото больше 10 МБ.')
                    finally:
                        await response.aclose()
                    try:
                        image_type(bytes(data))
                    except ValueError:
                        raise FetchError('По ссылке не изображение JPEG, PNG, GIF, WebP или AVIF. Нужна прямая ссылка '
                                         'на файл фото, а не на страницу товара.') from None
                    return bytes(data)
    except TimeoutError:
        raise FetchError('Сервер с фото не ответил вовремя.') from None
    except httpx.HTTPError:
        raise FetchError('Не удалось скачать фото: сервер недоступен или его сертификат не прошёл проверку.') from None
    raise FetchError('Слишком много перенаправлений по ссылке на фото.')


class ImageStore:
    """Content-addressed files named by SHA-256; every read is hashed again."""

    def __init__(self, root, limit=CACHE_LIMIT):
        self.root, self.limit = root, limit
        self.tmp = root.parent / 'tmp'

    def ready(self):
        for path in (self.root, self.tmp):
            path.mkdir(mode=0o700, parents=True, exist_ok=True)

    def path(self, sha):
        if not isinstance(sha, str) or not SHA.fullmatch(sha):
            raise ValueError('Некорректный image_ref.')
        return self.root / sha

    def has(self, sha):
        return self.path(sha).is_file()

    def get(self, sha):
        path = self.path(sha)
        try:
            data = path.read_bytes()
        except OSError:
            return None
        if hashlib.sha256(data).hexdigest() != sha:
            path.unlink(missing_ok=True)
            return None
        return data

    def touch(self, shas):
        for sha in shas:
            try:
                os.utime(self.path(sha))
            except OSError:
                pass

    def put(self, data):
        if not isinstance(data, bytes) or not 0 < len(data) <= IMAGE_LIMIT:
            raise FetchError('Нужно фото до 10 МБ.')
        try:
            extension = image_type(data)[0]
        except ValueError:
            raise FetchError('Нужно изображение JPEG, PNG, GIF, WebP или AVIF.') from None
        self.ready()
        sha = hashlib.sha256(data).hexdigest()
        if not self.has(sha):
            tmp = self.tmp / secrets.token_hex(8)
            with tmp.open('xb') as f:
                os.chmod(tmp, 0o600)
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            tmp.replace(self.path(sha))
        self.touch([sha])
        return {'image_ref': sha, 'bytes': len(data), 'type': extension}

    async def receive(self, chunks, limit=UPLOAD_LIMIT):
        """Stream an uploaded body to disk with a cap; nothing is kept on failure."""
        self.ready()
        tmp = self.tmp / secrets.token_hex(8)
        digest, size, head = hashlib.sha256(), 0, b''
        try:
            with tmp.open('xb') as f:
                os.chmod(tmp, 0o600)
                async for chunk in chunks:
                    size += len(chunk)
                    if size > limit:
                        raise OverflowError
                    if len(head) < 16:
                        head += chunk[:16 - len(head)]
                    digest.update(chunk)
                    f.write(chunk)
                f.flush()
                os.fsync(f.fileno())
            if not 0 < size <= IMAGE_LIMIT:
                raise FetchError('Нужно фото до 10 МБ.')
            try:
                extension = image_type(head)[0]
            except ValueError:
                raise FetchError('Нужно изображение JPEG, PNG, GIF, WebP или AVIF.') from None
            sha = digest.hexdigest()
            tmp.replace(self.path(sha))
        finally:
            tmp.unlink(missing_ok=True)
        self.touch([sha])
        return {'image_ref': sha, 'bytes': size, 'type': extension}

    def prune(self, keep=()):
        """Oldest first until the cache fits; files of live plans are kept even above the limit."""
        try:
            files = sorted((p.stat().st_mtime, p.stat().st_size, p) for p in self.root.iterdir()
                           if p.is_file() and SHA.fullmatch(p.name))
        except OSError:
            return
        total = sum(size for _, size, _ in files)
        for _, size, path in files:
            if total <= self.limit:
                break
            if path.name not in keep:
                path.unlink(missing_ok=True)
                total -= size


class Fetcher:
    """Downloads into the store with a simple process-wide rate limit and a short URL memory."""

    def __init__(self, store, *, resolver=resolve, transport=None):
        self.store, self.resolver, self.transport = store, resolver, transport
        self.recent, self.urls = deque(), {}
        self.parallel = asyncio.Semaphore(4)

    async def fetch(self, url, insecure=frozenset()):
        known = self.urls.get(url)
        if known and time.monotonic() - known[1] < URL_TTL and self.store.has(known[0]):
            self.store.touch([known[0]])
            return known[0]
        current = time.monotonic()
        while self.recent and current - self.recent[0] > RATE_WINDOW:
            self.recent.popleft()
        if len(self.recent) >= RATE_LIMIT:
            raise FetchError('Слишком много загрузок фото подряд. Повторите через несколько минут.')
        self.recent.append(current)
        async with self.parallel:
            data = await download(url, resolver=self.resolver, transport=self.transport, insecure=insecure)
        sha = self.store.put(data)['image_ref']
        self.urls[url] = (sha, time.monotonic())
        while len(self.urls) > 500:
            self.urls.pop(next(iter(self.urls)))
        return sha
