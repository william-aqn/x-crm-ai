import hashlib
import io
import json
import os
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import boto3
from botocore.response import StreamingBody
from botocore.stub import Stubber
import pyzipper
import yaml

import backup
import recovery


NAME = 'x-crm-ai-20261105T000000Z-123456abcdef.zip'
JOB = 'ab' * 16


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.config = self.folder / 'backup-config'
        self.config.mkdir()
        (self.config / 'zip.password').write_bytes(b'test-password')
        self.stack = self.folder / 'live-stack'
        self.stack.mkdir()
        (self.stack / '.env').write_text('MCP_DOMAIN=example.test\nRELEASE_ID=r-live\n')
        self.enterContext(patch.object(backup, 'STACK', self.stack))
        self.service = recovery.Recovery(self.folder, self.config)

    def tar(self, values):
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode='w:gz') as archive:
            for name, value in values.items():
                member = tarfile.TarInfo(name)
                if value is None:
                    member.type = tarfile.DIRTYPE
                    member.mode = 0o750
                else:
                    member.size, member.mode = len(value), 0o640
                archive.addfile(member, io.BytesIO(value) if value is not None else None)
        return output.getvalue()

    def archive(self, *, domain='example.test'):
        payloads = {name: b'PGDMPtest' if name.endswith('.dump') else self.tar({'test.txt': b'fixture'})
                    for name in backup.MEMBERS}
        payloads['rag/config.tar.gz'] = self.tar({
            'etc/x-crm-ai-stack': None, 'etc/x-crm-ai-auth': None, 'etc/x-crm-ai-mcp': None,
            'etc/x-crm-ai-stack/.env': f'MCP_DOMAIN={domain}\nRELEASE_ID=r-test\n'.encode()})
        path = self.folder / NAME
        with pyzipper.AESZipFile(path, 'w', encryption=pyzipper.WZ_AES) as zipped:
            zipped.setpassword(b'test-password')
            zipped.setencryption(pyzipper.WZ_AES, nbits=256)
            for name, data in payloads.items():
                zipped.writestr(name, data)
            zipped.writestr('manifest.json', json.dumps({'format': backup.FORMAT, 'release': 'r-test', 'domain': domain,
                'created_utc': '2026-11-05T00:00:00Z', 'sha256': {k: hashlib.sha256(v).hexdigest() for k, v in payloads.items()}}))
        return path

    @unittest.skipIf(os.name == 'nt', 'Uses Linux no-follow open')
    def test_preparation_authenticates_snapshot_and_never_changes_live_configuration(self):
        archive = self.archive()
        self.service.stage(JOB).mkdir()
        backup.write_json(self.service.state_file, {'id': JOB, 'source': 'local', 'name': NAME, 'status': 'checking'})
        self.service.check(Mock())
        state = self.service.ready(JOB)
        self.assertEqual(state['release'], 'r-test')
        self.assertEqual((self.stack / '.env').read_text(), 'MCP_DOMAIN=example.test\nRELEASE_ID=r-live\n')
        # Rotation/replacement of the selected local archive cannot change the reviewed snapshot.
        archive.write_bytes(b'changed later')
        self.assertEqual(backup.verify(self.service.stage(JOB) / 'archive.zip', b'test-password')['release'], 'r-test')
        with self.assertRaises(ValueError):
            self.service.ready('cd' * 16)
        self.service.update(expires=0)
        with self.assertRaises(ValueError):
            self.service.ready(JOB)

    @unittest.skipIf(os.name == 'nt', 'Uses Linux no-follow open')
    def test_wrong_password_and_different_host_stop_before_apply(self):
        for domain, password in [('example.test', b'wrong'), ('different.test', b'test-password')]:
            self.archive(domain=domain)
            (self.config / 'zip.password').write_bytes(password)
            self.service.stage(JOB).mkdir()
            backup.write_json(self.service.state_file, {'id': JOB, 'source': 'local', 'name': NAME, 'status': 'checking'})
            with patch.object(recovery, 'run') as commands:
                self.service.check(Mock())
            self.assertEqual(self.service.state()['status'], 'failed')
            commands.assert_not_called()
            self.assertFalse(self.service.stage(JOB).exists())
            self.assertIn('r-live', (self.stack / '.env').read_text())

    def test_tar_rejects_path_escape_links_devices_and_duplicates(self):
        for name, kind in [('../outside', tarfile.REGTYPE), ('/absolute', tarfile.REGTYPE),
                           ('a/link', tarfile.SYMTYPE), ('device', tarfile.FIFOTYPE)]:
            path = self.folder / 'bad.tgz'
            with tarfile.open(path, 'w:gz') as archive:
                member = tarfile.TarInfo(name)
                member.type, member.linkname = kind, '/etc/passwd'
                archive.addfile(member)
            with self.assertRaises(ValueError):
                recovery.safe_unpack(path, self.folder / 'staging')
        good = self.folder / 'good.tgz'
        good.write_bytes(self.tar({'data': None, 'data/file': b'original bytes'}))
        recovery.safe_unpack(good, self.folder / 'safe')
        self.assertEqual((self.folder / 'safe/data/file').read_bytes(), b'original bytes')
        if os.name != 'nt':
            self.assertEqual((self.folder / 'safe/data').stat().st_mode & 0o777, 0o750)
        native = self.folder / 'portainer.tgz'
        native.write_bytes(self.tar({'/portainer.db': b'native backup', '/certs/cert.pem': b'test'}))
        recovery.safe_unpack(native, self.folder / 'portainer', strip_root=True)
        self.assertEqual((self.folder / 'portainer/portainer.db').read_bytes(), b'native backup')
        native.write_bytes(self.tar({'/../escape': b'forbidden'}))
        with self.assertRaises(ValueError):
            recovery.safe_unpack(native, self.folder / 'other', strip_root=True)

    def test_cloud_lists_only_managed_prefix_and_requires_exact_object_checksum(self):
        settings = {'B2_BUCKET': 'test-bucket', 'B2_PREFIX': 'backups'}
        client = boto3.client('s3', region_name='us-east-1', aws_access_key_id='test', aws_secret_access_key='test')
        data = b'encrypted archive fixture'
        head = {'ContentLength': len(data), 'ETag': '"etag"', 'Metadata': {'sha256': hashlib.sha256(data).hexdigest()}}
        with Stubber(client) as stub, patch.object(backup, 's3_client', return_value=client):
            stub.add_response('list_objects_v2', {'Contents': [{'Key': 'backups/' + NAME, 'Size': len(data)},
                {'Key': 'backups/foreign.zip', 'Size': 1}, {'Key': 'backups/sub/' + NAME, 'Size': 1}]},
                {'Bucket': 'test-bucket', 'Prefix': 'backups/'})
            self.assertEqual(recovery.cloud_archives(settings), [{'name': NAME, 'bytes': len(data)}])
            args = {'Bucket': 'test-bucket', 'Key': 'backups/' + NAME}
            stub.add_response('head_object', head, args)
            stub.add_response('get_object', {'Body': StreamingBody(io.BytesIO(data), len(data))}, {**args, 'IfMatch': '"etag"'})
            recovery.cloud_download(settings, NAME, self.folder / 'download.zip')
            self.assertEqual((self.folder / 'download.zip').read_bytes(), data)
            stub.add_response('head_object', head, args)
            bad = b'changed object'
            stub.add_response('get_object', {'Body': StreamingBody(io.BytesIO(bad), len(bad))}, {**args, 'IfMatch': '"etag"'})
            with self.assertRaises(ValueError):
                recovery.cloud_download(settings, NAME, self.folder / 'bad.zip')
            stub.assert_no_pending_responses()
        with self.assertRaises(ValueError):
            backup.object_key(settings, '../secret')

    @unittest.skipIf(os.name == 'nt', 'Uses Linux flock')
    def test_apply_is_one_shot_and_starts_an_independent_worker(self):
        (self.stack / '.env').write_text('MAINTENANCE_IMAGE=x-crm-ai-maintenance:r-test\n')
        backup.write_json(self.service.state_file, {'id': JOB, 'status': 'ready', 'expires': time.time() + 60})
        with patch.object(recovery, 'run') as command:
            with self.assertRaises(ValueError):
                self.service.apply('cd' * 16)
            command.assert_not_called()
            self.service.apply(JOB)
            args = command.call_args.args[0]
            self.assertEqual(args[:3], ['docker', 'run', '-d'])
            self.assertIn('--rm', args)
            self.assertNotIn('--privileged', args)
            self.assertIn('x-crm-ai-recovery-' + JOB, args)
            self.assertEqual(args[-2:], ['worker', JOB])
            self.assertEqual(self.service.state()['status'], 'queued')
            with self.assertRaises(ValueError):
                self.service.apply(JOB)
            command.assert_called_once()

    def test_configuration_keeps_current_recovery_service_and_selects_new_volumes(self):
        stage = self.service.stage(JOB)
        saved = stage / 'config/etc/x-crm-ai-stack'
        saved.mkdir(parents=True)
        old = {'services': {'db': {'image': 'postgres:17'}, 'hindsight': {'image': '${HINDSIGHT_IMAGE}'},
                           'maintenance': {'image': 'old-maintenance'}}, 'volumes': {'postgres_data': None}}
        current_config = {'services': {'maintenance': {'image': '${MAINTENANCE_IMAGE}', 'read_only': True}},
                          'networks': {'management': {'internal': True}}, 'volumes': {'maintenance_socket': None}}
        (self.stack / 'compose.yaml').write_text(yaml.safe_dump(current_config))
        (saved / 'compose.yaml').write_text(yaml.safe_dump(old))
        (saved / '.env').write_text('RELEASE_ID=r-saved\nAUTH_UID=999\nAUTH_GID=999\n')
        current = {'MAINTENANCE_IMAGE': 'x-crm-ai-maintenance:r-current', 'AUTH_UID': '985', 'AUTH_GID': '985',
                   'MCP_PUBLIC_DOMAIN': 'public.example.test', 'PORTAINER_TRUSTED_ORIGINS': 'https://example.test'}
        worker = recovery.Worker(self.service, JOB)
        result = worker.prepare_configuration(current)
        env = backup.config(saved / '.env')
        self.assertEqual(env['RELEASE_ID'], 'r-saved')
        self.assertEqual(env['MAINTENANCE_IMAGE'], current['MAINTENANCE_IMAGE'])
        self.assertEqual(env['AUTH_UID'], '985')
        self.assertEqual(result['services']['maintenance'], current_config['services']['maintenance'])
        mapping = json.loads((saved / '.volume-map.json').read_text())
        self.assertEqual(set(mapping), set(recovery.VOLUMES))
        for key, name in mapping.items():
            self.assertEqual(result['volumes'][key], {'name': name, 'external': True})

    @unittest.skipUnless(hasattr(os, 'geteuid') and os.geteuid() == 0, 'Checks Linux container ownership')
    def test_restore_fixes_parent_permissions_missing_from_selected_file_archive(self):
        roots = tuple(self.folder / name for name in ('stack', 'auth', 'mcp'))
        for root in roots:
            root.mkdir(mode=0o700)
        for path in (roots[0] / 'secrets/hindsight-codex', roots[0] / 'notifications', roots[1] / 'directory'):
            path.mkdir(mode=0o700, parents=True)
            (path / 'fixture').write_text('synthetic')
        (roots[1] / 'container.yml').write_text('synthetic')
        (roots[1] / 'container.yml').chmod(0o640)
        worker = recovery.Worker(self.service, JOB)
        with patch.object(recovery, 'ROOTS', roots):
            worker.restore_ownership({'AUTH_UID': '985', 'AUTH_GID': '985'})
        self.assertEqual(roots[1].stat().st_mode & 0o777, 0o750)
        self.assertEqual(roots[2].stat().st_mode & 0o777, 0o755)
        self.assertEqual((roots[1] / 'container.yml').stat().st_gid, 985)
        self.assertEqual((roots[1] / 'directory/fixture').stat().st_uid, 985)
        self.assertEqual((roots[0] / 'secrets/hindsight-codex/fixture').stat().st_uid, 1000)

    @unittest.skipIf(os.name == 'nt', 'Uses Linux flock')
    def test_worker_switch_failure_restores_previous_configuration_and_checks_it(self):
        roots = tuple(self.folder / name for name in ('stack', 'auth', 'mcp'))
        for root in roots:
            root.mkdir()
            (root / 'marker').write_text('before')
        (roots[0] / '.env').write_text('RELEASE_ID=r-before\n')
        stage = self.service.stage(JOB)
        stage.mkdir()
        for root in roots:
            target = stage / 'config' / root.relative_to('/')
            target.mkdir(parents=True)
            (target / 'marker').write_text('after')
        (stage / 'archive.zip').write_bytes(b'prepared')
        (stage / 'payload').mkdir()
        (stage / 'payload/repository.tar.gz').write_bytes(b'source')
        backup.write_json(self.service.state_file, {'id': JOB, 'status': 'queued',
            'sha256': hashlib.sha256(b'prepared').hexdigest()})
        worker = recovery.Worker(self.service, JOB)
        worker.release = 'r-restored'
        safe = self.folder / NAME
        safe.write_bytes(b'safety')
        releases = self.folder / 'releases'
        releases.mkdir()
        with patch.object(recovery, 'ROOTS', roots), patch.object(backup, 'STACK', roots[0]), \
                patch.object(recovery, 'LOCK', self.folder / 'deploy.lock'), patch.object(recovery, 'RELEASES', releases), \
                patch.object(backup, 'create', return_value=safe), patch.object(worker, 'prepare_configuration'), \
                patch.object(worker, 'build_and_restore_data'), patch.object(worker, 'restore_ownership'), \
                patch.object(worker, 'stop') as stop, patch.object(recovery, 'run'), \
                patch.object(worker, 'start_and_check', side_effect=[RuntimeError('failed start'), None]) as start:
            worker.execute()
        self.assertEqual(self.service.state()['status'], 'rolled_back')
        self.assertEqual(stop.call_count, 2)
        self.assertEqual(start.call_count, 2)
        for root in roots:
            self.assertEqual((root / 'marker').read_text(), 'before')
        self.assertTrue(safe.exists())

    def test_health_check_requires_each_public_origin_and_its_oauth_issuer(self):
        (self.stack / '.env').write_text('MCP_DOMAIN=primary.example.test\nMCP_PUBLIC_DOMAIN=public.example.test\n')
        worker = recovery.Worker(self.service, JOB)
        worker.release = 'r-test'
        visited = set()
        def response(args, **kwargs):
            url = args[-1]
            visited.add(url)
            if url.endswith('/healthz'):
                return b'{"release":"r-test"}'
            if url.endswith('/oauth-authorization-server'):
                return json.dumps({'issuer': url.split('/.well-known/')[0]}).encode()
            if '/mcp' in url or '/api/banks' in url:
                return b'401'
            return b'{}'
        with patch.object(worker, 'compose'), patch.object(recovery, 'run', side_effect=response):
            worker.start_and_check()
        for domain in ('primary.example.test', 'public.example.test'):
            self.assertIn(f'https://{domain}/healthz', visited)
            self.assertIn(f'https://{domain}/.well-known/oauth-authorization-server', visited)
            self.assertIn(f'https://{domain}:443/mcp', visited)
        def wrong_issuer(args, **kwargs):
            if args[-1].startswith('https://public.') and args[-1].endswith('/oauth-authorization-server'):
                return b'{"issuer":"https://wrong.example.test"}'
            return response(args, **kwargs)
        with patch.object(worker, 'compose'), patch.object(recovery, 'time') as clock, \
                patch.object(recovery, 'run', side_effect=wrong_issuer):
            with self.assertRaises(ValueError):
                worker.start_and_check()
