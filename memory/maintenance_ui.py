"""Owner-facing views of the private backup service; no Docker socket in Hindsight."""
from html import escape
import re

import httpx
from panel_i18n import settings_text as tr
from starlette.responses import StreamingResponse

SOCKET = "/run/x-crm-ai-maintenance/control.sock"
ARCHIVE_NAME = re.compile(r"x-crm-ai-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}\.zip")


class MaintenanceClient:
    async def request(self, method, path, body=None):
        transport = httpx.AsyncHTTPTransport(uds=SOCKET)
        async with httpx.AsyncClient(transport=transport, base_url="http://maintenance", trust_env=False,
                                     timeout=60 if path == "/cloud" else 35) as client:
            return await client.request(method, path, json=body)

    async def snapshot(self):
        reply = await self.request("GET", "/status")
        reply.raise_for_status()
        return reply.json()

    async def download(self, name):
        if not ARCHIVE_NAME.fullmatch(name):
            raise FileNotFoundError("Unknown backup.")
        transport = httpx.AsyncHTTPTransport(uds=SOCKET)
        client = httpx.AsyncClient(transport=transport, base_url="http://maintenance", timeout=60, trust_env=False)
        try:
            response = await client.send(client.build_request("GET", "/archives/" + name), stream=True)
            if response.status_code == 404:
                raise FileNotFoundError("Unknown backup.")
            response.raise_for_status()
        except BaseException:
            await client.aclose()
            raise
        async def chunks():
            try:
                async for chunk in response.aiter_bytes(256 * 1024):
                    yield chunk
            finally:
                await response.aclose()
                await client.aclose()
        return StreamingResponse(chunks(), media_type="application/zip", headers={
            "Content-Disposition": f'attachment; filename="{name}"', "Content-Length": response.headers["content-length"],
            "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"})


def archive_links(items, portal):
    return "".join(f'<li><a href="{portal}backup/download/{escape(item["name"])}">{tr("backup.download")}</a>'
                   f'<span>{escape(item["name"])} · {archive_size(item["bytes"])}</span></li>'
                   for item in items if ARCHIVE_NAME.fullmatch(item["name"]))


def recovery_label(state):
    return tr({"checking": "recovery.checking",
            "ready": "recovery.ready",
            "queued": "recovery.queued", "safety": "recovery.safety",
            "building": "recovery.building", "database": "recovery.database",
            "switching": "recovery.switching",
            "validating": "recovery.validating", "rollback": "recovery.rollback",
            "success": "recovery.success",
            "rolled_back": "recovery.rolled_back",
            "rollback_failed": "recovery.rollback_failed",
            "interrupted": "recovery.interrupted",
            "expired": "recovery.expired",
            "failed": "recovery.failed",
            "cancelled": "recovery.cancelled"}.get(state.get("status"), ""))


def gib(value):
    return f"{value / 1024 ** 3:.1f} {tr('units.gib')}"


def archive_size(value):
    for unit in ("units.byte", "units.kib", "units.mib", "units.gib"):
        if value < 1024 or unit == "units.gib":
            return f"{value:.1f} {tr(unit)}"
        value /= 1024


