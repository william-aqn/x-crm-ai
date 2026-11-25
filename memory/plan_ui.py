"""Owner settings for the Hindsight bank and OpenAI subscription."""
import asyncio
import base64
import hashlib
import hmac
import os
import re
import secrets
import signal
import subprocess
import tempfile
import time
from html import escape
from pathlib import Path

import httpx
from fastapi import APIRouter, HTTPException, Request
from hindsight_api.engine.providers.codex_llm import CodexLLM
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from panel_i18n import Message, language, settings_text as tr
from panel_i18n.web import PanelRoute, picker
from auth import request_origin
from bank_admin import BANK, COUNTERS
from model_settings import EFFORTS, PLAN_DISABLED_FILE, ModelChoice, available_models, saved_model
from maintenance_ui import (MaintenanceClient, STATUS_POLL, RESTORE_POLL, ARCHIVE_NAME, archive_size,
                            recovery_label, labels as server_labels, section as server_section)

PORTAL = "/settings/openai/"
DEVICE_URL = "https://auth.openai.com/codex/device"
ASSETS = Path(__file__).with_name("static")
SETTINGS_CSS = (ASSETS / "settings.css").read_text(encoding="utf-8")
REGION_ERROR = "openai.region_blocked"
ESCAPES = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
POLL = """async function update() {
  try {
    const reply = await fetch(location.href, {cache: "no-store"});
    if (reply.ok) {
      const page = new DOMParser().parseFromString(await reply.text(), "text/html");
      const main = page.querySelector("main[data-poll]");
      if (main) {
        document.querySelector("main").replaceWith(main);
        if (main.dataset.poll === "no") return;
      }
    }
  } catch {}
  setTimeout(update, 3000);
}
setTimeout(update, 2000);"""
POLL_HASH = base64.b64encode(hashlib.sha256(POLL.encode()).digest()).decode()
MODEL_FORM = """document.addEventListener("change", (event) => {
  if (event.target.id !== "model-id") return;
  const allowed = event.target.selectedOptions[0].dataset.efforts.split(" ");
  const effort = event.target.form.elements.effort;
  for (const option of effort.options) {
    option.hidden = option.disabled = !!option.value && !allowed.includes(option.value);
  }
  if (effort.selectedOptions[0]?.disabled || effort.selectedIndex < 0) effort.value = "";
});"""
MODEL_FORM_HASH = base64.b64encode(hashlib.sha256(MODEL_FORM.encode()).digest()).decode()
STATUS_POLL_HASH = base64.b64encode(hashlib.sha256(STATUS_POLL.encode()).digest()).decode()
RESTORE_POLL_HASH = base64.b64encode(hashlib.sha256(RESTORE_POLL.encode()).digest()).decode()
RESPONSE_HEADERS = {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": f"default-src 'none'; script-src 'sha256-{POLL_HASH}' 'sha256-{MODEL_FORM_HASH}' 'sha256-{STATUS_POLL_HASH}' 'sha256-{RESTORE_POLL_HASH}'; connect-src 'self'; "
                               "style-src 'unsafe-inline'; font-src 'self'; form-action 'self'; frame-ancestors 'none'"}


def settings_page(content, title="settings.title", status=200, pending=None, script=""):
    attributes = ' class="compact"' if pending is None else f' data-poll="{"yes" if pending else "no"}"'
    return HTMLResponse(f'<!doctype html><html lang="{language.get()}"><head><meta charset="utf-8">'
                        f'<meta name="viewport" content="width=device-width,initial-scale=1">'
                        f'<title>{escape(tr(title))} · x-crm-ai</title><style>{SETTINGS_CSS}</style></head>'
                        f'<body><main{attributes}>{picker(tr("common.language"))}{content}<footer class="footer">x-crm-ai / Hindsight'
                        ' · <a href="https://x-crm.in" target="_blank" rel="noopener noreferrer">x-crm.in</a></footer>'
                        f'</main>{script}</body></html>', status_code=status, headers=RESPONSE_HEADERS)


async def connectivity():
    try:
        async with httpx.AsyncClient(timeout=7, follow_redirects=False) as client:
            response = await client.get("https://api.openai.com/v1/models")
        if response.status_code == 401:
            return ""
        if response.status_code == 403 and "unsupported_country_region_territory" in response.text:
            return REGION_ERROR
        return Message("openai.http_error", {"status": response.status_code})
    except httpx.HTTPError:
        return "openai.unreachable"


