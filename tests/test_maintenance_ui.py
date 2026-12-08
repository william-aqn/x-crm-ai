import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from starlette.testclient import TestClient
from starlette.responses import Response

from plan_ui import PORTAL, portal


STATE = {"host": {"cpu_percent": 12.5, "cpu_count": 4, "load": [.1, .2, .3], "memory_total": 8 * 1024 ** 3,
                  "memory_used": 3 * 1024 ** 3, "disk_total": 80 * 1024 ** 3, "disk_free": 50 * 1024 ** 3,
                  "uptime_seconds": 90000},
         "backup": {"running": False, "keep": 2, "count": 1, "bytes": 1000, "latest": "test.zip", "last": {}, "b2_configured": False}}


class BackupUITests(unittest.TestCase):
    def test_language_switch_on_cloud_restore_uses_the_public_url(self):
        key = Path(self.enterContext(tempfile.TemporaryDirectory())) / "key"
        key.write_bytes(b"synthetic-key")
        origin = "https://mcp.example.test"
        app = FastAPI()
        service = AsyncMock()
        service.snapshot.return_value = STATE
        with patch("plan_ui.MaintenanceClient", return_value=service):
            app.include_router(portal(origin, AsyncMock(), key), prefix="/ext")
        url = PORTAL + "backup/restore?cloud=true"
        with TestClient(app, base_url=origin, headers={"Remote-User": "owner", "Accept-Language": "ru"}) as client:
            page = client.get("/ext" + url)
            self.assertIn(f'href="{url}&amp;lang=en"', page.text)
            selected = client.get("/ext" + url + "&lang=en", follow_redirects=False)
            self.assertEqual((selected.status_code, selected.headers["location"]), (303, url))
            self.assertIn('<html lang="en">', client.get("/ext" + url).text)

    def test_download_and_restore_require_owner_and_archive_bound_confirmation(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        key = directory / "key"
        key.write_bytes(b"synthetic-key")
        service = AsyncMock()
        name = "x-crm-ai-20261105T000000Z-123456abcdef.zip"
        job = "ab" * 16
        state = {**STATE, "backup": {**STATE["backup"], "archives": [{"name": name, "bytes": 1000}]}}
        service.snapshot.return_value = state
        service.download.return_value = Response(b"ZIP fixture", media_type="application/zip")
        app = FastAPI()
        with patch("plan_ui.MaintenanceClient", return_value=service):
            app.include_router(portal("https://mcp.example.test", AsyncMock(), key))
        owner = {"Remote-User": "owner", "Origin": "https://mcp.example.test"}
        def response(status, data):
            return httpx.Response(status, json=data, request=httpx.Request("POST", "http://maintenance/test"))
        with TestClient(app) as client:
            url = PORTAL + "backup/download/" + name
            self.assertEqual(client.get(url).status_code, 403)
            self.assertEqual(client.get(url, headers={"Remote-User": "stranger"}).status_code, 403)
            service.download.assert_not_awaited()
            self.assertEqual(client.get(url, headers=owner).content, b"ZIP fixture")
            service.download.side_effect = FileNotFoundError()
            self.assertEqual(client.get(url, headers=owner).status_code, 404)
            restore = PORTAL + "backup/restore"
            self.assertEqual(client.get(restore).status_code, 403)
            page = client.get(restore, headers=owner).text
            self.assertIn(name, page)
            csrf = re.search('name="csrf" value="([^"]+)"', page)[1]
            service.request.return_value = response(202, {"id": job})
            for value in ("local/../secret", "cloud/manual.zip", "remote/" + name):
                self.assertEqual(client.post(restore + "/prepare", headers=owner,
                    data={"csrf": csrf, "archive": value}).status_code, 400)
            service.request.assert_not_awaited()
            self.assertEqual(client.post(restore + "/prepare", headers=owner,
                data={"csrf": csrf, "archive": "local/" + name}, follow_redirects=False).status_code, 303)
            ready = {"id": job, "name": name, "status": "ready", "expires": int(time.time()) + 1800,
                     "release": "r-test", "created_utc": "2026-11-05T00:00:00Z"}
            service.request.return_value = response(200, ready)
            review = client.get(restore + "/" + job, headers=owner).text
            self.assertIn("обе базы PostgreSQL", review)
            english = client.get(restore + "/" + job, headers={**owner, "Accept-Language": "en"})
            self.assertIn("<b>RESTORE</b>", english.text)
            self.assertIn("both PostgreSQL databases", english.text)
            token = re.search('name="csrf" value="([^"]+)"', review)[1]
            service.request.reset_mock()
            apply = restore + "/" + job + "/apply"
            for headers, data, expected in [({}, {"csrf": token, "confirmation": "ВОССТАНОВИТЬ"}, 403),
                    ({**owner, "Origin": "https://foreign.test"}, {"csrf": token}, 403),
                    (owner, {"csrf": csrf, "confirmation": "ВОССТАНОВИТЬ"}, 403),
                    (owner, {"csrf": token, "confirmation": "да"}, 400)]:
                self.assertEqual(client.post(apply, headers=headers, data=data).status_code, expected)
            self.assertEqual(client.post(restore + "/" + "cd" * 16 + "/apply", headers=owner,
                data={"csrf": token, "confirmation": "ВОССТАНОВИТЬ"}).status_code, 403)
            service.request.assert_not_awaited()
            service.request.return_value = response(202, {"accepted": True})
            self.assertEqual(client.post(apply, headers=owner, data={"csrf": token, "confirmation": "ВОССТАНОВИТЬ"},
                follow_redirects=False).status_code, 303)
            service.request.assert_awaited_with("POST", "/restore/apply", {"id": job})
            service.request.reset_mock()
            english_owner = {**owner, "Accept-Language": "en"}
            wrong = client.post(apply, headers=english_owner, data={"csrf": token, "confirmation": "ВОССТАНОВИТЬ"})
            self.assertEqual(wrong.status_code, 400)
            self.assertIn("Type RESTORE exactly", wrong.text)
            service.request.assert_not_awaited()
            accepted = client.post(apply, headers=english_owner, data={"csrf": token, "confirmation": "RESTORE"},
                                   follow_redirects=False)
            self.assertEqual(accepted.status_code, 303)
            service.request.assert_awaited_once_with("POST", "/restore/apply", {"id": job})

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
            english = {**owner, "Accept-Language": "en-US"}
            self.assertIn("50.0 GiB", client.get(PORTAL, headers=english).text)
            live_metrics = client.get(PORTAL + "server", headers=english).json()["labels"]
            self.assertEqual(live_metrics["disk"], "50.0 GiB")
            self.assertEqual(live_metrics["backup-status"], "No backups have run yet.")
            self.assertIn('href="https://x-crm.in"', page)
            self.assertIn('name="b2_retention_days"', page)
            self.assertIn('value="90"', page)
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
            for days in ("0", "3651", "-1", "1.5", "", "true"):
                self.assertEqual(client.post(PORTAL + "backup/retention", headers=owner,
                    data={"csrf": tokens["backup/retention"], "keep": "3", "b2_retention_days": days}).status_code, 400)
            self.assertEqual(client.post(PORTAL + "backup/retention", headers=owner,
                data={"csrf": tokens["backup/retention"], "keep": "3", "b2_retention_days": "180"},
                follow_redirects=False).status_code, 303)
            service.request.assert_awaited_with("POST", "/retention", {"keep": 3, "b2_retention_days": 180})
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
