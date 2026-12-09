#!/usr/bin/python3
"""Private Unix-socket service for host metrics and verified recovery backups."""
import json
import os
import shutil
import socketserver
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import backup
import recovery
from container_stats import ContainerStats

SOCKET = Path("/run/x-crm-ai-maintenance/control.sock")
FOLDER = Path("/var/backups/x-crm-ai")
CONFIG = Path("/etc/x-crm-ai-backup")


write_json = backup.write_json


class HostStats:
    def __init__(self, proc=Path("/host/proc"), disk=FOLDER):
        self.proc, self.disk = proc, disk
        self.previous = None
        self.cpu_percent = None
        self.sampled = 0
        self.lock = threading.Lock()

    def snapshot(self):
        with self.lock:
            rows = (self.proc / "stat").read_text().splitlines()
            values = [int(n) for n in rows[0].split()[1:9]]
            total, idle = sum(values), values[3] + values[4]
            now = time.monotonic()
            if now - self.sampled >= 1:
                if self.previous and total > self.previous[0]:
                    self.cpu_percent = round(max(0, min(100, 100 *
                        (1 - (idle - self.previous[1]) / (total - self.previous[0])))), 1)
                self.previous, self.sampled = (total, idle), now
            memory = {line.split(":")[0]: int(line.split()[1]) * 1024
                      for line in (self.proc / "meminfo").read_text().splitlines() if ":" in line}
            disk = shutil.disk_usage(self.disk)
            return {"cpu_percent": self.cpu_percent,
                    "cpu_count": sum(row.startswith("cpu") and row[3:4].isdigit() for row in rows),
                    "load": [float(n) for n in (self.proc / "loadavg").read_text().split()[:3]],
                    "memory_total": memory["MemTotal"],
                    "memory_used": memory["MemTotal"] - memory["MemAvailable"],
                    "disk_total": disk.total, "disk_free": disk.free,
                    "uptime_seconds": int(float((self.proc / "uptime").read_text().split()[0]))}


