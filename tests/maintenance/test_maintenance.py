import json
import http.client
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

import backup
from maintenance import HostStats, Manager


class HostTests(unittest.TestCase):
    def test_host_cpu_and_memory_are_not_container_limits_or_cache_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp)
            (proc / "stat").write_text("cpu 10 0 10 80 0 0 0 0 20 0\ncpu0 0\ncpu1 0\n")
            (proc / "meminfo").write_text("MemTotal: 1000 kB\nMemAvailable: 600 kB\nMemFree: 100 kB\n")
            (proc / "loadavg").write_text("0.10 0.20 0.30 1/2 3\n")
            (proc / "uptime").write_text("90000.0 10000.0\n")
            stats = HostStats(proc, proc)
            with patch("maintenance.time.monotonic", return_value=10):
                first = stats.snapshot()
            self.assertIsNone(first["cpu_percent"])
            self.assertEqual(first["cpu_count"], 2)
            self.assertEqual(first["memory_used"], 400 * 1024)
            self.assertEqual(first["uptime_seconds"], 90000)
            (proc / "stat").write_text("cpu 20 0 20 160 0 0 0 0 30 0\ncpu0 0\ncpu1 0\n")
            with patch("maintenance.time.monotonic", return_value=12):
                self.assertEqual(stats.snapshot()["cpu_percent"], 20.0)


