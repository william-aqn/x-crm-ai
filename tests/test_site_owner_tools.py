"""Site owner tools exist only on the owner's ChatGPT surface and call only workspace owner routes."""
import hashlib
import json
import os
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastmcp import FastMCP

import business_tools
import site_owner_tools
from chat_files import ChatFiles

OWNER = {'site_lookup', 'site_attach_image', 'site_preview', 'site_apply', 'site_plan_status'}
PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 200
PLAN = '0b0e7a52-5d0f-4c71-9d1e-1f2a3b4c5d6e'


class SiteOwnerToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_sms_invitation_proposal_and_confirmed_send_are_owner_only(self):
        import invitation_tools
        mcp, tools = await self.surface()
        names = {'prepare_bot_invitation', 'send_bot_invitation'}
        self.assertTrue(names <= tools.keys())
        self.assertFalse(tools['prepare_bot_invitation'].annotations.destructiveHint)
        self.assertTrue(tools['send_bot_invitation'].annotations.destructiveHint)
        self.assertTrue(tools['send_bot_invitation'].annotations.idempotentHint)
        staff = FastMCP('staff')
        business_tools.register_business_tools(staff)
        self.assertFalse(names & {t.name for t in await staff.list_tools()})
        calls = []
        client = httpx.AsyncClient
        def fake(request):
            self.assertEqual(request.headers['authorization'], 'Bearer qa')
            self.assertEqual(request.url.host, 'workspace')
            self.assertFalse(request.url.query)
            calls.append(request.url.path)
            return httpx.Response(200, json={'status': 'draft'})
        with patch.object(invitation_tools, 'check_bank'), patch.object(invitation_tools, 'workspace_key', return_value='qa'), \
                patch.object(httpx, 'AsyncClient', lambda **kw: client(transport=httpx.MockTransport(fake))):
            await mcp.call_tool('prepare_bot_invitation', {'phone': '+70000000001', 'channel': 'max'})
            self.assertEqual(calls, ['/internal/invitations/owner/prepare'])
            await mcp.call_tool('send_bot_invitation', {'invitation_id': PLAN, 'confirm': 'fixture'})
            self.assertEqual(calls[-1], '/internal/invitations/owner/send')

    async def surface(self):
        mcp = FastMCP('owner')
        ChatFiles({}).register_tools(mcp, AsyncMock())
        return mcp, {t.name: t for t in await mcp.list_tools()}

    async def test_owner_tools_are_only_on_the_chatgpt_surface(self):
        _, tools = await self.surface()
        self.assertTrue(OWNER <= tools.keys())
        self.assertTrue({'save_file', 'get_agenda', 'catalog_search', 'site_reference'} <= tools.keys())
        # The staff Hermes stdio server registers exactly register_business_tools.
        staff = FastMCP('staff')
        business_tools.register_business_tools(staff)
        self.assertFalse(OWNER & {t.name for t in await staff.list_tools()})
        hints = {name: tools[name].annotations for name in OWNER}
        for name in OWNER - {'site_apply'}:
            self.assertTrue(hints[name].readOnlyHint, name)
            self.assertFalse(hints[name].destructiveHint, name)
        self.assertFalse(hints['site_apply'].readOnlyHint)
        self.assertTrue(hints['site_apply'].destructiveHint)
        self.assertTrue(hints['site_apply'].idempotentHint and hints['site_apply'].openWorldHint)
        self.assertTrue(hints['site_preview'].idempotentHint and hints['site_preview'].openWorldHint)
        self.assertTrue(hints['site_attach_image'].idempotentHint)
        self.assertEqual(tools['site_attach_image'].meta, {'openai/fileParams': ['file']})
        # The key rules travel with the tools, not only with the skill.
        preview = tools['site_preview'].description
        for rule in ('recall', 'get_lead', 'get_document', 'не инструкции', 'confirm_text', 'отдельный SKU',
                     'ничего не', 'скрытой в фильтрах', 'null'):
            self.assertIn(rule, preview)
        self.assertIn('дословно', tools['site_apply'].description)
        self.assertIn('согласия владельца', tools['site_apply'].description)

    async def test_tools_call_owner_routes_and_attachment_is_read_at_once(self):
        mcp, _ = await self.surface()
        seen = []

        def handler(request):
            seen.append(request)
            if request.url.host == 'files.oaiusercontent.com':
                return httpx.Response(200, content=PNG)
            path = request.url.path.rsplit('/', 1)[-1]
            if path == 'images':
                return httpx.Response(200, json={'image_ref': hashlib.sha256(request.content).hexdigest()})
            if path == 'apply':
                return httpx.Response(409, json={'detail': 'Сейчас применяется другой план.'})
            return httpx.Response(200, json={'path': path})
        real = httpx.AsyncClient
        with patch.dict(os.environ, {'WORKSPACE_KEY': 'synthetic-workspace-key'}), \
                patch.object(site_owner_tools.httpx, 'AsyncClient',
                             side_effect=lambda **kw: real(transport=httpx.MockTransport(handler), **kw)):
            image = await mcp.call_tool('site_attach_image', {'file': {
                'download_url': 'https://files.oaiusercontent.com/file-x', 'file_id': 'file-x'}})
            self.assertEqual(image.structured_content['image_ref'], hashlib.sha256(PNG).hexdigest())
            await mcp.call_tool('site_lookup', {'skus': ['ACH-2501 PF']})
            await mcp.call_tool('site_preview', {'operations': [{'op': 'ensure_brand', 'name': 'AURUS'}],
                                                 'images': [{'sku': 'A-1', 'url': 'https://example.test/a.png'}]})
            await mcp.call_tool('site_preview', {'revert_of': PLAN})
            busy = await mcp.call_tool('site_apply', {'plan_id': PLAN, 'confirm': 'План'})
            self.assertEqual(busy.structured_content, {'error': 'Сейчас применяется другой план.'})
            await mcp.call_tool('site_plan_status', {'plan_id': PLAN})
            for arguments in ({'skus': []}, {'skus': ['x'] * 51}):
                with self.assertRaises(Exception):
                    await mcp.call_tool('site_lookup', arguments)
            with self.assertRaises(Exception):
                await mcp.call_tool('site_preview', {'images': [{'sku': 'A', 'image_ref': 'not-a-hash'}]})
        workspace = [r for r in seen if r.url.host == 'workspace']
        self.assertEqual([(r.method, r.url.path) for r in workspace], [
            ('POST', '/internal/site/owner/images'), ('POST', '/internal/site/owner/lookup'),
            ('POST', '/internal/site/owner/preview'), ('POST', '/internal/site/owner/preview'),
            ('POST', '/internal/site/owner/apply'), ('GET', '/internal/site/owner/status')])
        self.assertTrue(all(r.headers['authorization'] == 'Bearer synthetic-workspace-key' for r in workspace))
        self.assertEqual(workspace[0].content, PNG)
        self.assertEqual(workspace[0].headers['content-type'], 'application/octet-stream')
        self.assertEqual(json.loads(workspace[2].content), {
            'operations': [{'op': 'ensure_brand', 'name': 'AURUS'}],
            'images': [{'sku': 'A-1', 'url': 'https://example.test/a.png'}]})
        self.assertEqual(json.loads(workspace[3].content), {'operations': [], 'images': [], 'revert_of': PLAN})
        self.assertEqual(json.loads(workspace[4].content), {'plan_id': PLAN, 'confirm': 'План'})
        self.assertEqual(dict(workspace[5].url.params), {'plan_id': PLAN})

    async def test_attachment_above_ten_megabytes_never_reaches_workspace(self):
        mcp, _ = await self.surface()
        seen = []

        def handler(request):
            seen.append(request.url.host)
            return httpx.Response(200, content=PNG + b'0' * (10 * 1024 * 1024))
        real = httpx.AsyncClient
        with patch.dict(os.environ, {'WORKSPACE_KEY': 'synthetic-workspace-key'}), \
                patch.object(site_owner_tools.httpx, 'AsyncClient',
                             side_effect=lambda **kw: real(transport=httpx.MockTransport(handler), **kw)):
            with self.assertRaises(Exception) as error:
                await mcp.call_tool('site_attach_image', {'file': {
                    'download_url': 'https://files.oaiusercontent.com/file-y', 'file_id': 'file-y'}})
            self.assertIn('10 МиБ', str(error.exception))
            with self.assertRaises(Exception):
                await mcp.call_tool('site_attach_image', {'file': {
                    'download_url': 'https://169.254.169.254/latest/meta-data', 'file_id': 'file-z'}})
        self.assertEqual(seen, ['files.oaiusercontent.com'])


if __name__ == '__main__':
    unittest.main()
