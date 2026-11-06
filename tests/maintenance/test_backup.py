import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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
        for value in (0, -1, 101, True, "2", 1.5):
            settings.write_text(json.dumps({"keep": value}))
            with self.assertRaises(ValueError):
                backup.load_retention(settings)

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
