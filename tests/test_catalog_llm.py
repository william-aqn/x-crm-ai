import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from catalog_llm import catalog_router


class CatalogRouteTests(unittest.TestCase):
    def test_auth_fixed_schema_no_retrieval_and_no_error_echo(self):
        with tempfile.TemporaryDirectory() as directory:
            key=Path(directory)/'key';key.write_text('staff-key')
            llm=SimpleNamespace(provider='test',call=AsyncMock(return_value=SimpleNamespace(content={'complete':True,'entries':[],'omissions':[]})))
            app=FastAPI();app.include_router(catalog_router(SimpleNamespace(_llm_config=llm),key))
            c=TestClient(app);url='/internal/catalog/extract'
            self.assertEqual(c.post(url,json={}).status_code,401)
            self.assertEqual(c.post(url,json={},headers={'Authorization':'Bearer client-key'}).status_code,401)
            headers={'Authorization':'Bearer staff-key'}
            r=c.post(url,json={'lines':{'1':'PRIVATE_TEST_SOURCE'}},headers=headers)
            self.assertEqual(r.status_code,200)
            self.assertTrue(llm.call.call_args.kwargs['strict_schema'])
            self.assertNotIn('tools',llm.call.call_args.kwargs)
            llm.call.side_effect=ValueError('PRIVATE_TEST_SOURCE')
            r=c.post(url,json={},headers=headers)
            self.assertEqual(r.status_code,503);self.assertNotIn('PRIVATE_TEST_SOURCE',r.text)
            self.assertEqual(c.post('/internal/catalog/arbitrary',json={},headers=headers).status_code,404)
            llm.provider='none'
            self.assertEqual(c.post(url,json={},headers=headers).status_code,503)
