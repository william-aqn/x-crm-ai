import hashlib
import json
import logging
import unittest
import warnings
from unittest.mock import patch

import httpx

from workspace import site_client
from workspace.site_client import EXPORT_LIMIT, STATE_LIMIT, SiteClient, SiteError, normalize_origin

ORIGIN = 'https://xn--58-6kc5ajgimj2ah.xn--p1ai'
TOKEN = 'wagtail_' + 'Rk2' * 14
PLAN = '0b0e7a52-5d0f-4c71-9d1e-1f2a3b4c5d6e'


def problem(status, code, **extra):
    return httpx.Response(status, headers={'Content-Type': 'application/problem+json'},
                          json={'type': 'about:blank', 'title': 'Ошибка', 'status': status, 'code': code, **extra})


class SiteClientTests(unittest.IsolatedAsyncioTestCase):
    def client(self, handler):
        return SiteClient(ORIGIN, transport=httpx.MockTransport(handler))

    def test_origin_is_https_punycode_host_only(self):
        self.assertEqual(normalize_origin(ORIGIN), ORIGIN)
        self.assertEqual(normalize_origin(' https://Топклимат58.РФ/ '), ORIGIN)
        self.assertEqual(normalize_origin('https://shop.example.test:443'), 'https://shop.example.test')
        for value in ('http://' + ORIGIN[8:], 'https://user:pass@example.test', 'https://example.test:8443',
                      'https://example.test/catalog/', 'https://example.test/?a=1', 'https://example.test/#x',
                      'https://127.0.0.1', 'https://localhost', 'ftp://example.test', '', None, 'https://' + 'a' * 300):
            with self.assertRaises(ValueError):
                normalize_origin(value)

    async def test_no_certificate_check_proxy_env_or_redirects_and_no_warnings(self):
        created = []
        real = httpx.AsyncClient

        def capture(**kwargs):
            created.append(kwargs)
            return real(**kwargs)

        with warnings.catch_warnings(record=True) as caught, patch.object(site_client.httpx, 'AsyncClient', side_effect=capture):
            warnings.simplefilter('always')
            async with SiteClient(ORIGIN) as site:
                pool = site.client._transport._pool
        self.assertEqual(caught, [])
        self.assertIs(created[0]['verify'], False)
        self.assertIs(created[0]['trust_env'], False)
        self.assertIs(created[0]['follow_redirects'], False)
        self.assertEqual(created[0]['timeout'].connect, 10)
        self.assertEqual(pool._ssl_context.verify_mode.name, 'CERT_NONE')
        self.assertFalse(pool._ssl_context.check_hostname)

    async def test_health_whoami_and_redirects(self):
        def handler(request):
            self.assertEqual(request.url.scheme, 'https')
            if request.url.path == '/api/agent/v1/health/':
                self.assertNotIn('authorization', request.headers)
                return httpx.Response(200, json={'ok': True, 'api': 'agent/v1'})
            if request.url.path == '/api/agent/v1/whoami/':
                self.assertEqual(request.headers['authorization'], 'Bearer ' + TOKEN)
                return httpx.Response(200, json={'user': 'x-crm-ai-reader', 'groups': ['agent-api-read'], 'can_read': True,
                                                 'can_write': False, 'writes_enabled': True,
                                                 'token': {'name': 'x-crm-ai reader', 'prefix': 'wagtail_ab', 'age_days': 3}})
            return httpx.Response(302, headers={'Location': 'https://elsewhere.test/'})
        async with self.client(handler) as site:
            self.assertEqual(await site.health(), {'ok': True, 'api': 'agent/v1'})
            who = await site.whoami(TOKEN)
            self.assertEqual((who['user'], who['can_write'], who['token']['age_days']), ('x-crm-ai-reader', False, 3))
            self.assertNotIn('prefix', who['token'])
            with self.assertRaises(SiteError) as error:
                await site.export(TOKEN)
            self.assertEqual(error.exception.code, 'unexpected_redirect')
            with self.assertRaises(SiteError) as error:
                await site.whoami('short')
            self.assertEqual(error.exception.code, 'invalid_token')

    async def test_fixed_problem_codes_without_upstream_text(self):
        responses = [problem(401, 'invalid_token', detail='SENSITIVE_UPSTREAM'), problem(503, 'writes_disabled'),
                     problem(409, 'version_conflict', errors=[{'path': 'operations[0]', 'code': 'version_conflict',
                                                               'message': 'Товар изменился', 'allowed': ['a'] * 80}]),
                     problem(422, 'something_new'), httpx.Response(500, text='SENSITIVE_UPSTREAM Traceback'),
                     httpx.Response(404, text='<html>SENSITIVE_UPSTREAM</html>'), httpx.Response(200, text='not json'),
                     httpx.Response(200, json=['list']), httpx.Response(200, json={'user': 'x', 'unexpected': True})]
        expected = ['invalid_token', 'writes_disabled', 'version_conflict', 'validation_failed', 'server_error',
                    'not_found', 'invalid_response', 'invalid_response', 'invalid_response']
        async with self.client(lambda request: responses.pop(0)) as site:
            for code in expected:
                with self.assertRaises(SiteError) as error:
                    await site.whoami(TOKEN)
                self.assertEqual(error.exception.code, code)
                self.assertEqual(str(error.exception), code)
                self.assertNotIn('SENSITIVE_UPSTREAM', repr(error.exception.args) + str(error.exception.errors))
                if code == 'version_conflict':
                    self.assertEqual(error.exception.errors[0]['code'], 'version_conflict')
                    self.assertEqual(len(error.exception.errors[0]['allowed']), 50)

    async def test_export_etag_304_and_size_limit(self):
        body = json.dumps({'api': 'agent/v1'}).encode()
        tag = '"' + hashlib.sha256(body).hexdigest() + '"'
        seen = []

        def handler(request):
            seen.append(request.headers.get('if-none-match'))
            if request.headers.get('if-none-match') == tag:
                return httpx.Response(304, headers={'ETag': tag})
            return httpx.Response(200, content=body, headers={'ETag': tag})
        async with self.client(handler) as site:
            self.assertEqual(await site.export(TOKEN), (body, tag))
            self.assertEqual(await site.export(TOKEN, tag), (None, tag))
            # A malformed stored tag is never sent.
            self.assertEqual(await site.export(TOKEN, 'bad\ntag'), (body, tag))
        self.assertEqual(seen, [None, tag, None])

        class Endless(httpx.AsyncByteStream):
            async def __aiter__(self):
                for _ in range(EXPORT_LIMIT // 65536 + 2):
                    yield b' ' * 65536
        for headers in ({'Content-Length': str(EXPORT_LIMIT + 1)}, {}):
            async with self.client(lambda request: httpx.Response(200, headers=headers, stream=Endless())) as site:
                with self.assertRaises(SiteError) as error:
                    await site.export(TOKEN)
                self.assertEqual(error.exception.code, 'response_too_large')

    async def test_product_state_responses_allow_long_descriptions(self):
        # 15 products with ~20 000-character descriptions repeated before/after in validate/ exceed 2 MB.
        states = json.dumps({'valid': True, 'items': [{'after': {'description': 'Описание ' * 200000}}]},
                            ensure_ascii=False).encode()
        oversized = b'{"valid": true, "pad": "' + b'x' * STATE_LIMIT + b'"}'
        bodies = []

        def handler(request):
            return httpx.Response(200, content=bodies.pop(0))
        self.assertGreater(len(states), 3 * 1024 * 1024)
        async with self.client(handler) as site:
            bodies += [states] * 3
            self.assertTrue((await site.validate(TOKEN, [{'op': 'ensure_brand', 'name': 'AUX'}]))['valid'])
            self.assertTrue((await site.lookup(TOKEN, ['ACH-2501 PF']))['valid'])
            self.assertTrue((await site.changeset(TOKEN, PLAN))['valid'])
            bodies.append(states)
            with self.assertRaises(SiteError) as error:
                await site.whoami(TOKEN)  # Other answers keep the 2 MB limit.
            self.assertEqual(error.exception.code, 'response_too_large')
            bodies.append(oversized)
            with self.assertRaises(SiteError) as error:
                await site.validate(TOKEN, [{'op': 'ensure_brand', 'name': 'AUX'}])
            self.assertEqual(error.exception.code, 'response_too_large')

    async def test_transport_failures_are_fixed_codes_and_never_logged(self):
        def failing(error):
            def handler(request):
                raise error('SENSITIVE ' + str(request.url) + ' ' + request.headers['authorization'], request=request)
            return handler
        with self.assertLogs(level='DEBUG') as logs:
            for error, code in ((httpx.ConnectError, 'unreachable'), (httpx.ReadTimeout, 'timeout'),
                                (httpx.RemoteProtocolError, 'unreachable')):
                async with self.client(failing(error)) as site:
                    with self.assertRaises(SiteError) as raised:
                        await site.export(TOKEN)
                self.assertEqual(raised.exception.code, code)
                self.assertIsNone(raised.exception.__cause__)
                self.assertTrue(raised.exception.__suppress_context__)
            async with self.client(lambda request: httpx.Response(200, json={'ok': True, 'api': 'agent/v1'})) as site:
                await site.health()
            logging.getLogger('workspace').warning('canary')
        output = '\n'.join(logs.output)
        for secret in (TOKEN, ORIGIN, 'xn--58', '/api/agent/'):
            self.assertNotIn(secret, output)

    async def test_write_methods_follow_the_contract(self):
        image = b'\x89PNG\r\n\x1a\n' + b'0' * 100
        digest = hashlib.sha256(image).hexdigest()
        seen = []

        def handler(request):
            seen.append(request)
            path = request.url.path
            if path.endswith('/lookup/'):
                return httpx.Response(200, json={'items': json.loads(request.content)['skus']})
            if path.endswith('/validate/'):
                return httpx.Response(422, json={'valid': False, 'items': [], 'errors': []})
            if path.endswith('/images/'):
                return httpx.Response(200, json={'image_id': 27, 'sha256': digest, 'reused': False})
            if path.endswith('/apply/'):
                return httpx.Response(200, json={'changeset_id': request.headers['idempotency-key'], 'status': 'applied'})
            return httpx.Response(200, json={'changeset_id': path.split('/')[-2]})
        async with self.client(handler) as site:
            self.assertEqual(await site.lookup(TOKEN, ['ACH-2501 PF']), {'items': ['ACH-2501 PF']})
            self.assertFalse((await site.validate(TOKEN, [{'op': 'ensure_brand', 'name': 'AUX'}]))['valid'])
            self.assertEqual((await site.images(TOKEN, image, digest))['image_id'], 27)
            self.assertEqual((await site.apply(TOKEN, PLAN, {'operations': []}))['changeset_id'], PLAN)
            self.assertEqual((await site.changeset(TOKEN, PLAN))['changeset_id'], PLAN)
            count = len(seen)
            with self.assertRaises(SiteError) as error:
                await site.validate(TOKEN, [{'op': 'ensure_brand', 'name': 'x' * (1024 * 1024)}])
            self.assertEqual(error.exception.code, 'request_too_large')
            svg = b'<svg xmlns="http://www.w3.org/2000/svg"/>'
            for call in (site.lookup(TOKEN, []), site.images(TOKEN, image, '0' * 64), site.apply(TOKEN, '../x', {}),
                         site.images(TOKEN, svg, hashlib.sha256(svg).hexdigest()), site.changeset(TOKEN, '../../admin')):
                with self.assertRaises(ValueError):
                    await call
            self.assertEqual(len(seen), count)
        self.assertEqual([r.method for r in seen], ['POST', 'POST', 'POST', 'POST', 'GET'])
        self.assertTrue(all(r.url.path.startswith('/api/agent/v1/') and r.url.path.endswith('/') for r in seen))
        self.assertIn(b'name="sha256"', seen[2].content)
        self.assertIn(b'filename="agent.png"', seen[2].content)
        self.assertIn(b'Content-Type: image/png', seen[2].content)
        self.assertEqual(seen[3].headers['content-type'], 'application/json')


if __name__ == '__main__':
    unittest.main()
