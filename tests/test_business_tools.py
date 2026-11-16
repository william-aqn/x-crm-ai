"""The shared business tools: catalogue tools are read-only and call only workspace read routes."""
import json
import os
import unittest
from unittest.mock import patch

import httpx
from fastmcp import FastMCP

import business_tools

CATALOGUE = {'catalog_search', 'catalog_estimate', 'site_reference'}
OWNER_ONLY = {'site_lookup', 'site_attach_image', 'site_preview', 'site_apply', 'site_plan_status'}


class BusinessToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_catalogue_tools_are_read_only_and_use_internal_read_routes(self):
        mcp = FastMCP('test')
        business_tools.register_business_tools(mcp)
        tools = {t.name: t for t in await mcp.list_tools()}
        self.assertTrue(CATALOGUE <= tools.keys())
        self.assertFalse(OWNER_ONLY & tools.keys())
        for name in CATALOGUE:
            self.assertTrue(tools[name].annotations.readOnlyHint)
            self.assertFalse(tools[name].annotations.destructiveHint)
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json={'items': []})
        real = httpx.AsyncClient
        with patch.dict(os.environ, {'WORKSPACE_KEY': 'synthetic-workspace-key'}), \
                patch.object(business_tools.httpx, 'AsyncClient',
                             side_effect=lambda **kw: real(transport=httpx.MockTransport(handler), **kw)):
            await mcp.call_tool('catalog_search', {'query': 'AUX', 'kind': 'product', 'source': 'site', 'limit': 50})
            await mcp.call_tool('catalog_estimate', {'items': [{'item_id': 'site-' + '0' * 24, 'quantity': 2}]})
            await mcp.call_tool('site_reference', {'category': 'konditsionery'})
            await mcp.call_tool('site_reference', {})
            with self.assertRaises(Exception):
                await mcp.call_tool('catalog_estimate', {'items': [{'item_id': 'x', 'quantity': 1, 'unit_price': 1}]})
        self.assertEqual([(r.method, r.url.path) for r in seen],
                         [('GET', '/internal/site/search'), ('POST', '/internal/site/estimate'),
                          ('GET', '/internal/site/reference'), ('GET', '/internal/site/reference')])
        self.assertTrue(all(r.headers['authorization'] == 'Bearer synthetic-workspace-key' for r in seen))
        self.assertEqual(dict(seen[0].url.params), {'query': 'AUX', 'kind': 'product', 'source': 'site', 'limit': '20'})
        self.assertEqual(json.loads(seen[1].content), {'items': [{'item_id': 'site-' + '0' * 24, 'quantity': 2.0}]})
        self.assertEqual(dict(seen[2].url.params), {'category': 'konditsionery'})
        self.assertEqual(dict(seen[3].url.params), {})


if __name__ == '__main__':
    unittest.main()
