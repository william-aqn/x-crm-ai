import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from starlette.testclient import TestClient

from model_settings import EFFORT_ENV, MODEL_ENV, MODEL_FILE, ModelChoice, apply_saved_model, available_models, saved_model
from plan_ui import PORTAL, PlanLogin, portal, verify_plan


class ModelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.old = ModelChoice("gpt-5.6-luna", None)
        self.new = ModelChoice("gpt-6-luna", "high")
        self.enterContext(patch.dict(os.environ, {MODEL_ENV: self.old.model, EFFORT_ENV: "",
            "HINDSIGHT_API_LLM_PROVIDER": "openai-codex", "HINDSIGHT_API_LLM_CODEX_HOME": str(self.home)}))

    def test_catalog_uses_visible_models_and_direct_response_efforts(self):
        entries = [{"slug": self.new.model, "visibility": "list", "supported_reasoning_levels":
                   [{"effort": "high"}, {"effort": "ultra"}]},
                   {"slug": "hidden", "visibility": "hide"}, {"slug": "<html>", "visibility": "list"}]
        with patch("model_settings.subprocess.run", return_value=SimpleNamespace(stdout=json.dumps({"models": entries}))) as run:
            self.assertEqual(available_models(self.home), {self.new.model: ("high",)})
            self.assertEqual(run.call_args.kwargs["env"]["CODEX_HOME"], str(self.home))

    async def test_verify_passes_both_parameters_to_the_real_provider_interface(self):
        provider = AsyncMock()
        provider.call.return_value = SimpleNamespace(content="OK")
        with patch("plan_ui.CodexLLM", return_value=provider) as build:
            await verify_plan(self.home, self.new)
        self.assertEqual(build.call_args.kwargs["model"], self.new.model)
        self.assertEqual(build.call_args.kwargs["reasoning_effort"], "high")
        provider.cleanup.assert_awaited_once()

    async def test_failure_keeps_working_choice_and_success_survives_startup(self):
        self.old.save(self.home, self.old)
        previous = (self.home / MODEL_FILE).read_bytes()
        flow = PlanLogin(self.home)
        with patch("plan_ui.verify_plan", new=AsyncMock(side_effect=RuntimeError)), patch.object(flow, "restart") as restart:
            self.assertTrue(flow.start_model_change(self.new))
            self.assertFalse(flow.start_model_change(self.new))
            self.assertFalse(flow.restarting)
            await flow.task
            restart.assert_not_called()
        self.assertEqual((self.home / MODEL_FILE).read_bytes(), previous)
        self.assertEqual(flow.model_status, "model.verification_failed")
        with patch("plan_ui.verify_plan", new=AsyncMock()) as verify, patch.object(flow, "restart") as restart:
            self.assertTrue(flow.start_model_change(self.new))
            await flow.task
            verify.assert_awaited_once_with(self.home, self.new)
            restart.assert_called_once()
        self.assertEqual(saved_model(self.home), self.new)
        env = {"HINDSIGHT_API_LLM_PROVIDER": "openai-codex"}
        apply_saved_model(self.home, env)
        self.assertEqual((env[MODEL_ENV], env[EFFORT_ENV]), (self.new.model, "high"))
        with self.assertRaises(ValueError):
            self.old.save(self.home, self.old)
        self.assertEqual(saved_model(self.home), self.new)
        self.old.save(self.home, self.new)
        apply_saved_model(self.home, env)
        self.assertNotIn(EFFORT_ENV, env)
        local = {"HINDSIGHT_API_LLM_PROVIDER": "none"}
        apply_saved_model(self.home, local)
        self.assertNotIn(MODEL_ENV, local)

    def test_owner_form_and_stale_or_unavailable_choices(self):
        app = FastAPI()
        key = self.home / "key"
        key.write_bytes(b"test-only")
        origin = "https://mcp.example.test"
        app.include_router(portal(origin, AsyncMock(), key))
        owner = {"Remote-User": "owner", "Origin": origin}
        choices = {self.old.model: ("low", "medium"), self.new.model: ("medium", "high")}
        with TestClient(app) as client, patch("plan_ui.available_models", return_value=choices) as load, \
                patch("plan_ui.connectivity", new=AsyncMock(return_value="")), \
                patch("plan_ui.PlanLogin.start_model_change", return_value=True) as change:
            self.assertEqual(client.get(PORTAL).status_code, 403)
            load.assert_not_called()
            page = client.get(PORTAL, headers=owner).text
            self.assertIn("medium (по умолчанию модели)", page)
            self.assertIn(f'value="{self.new.model}" data-efforts="medium high"', page)
            self.assertNotIn("ultra", page)
            login_csrf = re.search(r'name="csrf" value="([^"]+)"', page)[1]
            token = re.search(r'action="/settings/openai/model">\s*<input type="hidden" name="csrf" value="([^"]+)"', page)[1]
            data = {"csrf": token, "model": self.new.model, "effort": "high"}
            url = PORTAL + "model"
            for headers, changes, status in [
                ({}, {}, 403), ({**owner, "Origin": "https://foreign.test"}, {}, 403),
                (owner, {"csrf": login_csrf}, 403), (owner, {"model": "unknown"}, 400),
                (owner, {"effort": "ultra"}, 400), (owner, {"model": self.old.model, "effort": "high"}, 400),
            ]:
                self.assertEqual(client.post(url, data={**data, **changes}, headers=headers).status_code, status)
            with patch.dict(os.environ, {EFFORT_ENV: "low"}):
                self.assertEqual(client.post(url, data=data, headers=owner).status_code, 403)
            unchanged = {**data, "model": self.old.model, "effort": ""}
            self.assertEqual(client.post(url, data=unchanged, headers=owner, follow_redirects=False).status_code, 303)
            change.assert_not_called()
            reply = client.post(url, data=data, headers={**owner, "Origin": "null"}, follow_redirects=False)
            self.assertEqual((reply.status_code, reply.headers["location"]), (303, PORTAL + "#model"))
            change.assert_called_once_with(self.new)
            load.assert_called_once()
            with patch.dict(os.environ, {"HINDSIGHT_API_LLM_PROVIDER": "none"}):
                self.assertNotIn('id="model-id"', client.get(PORTAL, headers=owner).text)
                self.assertEqual(client.post(url, data=data, headers=owner).status_code, 409)