class Manager:
    def __init__(self, folder=FOLDER, config_dir=CONFIG, stats=None):
        self.folder, self.config = folder, config_dir
        self.stats = stats or HostStats(disk=folder)
        self.containers = ContainerStats()
        self.mutex = threading.Lock()
        self.running = False
        self.recovery = recovery.Recovery(folder, config_dir)
        self.history = folder / ".last-backup.json"
        self.last = json.loads(self.history.read_text()) if self.history.exists() else {}
        if self.last.get("status") == "running":
            self.last = {"status": "interrupted", "finished_utc": datetime.now(timezone.utc).isoformat()}
            write_json(self.history, self.last)
        self.schedule_file = folder / ".backup-schedule.json"
        self.schedule = json.loads(self.schedule_file.read_text()) if self.schedule_file.exists() else {}
        if not self.schedule and self.last.get("status") == "success" and self.last.get("started_utc"):
            self.schedule["last_success_utc"] = self.last["started_utc"]
        self.scheduler_enabled = False

    def next_backup(self, now):
        """Called under mutex. One successful snapshot per UTC day; retry failures hourly."""
        due = now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        success = self.schedule.get("last_success_utc")
        if success and datetime.fromisoformat(success) >= due:
            return due + timedelta(days=1)
        attempt = self.schedule.get("last_attempt_utc")
        return max(due, datetime.fromisoformat(attempt) + timedelta(hours=1)) if attempt else due

    def locked(self):
        try:
            with backup.lock_backups(self.folder):
                return False
        except BlockingIOError:
            return True

    def snapshot(self):
        with self.mutex:
            settings = backup.load_settings(self.config / "settings.json")
            items = []
            for path in backup.archives(self.folder):
                try:
                    items.append({"name": path.name, "bytes": path.stat().st_size})
                except FileNotFoundError:
                    pass  # Rotation may have completed between directory enumeration and stat.
            return {"host": self.stats.snapshot(), "recovery": self.recovery.snapshot(), "backup": {
                "running": self.running or self.locked(), "keep": settings["keep"],
                "b2_retention_days": settings["b2_retention_days"],
                "schedule": {"enabled": self.scheduler_enabled, "daily_utc": "00:00",
                             "next_run_utc": self.next_backup(datetime.now(timezone.utc)).isoformat()},
                "count": len(items), "bytes": sum(p["bytes"] for p in items), "archives": items,
                "latest": items[0]["name"] if items else None,
                "last": dict(self.last), "b2_configured": (self.config / "b2.env").is_file()}}

    def set_retention(self, keep, b2_retention_days=None):
        backup.retention(keep)
        if b2_retention_days is not None:
            backup.cloud_retention(b2_retention_days)
        with self.mutex, backup.lock_backups(self.folder):
            settings = backup.load_settings(self.config / "settings.json")
            settings["keep"] = keep
            if b2_retention_days is not None:
                settings["b2_retention_days"] = b2_retention_days
            write_json(self.config / "settings.json", settings)

    def start(self, scheduled=False, now=None):
        now = now or datetime.now(timezone.utc)
        with self.mutex:
            if scheduled and self.next_backup(now) > now:
                return False
            if self.running:
                raise BlockingIOError("A backup is already running.")
            handle = backup.lock_backups(self.folder)
            try:
                self.last = {"status": "running", "started_utc": now.isoformat(),
                             "trigger": "schedule" if scheduled else "manual"}
                write_json(self.history, self.last)
                self.schedule["last_attempt_utc"] = now.isoformat()
                write_json(self.schedule_file, self.schedule)
                self.running = True
                worker = threading.Thread(target=self.run, args=(handle,), daemon=True)
                worker.start()
            except BaseException:
                self.running = False
                handle.close()
                raise
            return True

    def run(self, handle):
        result = dict(self.last)
        try:
            settings = backup.load_settings(self.config / "settings.json")
            password = (self.config / "zip.password").read_bytes().rstrip(b"\r\n")
            if not password:
                raise ValueError("Empty backup password.")
            b2 = self.config / "b2.env"
            path = backup.create_and_rotate(self.folder, password, settings["keep"],
                backup.config(b2) if b2.is_file() else None, settings["b2_retention_days"])
            result.update(status="success", archive=path.name, size=path.stat().st_size, uploaded=b2.is_file())
        except Exception as error:
            # Neither command output nor credentials are exposed to the browser or container logs.
            print(f"Backup or retention failed ({type(error).__name__}).", flush=True)
            result.update(status="failed")
        finally:
            result["finished_utc"] = datetime.now(timezone.utc).isoformat()
            with self.mutex:
                self.last = result
                try:
                    if result["status"] == "success":
                        self.schedule["last_success_utc"] = result["started_utc"]
                        write_json(self.schedule_file, self.schedule)
                    write_json(self.history, result)
                finally:
                    self.running = False
                    handle.close()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, value):
        payload = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.path == "/restore":
            return self.reply(200, self.server.manager.recovery.snapshot())
        if self.path == "/cloud":
            try:
                path = self.server.manager.config / "b2.env"
                self.reply(200, {"archives": recovery.cloud_archives(backup.config(path)) if path.is_file() else [],
                                 "configured": path.is_file()})
            except Exception:
                self.reply(503, {"error": "cloud_unavailable"})
            return
        if self.path.startswith("/archives/"):
            try:
                handle = backup.open_archive(self.server.manager.folder, self.path.removeprefix("/archives/"))
            except FileNotFoundError:
                return self.reply(404, {"error": "not_found"})
            with handle:
                self.connection.settimeout(60)
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Length", str(os.fstat(handle.fileno()).st_size))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                try:
                    shutil.copyfileobj(handle, self.wfile, 256 * 1024)
                except (BrokenPipeError, ConnectionResetError, TimeoutError):
                    pass
            return
        if self.path == "/resources":
            try:
                return self.reply(200, {**self.server.manager.stats.snapshot(),
                                        "containers": self.server.manager.containers.snapshot(),
                                        "measured_at": datetime.now(timezone.utc).isoformat()})
            except OSError:
                return self.reply(503, {"error": "unavailable"})
        if self.path != "/status":
            return self.reply(404, {"error": "not_found"})
        try:
            self.reply(200, self.server.manager.snapshot())
        except Exception:
            self.reply(503, {"error": "unavailable"})

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 256 or self.headers.get("Transfer-Encoding"):
                return self.reply(400, {"error": "invalid_body"})
            body = json.loads(self.rfile.read(length))
            if self.path == "/restore/prepare" and isinstance(body, dict) and set(body) == {"source", "name"}:
                job = self.server.manager.recovery.prepare(body["source"], body["name"])
                return self.reply(202, {"id": job})
            if self.path in ("/restore/apply", "/restore/cancel") and isinstance(body, dict) and set(body) == {"id"}:
                job = body["id"]
                if not isinstance(job, str) or not recovery.JOB_ID.fullmatch(job):
                    raise ValueError("Invalid job.")
                if self.path.endswith("apply"):
                    self.server.manager.recovery.apply(job)
                else:
                    self.server.manager.recovery.cancel(job)
                return self.reply(202, {"accepted": True})
            if self.path == "/backup" and body == {}:
                self.server.manager.start()
                return self.reply(202, {"started": True})
            if self.path == "/retention" and isinstance(body, dict) and set(body) in ({"keep"}, {"keep", "b2_retention_days"}):
                if "b2_retention_days" in body:
                    backup.cloud_retention(body["b2_retention_days"])
                self.server.manager.set_retention(body["keep"], body.get("b2_retention_days"))
                return self.reply(200, {"saved": True})
            self.reply(400, {"error": "invalid_request"})
        except BlockingIOError:
            self.reply(409, {"error": "busy"})
        except (ValueError, TypeError):
            self.reply(400, {"error": "invalid_value"})
        except Exception:
            self.reply(503, {"error": "unavailable"})


def schedule_loop(manager, stop):
    while not stop.is_set():
        try:
            manager.start(scheduled=True)
        except BlockingIOError:
            pass  # A manual backup or recovery worker owns the same lock.
        except Exception as error:
            print(f"Backup schedule unavailable ({type(error).__name__}).", flush=True)
        stop.wait(30)


def serve(socket_path, manager, scheduled=False):
    class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        daemon_threads = True

        def get_request(self):
            sock, address = super().get_request()
            sock.settimeout(5)
            return sock, address

    os.umask(0o077)
    socket_path.parent.mkdir(parents=True, exist_ok=True)
    socket_path.parent.chmod(0o755)
    socket_path.unlink(missing_ok=True)
    with Server(str(socket_path), Handler) as server:
        server.manager = manager
        os.chown(socket_path, 0, 1000)
        socket_path.chmod(0o660)
        stop = threading.Event()
        manager.scheduler_enabled = scheduled
        scheduler = threading.Thread(target=schedule_loop, args=(manager, stop), daemon=True) if scheduled else None
        if scheduler:
            scheduler.start()
        try:
            server.serve_forever()
        finally:
            stop.set()
            if scheduler:
                scheduler.join(timeout=2)


if __name__ == "__main__":
    os.umask(0o077)
    FOLDER.mkdir(parents=True, exist_ok=True)
    serve(SOCKET, Manager(), scheduled=True)