def labels(state):
    host, copies = state["host"], state["backup"]
    cpu = tr("server.measuring") if host["cpu_percent"] is None else f'{host["cpu_percent"]:.1f}%'
    last = copies["last"]
    status = {"success": "backup.verified", "failed": "backup.failed",
              "interrupted": "backup.interrupted"}.get(last.get("status"), "backup.never_started")
    if copies["running"]:
        status = "backup.running"
    elif last.get("status") == "success" and last.get("uploaded"):
        status = "backup.uploaded"
    status = tr(status)
    finished = last.get("finished_utc")
    if finished and not copies["running"]:
        status += " " + finished[:19].replace("T", " ") + " UTC."
    return {"cpu": cpu, "cpu-detail": tr("server.load", count=host["cpu_count"]) + " / ".join(f"{n:.2f}" for n in host["load"]),
            "memory": f'{gib(host["memory_used"])} / {gib(host["memory_total"])}',
            "memory-detail": tr("server.memory_used", percent=100 * host["memory_used"] / host["memory_total"]),
            "disk": gib(host["disk_free"]), "disk-detail": tr("server.disk_free", total=gib(host["disk_total"])),
            "uptime": tr("server.uptime", days=host["uptime_seconds"] // 86400, hours=host["uptime_seconds"] % 86400 // 3600),
            "backup-count": tr("backup.count", count=copies["count"], size=archive_size(copies["bytes"])),
            "backup-latest": copies["latest"] or tr("backup.none"), "backup-status": status,
            "backup-schedule": tr("backup.daily")
                if copies.get("schedule", {}).get("enabled") else tr("backup.no_schedule"),
            "backup-storage": tr("backup.b2") if copies["b2_configured"] else tr("backup.local")}


def section(state, portal, start_token, retention_token):
    header = ('<section class="settings-section" id="server"><header class="section-head">'
              f'<p class="section-kicker"><span>03.</span> {tr("server.section")}</p><h2>{tr("server.heading")}</h2></header>'
              '<div class="section-body">')
    if state is None:
        return header + f'<p>{tr("server.unavailable")}</p></div></section>'
    data = labels(state)
    def value(key):
        return f'<span id="server-{key}">{escape(data[key])}</span>'
    cards = '<dl class="server-stats">' + "".join(
        f'<div><dt>{tr(title)}</dt><dd>{value(key)}</dd><dd class="metric-note">{value(key + "-detail")}</dd></div>'
        for title, key in (("server.cpu", "cpu"), ("server.memory", "memory"), ("server.space", "disk"))) + '</dl>'
    disabled = " disabled" if state["backup"]["running"] else ""
    return header + cards + f'''<p class="model-note">{tr("server.uptime_title")} {value("uptime")}{tr("server.refresh_interval")}</p>
<div class="backup-panel"><h3>{tr("backup.archive")}</h3><p class="model-note">{value("backup-storage")}</p>
<p class="model-note">{value("backup-schedule")}</p>
<p>{value("backup-count")}</p><p class="archive-name">{value("backup-latest")}</p>
<ul data-download-label="{tr('backup.download')}" id="backup-downloads" class="backup-downloads">{archive_links(state['backup'].get('archives', []), portal)}</ul>
<p data-retry-label="{tr('server.retry')}" id="backup-live-status" role="status">{value("backup-status")}</p>
<form method="post" action="{portal}backup"><input type="hidden" name="csrf" value="{start_token}">
<button id="backup-start"{disabled}>{tr("backup.create")}</button></form>
<form class="retention-form" method="post" action="{portal}backup/retention">
<input type="hidden" name="csrf" value="{retention_token}"><label>{tr("backup.keep_local")}
<input id="backup-keep" type="number" name="keep" min="1" max="100" required value="{state["backup"]["keep"]}"{disabled}></label>
<label>{tr("backup.keep_b2")}
<input id="backup-b2-days" type="number" name="b2_retention_days" min="1" max="3650" required value="{state["backup"].get("b2_retention_days", 90)}"{disabled}></label>
<button id="backup-save" class="secondary"{disabled}>{tr("backup.save_retention")}</button></form>
<p class="model-note">{tr("backup.retention_help")}</p>
<p><a class="button secondary" href="{portal}backup/restore">{tr("backup.restore")}</a></p>
<p id="recovery-summary" role="status">{escape(recovery_label(state.get('recovery', {})))}</p></div></div></section>'''


STATUS_POLL = """async function serverStatus() {
  try {
    if (!document.hidden) {
      const reply = await fetch('/settings/openai/server', {cache: 'no-store'});
      if (reply.ok) {
        const state = await reply.json();
        for (const [key, value] of Object.entries(state.labels)) {
          const node = document.getElementById('server-' + key);
          if (node) node.textContent = value;
        }
        for (const id of ['backup-start', 'backup-save', 'backup-keep', 'backup-b2-days']) {
          const node = document.getElementById(id);
          if (node) node.disabled = state.running;
        }
        const list = document.getElementById('backup-downloads');
        if (list && state.archives) {
          list.replaceChildren(...state.archives.map(item => {
            const row = document.createElement('li');
            const link = document.createElement('a');
            link.href = '/settings/openai/backup/download/' + encodeURIComponent(item.name);
            link.textContent = list.dataset.downloadLabel;
            const text = document.createElement('span');
            text.textContent = item.name + ' · ' + item.size;
            row.append(link, text); return row;
          }));
        }
        const recovery = document.getElementById('recovery-summary');
        if (recovery) recovery.textContent = state.recovery || '';
      } else {
        const node = document.getElementById('server-backup-status');
        if (node) node.textContent = document.getElementById('backup-live-status').dataset.retryLabel;
      }
    }
  } catch {}
  setTimeout(serverStatus, 5000);
}
setTimeout(serverStatus, 5000);"""

RESTORE_POLL = """async function restoreStatus() {
  try {
    const reply = await fetch(location.href, {cache: 'no-store'});
    if (reply.redirected) { location.assign('/settings/openai/'); return; }
    if (reply.ok) {
      const page = new DOMParser().parseFromString(await reply.text(), 'text/html');
      const main = page.querySelector('main');
      if (main) {
        document.querySelector('main').replaceWith(main);
        if (!main.querySelector('[data-restoring]')) return;
      }
    }
  } catch {}
  setTimeout(restoreStatus, 5000);
}
setTimeout(restoreStatus, 5000);"""
