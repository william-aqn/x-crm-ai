"""Opt-in Docker recovery exercise; uses only fresh, named test volumes and containers.

Run in the maintenance image with a Docker socket and a private staging directory
mounted at the SAME absolute path on the Docker host. Set RECOVERY_QA_ROOT,
RECOVERY_QA_APP_IMAGE, RECOVERY_QA_DB_IMAGE. Never use an application config directory.
"""
import hashlib
import io
import json
import os
import secrets
import tarfile
import time
from pathlib import Path

import backup
from recovery import Recovery, Worker, run


def tar(path, entries):
    with tarfile.open(path, 'w:gz') as archive:
        for name, content in entries.items():
            entry = tarfile.TarInfo(name)
            entry.size, entry.mode = len(content), 0o644
            archive.addfile(entry, io.BytesIO(content))


def ready(container):
    import subprocess
    for _ in range(90):
        try:
            run(['docker', 'exec', container, 'pg_isready', '-h', '127.0.0.1', '-U', 'postgres'], timeout=5)
            return
        except subprocess.SubprocessError:
            time.sleep(1)
    raise RuntimeError('Test database did not start.')


def main():
    root = Path(os.environ['RECOVERY_QA_ROOT'])
    if not root.is_absolute() or not root.name.startswith('.qa-recovery-') or not root.is_dir():
        raise ValueError('Use a newly created private QA directory.')
    job = secrets.token_hex(16)
    service = Recovery(root, root)
    stage = service.stage(job)
    cfg = stage / 'config/etc/x-crm-ai-stack'
    (cfg / 'secrets').mkdir(parents=True)
    (stage / 'payload/rag/db').mkdir(parents=True)
    for name in ('postgres_password', 'hindsight_password', 'auth_password'):
        (cfg / 'secrets' / name).write_text('synthetic-qa-password')
    # Use the repository's actual database initialization script.
    (cfg / 'init-postgres.sh').write_bytes(Path('/opt/x-crm-ai/qa-init-postgres.sh').read_bytes())
    (cfg / 'init-postgres.sh').chmod(0o755)
    base = os.environ['RECOVERY_QA_APP_IMAGE']
    tar(stage / 'payload/repository.tar.gz', {'Dockerfile': (f'FROM {base} AS workspace\nFROM {base} AS hermes\nFROM {base}\n').encode()})
    tar(stage / 'payload/rag/caddy-data.tar.gz', {'caddy/qa-marker': b'certificate fixture'})
    tar(stage / 'payload/rag/portainer.tar.gz', {'/portainer.db': b'portainer fixture'})
    for part in backup.WORKSPACE_VOLUMES.values():
        tar(stage / f'payload/rag/{part}.tar.gz', {'qa-marker': ('fixture:' + part).encode()})
    worker = Worker(service, job)
    worker.release = 'r-qa-' + job
    worker.image = 'x-crm-ai-hindsight:' + worker.release
    worker.workspace_image = 'x-crm-ai-workspace:' + worker.release
    worker.hermes_image = 'x-crm-ai-hermes:' + worker.release
    seed = 'x-crm-ai-qa-source-' + job
    seed_volume = seed + '-data'
    db_image = os.environ['RECOVERY_QA_DB_IMAGE']
    marker = b'%PDF-1.7\n' + b'example template\n' * (600 * 1024)
    def start(container, volume, initialize=False):
        args = ['docker', 'run', '-d', '--name', container, '--network', 'none',
                '-e', 'POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password',
                '-v', volume + ':/var/lib/postgresql/data']
        for name in ('postgres_password', 'hindsight_password', 'auth_password'):
            args += ['-v', str(cfg / 'secrets' / name) + ':/run/secrets/' + name + ':ro']
        if initialize:
            args += ['-v', str(cfg / 'init-postgres.sh') + ':/docker-entrypoint-initdb.d/10-project.sh:ro']
        run([*args, db_image])
        ready(container)
    try:
        start(seed, seed_volume, True)
        for db in backup.DBS:
            # Real PostgreSQL ownership, a file larger than 8 MiB and a checked binary digest.
            sql = (f'SET ROLE {db}; CREATE TABLE recovery_original (id int PRIMARY KEY, data bytea);\n'
                   "INSERT INTO recovery_original VALUES (1, decode('" + marker.hex() + "', 'hex'));\n").encode()
            with io.BytesIO(sql) as input_stream:
                # subprocess stdin needs a real file descriptor, so write only synthetic test data.
                path = root / 'seed.sql'
                path.write_bytes(input_stream.read())
            with path.open('rb') as src:
                run(['docker', 'exec', '-i', seed, 'psql', '-X', '-U', 'postgres', '-v', 'ON_ERROR_STOP=1', '-d', db], stdin=src)
            (stage / f'payload/rag/db/{db}.dump').write_bytes(run(['docker', 'exec', seed, 'pg_dump', '-U', 'postgres', '-Fc', '-d', db]))
        worker.build_and_restore_data({'services': {'db': {'image': db_image}}})
        start(worker.db, worker.new_volumes['postgres_data'])
        for db in backup.DBS:
            result = run(['docker', 'exec', worker.db, 'psql', '-At', '-U', 'postgres', '-d', db, '-c',
                          "SELECT octet_length(data)||':'||md5(data) FROM recovery_original WHERE id=1"]).decode().strip()
            assert result == str(len(marker)) + ':' + hashlib.md5(marker).hexdigest(), 'Restored binary data differs'
            owner = run(['docker', 'exec', worker.db, 'psql', '-At', '-U', 'postgres', '-d', db, '-c',
                         "SELECT tableowner FROM pg_tables WHERE tablename='recovery_original'"]).decode().strip()
            assert owner == db, 'Restored ownership differs'
        for name, file, expected in [('caddy_data', '/data/caddy/qa-marker', b'certificate fixture'),
                                     ('portainer_data', '/data/portainer.db', b'portainer fixture'),
                                    *[(k, '/data/qa-marker', ('fixture:' + v).encode()) for k,v in backup.WORKSPACE_VOLUMES.items()]]:
            assert run(['docker', 'run', '--rm', '--network', 'none', '-v', worker.new_volumes[name] + ':/data:ro',
                        '--entrypoint', 'cat', worker.image, file]) == expected
        print(json.dumps({'result': 'passed', 'databases': list(backup.DBS), 'original_bytes': len(marker),
                          'volume_payloads': ['caddy', 'portainer', *backup.WORKSPACE_VOLUMES.values()]}))
    finally:
        import subprocess
        for name in (seed, worker.db):
            try:
                run(['docker', 'rm', '-f', name])
            except subprocess.SubprocessError:
                pass
        for name in (seed_volume, *worker.new_volumes.values()):
            try:
                run(['docker', 'volume', 'rm', name])
            except subprocess.SubprocessError:
                pass
        for image in (worker.image, worker.workspace_image, worker.hermes_image):
            try:
                run(['docker', 'image', 'rm', image])
            except subprocess.SubprocessError:
                pass


if __name__ == '__main__':
    os.umask(0o077)
    main()
