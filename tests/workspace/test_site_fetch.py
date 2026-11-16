import ast
import asyncio
import hashlib
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from workspace import site_fetch
from workspace.site_fetch import FetchError, Fetcher, ImageStore, download, public

PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 64
IMAGES = {'jpg': b'\xff\xd8\xff\xe0' + b'\x00' * 64, 'png': PNG, 'gif': b'GIF89a' + b'\x00' * 64,
          'webp': b'RIFF\x00\x00\x00\x00WEBPVP8 ' + b'\x00' * 64, 'avif': b'\x00\x00\x00\x1cftypavif' + b'\x00' * 64}
PUBLIC_V4, PUBLIC_V6 = '93.184.216.34', '2606:2800:220:1:248:1893:25c8:1946'


def resolver(table):
    """host -> addresses, or a list of successive answers (to simulate DNS rebinding)."""
    calls = []

    async def resolve(host):
        calls.append(host)
        answer = table[host]
        if answer and isinstance(answer[0], list):
            return answer.pop(0)
        return answer
    resolve.calls = calls
    return resolve


class Site:
    def __init__(self, routes):
        self.routes, self.requests = routes, []

    def handler(self, request):
        self.requests.append(request)
        route = self.routes[(request.headers['host'], request.url.path)]
        return route(request) if callable(route) else route