async def verify_plan(directory, choice=None):
    choice = choice or ModelChoice.running()
    provider = CodexLLM(provider="openai-codex", api_key="", base_url="",
                        model=choice.model, reasoning_effort=choice.effort, codex_home=str(directory))
    try:
        result = await provider.call(messages=[{"role": "user", "content": "Reply only OK."}],
                                     max_completion_tokens=96, max_retries=1, scope="verification")
        if not result.content:
            raise ValueError("Empty model response.")
    finally:
        await provider.cleanup()


class PlanLogin:
    def __init__(self, home):
        self.home = home
        self.task = None
        self.code = ""
        self.has_url = False
        self.attempt = ""
        self.code_minutes = None
        self.renewing = False
        self.status = ""
        self.model_status = ""
        self.access = ""
        self.checked = 0.0
        self.restarting = False
        self.catalog = {}
        self.catalog_until = 0.0
        self.catalog_lock = asyncio.Lock()

    @property
    def busy(self):
        return self.restarting or self.renewing or (self.task is not None and not self.task.done())

    async def models(self):
        async with self.catalog_lock:
            if time.monotonic() >= self.catalog_until:
                try:
                    self.catalog = await asyncio.to_thread(available_models, self.home)
                except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
                    self.catalog = {}
                self.catalog_until = time.monotonic() + (300 if self.catalog else 15)
        return self.catalog

    def restart(self):
        self.restarting = True
        # Docker restarts only our Hindsight container and reloads its verified settings.
        asyncio.get_running_loop().call_later(3, os.kill, 1, signal.SIGTERM)

    def start_model_change(self, choice):
        if self.busy:
            return False
        self.code, self.has_url = "", False
        self.attempt = ""
        self.model_status = Message("model.checking", {"model": choice.model})
        self.task = asyncio.create_task(self.change_model(choice, ModelChoice.running()))
        return True

    def disconnect(self):
        if self.busy:
            return False
        (self.home / PLAN_DISABLED_FILE).touch(mode=0o600)
        (self.home / "auth.json").unlink(missing_ok=True)
        self.code, self.has_url, self.model_status = "", False, ""
        self.attempt = ""
        self.catalog, self.catalog_until = {}, 0.0
        self.status = "subscription.disconnecting"
        self.restart()
        return True

    async def change_model(self, choice, expected):
        try:
            async with asyncio.timeout(75):
                await verify_plan(self.home, choice)
        except Exception:
            self.model_status = "model.verification_failed"
            return
        try:
            choice.save(self.home, expected)
        except ValueError:
            self.model_status = "model.conflict"
            return
        except OSError:
            self.model_status = "model.save_failed"
            return
        self.model_status = "model.restarting"
        self.restart()

    async def network_status(self, fresh=False):
        if fresh or time.monotonic() - self.checked > 30:
            self.access = await connectivity()
            self.checked = time.monotonic()
        return self.access

    def start(self):
        if not self.busy:
            self.model_status = ""
            self.attempt = secrets.token_hex(16)
            self.code_minutes = None
            self.code, self.has_url, self.status = "", False, "auth.requesting_code"
            self.task = asyncio.create_task(self.run())

    async def renew_code(self, expected):
        if (self.restarting or self.renewing or expected != self.attempt or not self.code
                or not self.has_url or self.task is None or self.task.done()):
            return False
        self.renewing = True
        try:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
        finally:
            self.renewing = False
        self.start()
        return True

    async def device_login(self, directory):
        proc = await asyncio.create_subprocess_exec("/usr/local/bin/codex", "-c", 'cli_auth_credentials_store="file"',
            "login", "--device-auth", env={**os.environ, "CODEX_HOME": str(directory), "NO_COLOR": "1", "TERM": "dumb"},
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        try:
            async for raw in proc.stdout:
                line = ESCAPES.sub("", raw.decode(errors="replace")).strip()
                if DEVICE_URL in line:
                    self.has_url = True
                if match := re.search(r"\bexpires in ([1-9][0-9]*) minutes?\b", line, re.I):
                    self.code_minutes = int(match[1])
                if match := re.fullmatch(r"[A-Z0-9]{3,6}-[A-Z0-9]{3,6}", line):
                    self.code = match[0]
                    self.status = "auth.waiting"
                if "unsupported_country_region_territory" in line:
                    self.status = REGION_ERROR
            if await proc.wait():
                if self.status != REGION_ERROR:
                    self.status = "auth.denied"
                return False
            return True
        finally:
            # Stop the old poller before removing its temporary credentials or starting another login.
            if proc.returncode is None:
                proc.kill()
                await proc.wait()

    async def run(self):
        try:
            if error := await self.network_status(fresh=True):
                self.status = error
                return
            # The running grant stays intact until both the new login and a live model call succeed.
            with tempfile.TemporaryDirectory(prefix=".sign-in-", dir=self.home) as directory:
                new_home = Path(directory)
                async with asyncio.timeout(16 * 60):
                    if not await self.device_login(new_home):
                        return
                    self.code = ""
                    self.status = "auth.verifying"
                    await verify_plan(new_home, saved_model(self.home) or ModelChoice.running())
                credential = new_home / "auth.json"
                credential.chmod(0o600)
                os.replace(credential, self.home / "auth.json")
                (self.home / PLAN_DISABLED_FILE).unlink(missing_ok=True)
            self.status = "auth.connected"
            self.restart()
        except TimeoutError:
            self.status = "auth.expired"
        except Exception:
            self.status = "auth.verification_failed"
        finally:
            self.code, self.has_url = "", False


def portal(origin, bank, signing_key=Path("/run/secrets/pdf_ticket_key")):
    router = APIRouter(route_class=PanelRoute)
    owner_name = os.getenv("MCP_OWNER", "owner")
    flow = PlanLogin(Path(os.getenv("HINDSIGHT_API_LLM_CODEX_HOME", "/var/lib/hindsight/codex")))
    maintenance = MaintenanceClient()
    def control_plane(request):
        host = escape(request_origin(request, origin))
        return f'<a href="{host}:8443/banks/{BANK}">{tr("memory.control_plane")}</a>'

    def owner(request):
        if request.headers.get("remote-user") != owner_name:
            raise HTTPException(403)

    @router.get(PORTAL + "assets/{name}")
    async def asset(request: Request, name: str):
        owner(request)
        if name not in ("exo2-regular.woff2", "exo2-bold.woff2"):
            raise HTTPException(404)
        return FileResponse(ASSETS / name, media_type="font/woff2",
                            headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"})

    def form_token(request, expires, purpose="plan-form-v1"):
        message = f"{purpose}\n{request_origin(request, origin)}\n{owner_name}\n{expires}".encode()
        return f"{expires}." + hmac.digest(signing_key.read_bytes().strip(), message, "sha256").hex()

    def valid_form(request, token, purpose="plan-form-v1", lifetime=3600):
        # A browser can send null or omit Origin under its referrer policy. The
        # signed owner- and action-specific form token is required in every case.
        match = re.fullmatch(r"([0-9]{10})\.[0-9a-f]{64}", token) if isinstance(token, str) else None
        now = int(time.time())
        return (request.headers.get("origin") in (request_origin(request, origin), "null", None) and match
                and now < int(match[1]) <= now + lifetime
                and hmac.compare_digest(form_token(request, int(match[1]), purpose), token))

    def memory_page(content, status=200):
        return settings_page(f'<a href="{PORTAL}">{tr("settings.back")}</a>'
                             f'<header class="section-head"><p class="section-kicker">{tr("memory.storage_kicker")}</p>'
                             f'<h1>{tr("memory.title")}</h1></header>{content}', "memory.title", status)

    def try_again(message, status):
        return memory_page(f'<p>{escape(tr(message))}</p><a href="{PORTAL}memory">{tr("memory.refresh")}</a>', status)

    def model_purpose(choice):
        return f"model-form-v1/{choice.model}/{choice.effort or 'auto'}"

    def model_error(message, status):
        return settings_page(f'<h1>{tr("model.settings")}</h1><p>{escape(tr(message))}</p>'
                             f'<a href="{PORTAL}#model">{tr("model.back")}</a>', "model.settings", status)

    def subscription_error(message, status):
        return settings_page(f'<h1>{tr("subscription.title")}</h1><p>{escape(tr(message))}</p>'
                             f'<a href="{PORTAL}#subscription">{tr("subscription.settings")}</a>', "subscription.title", status)

    def backup_error(message, status):
        return settings_page(f'<h1>{tr("backup.title")}</h1><p>{escape(tr(message))}</p>'
                             f'<a href="{PORTAL}#server">{tr("server.back")}</a>', "backup.title", status)

    @router.get(PORTAL + "server")
    async def server_status(request: Request):
        owner(request)
        try:
            state = await maintenance.snapshot()
            return JSONResponse({"labels": server_labels(state), "running": state["backup"]["running"],
                "archives": [{"name": p["name"], "size": archive_size(p["bytes"])} for p in state["backup"].get("archives", [])],
                "recovery": recovery_label(state.get("recovery", {}))}, headers=RESPONSE_HEADERS)
        except (httpx.HTTPError, ValueError, KeyError):
            return JSONResponse({"error": "unavailable"}, status_code=503, headers=RESPONSE_HEADERS)

    async def backup_action(request, path, purpose):
        owner(request)
        async with request.form(max_files=0, max_fields=3) as fields:
            if not valid_form(request, fields.get("csrf"), purpose):
                return backup_error("forms.expired", 403)
            body = {}
            if path == "/retention":
                keep = fields.get("keep")
                if not isinstance(keep, str) or not re.fullmatch(r"[0-9]{1,3}", keep) or not 1 <= int(keep) <= 100:
                    return backup_error("backup.invalid_count", 400)
                body = {"keep": int(keep)}
                if "b2_retention_days" in fields:
                    days = fields.get("b2_retention_days")
                    if not isinstance(days, str) or not re.fullmatch(r"[0-9]{1,4}", days) or not 1 <= int(days) <= 3650:
                        return backup_error("backup.invalid_days", 400)
                    body["b2_retention_days"] = int(days)
        try:
            reply = await maintenance.request("POST", path, body)
            if reply.status_code == 409:
                return backup_error("backup.busy", 409)
            reply.raise_for_status()
        except httpx.HTTPError:
            return backup_error("backup.unavailable", 503)
        return RedirectResponse(PORTAL + "#server", status_code=303, headers=RESPONSE_HEADERS)

    @router.post(PORTAL + "backup")
    async def start_backup(request: Request):
        return await backup_action(request, "/backup", "create-backup-v1")

    @router.post(PORTAL + "backup/retention")
    async def save_retention(request: Request):
        return await backup_action(request, "/retention", "backup-retention-v1")

    @router.get(PORTAL + "backup/download/{name}")
    async def download_backup(request: Request, name: str):
        owner(request)
        try:
            return await maintenance.download(name)
        except FileNotFoundError:
            return backup_error("backup.not_found", 404)
        except httpx.HTTPError:
            return backup_error("backup.open_failed", 503)

    @router.get(PORTAL + "backup/restore")
    async def restore_page(request: Request, cloud: bool = False):
        owner(request)
        try:
            state = await maintenance.snapshot()
            active = state.get("recovery", {})
            if (active.get("status") in ("checking", "queued", "safety", "building", "database", "switching", "validating", "rollback")
                    or active.get("status") == "ready" and time.time() < active["expires"]):
                return RedirectResponse(PORTAL + "backup/restore/" + active["id"], status_code=303, headers=RESPONSE_HEADERS)
            items = [("local", p) for p in state["backup"].get("archives", [])]
            cloud_error = ""
            if cloud and state["backup"]["b2_configured"]:
                reply = await maintenance.request("GET", "/cloud")
                if reply.is_success:
                    items.extend(("cloud", p) for p in reply.json()["archives"])
                else:
                    cloud_error = f'<p role="status">{tr("restore.cloud_failed")}</p>'
        except (httpx.HTTPError, ValueError, KeyError):
            return backup_error("restore.list_failed", 503)
        csrf = form_token(request, int(time.time()) + 3600, "prepare-restore-v1")
        options = "".join(f'<option value="{source}/{p["name"]}">{"VPS" if source == "local" else "B2"} · '
                          f'{escape(p["name"])} · {archive_size(p["bytes"])}</option>'
                          for source, p in items if ARCHIVE_NAME.fullmatch(p["name"]))
        body = f'<h1>{tr("restore.full")}</h1><p>{tr("restore.select_help")}</p>'
        body += f'<p role="status">{escape(recovery_label(active))}</p>'
        if state["backup"]["b2_configured"]:
            body += f'<p><a href="{PORTAL}backup/restore?cloud=true">{tr("restore.refresh_cloud")}</a></p>' + cloud_error
        else:
            body += f'<p class="model-note">{tr("restore.local_only")}</p>'
        if options:
            body += f'<form method="post" action="{PORTAL}backup/restore/prepare"><input type="hidden" name="csrf" value="{csrf}">'
            body += f'<label>{tr("backup.archive")}<select name="archive" required>{options}</select></label><p><button>{tr("restore.verify")}</button></p></form>'
        else:
            body += f'<p>{tr("restore.no_archives")}</p>'
        return settings_page(body + f'<a href="{PORTAL}#server">{tr("server.back")}</a>', "restore.title")

    @router.post(PORTAL + "backup/restore/prepare")
    async def prepare_restore(request: Request):
        owner(request)
        async with request.form(max_files=0, max_fields=2) as fields:
            if not valid_form(request, fields.get("csrf"), "prepare-restore-v1"):
                return backup_error("restore.list_invalid", 403)
            selection = fields.get("archive", "")
            if not isinstance(selection, str) or "/" not in selection:
                return backup_error("restore.choose_from_list", 400)
            source, name = selection.split("/", 1)
            if source not in ("local", "cloud") or not ARCHIVE_NAME.fullmatch(name):
                return backup_error("restore.choose_from_list", 400)
        try:
            reply = await maintenance.request("POST", "/restore/prepare", {"source": source, "name": name})
            if reply.status_code == 409:
                return backup_error("restore.wait", 409)
            reply.raise_for_status()
            job = reply.json()["id"]
        except (httpx.HTTPError, KeyError):
            return backup_error("restore.check_failed", 503)
        return RedirectResponse(PORTAL + "backup/restore/" + job, status_code=303, headers=RESPONSE_HEADERS)

    @router.get(PORTAL + "backup/restore/{job}")
    async def restore_review(request: Request, job: str):
        owner(request)
        if not re.fullmatch(r"[0-9a-f]{32}", job):
            raise HTTPException(404)
        try:
            reply = await maintenance.request("GET", "/restore")
            reply.raise_for_status()
            state = reply.json()
        except (httpx.HTTPError, ValueError):
            return backup_error("restore.recovering", 503)
        if state.get("id") != job:
            return backup_error("restore.replaced", 409)
        body = f'<h1>{tr("restore.stack")}</h1><p class="archive-name">{escape(state["name"])}</p><p role="status">{escape(recovery_label(state))}</p>'
        status = state["status"]
        pending = status in ("checking", "queued", "safety", "building", "database", "switching", "validating", "rollback")
        if pending:
            body += f'<p data-restoring>{tr("restore.background")}</p>'
        if status == "ready":
            if time.time() > state["expires"]:
                body += f'<p>{tr("restore.expired")}</p>'
            else:
                csrf = form_token(request, min(state["expires"], int(time.time()) + 1800), "apply-restore-v1/" + job)
                cancel = form_token(request, int(time.time()) + 1800, "cancel-restore-v1/" + job)
                body += f'<dl><dt>{tr("restore.backup_date")}</dt><dd>{escape(state["created_utc"])}</dd><dt>{tr("restore.release")}</dt><dd>{escape(state["release"])}</dd></dl>'
                body += f'<section class="warning"><h2>{tr("restore.replace")}</h2><p>{tr("restore.warning")}</p><p>{tr("restore.safety_help")}</p><p>{tr("restore.config_help")}</p></section>'
                body += f'<form method="post" action="{PORTAL}backup/restore/{job}/apply"><input type="hidden" name="csrf" value="{csrf}">'
                body += f'<p><label>{tr("forms.type")} <b>{tr("restore.confirm_word")}</b><input name="confirmation" required autocomplete="off" spellcheck="false"></label></p><button>{tr("restore.full")}</button></form>'
                body += f'<form method="post" action="{PORTAL}backup/restore/{job}/cancel"><input type="hidden" name="csrf" value="{cancel}"><p><button class="secondary">{tr("common.cancel")}</button></p></form>'
        if state.get("safety"):
            body += f'<p>{tr("restore.safety_copy")} <a href="{PORTAL}backup/download/{escape(state["safety"])}">{tr("backup.download")}</a></p>'
        body += f'<p><a href="{PORTAL}#server">{tr("settings.open")}</a> · <a href="{PORTAL}backup/restore">{tr("restore.choose")}</a></p>'
        return settings_page(body, "restore.title", script=f'<script>{RESTORE_POLL}</script>' if pending else "")

    async def recovery_action(request, job, action):
        owner(request)
        if not re.fullmatch(r"[0-9a-f]{32}", job):
            raise HTTPException(404)
        async with request.form(max_files=0, max_fields=2) as fields:
            if not valid_form(request, fields.get("csrf"), f"{action}-restore-v1/" + job, 1800):
                return backup_error("restore.invalid_confirmation", 403)
            word = tr("restore.confirm_word")
            if action == "apply" and fields.get("confirmation") != word:
                return backup_error(Message("restore.word_error", {"word": word}), 400)
        try:
            reply = await maintenance.request("POST", "/restore/" + action, {"id": job})
            if reply.status_code in (400, 409):
                return backup_error("restore.state_changed", 409)
            reply.raise_for_status()
        except httpx.HTTPError:
            return backup_error("restore.uncertain", 503)
        return RedirectResponse(PORTAL + "backup/restore/" + job, status_code=303, headers=RESPONSE_HEADERS)

    @router.post(PORTAL + "backup/restore/{job}/apply")
    async def apply_restore(request: Request, job: str):
        return await recovery_action(request, job, "apply")

    @router.post(PORTAL + "backup/restore/{job}/cancel")
    async def cancel_restore(request: Request, job: str):
        return await recovery_action(request, job, "cancel")

    def model_form(request, current, catalog):
        models = "".join(
            f'<option value="{model}" data-efforts="{" ".join(levels)}"'
            f'{" selected" if model == current.model else ""}>{model}</option>'
            for model, levels in catalog.items()
        )
        if current.model not in catalog:
            models = f'<option value="" data-efforts="" disabled selected>{tr("model.choose")}</option>' + models
        supported = catalog.get(current.model, ())
        efforts = "".join(
            f'<option value="{level}"{" hidden disabled" if level not in supported else ""}'
            f'{" selected" if level == current.effort and level in supported else ""}>{level}</option>'
            for level in EFFORTS
        )
        csrf = form_token(request, int(time.time()) + 3600, model_purpose(current))
        return f"""<form method="post" action="{PORTAL}model">
<input type="hidden" name="csrf" value="{csrf}">
<div class="model-fields">
<label>{tr('model.name')} <select id="model-id" name="model" required>{models}</select></label>
<label>{tr('model.effort')} <select name="effort"><option value="">{tr('model.default_effort')}</option>{efforts}</select></label>
</div><p class="model-note">{tr('model.verification_help')}</p>
<button>{tr('model.apply')}</button></form>"""

    @router.get(PORTAL)
    async def page(request: Request):
        owner(request)
        error = await flow.network_status()
        active = os.getenv("HINDSIGHT_API_LLM_PROVIDER") == "openai-codex"
        current = ModelChoice.running()
        catalog = await flow.models() if active and not flow.busy else {}
        pending = flow.busy
        mode = ("openai.offline" if error else "subscription.connected") if active else "memory.local"
        if not active and (flow.home / PLAN_DISABLED_FILE).exists():
            mode = "subscription.disconnected"
        status = escape(tr(flow.status or error))
        token = form_token(request, int(time.time()) + 3600)
        start_label = "auth.new_code" if flow.attempt else "subscription.connect"
        control = (f'<form method="post" action="{PORTAL}start"><input type="hidden" name="csrf" value="{token}">'
                   f'<button>{tr(start_label)}</button></form>')
        if active:
            disconnect_token = form_token(request, int(time.time()) + 3600, "disconnect-plan-v1")
            control += (f'<form method="post" action="{PORTAL}disconnect">'
                        f'<input type="hidden" name="csrf" value="{disconnect_token}">'
                        f'<button class="secondary">{tr("subscription.disconnect")}</button></form>')
        control = f'<div class="plan-actions">{control}</div>'
        if pending:
            control = ""
            if flow.code and flow.has_url:
                renew_token = form_token(request, int(time.time()) + 3600, "renew-plan-v1/" + flow.attempt)
                lifetime = f'<p>{tr("auth.code_lifetime", minutes=flow.code_minutes)}</p>' if flow.code_minutes else ""
                control = (f'<p><a href="{DEVICE_URL}" target="_blank" rel="noopener noreferrer">{tr("auth.open")}</a></p>'
                           f'<p>{tr("auth.code")} <strong class="device-code">{escape(flow.code)}</strong></p>'
                           f'{lifetime}<p>{tr("auth.code_help")}</p>'
                           f'<form method="post" action="{PORTAL}new-code">'
                           f'<input type="hidden" name="attempt" value="{flow.attempt}">'
                           f'<input type="hidden" name="csrf" value="{renew_token}">'
                           f'<button>{tr("auth.new_code")}</button></form>')
        if active:
            model_section = (f'<dl class="model-current"><div><dt>{tr("model.current")}</dt><dd>{escape(current.model)}</dd></div>'
                             f'<div><dt>{tr("model.effort")}</dt><dd>{escape(current.effort_label())}</dd></div></dl>')
            if flow.model_status:
                model_section += f'<p role="status">{escape(tr(flow.model_status))}</p>'
            if not pending:
                model_section += (model_form(request, current, catalog) if catalog else
                                  f"<p>{tr('model.catalog_unavailable')}</p>")
        else:
            model_section = f"<p>{tr('model.connect_first')}</p>"
        script = f"<script>{MODEL_FORM}</script><script>{STATUS_POLL}</script>" + (f"<script>{POLL}</script>" if pending else "")
        try:
            server = await maintenance.snapshot()
        except (httpx.HTTPError, ValueError, KeyError):
            server = None
        server_html = server_section(server, PORTAL,
            form_token(request, int(time.time()) + 3600, "create-backup-v1"),
            form_token(request, int(time.time()) + 3600, "backup-retention-v1"))
        try:
            state = await bank.snapshot()
            counts = '<dl class="stats">' + "".join(
                f'<div><dt>{tr(label)}</dt><dd>{escape(str(state[name]))}</dd></div>'
                for name, label in (("documents", "memory.documents"), ("files", "memory.files"),
                                    ("facts", "memory.facts"), ("observations", "memory.observations"))) + '</dl>'
        except Exception:
            counts = f"<p>{tr('memory.unavailable')}</p>"
        body = f"""<header class="masthead"><div><p class="eyebrow">{tr('settings.heading')}</p>
<h1>x-crm-ai</h1><p>{tr('memory.title')}</p></div><span class="brand-mark">Hindsight</span></header>
<nav class="section-nav" aria-label="{tr('nav.sections')}"><a href="#memory"><span>00.</span>{tr('nav.memory')}</a>
<a href="#subscription"><span>01.</span>{tr('nav.subscription')}</a><a href="#model"><span>02.</span>{tr('model.name')}</a>
<a href="#server"><span>03.</span>{tr('nav.server')}</a><a href="/board/"><span>04.</span>{tr('nav.today')}</a></nav>
<section class="settings-section" id="memory"><header class="section-head">
<p class="section-kicker"><span>00.</span> {tr('memory.section')}</p><h2>{tr('memory.title')}</h2></header>
<div class="section-body">{counts}<div class="memory-actions">
<form method="get" action="{PORTAL}memory"><button class="secondary">{tr('memory.manage')}</button></form>
{control_plane(request)}</div></div></section>
<section class="settings-section" id="subscription"><header class="section-head">
<p class="section-kicker"><span>01.</span> {tr('subscription.section')}</p><h2>{tr('subscription.heading')}</h2></header>
<div class="section-body"><div class="console"><div class="console-bar">
<span class="console-lights" aria-hidden="true"><i></i><i></i><i></i></span>ChatGPT / Hindsight</div>
<div class="console-body"><p class="status">{tr(mode)}</p><p class="notice" role="status">{status}</p>{control}</div></div>
<details class="help"><summary>{tr('subscription.help')}</summary><p>{tr('subscription.device_help')}</p><p>{tr('subscription.disconnect_help')}</p></details></div></section>
<section class="settings-section" id="model"><header class="section-head">
<p class="section-kicker"><span>02.</span> {tr('model.section')}</p><h2>{tr('model.heading')}</h2></header>
<div class="section-body">{model_section}</div></section>{server_html}"""
        return settings_page(body, pending=pending, script=script)

    @router.post(PORTAL + "model")
    async def change(request: Request):
        owner(request)
        current = ModelChoice.running()
        async with request.form(max_files=0, max_fields=3) as fields:
            if not valid_form(request, fields.get("csrf"), model_purpose(current)):
                return model_error("forms.expired", 403)
            model, effort = fields.get("model"), fields.get("effort")
        if os.getenv("HINDSIGHT_API_LLM_PROVIDER") != "openai-codex":
            return model_error("subscription.required", 409)
        if flow.busy:
            return model_error("model.wait", 409)
        catalog = await flow.models()
        if not catalog:
            return model_error("model.load_failed", 503)
        if (not isinstance(model, str) or model not in catalog or not isinstance(effort, str)
                or (effort and effort not in catalog[model])):
            return model_error("model.invalid_choice", 400)
        choice = ModelChoice(model, effort or None)
        if choice == current:
            flow.model_status = "model.unchanged"
        elif not flow.start_model_change(choice):
            return model_error("model.wait", 409)
        return RedirectResponse(PORTAL + "#model", status_code=303, headers=RESPONSE_HEADERS)

    @router.post(PORTAL + "start")
    async def start(request: Request):
        owner(request)
        async with request.form(max_files=0, max_fields=1) as fields:
            if valid_form(request, fields.get("csrf", "")):
                flow.start()
                return RedirectResponse(PORTAL, status_code=303, headers=RESPONSE_HEADERS)
        return subscription_error("subscription.reopen", 403)

    @router.post(PORTAL + "new-code")
    async def new_code(request: Request):
        owner(request)
        async with request.form(max_files=0, max_fields=2) as fields:
            attempt = fields.get("attempt", "")
            if (not isinstance(attempt, str) or not re.fullmatch(r"[0-9a-f]{32}", attempt)
                    or not valid_form(request, fields.get("csrf"), "renew-plan-v1/" + attempt)):
                return subscription_error("forms.expired", 403)
        if not await flow.renew_code(attempt):
            return subscription_error("auth.attempt_changed", 409)
        return RedirectResponse(PORTAL, status_code=303, headers=RESPONSE_HEADERS)

    @router.post(PORTAL + "disconnect")
    async def disconnect(request: Request):
        owner(request)
        async with request.form(max_files=0, max_fields=1) as fields:
            if not valid_form(request, fields.get("csrf"), "disconnect-plan-v1"):
                return subscription_error("forms.expired", 403)
        try:
            if not flow.disconnect():
                return subscription_error("subscription.wait", 409)
        except OSError:
            return subscription_error("subscription.remove_failed", 503)
        return RedirectResponse(PORTAL, status_code=303, headers=RESPONSE_HEADERS)

    @router.get(PORTAL + "memory")
    async def memory_settings(request: Request):
        owner(request)
        try:
            state = await bank.snapshot()
        except Exception:
            return try_again("memory.read_failed", 503)
        summary = "".join(f"<dt>{tr(label)}</dt><dd>{state[key]}</dd>" for key, label in COUNTERS.items())
        body = f"<p>{tr('memory.bank')} <strong>{BANK}</strong></p><dl>{summary}</dl><p>{control_plane(request)}</p>"
        if state["busy"]:
            return memory_page(body + f"<p>{tr('memory.busy')}</p>")
        if not any(state[key] for key in COUNTERS):
            return memory_page(body + f"<p>{tr('memory.empty')}</p>")
        revision = state["revision"]
        csrf = form_token(request, int(time.time()) + 300, "clear-bank-v1/" + revision)
        return memory_page(body + f"""<section class="warning"><h2>{tr('memory.clear_title')}</h2>
<p>{tr('memory.clear_warning')}</p></section>
<form method="post" action="{PORTAL}memory/clear"><input type="hidden" name="revision" value="{revision}">
<input type="hidden" name="csrf" value="{csrf}"><p><label>{tr('forms.confirm_type')} <b>{tr('memory.confirm_word')}</b><br>
<input name="confirmation" required autocomplete="off" spellcheck="false"></label></p>
<button type="submit">{tr('memory.clear_action')}</button></form>""")

    @router.post(PORTAL + "memory/clear")
    async def clear_memory(request: Request):
        owner(request)
        async with request.form(max_files=0, max_fields=3) as fields:
            revision = fields.get("revision", "")
            if (not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{64}", revision)
                    or not valid_form(request, fields.get("csrf"), "clear-bank-v1/" + revision, 300)):
                return try_again("memory.invalid_confirmation", 403)
            word = tr("memory.confirm_word")
            if fields.get("confirmation") != word:
                return try_again(Message("memory.word_error", {"word": word}), 400)
        try:
            cleared = await bank.clear(revision)
        except Exception:
            return try_again("memory.verify_failed", 503)
        if not cleared:
            return try_again("memory.bank_changed", 409)
        return RedirectResponse(PORTAL + "memory", status_code=303, headers=RESPONSE_HEADERS)
    return router
