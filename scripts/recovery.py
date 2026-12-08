#!/usr/bin/python3
"""Owner-confirmed whole-stack recovery, run independently of the application."""
import argparse
import copy
import json
import os
import re
import secrets
import shutil
import subprocess
import tarfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

import backup
import yaml

FOLDER = Path('/var/backups/x-crm-ai')
CONFIG = Path('/etc/x-crm-ai-backup')
ROOTS = tuple(Path('/etc/' + n) for n in ('x-crm-ai-stack', 'x-crm-ai-auth', 'x-crm-ai-mcp'))
LOCK = Path('/run/lock/x-crm-ai-container-deploy.lock')
RELEASES = Path('/var/lib/x-crm-ai-releases')
JOB_ID = re.compile(r'[0-9a-f]{32}')
VOLUMES = ('postgres_data', 'caddy_data', 'caddy_config', 'portainer_data', *backup.WORKSPACE_VOLUMES)
ACTIVE = {'checking', 'queued', 'safety', 'building', 'database', 'switching', 'validating', 'rollback'}


def run(args, *, stdin=None, timeout=900):
    # Configuration and command stderr can contain credentials; never publish them.
    return subprocess.run(args, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          check=True, timeout=timeout).stdout


def safe_unpack(archive, destination, *, strip_root=False):
    """Extract regular files/directories only; never links, devices or paths outside staging."""
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tarfile.open(archive, 'r:gz') as source:
        seen, directories = set(), []
        for member in source:
            # Portainer's native backup uses /portainer.db and /certs/..., relative to its volume.
            path = PurePosixPath(member.name.lstrip('/') if strip_root else member.name)
            if (path.is_absolute() or '..' in path.parts or '\\' in member.name
                    or not (member.isfile() or member.isdir()) or path in seen):
                raise ValueError('Unsafe or duplicate tar member.')
            seen.add(path)
            target = destination.joinpath(*path.parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                directories.append((target, member.mode & 0o777))
            else:
                if member.size > shutil.disk_usage(destination).free - 256 * 1024 ** 2:
                    raise ValueError('Insufficient staging space.')
                target.parent.mkdir(parents=True, exist_ok=True)
                with source.extractfile(member) as src, target.open('xb') as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
                target.chmod(member.mode & 0o777)
        # Apply directory modes after writing children, without special permission bits.
        for target, mode in reversed(directories):
            target.chmod(mode)
    return destination


def cloud_archives(settings):
    client = backup.s3_client(settings)
    prefix = settings.get('B2_PREFIX', 'x-crm-ai').strip('/')
    prefix = prefix + '/' if prefix else ''
    result = []
    for page in client.get_paginator('list_objects_v2').paginate(Bucket=settings['B2_BUCKET'], Prefix=prefix):
        for item in page.get('Contents', []):
            name = item['Key'][len(prefix):]
            if backup.ARCHIVE_NAME.fullmatch(name):
                result.append({'name': name, 'bytes': item['Size']})
    return sorted(result, key=lambda item: item['name'], reverse=True)


def cloud_download(settings, name, target):
    client = backup.s3_client(settings)
    args = {'Bucket': settings['B2_BUCKET'], 'Key': backup.object_key(settings, name)}
    head = client.head_object(**args)
    size, expected = head['ContentLength'], head.get('Metadata', {}).get('sha256', '')
    if not re.fullmatch(r'[0-9a-f]{64}', expected) or size > shutil.disk_usage(target.parent).free // 3:
        raise ValueError('Invalid object metadata or insufficient free space.')
    response = client.get_object(**args, IfMatch=head['ETag'])
    try:
        with target.open('xb') as output:
            digest = backup.copy_hash(response['Body'], output)
    finally:
        response['Body'].close()
    if target.stat().st_size != size or digest != expected:
        raise ValueError('The cloud object changed or failed checksum verification.')


class Recovery:
    def __init__(self, folder=FOLDER, config_dir=CONFIG):
        self.folder, self.config = folder, config_dir
        self.state_file = folder / '.restore-state.json'
        self.mutex = threading.RLock()
        self.thread = None

    def state(self):
        return json.loads(self.state_file.read_text()) if self.state_file.exists() else {}

    def snapshot(self):
        with self.mutex:
            state = self.state()
            if state.get('status') == 'ready' and time.time() > state['expires']:
                try:
                    with backup.lock_backups(self.folder):
                        if self.state().get('status') == 'ready':
                            self.cleanup(state['id'])
                            state = self.update(status='expired')
                except BlockingIOError:
                    pass
            if state.get('status') == 'checking' and self.thread is None:
                state = self.update(status='interrupted')
            elif state.get('status') in ACTIVE - {'checking'}:
                try:
                    status = json.loads(run(['docker', 'inspect', '--format', '{{json .State}}',
                                             'x-crm-ai-recovery-' + state['id']], timeout=5))
                    if not status['Running'] and self.state().get('status') in ACTIVE:
                        state = self.update(status='interrupted')
                except subprocess.CalledProcessError:
                    # Docker creation can take a moment after the queued state is written.
                    if (time.time() - datetime.fromisoformat(state['updated_utc']).timestamp() > 60
                            and self.state().get('status') in ACTIVE):
                        state = self.update(status='interrupted')
                except subprocess.TimeoutExpired:
                    pass
            return state

    def update(self, **fields):
        state = self.state()
        now = datetime.now(timezone.utc).isoformat()
        if fields.get('status') and fields['status'] != state.get('status'):
            events = state.setdefault('events', [])
            events.append({'status': fields['status'], 'utc': now})
        state.update(fields, updated_utc=now)
        backup.write_json(self.state_file, state)
        return state

    def stage(self, job):
        if not isinstance(job, str) or not JOB_ID.fullmatch(job):
            raise ValueError('Invalid recovery job.')
        return self.folder / ('.restore-' + job)

    def ready(self, job):
        state = self.state()
        if state.get('id') != job or state.get('status') != 'ready' or time.time() > state['expires']:
            raise ValueError('Recovery confirmation is stale.')
        return state

    def cleanup(self, job):
        path = self.stage(job)
        if path.is_symlink():
            raise ValueError('Invalid staging directory.')
        if path.exists():
            shutil.rmtree(path)

    def prepare(self, source, name):
        if source not in ('local', 'cloud') or not isinstance(name, str) or not backup.ARCHIVE_NAME.fullmatch(name):
            raise ValueError('Invalid archive selection.')
        with self.mutex:
            previous = self.state()
            if (previous.get('status') in ACTIVE or previous.get('status') == 'rollback_failed'
                    or previous.get('status') == 'interrupted' and previous.get('switched')):
                raise BlockingIOError('Recovery is already running.')
            handle = backup.lock_backups(self.folder)
            try:
                old = self.state()
                if old.get('id') and old.get('status') != 'rollback_failed':
                    self.cleanup(old['id'])
                job = secrets.token_hex(16)
                stage = self.stage(job)
                stage.mkdir(mode=0o700)
                backup.write_json(self.state_file, {'id': job, 'source': source, 'name': name, 'status': 'checking'})
                self.thread = threading.Thread(target=self.check, args=(handle,), daemon=True)
                self.thread.start()
            except BaseException:
                handle.close()
                raise
        return job

    def check(self, handle):
        state = self.state()
        stage = self.stage(state['id'])
        try:
            target = stage / 'archive.zip'
            if state['source'] == 'local':
                with backup.open_archive(self.folder, state['name']) as src, target.open('xb') as dst:
                    if os.fstat(src.fileno()).st_size > shutil.disk_usage(stage).free // 3:
                        raise ValueError('Insufficient free space.')
                    backup.copy_hash(src, dst)
            else:
                cloud_download(backup.config(self.config / 'b2.env'), state['name'], target)
            password = (self.config / 'zip.password').read_bytes().rstrip(b'\r\n')
            manifest = backup.verify(target, password, stage / 'payload')
            if manifest['format'] != backup.FORMAT or not re.fullmatch(r'r-[A-Za-z0-9-]+', manifest['release']):
                raise ValueError('Use clean-host CLI recovery for this older format.')
            current = backup.config(backup.STACK / '.env')
            if manifest['domain'] != current['MCP_DOMAIN']:
                raise ValueError('The archive belongs to a different installation.')
            cfg = safe_unpack(stage / 'payload/rag/config.tar.gz', stage / 'config')
            saved = backup.config(cfg / 'etc/x-crm-ai-stack/.env')
            if saved['MCP_DOMAIN'] != manifest['domain'] or saved['RELEASE_ID'] != manifest['release']:
                raise ValueError('Manifest and saved configuration differ.')
            for path in ROOTS:
                if not (cfg / path.relative_to('/')).is_dir():
                    raise ValueError('Missing application configuration.')
            safe_unpack(stage / 'payload/repository.tar.gz', stage / 'source')
            for name in ('caddy-data', 'portainer', *backup.WORKSPACE_VOLUMES.values()):
                safe_unpack(stage / f'payload/rag/{name}.tar.gz', stage / name, strip_root=name == 'portainer')
            with target.open('rb') as src:
                digest = backup.copy_hash(src)
            self.update(status='ready', release=manifest['release'], created_utc=manifest['created_utc'],
                        bytes=target.stat().st_size, sha256=digest, expires=int(time.time()) + 1800)
        except Exception as error:
            print(f'Recovery preparation failed ({type(error).__name__}).', flush=True)
            self.update(status='failed')
            self.cleanup(state['id'])
        finally:
            handle.close()

    def cancel(self, job):
        with self.mutex, backup.lock_backups(self.folder):
            self.ready(job)
            self.cleanup(job)
            self.update(status='cancelled')

    def apply(self, job):
        with self.mutex, backup.lock_backups(self.folder):
            self.ready(job)
            env = backup.config(backup.STACK / '.env')
            image = env['MAINTENANCE_IMAGE']
            if not re.fullmatch(r'x-crm-ai-maintenance:r-[A-Za-z0-9-]+', image):
                raise ValueError('Unexpected recovery image.')
            args = ['docker', 'run', '-d', '--rm', '--name', 'x-crm-ai-recovery-' + job, '--network', 'x-crm-ai_management',
                    '--label', 'x-crm-ai.recovery=' + job, '--init', '--entrypoint', '/usr/bin/python3']
            mounts = [*ROOTS, self.folder, RELEASES, LOCK, Path('/var/run/docker.sock')]
            mounts += [self.config, Path('/usr/local/lib/x-crm-ai'), Path('/usr/local/sbin/x-crm-ai-backup'),
                       Path('/usr/local/sbin/x-crm-ai-container-deploy'), Path('/etc/sudoers.d/x-crm-ai-deploy')]
            for path in mounts:
                readonly = path in mounts[-5:]
                args += ['--mount', f'type=bind,src={path},dst={path}' + (',readonly' if readonly else '')]
            self.update(status='queued')
            try:
                run([*args, image, '/opt/x-crm-ai/recovery.py', 'worker', job], timeout=30)
            except Exception:
                self.update(status='failed')
                raise


def replace_contents(source, target):
    """Keep the bind-mounted root inode while replacing its contents."""
    if not source.is_dir() or target not in ROOTS:
        raise ValueError('Invalid configuration target.')
    for child in target.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    shutil.copytree(source, target, dirs_exist_ok=True, copy_function=shutil.copy2)


class Worker:
    def __init__(self, recovery, job):
        self.recovery, self.job = recovery, job
        self.stage = recovery.stage(job)
        self.db = 'x-crm-ai-restore-db-' + job
        self.new_volumes = {key: 'x-crm-ai_restore_' + job + '_' + key for key in VOLUMES}
        self.switched = False

    def phase(self, status):
        self.recovery.update(status=status)

    def compose(self, *args, **kwargs):
        return run([*backup.COMPOSE, *args], **kwargs)

    def prepare_configuration(self, current):
        saved = self.stage / 'config/etc/x-crm-ai-stack'
        env = backup.config(saved / '.env')
        self.release = env['RELEASE_ID']
        self.image = 'x-crm-ai-hindsight:' + self.release
        self.workspace_image = 'x-crm-ai-workspace:' + self.release
        self.hermes_image = 'x-crm-ai-hermes:' + self.release
        env.update(HINDSIGHT_IMAGE=self.image, MAINTENANCE_IMAGE=current['MAINTENANCE_IMAGE'],
                   WORKSPACE_IMAGE=self.workspace_image, HERMES_IMAGE=self.hermes_image,
                   AUTH_UID=current['AUTH_UID'], AUTH_GID=current['AUTH_GID'])
        for key in ('MCP_PUBLIC_DOMAIN', 'PORTAINER_TRUSTED_ORIGINS'):
            if key in current:
                env[key] = current[key]
        (saved / '.env').write_text(''.join(f'{k}={v}\n' for k, v in env.items()))
        old_compose = yaml.safe_load((backup.STACK / 'compose.yaml').read_text())
        restored = yaml.safe_load((saved / 'compose.yaml').read_text())
        # Recovery tooling stays current so a restored old app can still be deployed/backed up.
        restored['services']['maintenance'] = copy.deepcopy(old_compose['services']['maintenance'])
        for name, value in old_compose.get('networks', {}).items():
            restored.setdefault('networks', {}).setdefault(name, value)
        restored['services']['hindsight'].setdefault('environment', {})['MCP_PUBLIC_DOMAIN'] = '${MCP_PUBLIC_DOMAIN:-}'
        for key, name in self.new_volumes.items():
            restored.setdefault('volumes', {})[key] = {'name': name, 'external': True}
        restored['volumes'].setdefault('maintenance_socket', old_compose['volumes'].get('maintenance_socket'))
        (saved / 'compose.yaml').write_text(yaml.safe_dump(restored, sort_keys=False))
        backup.write_json(saved / '.volume-map.json', self.new_volumes)
        return restored

    def build_and_restore_data(self, config):
        self.phase('building')
        with (self.stage / 'payload/repository.tar.gz').open('rb') as src:
            run(['docker', 'build', '-t', self.image, '-'], stdin=src, timeout=1800)
        for target, image in (('workspace', self.workspace_image), ('hermes', self.hermes_image)):
            with (self.stage / 'payload/repository.tar.gz').open('rb') as src:
                run(['docker', 'build', '--target', target, '-t', image, '-'], stdin=src, timeout=1800)
        for name in self.new_volumes.values():
            run(['docker', 'volume', 'create', '--label', 'x-crm-ai.recovery=' + self.job, name])
        saved = self.stage / 'config/etc/x-crm-ai-stack'
        args = ['docker', 'run', '-d', '--name', self.db, '--network', 'none',
                '-e', 'POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password',
                '-e', 'POSTGRES_INITDB_ARGS=--encoding=UTF8 --locale=C.UTF-8',
                '-v', self.new_volumes['postgres_data'] + ':/var/lib/postgresql/data',
                '-v', str(saved / 'init-postgres.sh') + ':/docker-entrypoint-initdb.d/10-project.sh:ro']
        for secret in ('postgres_password', 'auth_password', 'hindsight_password'):
            args += ['-v', str(saved / 'secrets' / secret) + ':/run/secrets/' + secret + ':ro']
        self.phase('database')
        run([*args, config['services']['db']['image']])
        for attempt in range(120):
            try:
                run(['docker', 'exec', self.db, 'pg_isready', '-h', '127.0.0.1', '-U', 'postgres'], timeout=5)
                break
            except subprocess.SubprocessError:
                time.sleep(1)
        else:
            raise RuntimeError('Recovery database did not start.')
        for db in backup.DBS:
            with (self.stage / f'payload/rag/db/{db}.dump').open('rb') as src:
                run(['docker', 'exec', '-i', self.db, 'pg_restore', '-U', 'postgres', '--exit-on-error',
                     '--single-transaction', '-d', db], stdin=src, timeout=1800)
        run(['docker', 'stop', '-t', '60', self.db])
        run(['docker', 'rm', self.db])
        # Tar input was already checked for paths, types, checksums and ZIP authentication.
        for name, archive in (('caddy_data', 'caddy-data'), ('portainer_data', 'portainer'), *backup.WORKSPACE_VOLUMES.items()):
            with (self.stage / f'payload/rag/{archive}.tar.gz').open('rb') as src:
                run(['docker', 'run', '--rm', '-i', '--network', 'none', '--user', '0:0',
                     '-v', self.new_volumes[name] + ':/data', '--entrypoint', 'tar', self.image,
                     '-xzf', '-', '--no-same-owner', '-C', '/data'], stdin=src)
            if name in backup.WORKSPACE_VOLUMES:
                run(['docker', 'run', '--rm', '--network', 'none', '--user', '0:0',
                     '-v', self.new_volumes[name] + ':/data', '--entrypoint', 'chown', self.image,
                     '-R', '1000:1000', '/data'])

    def stop(self):
        # Removing only this Compose project's containers keeps the worker/network alive.
        self.compose('stop', '--timeout', '90')
        self.compose('rm', '-f')

    def start_and_check(self):
        self.compose('up', '-d', '--wait', '--wait-timeout', '360', timeout=600)
        self.compose('exec', '-T', 'hindsight', 'python3', '/opt/x-crm-ai/tests/probe_hindsight.py', timeout=60)
        # Verify actual version and public protection, not merely a running container.
        code = "import json,urllib.request; d=json.load(urllib.request.urlopen('http://127.0.0.1:8888/ext/healthz')); assert d['release']==__import__('sys').argv[1]"
        self.compose('exec', '-T', 'hindsight', 'python3', '-c', code, self.release)
        env = backup.config(backup.STACK / '.env')
        domains = list(dict.fromkeys(filter(None, (env['MCP_DOMAIN'], env.get('MCP_PUBLIC_DOMAIN')))))
        curl = ['curl', '--silent', '--show-error', '--noproxy', '*', '--max-time', '15']
        for attempt in range(12):
            try:
                for domain in domains:
                    connection = [*curl, '--fail', '--connect-to', f'{domain}:443:caddy:443']
                    data = run([*connection, f'https://{domain}/healthz'], timeout=20)
                    if json.loads(data)['release'] != self.release:
                        raise ValueError('Unexpected public release.')
                    discovery = json.loads(run([*connection, f'https://{domain}/.well-known/oauth-authorization-server'], timeout=20))
                    if discovery['issuer'] != f'https://{domain}':
                        raise ValueError('Unexpected OAuth issuer.')
                    for port, path in ((443, '/mcp'), (8443, '/api/banks?limit=1')):
                        code = run([*curl, '--connect-to', f'{domain}:{port}:caddy:{port}', '-H', 'Accept: application/json',
                                    '-o', '/dev/null', '-w', '%{http_code}', f'https://{domain}:{port}{path}'], timeout=20)
                        if code != b'401':
                            raise ValueError('Public authentication check failed.')
                run([*curl, '--fail', 'http://portainer:9000/api/status'], timeout=20)
                return
            except (subprocess.SubprocessError, ValueError):
                if attempt == 11:
                    raise
                time.sleep(2)

    def restore_ownership(self, env):
        # The archive includes selected auth/public-key files, not their parent directory metadata.
        ROOTS[1].chmod(0o750)
        ROOTS[2].chmod(0o755)
        for path in (ROOTS[0] / 'secrets/hindsight-codex', ROOTS[0] / 'secrets/work-accounts'):
            if not path.is_dir():
                continue
            for item in [path, *path.rglob('*')]:
                os.chown(item, 1000, 1000)
        for path in (ROOTS[1] / 'directory', ROOTS[0] / 'notifications'):
            for item in [path, *path.rglob('*')]:
                os.chown(item, int(env['AUTH_UID']), int(env['AUTH_GID']))
        os.chown(ROOTS[1], 0, int(env['AUTH_GID']))
        for item in ROOTS[1].iterdir():
            if item.is_file():
                os.chown(item, 0, int(env['AUTH_GID']))

    def execute(self):
        import fcntl
        state = self.recovery.state()
        if state.get('id') != self.job or state.get('status') != 'queued':
            raise ValueError('Recovery was not confirmed.')
        # Allow the launcher's short transaction to release its lock first.
        with (self.recovery.folder / '.backup.lock').open('a') as operation, LOCK.open('a') as deployment:
            fcntl.flock(operation, fcntl.LOCK_EX)
            fcntl.flock(deployment, fcntl.LOCK_EX)
            try:
                with (self.stage / 'archive.zip').open('rb') as src:
                    if backup.copy_hash(src) != state['sha256']:
                        raise ValueError('Prepared archive changed.')
                current = backup.config(backup.STACK / '.env')
                self.phase('safety')
                password = (self.recovery.config / 'zip.password').read_bytes().rstrip(b'\r\n')
                safety = backup.create(self.recovery.folder, password, deployment_locked=True)
                self.recovery.update(safety=safety.name)
                for root in ROOTS:
                    shutil.copytree(root, self.stage / 'previous' / root.name)
                config = self.prepare_configuration(current)
                self.build_and_restore_data(config)
                self.phase('switching')
                self.switched = True
                self.recovery.update(switched=True)
                self.stop()
                for root in ROOTS:
                    replace_contents(self.stage / 'config' / root.relative_to('/'), root)
                self.restore_ownership(current)
                shutil.copyfile(self.stage / 'payload/repository.tar.gz', RELEASES / (self.release + '.tar.gz'))
                self.phase('validating')
                self.start_and_check()
                self.phase('success')
                # Upload and retention are optional housekeeping after a successful restore.
                try:
                    b2 = self.recovery.config / 'b2.env'
                    if b2.is_file():
                        backup.upload(safety, backup.config(b2))
                    backup.rotate(self.recovery.folder, backup.load_retention(self.recovery.config / 'settings.json'), safety)
                except Exception:
                    self.recovery.update(retention_pending=True)
            except Exception as error:
                print(f'Recovery failed ({type(error).__name__}).', flush=True)
                self.recovery.update(failed_phase=self.recovery.state()['status'], error_type=type(error).__name__)
                if self.switched:
                    self.phase('rollback')
                    try:
                        self.stop()
                        for root in ROOTS:
                            replace_contents(self.stage / 'previous' / root.name, root)
                        self.restore_ownership(current)
                        self.release = current['RELEASE_ID']
                        self.start_and_check()
                        self.phase('rolled_back')
                    except Exception as rollback_error:
                        print(f'Recovery rollback needs administrator attention ({type(rollback_error).__name__}).', flush=True)
                        self.phase('rollback_failed')
                else:
                    self.phase('failed')
            finally:
                try:
                    run(['docker', 'rm', '-f', self.db], timeout=60)
                except subprocess.SubprocessError:
                    pass
                if self.recovery.state()['status'] in ('failed', 'rolled_back'):
                    for name in self.new_volumes.values():
                        try:
                            run(['docker', 'volume', 'rm', name])
                        except subprocess.SubprocessError:
                            pass
                # Previous volumes are deliberately retained for manual fallback after success.
                if self.recovery.state()['status'] != 'rollback_failed':
                    self.recovery.cleanup(self.job)


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['worker'])
    parser.add_argument('job')
    args = parser.parse_args()
    Worker(Recovery(), args.job).execute()
