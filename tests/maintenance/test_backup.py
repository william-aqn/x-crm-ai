import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

import pyzipper
import backup


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def archive(self, day):
        path = self.folder / f"x-crm-ai-202611{day:02}T000000Z-123456abcdef.zip"
        path.write_bytes(b"fixture")
        return path

    def test_rotation_is_limited_to_our_archives_and_keeps_the_new_copy(self):
        first, second, third = [self.archive(day) for day in (1, 2, 3)]
        # The current host clock can be behind the previous successful run.
        newest = self.archive(0)
        other = self.folder / "manual.zip"
        other.write_bytes(b"not managed")
        (self.folder / ".backup-incomplete").mkdir()
        if os.name != "nt":
            alias = self.folder / "x-crm-ai-20261130T000000Z-123456abcdef.zip"
            alias.symlink_to(other)
        removed = backup.rotate(self.folder, 2, newest)
        self.assertEqual(set(removed), {first.name, second.name})
        self.assertTrue(newest.exists())
        self.assertTrue(third.exists())
        self.assertEqual(other.read_bytes(), b"not managed")
        if os.name != "nt":
            self.assertTrue(alias.is_symlink())
        with self.assertRaises(ValueError):
            backup.rotate(self.folder, 0, newest)
        self.assertEqual(len(backup.archives(self.folder)), 2)

    def test_no_rotation_after_creation_or_upload_failure(self):
        first = self.archive(1)
        with patch.object(backup, "create", side_effect=ValueError("verification failed")), \
                patch.object(backup, "rotate") as rotate:
            with self.assertRaises(ValueError):
                backup.create_and_rotate(self.folder, b"password", 1)
            rotate.assert_not_called()
        second = self.archive(2)
        with patch.object(backup, "create", return_value=second), \
                patch.object(backup, "upload", side_effect=ValueError("upload failed")), \
                patch.object(backup, "rotate") as rotate:
            with self.assertRaises(ValueError):
                backup.create_and_rotate(self.folder, b"password", 1, {"test": "settings"})
            rotate.assert_not_called()
        self.assertTrue(first.exists())
        self.assertTrue(second.exists())
        with patch.object(backup, "create", return_value=second):
            backup.create_and_rotate(self.folder, b"password", 1)
        self.assertFalse(first.exists())
        self.assertTrue(second.exists())

    @unittest.skipIf(os.name == "nt", "Uses the Linux host's flock")
    def test_cli_and_web_share_the_same_exclusive_lock(self):
        with backup.lock_backups(self.folder):
            with self.assertRaises(BlockingIOError):
                backup.lock_backups(self.folder)
        with backup.lock_backups(self.folder):
            pass

    def test_default_retention_and_reject_invalid_settings(self):
        settings = self.folder / "settings.json"
        self.assertEqual(backup.load_retention(settings), 2)
        self.assertEqual(backup.load_settings(settings)["b2_retention_days"], 90)
        settings.write_text(json.dumps({"keep": 7}))
        self.assertEqual(backup.load_settings(settings), {"keep": 7, "b2_retention_days": 90})
        for value in (0, -1, 101, True, "2", 1.5):
            settings.write_text(json.dumps({"keep": value}))
            with self.assertRaises(ValueError):
                backup.load_retention(settings)
        for value in (0, -1, 3651, True, "90", 1.5):
            with self.assertRaises(ValueError):
                backup.cloud_retention(value)

    def test_cloud_retention_limits_prefix_age_versions_and_preserves_newest(self):
        now = datetime(2026, 11, 10, tzinfo=timezone.utc)
        old = now - timedelta(days=100)
        cutoff = now - timedelta(days=90)
        settings = {"B2_BUCKET": "fixture", "B2_PREFIX": "backups/app"}
        def name(date, suffix="123456abcdef"):
            return f"x-crm-ai-{date:%Y%m%dT%H%M%SZ}-{suffix}.zip"
        newest = name(old, "abcdef123456")  # Keep the new run even after a clock rollback.
        def item(key, stamp, version, **extra):
            return {"Key": key, "LastModified": stamp, "VersionId": version, **extra}
        prefix = "backups/app/"
        expired = item(prefix + name(old), old, "expired")
        marker = item(prefix + name(old), old, "marker")
        items = [item(prefix + newest, old, "protected", IsLatest=True), expired,
                 item(prefix + name(old), cutoff, "boundary"),
                 item(prefix + name(old), now, "recent-upload"),
                 item(prefix + name(now), old, "recent-filename"),
                 item(prefix + "nested/" + name(old), old, "nested"),
                 item("backups/application/" + name(old), old, "neighbor"),
                 item(prefix + "manual.zip", old, "manual"),
                 item(prefix + "x-crm-ai-20260230T000000Z-123456abcdef.zip", old, "invalid-date")]
        client = Mock()
        client.get_paginator.return_value.paginate.return_value = [{"Versions": items[:2]},
            {"Versions": items[2:], "DeleteMarkers": [marker]}]
        with patch.object(backup, "s3_client", return_value=client):
            self.assertEqual(backup.rotate_cloud(settings, 90, newest, now), 2)
        client.get_paginator.return_value.paginate.assert_called_once_with(Bucket="fixture", Prefix=prefix)
        self.assertEqual([call.kwargs for call in client.delete_object.call_args_list], [
            {"Bucket": "fixture", "Key": expired["Key"], "VersionId": "expired"},
            {"Bucket": "fixture", "Key": marker["Key"], "VersionId": "marker"}])

    def test_cloud_listing_failure_or_missing_new_archive_never_deletes(self):
        now = datetime(2026, 11, 10, tzinfo=timezone.utc)
        name = self.archive(10).name
        client = Mock()
        old = {"Key": "x-crm-ai/x-crm-ai-20260101T000000Z-123456abcdef.zip",
               "VersionId": "old", "LastModified": now - timedelta(days=100)}
        def pages():
            yield {"Versions": [old]}
            raise RuntimeError("listing interrupted")
        with patch.object(backup, "s3_client", return_value=client):
            for listing in ([{"Versions": [old]}], pages()):
                client.get_paginator.return_value.paginate.return_value = listing
                with self.assertRaises((ValueError, RuntimeError)):
                    backup.rotate_cloud({"B2_BUCKET": "fixture"}, 90, name, now)
        client.delete_object.assert_not_called()

    def test_cloud_failure_preserves_local_archives_and_happens_after_upload(self):
        first, second = self.archive(1), self.archive(2)
        calls = []
        def cloud(*args):
            calls.append("rotate-cloud")
            raise RuntimeError("retention unavailable")
        with patch.object(backup, "create", return_value=second), \
                patch.object(backup, "upload", side_effect=lambda *args: calls.append("upload")), \
                patch.object(backup, "rotate_cloud", side_effect=cloud), patch.object(backup, "rotate") as local:
            with self.assertRaises(RuntimeError):
                backup.create_and_rotate(self.folder, b"password", 1, {"B2_BUCKET": "fixture"}, 120)
            local.assert_not_called()
        self.assertEqual(calls, ["upload", "rotate-cloud"])
        self.assertTrue(first.exists())
        self.assertTrue(second.exists())

    def test_encrypted_recovery_archive_verifies_and_extracts_exact_payload(self):
        archive = self.folder / "recovery.zip"
        payloads = {name: (b"PGDMP" if name.endswith(".dump") else b"\x1f\x8b") + b"test data"
                    for name in backup.MEMBERS}
        with pyzipper.AESZipFile(archive, "w", encryption=pyzipper.WZ_AES) as zipped:
            zipped.setpassword(b"test password")
            zipped.setencryption(pyzipper.WZ_AES, nbits=256)
            for name, data in payloads.items():
                zipped.writestr(name, data)
            zipped.writestr(backup.MANIFEST, json.dumps({"format": backup.FORMAT,
                "sha256": {name: hashlib.sha256(data).hexdigest() for name, data in payloads.items()}}))
        with self.assertRaises(RuntimeError):
            backup.verify(archive, b"wrong password")
        destination = self.folder / "restored"
        backup.verify(archive, b"test password", destination)
        for name, data in payloads.items():
            self.assertEqual((destination / name).read_bytes(), data)

    def test_calendar_writers_resume_even_when_capture_fails(self):
        cfg = {'services': {'workspace': {'image': 'test-image'}},
               'volumes': {k: {'name': 'test-' + k} for k in backup.WORKSPACE_VOLUMES}}
        def command(args, **kw):
            if 'config' in args:
                return json.dumps(cfg).encode()
            if 'ps' in args:
                return 'first second'
            return json.dumps({'Running': True, 'Paused': False}).encode()
        with patch.object(backup.subprocess, 'check_output', side_effect=command), \
                patch.object(backup.subprocess, 'run') as run:
            run.return_value.returncode = 0
            with self.assertRaisesRegex(RuntimeError, 'fixture'):
                with backup.workspace_snapshot() as commands:
                    self.assertEqual(set(commands), {'calendar', 'hermes-staff', 'hermes-client'})
                    raise RuntimeError('fixture')
            unpaused = [c.args[0][-1] for c in run.call_args_list if c.args[0][1] == 'unpause']
            self.assertEqual(unpaused, ['second', 'first'])