class FetchTests(unittest.IsolatedAsyncioTestCase):
    def test_only_global_unicast_addresses_are_public(self):
        blocked = ['10.0.0.1', '172.16.5.4', '192.168.1.1', '127.0.0.1', '0.0.0.0', '169.254.169.254', '100.64.0.1',
                   '100.127.255.254', '224.0.0.1', '255.255.255.255', '198.18.0.1', '192.0.2.1', '240.0.0.1',
                   '::1', '::', 'fe80::1', 'fe80::1%eth0', 'fc00::1', 'fd12:3456::1', 'ff02::1', '::ffff:10.0.0.1',
                   '::ffff:127.0.0.1', '::ffff:169.254.169.254', '64:ff9b::a00:1', '64:ff9b::7f00:1', '64:ff9b:1::a00:1',
                   '2002:a00:1::', '2002:808:808::', '2001:0:4136:e378:8000:63bf:3fff:fdd2', '::127.0.0.1', '2001:db8::1']
        for address in blocked:
            with self.subTest(address=address):
                self.assertFalse(public(address))
        for address in (PUBLIC_V4, '8.8.8.8', PUBLIC_V6, '::ffff:8.8.8.8', '64:ff9b::808:808'):
            with self.subTest(address=address):
                self.assertTrue(public(address))

    async def test_links_are_https_443_without_credentials_and_resolve_only_to_public_addresses(self):
        resolve = resolver({'images.example.test': [PUBLIC_V4], 'localhost': ['127.0.0.1'],
                            'mixed.example.test': [PUBLIC_V4, '10.0.0.7'], 'meta.example.test': ['169.254.169.254'],
                            'cgnat.example.test': ['100.64.1.1'], 'mapped.example.test': ['::ffff:192.168.0.1'],
                            'nat64.example.test': ['64:ff9b::c0a8:1'], 'sixtofour.example.test': ['2002:c0a8:1::'],
                            'empty.example.test': []})
        site = Site({})
        for url in ('http://images.example.test/a.png', 'https://images.example.test:8443/a.png',
                    'https://user:pass@images.example.test/a.png', 'https://@images.example.test/a.png',
                    'https:///a.png', 'ftp://images.example.test/a.png', 'https://images.example.test/a b.png',
                    'https://images.example.test/' + 'a' * 2048, 'https://10.0.0.1/a.png', 'https://[::1]/a.png',
                    'https://[::ffff:10.0.0.1]/a.png', 'https://localhost/a.png', 'https://mixed.example.test/a.png',
                    'https://meta.example.test/latest/meta-data', 'https://cgnat.example.test/a.png',
                    'https://mapped.example.test/a.png', 'https://nat64.example.test/a.png',
                    'https://sixtofour.example.test/a.png', 'https://empty.example.test/a.png', None, ''):
            with self.subTest(url=url):
                with self.assertRaises(FetchError):
                    await download(url, resolver=resolve, transport=httpx.MockTransport(site.handler))

        async def failing(host):
            raise OSError('SENSITIVE resolver detail')
        with self.assertRaises(FetchError) as error:
            await download('https://nowhere.example.test/a.png', resolver=failing,
                           transport=httpx.MockTransport(site.handler))
        self.assertNotIn('SENSITIVE', str(error.exception))
        self.assertEqual(site.requests, [])

    async def test_connection_goes_to_the_vetted_address_with_sni_and_host(self):
        for address, host in ((PUBLIC_V4, PUBLIC_V4), (PUBLIC_V6, PUBLIC_V6), ('::ffff:8.8.8.8', '8.8.8.8')):
            with self.subTest(address=address):
                resolve = resolver({'images.example.test': [address]})
                site = Site({('images.example.test', '/a.png'): httpx.Response(200, content=PNG)})
                data = await download('https://images.example.test/a.png?size=big', resolver=resolve,
                                      transport=httpx.MockTransport(site.handler))
                self.assertEqual(data, PNG)
                request = site.requests[0]
                self.assertEqual((request.url.scheme, request.url.host, request.url.port), ('https', host, None))
                self.assertEqual(request.url.query, b'size=big')
                self.assertEqual(request.headers['host'], 'images.example.test')
                self.assertEqual(request.extensions['sni_hostname'], 'images.example.test')
                self.assertEqual(request.headers['accept-encoding'], 'identity')
                self.assertEqual(resolve.calls, ['images.example.test'])
        # An internationalized name is resolved and sent in punycode.
        resolve = resolver({'xn--58-6kc5ajgimj2ah.xn--p1ai': [PUBLIC_V4]})
        site = Site({('xn--58-6kc5ajgimj2ah.xn--p1ai', '/media/a.png'): httpx.Response(200, content=PNG)})
        await download('https://топклимат58.рф/media/a.png', resolver=resolve, transport=httpx.MockTransport(site.handler))
        self.assertEqual(site.requests[0].extensions['sni_hostname'], 'xn--58-6kc5ajgimj2ah.xn--p1ai')

    async def test_redirects_are_vetted_again_and_limited_to_three(self):
        resolve = resolver({'a.example.test': [PUBLIC_V4], 'b.example.test': ['8.8.8.8'], 'c.example.test': ['8.8.4.4'],
                            'internal.example.test': ['10.0.0.5']})
        hop = lambda location: httpx.Response(302, headers={'Location': location})
        site = Site({('a.example.test', '/1'): hop('https://b.example.test/2'),
                     ('b.example.test', '/2'): hop('/3'),
                     ('b.example.test', '/3'): hop('https://c.example.test/4'),
                     ('c.example.test', '/4'): httpx.Response(200, content=PNG)})
        self.assertEqual(await download('https://a.example.test/1', resolver=resolve,
                                        transport=httpx.MockTransport(site.handler)), PNG)
        self.assertEqual([r.url.host for r in site.requests], [PUBLIC_V4, '8.8.8.8', '8.8.8.8', '8.8.4.4'])
        self.assertEqual(resolve.calls, ['a.example.test', 'b.example.test', 'b.example.test', 'c.example.test'])
        cases = {'four': ('https://a.example.test/0', {('a.example.test', '/0'): hop('https://a.example.test/1')}),
                 'internal': ('https://a.example.test/x', {('a.example.test', '/x'): hop('https://internal.example.test/a.png')}),
                 'plain_http': ('https://a.example.test/y', {('a.example.test', '/y'): hop('http://b.example.test/a.png')}),
                 'metadata': ('https://a.example.test/z', {('a.example.test', '/z'): hop('https://169.254.169.254/')}),
                 'no_location': ('https://a.example.test/n', {('a.example.test', '/n'): httpx.Response(302)})}
        for name, (url, routes) in cases.items():
            with self.subTest(name=name):
                site = Site({**site.routes, **routes})
                with self.assertRaises(FetchError):
                    await download(url, resolver=resolve, transport=httpx.MockTransport(site.handler))
                self.assertFalse({'10.0.0.5', '169.254.169.254'} & {r.url.host for r in site.requests})

    async def test_rebinding_resolver_cannot_redirect_the_connection(self):
        # First answer public, then private: the second hop is checked again and refused.
        resolve = resolver({'rebind.example.test': [[PUBLIC_V4], ['127.0.0.1']]})
        site = Site({('rebind.example.test', '/a'): httpx.Response(302, headers={'Location': '/b'}),
                     ('rebind.example.test', '/b'): httpx.Response(200, content=PNG)})
        with self.assertRaises(FetchError):
            await download('https://rebind.example.test/a', resolver=resolve, transport=httpx.MockTransport(site.handler))
        self.assertEqual([r.url.host for r in site.requests], [PUBLIC_V4])

    async def test_size_encoding_and_magic_bytes_without_decoding(self):
        resolve = resolver({'images.example.test': [PUBLIC_V4]})
        streamed = []

        class Endless(httpx.AsyncByteStream):
            async def __aiter__(self):
                for _ in range(200):
                    streamed.append(1)
                    yield PNG[:8] + b'\x00' * 65528

        class Raw(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield PNG

        responses = {'declared': httpx.Response(200, headers={'Content-Length': str(10 * 1024 * 1024 + 1)}, stream=Endless()),
                     'streamed': httpx.Response(200, stream=Endless()),
                     'gzip': httpx.Response(200, headers={'Content-Encoding': 'gzip'}, stream=Raw()),
                     'svg': httpx.Response(200, content=b'<svg xmlns="http://www.w3.org/2000/svg"/>'),
                     'html': httpx.Response(200, content=b'<html>SENSITIVE</html>'),
                     'missing': httpx.Response(404, content=b'SENSITIVE'), 'empty': httpx.Response(200, content=b'')}
        for name, response in responses.items():
            with self.subTest(name=name):
                streamed.clear()
                site = Site({('images.example.test', '/a'): response})
                with self.assertRaises(FetchError) as error:
                    await download('https://images.example.test/a', resolver=resolve, transport=httpx.MockTransport(site.handler))
                self.assertNotIn('SENSITIVE', str(error.exception))
                if name == 'declared':
                    self.assertEqual(streamed, [])
                if name == 'streamed':
                    self.assertLessEqual(len(streamed), 161)
        for kind, data in IMAGES.items():
            with self.subTest(kind=kind):
                site = Site({('images.example.test', '/a'): httpx.Response(200, content=data)})
                self.assertEqual(await download('https://images.example.test/a', resolver=resolve,
                                                transport=httpx.MockTransport(site.handler)), data)

    async def test_overall_deadline(self):
        resolve = resolver({'slow.example.test': [PUBLIC_V4]})

        class Slow(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield PNG
                await asyncio.sleep(5)
                yield PNG
        site = Site({('slow.example.test', '/a'): httpx.Response(200, stream=Slow())})
        with self.assertRaises(FetchError) as error:
            await download('https://slow.example.test/a', resolver=resolve, transport=httpx.MockTransport(site.handler),
                           deadline=0.2)
        self.assertIn('вовремя', str(error.exception))

    async def test_certificates_are_verified_except_for_the_company_site(self):
        created = []
        real = httpx.AsyncClient
        site = Site({('images.example.test', '/a'): httpx.Response(200, content=PNG),
                     ('xn--58-6kc5ajgimj2ah.xn--p1ai', '/media/a'): httpx.Response(200, content=PNG)})

        def capture(**kwargs):
            created.append(dict(kwargs))
            return real(**{**kwargs, 'transport': httpx.MockTransport(site.handler)})
        resolve = resolver({'images.example.test': [PUBLIC_V4], 'xn--58-6kc5ajgimj2ah.xn--p1ai': ['8.8.8.8']})
        with patch.object(site_fetch.httpx, 'AsyncClient', side_effect=capture):
            await download('https://images.example.test/a', resolver=resolve,
                           insecure=frozenset({'xn--58-6kc5ajgimj2ah.xn--p1ai'}))
            await download('https://xn--58-6kc5ajgimj2ah.xn--p1ai/media/a', resolver=resolve,
                           insecure=frozenset({'xn--58-6kc5ajgimj2ah.xn--p1ai'}))
        self.assertEqual([c['verify'] for c in created], [True, False])
        self.assertTrue(all(c['trust_env'] is False and c['follow_redirects'] is False and c['transport'] is None
                            for c in created))

    async def test_cache_is_private_verified_pruned_and_rate_limited(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'site' / 'cache' / 'images'
        store = ImageStore(root, limit=400)
        first = store.put(PNG)
        sha = first['image_ref']
        self.assertEqual((first['type'], sha), ('png', hashlib.sha256(PNG).hexdigest()))
        self.assertEqual(stat.S_IMODE((root / sha).stat().st_mode), 0o600)
        self.assertEqual(store.get(sha), PNG)
        (root / sha).write_bytes(PNG + b'tampered')
        self.assertIsNone(store.get(sha))
        self.assertFalse(store.has(sha))
        with self.assertRaises(FetchError):
            store.put(b'<svg/>')
        with self.assertRaises(ValueError):
            store.has('../registry.json')
        names = []
        for n in range(4):
            names.append(store.put(PNG + bytes([n]) * 100)['image_ref'])
            os.utime(root / names[-1], (1000 + n, 1000 + n))
        store.prune(keep={names[0]})
        self.assertEqual(sorted(p.name for p in root.iterdir()), sorted([names[0], names[3]]))

        async def chunks(parts):
            for part in parts:
                yield part
        received = await store.receive(chunks([PNG[:5], PNG[5:]]))
        self.assertEqual(received['image_ref'], sha)
        with self.assertRaises(OverflowError):
            await store.receive(chunks([PNG] + [b'\x00' * 1024] * 20), limit=10000)
        with self.assertRaises(FetchError):
            await store.receive(chunks([b'<html>']))
        self.assertEqual(list(store.tmp.iterdir()), [])
        # The cache is under a directory the volume snapshot skips.
        source = Path(site_fetch.__file__).with_name('snapshot.py').read_text()
        excluded = next(ast.literal_eval(node.value) for node in ast.walk(ast.parse(source))
                        if isinstance(node, ast.Assign) and getattr(node.targets[0], 'id', '') == 'excluded')
        self.assertIn('cache', excluded)
        self.assertIn('cache', root.relative_to(root.parents[2]).parts)

        resolve = resolver({'images.example.test': [PUBLIC_V4]})
        site = Site({('images.example.test', '/a'): httpx.Response(200, content=PNG),
                     ('images.example.test', '/b'): httpx.Response(200, content=PNG + b'b')})
        fetcher = Fetcher(ImageStore(root), resolver=resolve, transport=httpx.MockTransport(site.handler))
        with patch.object(site_fetch, 'RATE_LIMIT', 2):
            self.assertEqual(await fetcher.fetch('https://images.example.test/a'), sha)
            self.assertEqual(await fetcher.fetch('https://images.example.test/a'), sha)
            await fetcher.fetch('https://images.example.test/b')
            with self.assertRaises(FetchError):
                await fetcher.fetch('https://images.example.test/c')
        self.assertEqual(len(site.requests), 2)


if __name__ == '__main__':
    unittest.main()
