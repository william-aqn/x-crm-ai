"""Owner-facing views of the private backup service; no Docker socket in Hindsight."""
from html import escape

import httpx

SOCKET = "/run/x-crm-ai-maintenance/control.sock"


class MaintenanceClient:
    async def request(self, method, path, body=None):
        transport = httpx.AsyncHTTPTransport(uds=SOCKET)
        async with httpx.AsyncClient(transport=transport, base_url="http://maintenance", timeout=3) as client:
            return await client.request(method, path, json=body)

    async def snapshot(self):
        reply = await self.request("GET", "/status")
        reply.raise_for_status()
        return reply.json()


def gib(value):
    return f"{value / 1024 ** 3:.1f} ГиБ"


def archive_size(value):
    for unit in ("Б", "КиБ", "МиБ", "ГиБ"):
        if value < 1024 or unit == "ГиБ":
            return f"{value:.1f} {unit}"
        value /= 1024


def labels(state):
    host, copies = state["host"], state["backup"]
    cpu = "Измеряем…" if host["cpu_percent"] is None else f'{host["cpu_percent"]:.1f}%'
    last = copies["last"]
    status = {"success": "Последняя копия проверена.", "failed": "Копия не завершена. Проверьте журнал службы резервного копирования.",
              "interrupted": "Создание прервано перезапуском. Запустите копирование снова."}.get(last.get("status"), "Копирование ещё не запускалось из панели.")
    if copies["running"]:
        status = "Создаём и проверяем архив. Эту страницу можно закрыть."
    elif last.get("status") == "success" and last.get("uploaded"):
        status = "Последняя копия проверена и отправлена в B2."
    finished = last.get("finished_utc")
    if finished and not copies["running"]:
        status += " " + finished[:19].replace("T", " ") + " UTC."
    return {"cpu": cpu, "cpu-detail": f'{host["cpu_count"]} vCPU · нагрузка 1 / 5 / 15 мин: ' + " / ".join(f"{n:.2f}" for n in host["load"]),
            "memory": f'{gib(host["memory_used"])} / {gib(host["memory_total"])}',
            "memory-detail": f'{100 * host["memory_used"] / host["memory_total"]:.1f}% занято · без файлового кеша',
            "disk": gib(host["disk_free"]), "disk-detail": f'свободно из {gib(host["disk_total"])} на диске копий',
            "uptime": f'{host["uptime_seconds"] // 86400} д. {host["uptime_seconds"] % 86400 // 3600} ч.',
            "backup-count": f'{copies["count"]} шт. · {archive_size(copies["bytes"])}',
            "backup-latest": copies["latest"] or "Копий пока нет", "backup-status": status,
            "backup-storage": "Локально и в B2" if copies["b2_configured"] else "Локально на основном VPS · B2 не настроен"}


def section(state, portal, start_token, retention_token):
    header = ('<section class="settings-section" id="server"><header class="section-head">'
              '<p class="section-kicker"><span>03.</span> / Сервер</p><h2>Ресурсы и резервные копии</h2></header>'
              '<div class="section-body">')
    if state is None:
        return header + '<p>Служба резервного копирования временно недоступна. Обновите страницу позже.</p></div></section>'
    data = labels(state)
    def value(key):
        return f'<span id="server-{key}">{escape(data[key])}</span>'
    cards = '<dl class="server-stats">' + "".join(
        f'<div><dt>{title}</dt><dd>{value(key)}</dd><dd class="metric-note">{value(key + "-detail")}</dd></div>'
        for title, key in (("Загрузка CPU", "cpu"), ("Память VPS", "memory"), ("Свободное место", "disk"))) + '</dl>'
    disabled = " disabled" if state["backup"]["running"] else ""
    return header + cards + f'''<p class="model-note">Время работы VPS: {value("uptime")}. Показатели обновляются каждые 5 секунд.</p>
<div class="backup-panel"><h3>Резервная копия</h3><p class="model-note">{value("backup-storage")}</p>
<p>{value("backup-count")}</p><p class="archive-name">{value("backup-latest")}</p>
<p id="backup-live-status" role="status">{value("backup-status")}</p>
<form method="post" action="{portal}backup"><input type="hidden" name="csrf" value="{start_token}">
<button id="backup-start"{disabled}>Создать резервную копию</button></form>
<form class="retention-form" method="post" action="{portal}backup/retention">
<input type="hidden" name="csrf" value="{retention_token}"><label>Хранить локальных копий
<input id="backup-keep" type="number" name="keep" min="1" max="100" required value="{state["backup"]["keep"]}"{disabled}></label>
<button id="backup-save" class="secondary"{disabled}>Сохранить лимит</button></form>
<p class="model-note">После успешной проверки новой копии старые ZIP удаляются до заданного лимита.
При ошибке копирования или отправки в B2 ротация не запускается. Пароль архива хранится отдельно на сервере.</p></div></div></section>'''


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
        for (const id of ['backup-start', 'backup-save', 'backup-keep']) {
          const node = document.getElementById(id);
          if (node) node.disabled = state.running;
        }
      } else {
        const node = document.getElementById('server-backup-status');
        if (node) node.textContent = 'Не удалось обновить состояние сервера. Повторяем запрос…';
      }
    }
  } catch {}
  setTimeout(serverStatus, 5000);
}
setTimeout(serverStatus, 5000);"""
