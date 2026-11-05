#!/usr/bin/python3
"""Private Unix-socket service for host metrics and verified recovery backups."""
import json
import os
import shutil
import socketserver
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import backup
import recovery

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
        self.mutex = threading.Lock()
        self.running = False
        self.recovery = recovery.Recovery(folder, config_dir)
        self.history = folder / ".last-backup.json"
        self.last = json.loads(self.history.read_text()) if self.history.exists() else {}
        if self.last.get("status") == "running":
            self.last = {"status": "interrupted", "finished_utc": datetime.now(timezone.utc).isoformat()}
            write_json(self.history, self.last)

    def locked(self):
        try:
            with backup.lock_backups(self.folder):
                return False
        except BlockingIOError:
            return True

    def snapshot(self):
        with self.mutex:
            items = []
            for path in backup.archives(self.folder):
                try:
                    items.append({"name": path.name, "bytes": path.stat().st_size})
                except FileNotFoundError:
                    pass  # Rotation may have completed between directory enumeration and stat.
            return {"host": self.stats.snapshot(), "recovery": self.recovery.snapshot(), "backup": {
                "running": self.running or self.locked(), "keep": backup.load_retention(self.config / "settings.json"),
                "count": len(items), "bytes": sum(p["bytes"] for p in items), "archives": items,
                "latest": items[0]["name"] if items else None,
                "last": dict(self.last), "b2_configured": (self.config / "b2.env").is_file()}}

    def set_retention(self, keep):
        backup.retention(keep)
        with self.mutex, backup.lock_backups(self.folder):
            write_json(self.config / "settings.json", {"keep": keep})

    def start(self):
        with self.mutex:
            if self.running:
                raise BlockingIOError("A backup is already running.")
            handle = backup.lock_backups(self.folder)
            try:
                self.last = {"status": "running", "started_utc": datetime.now(timezone.utc).isoformat()}
                write_json(self.history, self.last)
                self.running = True
                worker = threading.Thread(target=self.run, args=(handle,), daemon=True)
                worker.start()
            except BaseException:
                self.running = False
                handle.close()
                raise

    def run(self, handle):
        result = dict(self.last)
        try:
            keep = backup.load_retention(self.config / "settings.json")
            password = (self.config / "zip.password").read_bytes().rstrip(b"\r\n")
            if not password:
                raise ValueError("Empty backup password.")
            b2 = self.config / "b2.env"
            path = backup.create_and_rotate(self.folder, password, keep, backup.config(b2) if b2.is_file() else None)
            result.update(status="success", archive=path.name, size=path.stat().st_size, uploaded=b2.is_file())
        except Exception as error:
            # Neither command output nor credentials are exposed to the browser or container logs.
            print(f"Backup failed ({type(error).__name__}); previous archives retained.", flush=True)
            result.update(status="failed")
        finally:
            result["finished_utc"] = datetime.now(timezone.utc).isoformat()
            with self.mutex:
                self.last = result
                try:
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
            if self.path == "/retention" and isinstance(body, dict) and set(body) == {"keep"}:
                self.server.manager.set_retention(body["keep"])
                return self.reply(200, {"saved": True})
            self.reply(400, {"error": "invalid_request"})
        except BlockingIOError:
            self.reply(409, {"error": "busy"})
        except (ValueError, TypeError):
            self.reply(400, {"error": "invalid_value"})
        except Exception:
            self.reply(503, {"error": "unavailable"})


def serve(socket_path, manager):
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
        server.serve_forever()


if __name__ == "__main__":
    os.umask(0o077)
    FOLDER.mkdir(parents=True, exist_ok=True)
    serve(SOCKET, Manager())
