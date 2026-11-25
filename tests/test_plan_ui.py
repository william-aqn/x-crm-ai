import ast
import asyncio
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI
from starlette.testclient import TestClient

from bank_admin import COUNTERS
from model_settings import MODEL_FILE, PLAN_DISABLED_FILE, apply_subscription_state
from panel_i18n import catalog
import plan_ui
from plan_ui import DEVICE_URL, PORTAL, REGION_ERROR, PlanLogin, portal


class PlanTests(unittest.IsolatedAsyncioTestCase):
    def test_settings_references_use_catalog_codes(self):
        keys = catalog("settings", "ru")
        for name in ("plan_ui.py", "maintenance_ui.py", "model_settings.py"):
            source = Path(plan_ui.__file__).with_name(name).read_text(encoding="utf-8")
            for node in ast.walk(ast.parse(source)):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                        and node.func.id in ("tr", "Message", "settings_text", "try_again", "model_error",
                                             "subscription_error", "backup_error")
                        and node.args and isinstance(node.args[0], ast.Constant)):
                    self.assertIn(node.args[0].value, keys, name)

    async def test_region_rejection_keeps_local_memory_and_prior_grant(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            original = home / "auth.json"
            original.write_text("unchanged")
            disabled = home / PLAN_DISABLED_FILE
            disabled.touch()
            flow = PlanLogin(home)
            with patch("plan_ui.connectivity", new=AsyncMock(return_value=REGION_ERROR)), \
                    patch("plan_ui.asyncio.create_subprocess_exec") as spawn:
                await flow.run()
            self.assertEqual(flow.status, REGION_ERROR)
            self.assertEqual(original.read_text(), "unchanged")
            self.assertTrue(disabled.exists())
            spawn.assert_not_called()

    async def test_headless_link_and_replace_only_after_model_call(self):
        real_spawn = asyncio.create_subprocess_exec
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            flow = PlanLogin(home)
            disabled = home / PLAN_DISABLED_FILE
            disabled.touch()
            async def spawn(*args, **kwargs):
                self.assertIn("--device-auth", args)
                code = ("import os,time; from pathlib import Path; "
                        f"print('{DEVICE_URL}',flush=True); print('Enter this one-time code (expires in 15 minutes)',flush=True); "
                        "print('ABCD-EFGH',flush=True); "
                        "time.sleep(.25); (Path(os.environ['CODEX_HOME'])/'auth.json').write_text('verified test grant')")
                return await real_spawn(sys.executable, "-c", code, **kwargs)
            async def verify(staging, choice):
                self.assertEqual(flow.status, "auth.verifying")
                self.assertTrue(choice.model)
                self.assertFalse((home / "auth.json").exists())
                self.assertTrue((staging / "auth.json").is_file())
                self.assertTrue(disabled.exists())

            with patch("plan_ui.connectivity", new=AsyncMock(return_value="")), \
                    patch("plan_ui.asyncio.create_subprocess_exec", side_effect=spawn), \
                    patch("plan_ui.verify_plan", side_effect=verify), patch("plan_ui.os.kill") as restart:
                flow.start()
                task = flow.task
                flow.start()
                self.assertIs(task, flow.task)
                for _ in range(100):
                    if flow.code:
                        break
                    await asyncio.sleep(.01)
                self.assertTrue(flow.has_url)
                self.assertEqual(flow.code, "ABCD-EFGH")
                self.assertEqual(flow.code_minutes, 15)
                await task
                self.assertEqual((home / "auth.json").read_text(), "verified test grant")
                self.assertFalse(disabled.exists())
                self.assertFalse(flow.code)
                restart.assert_not_called()

    async def test_new_code_stops_old_process_before_starting_another_login(self):
        real_spawn = asyncio.create_subprocess_exec
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            grant = home / "auth.json"
            grant.write_text("existing verified grant")
            flow = PlanLogin(home)
            processes, staging = [], []

            async def spawn(*args, **kwargs):
                code = "AAAA-BBBB" if not processes else "CCCC-DDDD"
                if processes:
                    self.assertIsNotNone(processes[0].returncode)
                    self.assertFalse(staging[0].exists())
                source = (f"import time; print('{DEVICE_URL}',flush=True); "
                          "print('Enter this one-time code (expires in 15 minutes)',flush=True); "
                          f"print('{code}',flush=True); time.sleep(60)")
                proc = await real_spawn(sys.executable, "-c", source, **kwargs)
                processes.append(proc)
                staging.append(Path(kwargs["env"]["CODEX_HOME"]))
                return proc

            async def wait_code(value):
                async with asyncio.timeout(5):
                    while flow.code != value:
                        await asyncio.sleep(.01)

            with patch("plan_ui.connectivity", new=AsyncMock(return_value="")), \
                    patch("plan_ui.asyncio.create_subprocess_exec", side_effect=spawn), \
                    patch("plan_ui.verify_plan", new=AsyncMock()) as verify, patch.object(flow, "restart") as restart:
                try:
                    flow.start()
                    await wait_code("AAAA-BBBB")
                    attempt = flow.attempt
                    old_task = flow.task
                    self.assertFalse(await flow.renew_code("invalid-attempt"))
                    results = await asyncio.gather(flow.renew_code(attempt), flow.renew_code(attempt))
                    self.assertEqual(sorted(results), [False, True])
                    await wait_code("CCCC-DDDD")
                    self.assertTrue(old_task.cancelled())
                    self.assertNotEqual(flow.attempt, attempt)
                    self.assertFalse(await flow.renew_code(attempt))
                    self.assertEqual(len(processes), 2)
                    self.assertEqual(grant.read_text(), "existing verified grant")
                    self.assertEqual(flow.code_minutes, 15)
                    # Once OpenAI has returned a grant, model verification must finish without renewal.
                    flow.code = ""
                    self.assertFalse(await flow.renew_code(flow.attempt))
                    verify.assert_not_awaited()
                    restart.assert_not_called()
                finally:
                    flow.task.cancel()
                    await asyncio.gather(flow.task, return_exceptions=True)
            self.assertTrue(all(p.returncode is not None for p in processes))
            self.assertTrue(all(not p.exists() for p in staging))

    def test_new_code_form_requires_owner_origin_and_current_attempt(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        key = home / "key"
        key.write_bytes(b"synthetic-key")
        flow = PlanLogin(home)
        flow.task = Mock()
        flow.task.done.return_value = False
        flow.code, flow.has_url, flow.code_minutes = "AAAA-BBBB", True, 15
        flow.attempt = "a" * 32
        origin, public = "https://mcp.example.test", "https://public.example.test"
        owner = {"Remote-User": "owner", "Origin": origin}
        app = FastAPI()
        with patch("plan_ui.PlanLogin", return_value=flow):
            app.include_router(portal(origin, AsyncMock(), key))
        with TestClient(app) as client, patch("plan_ui.connectivity", new=AsyncMock(return_value="")), \
                patch.object(flow, "renew_code", new=AsyncMock(return_value=True)) as renew, \
                patch.dict(os.environ, MCP_PUBLIC_DOMAIN="public.example.test"):
            page = client.get(PORTAL, headers=owner).text
            self.assertIn("Код действует 15 мин.", page)
            self.assertIn("Получить новый код", page)
            token = re.search(r'name="csrf" value="([^"]+)"', page)[1]
            data = {"attempt": flow.attempt, "csrf": token}
            route = PORTAL + "new-code"
            self.assertEqual(client.get(route, headers=owner).status_code, 405)
            for headers, changes in [({}, {}), ({**owner, "Remote-User": "stranger"}, {}),
                                     ({**owner, "Origin": "https://foreign.test"}, {}),
                                     (owner, {"csrf": "invalid"}), (owner, {"attempt": "b" * 32})]:
                self.assertEqual(client.post(route, headers=headers, data={**data, **changes}).status_code, 403)
            self.assertEqual(client.post(public + route, headers={**owner, "Origin": public}, data=data).status_code, 403)
            with patch("plan_ui.time.time", return_value=int(token.split(".")[0]) + 1):
                self.assertEqual(client.post(route, headers=owner, data=data).status_code, 403)
            renew.assert_not_awaited()
            reply = client.post(route, headers={**owner, "Origin": "null"}, data=data, follow_redirects=False)
            self.assertEqual((reply.status_code, reply.headers["location"]), (303, PORTAL))
            renew.assert_awaited_once_with(flow.attempt)
            renew.return_value = False
            self.assertEqual(client.post(route, headers=owner, data=data).status_code, 409)
            flow.task.done.return_value = True
            flow.code, flow.has_url = "", False
            expired = client.get(PORTAL, headers=owner).text
            self.assertIn("Получить новый код", expired)
            self.assertNotIn("Одноразовый код", expired)

    async def test_disconnect_blocks_parallel_changes_and_survives_token_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            grant = home / "auth.json"
            grant.write_text("test grant")
            model = home / MODEL_FILE
            model.write_text("saved model choice")
            flow = PlanLogin(home)
            flow.task = asyncio.create_task(asyncio.Event().wait())
            with patch.object(flow, "restart") as restart:
                self.assertFalse(flow.disconnect())
                self.assertEqual(grant.read_text(), "test grant")
                self.assertFalse((home / PLAN_DISABLED_FILE).exists())
                restart.assert_not_called()
                flow.task.cancel()
                await asyncio.gather(flow.task, return_exceptions=True)
                with patch("plan_ui.Path.touch", side_effect=PermissionError):
                    with self.assertRaises(PermissionError):
                        flow.disconnect()
                self.assertTrue(grant.exists())
                restart.assert_not_called()
                self.assertTrue(flow.disconnect())
                restart.assert_called_once()
            self.assertFalse(grant.exists())
            self.assertTrue((home / PLAN_DISABLED_FILE).is_file())
            # The old provider can finish a token refresh while shutting down.
            grant.write_text("late refreshed grant")
            env = {"HINDSIGHT_API_LLM_PROVIDER": "openai-codex"}
            apply_subscription_state(home, env)
            self.assertEqual(env["HINDSIGHT_API_LLM_PROVIDER"], "none")
            self.assertFalse(grant.exists())
            self.assertEqual(model.read_text(), "saved model choice")
            apply_subscription_state(home, env)
            (home / PLAN_DISABLED_FILE).unlink()
            grant.write_text("new verified grant")
            env["HINDSIGHT_API_LLM_PROVIDER"] = "openai-codex"
            apply_subscription_state(home, env)
            self.assertEqual(env["HINDSIGHT_API_LLM_PROVIDER"], "openai-codex")
            self.assertEqual(grant.read_text(), "new verified grant")

    def test_disconnect_requires_owner_and_its_own_form_on_each_domain(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        key = home / "ticket.key"
        key.write_bytes(b"synthetic-key")
        grant = home / "auth.json"
        grant.write_text("test grant")
        origin = "https://mcp.example.test"
        public = "https://public.example.test"
        owner = {"Remote-User": "owner", "Origin": origin}
        bank = AsyncMock()
        self.enterContext(patch.dict(os.environ, HINDSIGHT_API_LLM_PROVIDER="openai-codex",
                                     HINDSIGHT_API_LLM_CODEX_HOME=str(home), MCP_PUBLIC_DOMAIN="public.example.test"))
        app = FastAPI()
        app.include_router(portal(origin, bank, key))
        with TestClient(app) as client, patch("plan_ui.connectivity", new=AsyncMock(return_value=REGION_ERROR)), \
                patch("plan_ui.available_models", return_value={}), \
                patch("plan_ui.PlanLogin.restart", autospec=True,
                      side_effect=lambda flow: setattr(flow, "restarting", True)) as restart:
            page = client.get(PORTAL, headers=owner)
            self.assertIn("Отключить подписку", page.text)
            pattern = r'action="/settings/openai/disconnect"><input type="hidden" name="csrf" value="([^"]+)"'
            token = re.search(pattern, page.text)[1]
            login_token = re.search(r'name="csrf" value="([^"]+)"', page.text)[1]
            route = PORTAL + "disconnect"
            self.assertEqual(client.get(route, headers=owner).status_code, 405)
            for headers, value in [({}, token), ({**owner, "Remote-User": "someone-else"}, token),
                                   ({**owner, "Origin": "https://foreign.test"}, token),
                                   (owner, login_token), (owner, "invalid")]:
                self.assertEqual(client.post(route, headers=headers, data={"csrf": value}).status_code, 403)
            with patch("plan_ui.time.time", return_value=int(token.split(".")[0]) + 1):
                self.assertEqual(client.post(route, headers=owner, data={"csrf": token}).status_code, 403)
            public_owner = {**owner, "Origin": public}
            self.assertEqual(client.post(public + route, headers=public_owner, data={"csrf": token}).status_code, 403)
            public_page = client.get(public + PORTAL, headers=public_owner)
            public_token = re.search(pattern, public_page.text)[1]
            self.assertEqual(grant.read_text(), "test grant")
            restart.assert_not_called()
            reply = client.post(public + route, headers={**public_owner, "Origin": "null"},
                                data={"csrf": public_token}, follow_redirects=False)
            self.assertEqual((reply.status_code, reply.headers["location"]), (303, PORTAL))
            self.assertEqual(reply.headers["Cache-Control"], "private, no-store")
            restart.assert_called_once()
            self.assertFalse(grant.exists())
            self.assertTrue((home / PLAN_DISABLED_FILE).exists())
            self.assertEqual(client.post(route, headers=owner, data={"csrf": token}).status_code, 409)
            self.assertNotIn("Отключить подписку", client.get(PORTAL, headers=owner).text)
            bank.clear.assert_not_awaited()

            # A fresh application process reflects the disconnected state after restart.
            apply_subscription_state(home, os.environ)
            restarted_app = FastAPI()
            restarted_app.include_router(portal(origin, bank, key))
            with TestClient(restarted_app) as restarted:
                local_page = restarted.get(PORTAL, headers=owner).text
                self.assertIn("Подписка отключена. Память работает локально.", local_page)
                self.assertIn("Подключить подписку ChatGPT", local_page)
                self.assertNotIn("Отключить подписку", local_page)
                self.assertNotIn('id="model-id"', local_page)

    def test_portal_requires_owner_and_same_origin(self):
        app = FastAPI()
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        key = Path(temporary) / "ticket.key"
        key.write_bytes(b"synthetic-key")
        origin = "https://mcp.example.test"
        with patch.dict(os.environ, MCP_OWNER="operator"):
            app.include_router(portal(origin, AsyncMock(), key))
        with patch("plan_ui.connectivity", new=AsyncMock(return_value=REGION_ERROR)), TestClient(app) as client:
            self.assertEqual(client.get(PORTAL).status_code, 403)
            self.assertEqual(client.get(PORTAL, headers={"Remote-User": "owner"}).status_code, 403)
            auth = {"Remote-User": "operator"}
            font_url = PORTAL + "assets/exo2-regular.woff2"
            self.assertEqual(client.get(font_url).status_code, 403)
            font = client.get(font_url, headers=auth)
            self.assertEqual((font.status_code, font.headers["content-type"]), (200, "font/woff2"))
            self.assertTrue(font.content.startswith(b"wOF2"))
            self.assertEqual(client.get(PORTAL + "assets/auth.json", headers=auth).status_code, 404)
            page = client.get(PORTAL, headers=auth).text
            self.assertIn("<h1>x-crm-ai</h1>", page)
            self.assertIn("unsupported_country", page)
            token = re.search(r'name="csrf" value="([^"]+)"', page)[1]
            with patch("plan_ui.PlanLogin.start") as begin:
                for extra in ({}, {"Origin": "null"}, {"Origin": origin}):
                    r = client.post(PORTAL + "start", headers={**auth, **extra}, data={"csrf": token}, follow_redirects=False)
                    self.assertEqual((r.status_code, r.headers["location"]), (303, PORTAL))
                for extra, data in [({"Origin": "https://foreign.test"}, {"csrf": token}),
                                    ({"Origin": "null"}, {}), ({}, {"csrf": token[:-2] + "xx"})]:
                    r = client.post(PORTAL + "start", headers={**auth, **extra}, data=data)
                    self.assertEqual(r.status_code, 403)
                    self.assertIn("Открыть настройки", r.text)
                self.assertEqual(begin.call_count, 3)
                with patch.dict(os.environ, MCP_PUBLIC_DOMAIN="public.example.test"):
                    public = "https://public.example.test"
                    page = client.get(public + PORTAL, headers=auth)
                    self.assertIn(public + ":8443/banks/x-crm-ai", page.text)
                    token_public = re.search(r'name="csrf" value="([^"]+)"', page.text)[1]
                    for value, expected in [(token, 403), (token_public, 303)]:
                        response = client.post(public + PORTAL + "start", headers={**auth, "Origin": public},
                                               data={"csrf": value}, follow_redirects=False)
                        self.assertEqual(response.status_code, expected)

    def test_bank_reset_needs_owner_current_form_and_typed_confirmation(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        key = Path(temp) / "form.key"
        key.write_bytes(b"test-only")
        origin = "https://mcp.example.test"
        owner = {"Remote-User": "owner"}
        bank = AsyncMock()
        revision = "a" * 64
        state = {**dict.fromkeys(COUNTERS, 0), "documents": 2, "revision": revision, "busy": 0}
        bank.snapshot.return_value = state
        app = FastAPI()
        app.include_router(portal(origin, bank, key))
        route = PORTAL + "memory"
        with TestClient(app) as client, patch("plan_ui.connectivity", new=AsyncMock(return_value="")):
            self.assertEqual(client.get(route).status_code, 403)
            bank.snapshot.assert_not_awaited()
            page = client.get(route, headers=owner)
            self.assertIn("Документы</dt><dd>2", page.text)
            self.assertIn(f'href="{origin}:8443/banks/x-crm-ai"', page.text)
            self.assertIn("Безвозвратно", page.text)
            token = re.search(r'name="csrf" value="([^"]+)"', page.text)[1]
            data = {"revision": revision, "confirmation": "ОЧИСТИТЬ", "csrf": token}
            post = route + "/clear"
            self.assertEqual(client.post(post, data=data).status_code, 403)
            for changes, headers, code in [
                ({"confirmation": ""}, owner, 400),
                ({}, {**owner, "Origin": "https://foreign.test"}, 403),
                ({"revision": "b" * 64}, owner, 403),
                ({"csrf": "invalid"}, owner, 403),
            ]:
                self.assertEqual(client.post(post, data={**data, **changes}, headers=headers).status_code, code)
            login = client.get(PORTAL, headers=owner)
            self.assertIn(f'href="{origin}:8443/banks/x-crm-ai"', login.text)
            login_token = re.search(r'name="csrf" value="([^"]+)"', login.text)[1]
            self.assertEqual(client.post(post, headers=owner, data={**data, "csrf": login_token}).status_code, 403)
            with patch("plan_ui.time.time", return_value=int(token.split(".")[0]) + 1):
                self.assertEqual(client.post(post, headers=owner, data=data).status_code, 403)
            bank.clear.assert_not_awaited()
            bank.clear.return_value = False
            self.assertEqual(client.post(post, headers=owner, data=data).status_code, 409)
            bank.clear.return_value = True
            r = client.post(post, headers={**owner, "Origin": "null"}, data=data, follow_redirects=False)
            self.assertEqual((r.status_code, r.headers["location"]), (303, route))
            bank.clear.assert_awaited_with(revision)
            bank.snapshot.return_value = {**state, "documents": 0}
            self.assertIn("Память пуста", client.get(route, headers=owner).text)
            self.assertNotIn("Безвозвратно", client.get(route, headers=owner).text)

    def test_english_memory_confirmation_uses_the_word_on_the_form(self):
        key = Path(self.enterContext(tempfile.TemporaryDirectory())) / "test.key"
        key.write_bytes(b"synthetic")
        bank = AsyncMock()
        revision = "a" * 64
        bank.snapshot.return_value = {**dict.fromkeys(COUNTERS, 0), "documents": 1, "revision": revision, "busy": 0}
        origin = "https://mcp.example.test"
        app = FastAPI()
        app.include_router(portal(origin, bank, key))
        with TestClient(app, base_url=origin, headers={"Remote-User": "owner", "Accept-Language": "ru"}) as client:
            page = client.get(PORTAL + "memory?lang=en")
            self.assertIn("<b>CLEAR</b>", page.text)
            self.assertEqual(page.headers["content-language"], "en")
            csrf = re.search(r'name="csrf" value="([^"]+)"', page.text)[1]
            data = {"revision": revision, "csrf": csrf, "confirmation": "ОЧИСТИТЬ"}
            wrong = client.post(PORTAL + "memory/clear", data=data)
            self.assertEqual(wrong.status_code, 400)
            self.assertIn("Type CLEAR exactly", wrong.text)
            bank.clear.assert_not_awaited()
            data["confirmation"] = "CLEAR"
            denied = client.post(PORTAL + "memory/clear", data=data, headers={"Origin": "https://foreign.test"})
            self.assertEqual(denied.status_code, 403)
            bank.clear.assert_not_awaited()
            self.assertEqual(client.post(PORTAL + "memory/clear", data=data, follow_redirects=False).status_code, 303)
            bank.clear.assert_awaited_once_with(revision)
