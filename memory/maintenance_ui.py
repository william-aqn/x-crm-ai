"""Owner-facing views of the private backup service; no Docker socket in Hindsight."""
from html import escape
import re

import httpx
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
    return "".join(f'<li><a href="{portal}backup/download/{escape(item["name"])}">Скачать ZIP</a>'
                   f'<span>{escape(item["name"])} · {archive_size(item["bytes"])}</span></li>'
                   for item in items if ARCHIVE_NAME.fullmatch(item["name"]))


def recovery_label(state):
    return {"checking": "Проверяем и распаковываем архив. Рабочие данные пока не меняются.",
            "ready": "Архив проверен. Ожидается подтверждение восстановления.",
            "queued": "Запуск восстановления…", "safety": "Создаём страховочную копию текущего стека…",
            "building": "Собираем сохранённую версию приложения…", "database": "Восстанавливаем данные в новые тома…",
            "switching": "Переключаем стек. Панель может временно отключиться.",
            "validating": "Проверяем запуск восстановленного стека…", "rollback": "Выполняем откат к прежнему состоянию…",
            "success": "Стек восстановлен и прошёл проверку запуска.",
            "rolled_back": "Восстановление не удалось. Прежний стек возвращён и проверен.",
            "rollback_failed": "Нужна помощь администратора: автоматический откат не завершён. Прежние тома и конфигурация сохранены.",
            "interrupted": "Задача прервана. Проверьте состояние стека и журнал контейнера восстановления.",
            "expired": "Срок подтверждения истёк. Временная распаковка удалена; можно проверить архив снова.",
            "failed": "Архив не прошёл подготовку или восстановление остановилось до переключения. Рабочие данные сохранены.",
            "cancelled": "Восстановление отменено."}.get(state.get("status"), "")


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
              "interrupted": "Создание прервано перезапуском. Автоматическая попытка будет повторена."}.get(last.get("status"), "Копирование ещё не запускалось.")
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
            "backup-schedule": "Ежедневно в 03:00 МСК (00:00 UTC). После простоя — пропущенная копия, при ошибке — повтор через час."
                if copies.get("schedule", {}).get("enabled") else "Автоматическое расписание не включено.",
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
<p class="model-note">{value("backup-schedule")}</p>
<p>{value("backup-count")}</p><p class="archive-name">{value("backup-latest")}</p>
<ul id="backup-downloads" class="backup-downloads">{archive_links(state['backup'].get('archives', []), portal)}</ul>
<p id="backup-live-status" role="status">{value("backup-status")}</p>
<form method="post" action="{portal}backup"><input type="hidden" name="csrf" value="{start_token}">
<button id="backup-start"{disabled}>Создать резервную копию</button></form>
<form class="retention-form" method="post" action="{portal}backup/retention">
<input type="hidden" name="csrf" value="{retention_token}"><label>Хранить локальных копий
<input id="backup-keep" type="number" name="keep" min="1" max="100" required value="{state["backup"]["keep"]}"{disabled}></label>
<label>Хранить в B2, дней
<input id="backup-b2-days" type="number" name="b2_retention_days" min="1" max="3650" required value="{state["backup"].get("b2_retention_days", 90)}"{disabled}></label>
<button id="backup-save" class="secondary"{disabled}>Сохранить сроки</button></form>
<p class="model-note">После успешной проверки новой копии старые ZIP удаляются до заданного лимита.
В B2 удаляются версии наших архивов старше указанного срока. Изменение настроек применяется при следующей успешной копии.
При ошибке копирования или отправки в B2 ротация не запускается. Пароль архива хранится отдельно на сервере.</p>
<p><a class="button secondary" href="{portal}backup/restore">Восстановить из резервной копии</a></p>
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
            link.textContent = 'Скачать ZIP';
            const text = document.createElement('span');
            text.textContent = item.name + ' · ' + item.size;
            row.append(link, text); return row;
          }));
        }
        const recovery = document.getElementById('recovery-summary');
        if (recovery) recovery.textContent = state.recovery || '';
      } else {
        const node = document.getElementById('server-backup-status');
        if (node) node.textContent = 'Не удалось обновить состояние сервера. Повторяем запрос…';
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