@unittest.skipIf(os.name == "nt", "Uses the Linux host's flock")
class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = self.folder / "config"
        self.config.mkdir()
        (self.config / "zip.password").write_bytes(b"test password")
        self.manager = Manager(self.folder, self.config, Mock(snapshot=Mock(return_value={"cpu_count": 2})))

    def wait_finished(self):
        deadline = time.monotonic() + 5
        while self.manager.running and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertFalse(self.manager.running)

    def test_background_backup_rejects_duplicate_runs_and_shared_cli_changes(self):
        started, finish = threading.Event(), threading.Event()
        def create(*args):
            started.set()
            if not finish.wait(3):
                raise RuntimeError("Test worker timed out")
            path = self.folder / "x-crm-ai-20261105T000000Z-123456abcdef.zip"
            path.write_bytes(b"archive")
            return path
        with patch.object(backup, "create_and_rotate", side_effect=create):
            self.manager.start()
            try:
                self.assertTrue(started.wait(2))
                self.assertTrue(self.manager.snapshot()["backup"]["running"])
                with self.assertRaises(BlockingIOError):
                    self.manager.start()
                with self.assertRaises(BlockingIOError):
                    self.manager.set_retention(1)
                with self.assertRaises(BlockingIOError):
                    backup.lock_backups(self.folder)
            finally:
                finish.set()
                self.wait_finished()
        state = self.manager.snapshot()["backup"]
        self.assertEqual((state["count"], state["last"]["status"]), (1, "success"))
        self.manager.set_retention(3)
        self.assertEqual(self.manager.snapshot()["backup"]["keep"], 3)
        restored = Manager(self.folder, self.config, self.manager.stats)
        self.assertEqual(restored.last["status"], "success")

    def test_failure_and_restart_do_not_report_a_successful_backup(self):
        with patch.object(backup, "create_and_rotate", side_effect=ValueError("private details")):
            self.manager.start()
            self.wait_finished()
        self.assertEqual(self.manager.last["status"], "failed")
        self.assertNotIn("private details", json.dumps(self.manager.snapshot()))
        self.manager.history.write_text(json.dumps({"status": "running"}))
        restarted = Manager(self.folder, self.config, self.manager.stats)
        self.assertEqual(restarted.last["status"], "interrupted")

    def test_independent_retention_settings_survive_older_clients_and_restart(self):
        self.manager.set_retention(4, 120)
        self.manager.set_retention(3)
        restarted = Manager(self.folder, self.config, self.manager.stats)
        state = restarted.snapshot()["backup"]
        self.assertEqual((state["keep"], state["b2_retention_days"]), (3, 120))
        for invalid in (0, 3651, True, "90"):
            with self.assertRaises(ValueError):
                restarted.set_retention(2, invalid)
        self.assertEqual(backup.load_settings(self.config / "settings.json")["keep"], 3)

    def test_daily_backup_catches_up_once_and_survives_restart(self):
        now = datetime(2026, 11, 10, 12, tzinfo=timezone.utc)
        archive = self.folder / "x-crm-ai-20261110T120000Z-123456abcdef.zip"
        archive.write_bytes(b"fixture")
        with patch.object(backup, "create_and_rotate", return_value=archive) as create:
            self.assertTrue(self.manager.start(scheduled=True, now=now))
            self.wait_finished()
            self.assertEqual(self.manager.last["trigger"], "schedule")
            self.assertFalse(self.manager.start(scheduled=True, now=now + timedelta(hours=1)))
            self.manager = Manager(self.folder, self.config, self.manager.stats)
            self.assertFalse(self.manager.start(scheduled=True, now=now + timedelta(hours=2)))
            due = datetime(2026, 11, 11, tzinfo=timezone.utc)
            self.assertEqual(self.manager.next_backup(now), due)
            self.assertTrue(self.manager.start(scheduled=True, now=due))
            self.wait_finished()
            self.assertEqual(create.call_count, 2)

    def test_failed_scheduled_backup_retries_hourly_and_busy_lock_does_not_consume_day(self):
        now = datetime(2026, 11, 10, tzinfo=timezone.utc)
        with backup.lock_backups(self.folder):
            with self.assertRaises(BlockingIOError):
                self.manager.start(scheduled=True, now=now)
        self.assertFalse(self.manager.schedule_file.exists())
        with patch.object(backup, "create_and_rotate", side_effect=RuntimeError("private failure")) as create:
            self.manager.start(scheduled=True, now=now)
            self.wait_finished()
            self.manager = Manager(self.folder, self.config, self.manager.stats)
            self.assertFalse(self.manager.start(scheduled=True, now=now + timedelta(minutes=59)))
            self.assertTrue(self.manager.start(scheduled=True, now=now + timedelta(hours=1)))
            self.wait_finished()
            self.assertEqual(create.call_count, 2)
        self.assertEqual(self.manager.last["status"], "failed")
        self.assertNotIn("private failure", json.dumps(self.manager.snapshot()))

    def test_successful_manual_backup_satisfies_today_but_failure_does_not_erase_success(self):
        now = datetime(2026, 11, 10, 8, tzinfo=timezone.utc)
        archive = self.folder / "x-crm-ai-20261110T080000Z-123456abcdef.zip"
        archive.write_bytes(b"fixture")
        with patch.object(backup, "create_and_rotate", return_value=archive):
            self.manager.start(now=now)
            self.wait_finished()
        with patch.object(backup, "create_and_rotate", side_effect=RuntimeError("fixture")):
            self.manager.start(now=now + timedelta(hours=1))
            self.wait_finished()
        self.assertFalse(self.manager.start(scheduled=True, now=now + timedelta(hours=3)))
        self.assertEqual(self.manager.next_backup(now), datetime(2026, 11, 11, tzinfo=timezone.utc))

    @unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() == 0, "Production service runs as container root")
    def test_real_unix_server_startup_permissions_and_http_contract(self):
        endpoint = self.folder / "socket" / "control.sock"
        source = ("from pathlib import Path; from maintenance import serve,Manager,HostStats; "
                  f"folder=Path({str(self.folder)!r}); config=Path({str(self.config)!r}); "
                  f"serve(Path({str(endpoint)!r}),Manager(folder,config,HostStats(Path('/proc'),folder)))")
        child = subprocess.Popen([sys.executable, "-c", source], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            deadline = time.monotonic() + 5
            while not endpoint.exists() and child.poll() is None and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertIsNone(child.poll(), "Unix service failed to start")
            self.assertTrue(endpoint.exists())
            # The first request also waits for chmod/chown performed directly after bind.
            def request(method, path, body=None):
                connection = http.client.HTTPConnection("localhost", timeout=3)
                connection.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                connection.sock.settimeout(3)
                connection.sock.connect(str(endpoint))
                try:
                    connection.request(method, path, body=json.dumps(body) if body is not None else None)
                    response = connection.getresponse()
                    data = response.read()
                    return response.status, data if response.getheader("Content-Type") == "application/zip" else json.loads(data)
                finally:
                    connection.close()
            code, state = request("GET", "/status")
            self.assertEqual(code, 200)
            self.assertGreater(state["host"]["memory_total"], 0)
            self.assertNotIn("containers", state["host"])
            code, resources = request("GET", "/resources")
            self.assertEqual(code, 200)
            self.assertGreater(resources["disk_total"], 0)
            self.assertGreaterEqual(resources["disk_free"], 0)
            self.assertIn("measured_at", resources)
            self.assertIn("containers", resources)
            self.assertNotIn("backup", resources)
            self.assertEqual(endpoint.stat().st_mode & 0o777, 0o660)
            self.assertEqual(endpoint.stat().st_gid, 1000)
            self.assertEqual(request("POST", "/retention", {"keep": 3})[0], 200)
            self.assertEqual(request("GET", "/status")[1]["backup"]["keep"], 3)
            self.assertEqual(request("POST", "/retention", {"keep": 3, "b2_retention_days": 180})[0], 200)
            self.assertEqual(request("GET", "/status")[1]["backup"]["b2_retention_days"], 180)
            for invalid in (0, True, "90", None, 3651):
                self.assertEqual(request("POST", "/retention", {"keep": 3, "b2_retention_days": invalid})[0], 400)
            self.assertEqual(request("POST", "/retention", {"keep": 0})[0], 400)
            self.assertEqual(request("POST", "/backup", {"command": "not allowed"})[0], 400)
            self.assertEqual(request("GET", "/unknown")[0], 404)
            name = "x-crm-ai-20261105T000000Z-123456abcdef.zip"
            data = os.urandom(2 * 1024 * 1024)
            (self.folder / name).write_bytes(data)
            self.assertEqual(request("GET", "/archives/" + name), (200, data))
            self.assertEqual(request("GET", "/status")[1]["backup"]["archives"], [{"name": name, "bytes": len(data)}])
            for suffix in ("../config/zip.password", "manual.zip", name + "/extra", name + "?test=1"):
                self.assertEqual(request("GET", "/archives/" + suffix)[0], 404)
            (self.folder / name).unlink()
            (self.folder / name).symlink_to(self.config / "zip.password")
            self.assertEqual(request("GET", "/archives/" + name)[0], 404)
            (self.folder / name).unlink()
            os.mkfifo(self.folder / name)
            self.assertEqual(request("GET", "/archives/" + name)[0], 404)
        finally:
            child.terminate()
            child.communicate(timeout=5)
