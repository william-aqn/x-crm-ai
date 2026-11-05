import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from starlette.testclient import TestClient

from plan_ui import PORTAL, portal


STATE = {"host": {"cpu_percent": 12.5, "cpu_count": 4, "load": [.1, .2, .3], "memory_total": 8 * 1024 ** 3,
                  "memory_used": 3 * 1024 ** 3, "disk_total": 80 * 1024 ** 3, "disk_free": 50 * 1024 ** 3,
                  "uptime_seconds": 90000},
         "backup": {"running": False, "keep": 2, "count": 1, "bytes": 1000, "latest": "test.zip", "last": {}, "b2_configured": False}}


class BackupUITests(unittest.TestCase):
    def test_owner_actions_require_separate_tokens_and_valid_retention(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        key = directory / "key"
        key.write_bytes(b"synthetic-key")
        service = AsyncMock()
        service.snapshot.return_value = STATE
        service.request.return_value = httpx.Response(202, request=httpx.Request("POST", "http://maintenance/backup"))
        app = FastAPI()
        with patch("plan_ui.MaintenanceClient", return_value=service):
            app.include_router(portal("https://mcp.example.test", AsyncMock(), key))
        owner = {"Remote-User": "owner", "Origin": "https://mcp.example.test"}
        with TestClient(app) as client, patch("plan_ui.connectivity", new=AsyncMock(return_value="")):
            page = client.get(PORTAL, headers=owner).text
            self.assertIn("50.0 ГиБ", page)
            self.assertIn('href="https://x-crm.in"', page)
            tokens = {}
            for action in ("backup", "backup/retention"):
                tokens[action] = re.search(r'action="' + PORTAL + action + r'"[^>]*>\s*<input type="hidden" name="csrf" value="([^"]+)"', page)[1]
            for action, token in tokens.items():
                route = PORTAL + action
                data = {"csrf": token, "keep": "2"}
                self.assertEqual(client.get(route, headers=owner).status_code, 405)
                for headers, changes in [({}, {}), ({**owner, "Remote-User": "stranger"}, {}),
                        ({**owner, "Origin": "https://foreign.test"}, {}), (owner, {"csrf": "invalid"})]:
                    self.assertEqual(client.post(route, headers=headers, data={**data, **changes}).status_code, 403)
            self.assertEqual(client.post(PORTAL + "backup", headers=owner,
                data={"csrf": tokens["backup/retention"]}).status_code, 403)
            for keep in ("0", "101", "-1", "2.5", "two"):
                self.assertEqual(client.post(PORTAL + "backup/retention", headers=owner,
                    data={"csrf": tokens["backup/retention"], "keep": keep}).status_code, 400)
            service.request.assert_not_awaited()
            self.assertEqual(client.post(PORTAL + "backup/retention", headers=owner,
                data={"csrf": tokens["backup/retention"], "keep": "3"}, follow_redirects=False).status_code, 303)
            service.request.assert_awaited_with("POST", "/retention", {"keep": 3})
            self.assertEqual(client.post(PORTAL + "backup", headers=owner,
                data={"csrf": tokens["backup"]}, follow_redirects=False).status_code, 303)
            service.request.assert_awaited_with("POST", "/backup", {})
            service.request.return_value = httpx.Response(409)
            self.assertEqual(client.post(PORTAL + "backup", headers=owner,
                data={"csrf": tokens["backup"]}).status_code, 409)
            self.assertEqual(client.get(PORTAL + "server").status_code, 403)
            live = client.get(PORTAL + "server", headers=owner)
            self.assertEqual(live.status_code, 200)
            self.assertEqual(live.json()["labels"]["cpu"], "12.5%")
            service.snapshot.side_effect = httpx.ConnectError("offline")
            self.assertEqual(client.get(PORTAL + "server", headers=owner).status_code, 503)
            self.assertIn("временно недоступна", client.get(PORTAL, headers=owner).text)
