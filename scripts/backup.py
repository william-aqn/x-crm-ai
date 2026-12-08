#!/usr/bin/python3
"""Create, verify, extract or upload an encrypted x-crm-ai recovery ZIP."""

import argparse
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pyzipper

STACK = Path("/etc/x-crm-ai-stack")
COMPOSE = ["docker", "compose", "--project-directory", str(STACK), "-p", "x-crm-ai", "-f", str(STACK / "compose.yaml")]
DBS = ("hindsight", "x_crm_ai_auth")
BASE_MEMBERS = {"repository.tar.gz", "rag/config.tar.gz", "rag/caddy-data.tar.gz", "rag/portainer.tar.gz",
           *(f"rag/db/{db}.dump" for db in DBS)}
WORKSPACE_VOLUMES = {'calendar_data': 'calendar', 'hermes_staff_data': 'hermes-staff', 'hermes_client_data': 'hermes-client'}
MEMBERS = BASE_MEMBERS | {f'rag/{name}.tar.gz' for name in WORKSPACE_VOLUMES.values()}
MANIFEST = "manifest.json"
FORMAT = 4
SETTINGS = Path("/etc/x-crm-ai-backup/settings.json")
ARCHIVE_NAME = re.compile(r"x-crm-ai-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}\.zip")


def retention(value):
    if type(value) is not int or not 1 <= value <= 100:
        raise ValueError("Keep between 1 and 100 local backups.")
    return value


def load_retention(path=SETTINGS):
    return load_settings(path)["keep"]


def cloud_retention(value):
    if type(value) is not int or not 1 <= value <= 3650:
        raise ValueError("Keep B2 backups between 1 and 3650 days.")
    return value


def load_settings(path=SETTINGS):
    settings = {"keep": 2, "b2_retention_days": 90}
    if path.exists():
        settings.update(json.loads(path.read_text()))
    retention(settings["keep"])
    cloud_retention(settings["b2_retention_days"])
    return settings


def archives(folder):
    return sorted((p for p in folder.iterdir() if ARCHIVE_NAME.fullmatch(p.name)
                   and not p.is_symlink() and p.is_file()), reverse=True)


def open_archive(folder, name):
    if not isinstance(name, str) or not ARCHIVE_NAME.fullmatch(name):
        raise FileNotFoundError("Unknown archive.")
    try:
        fd = os.open(folder / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as error:
        raise FileNotFoundError("Unknown archive.") from error
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise FileNotFoundError("Unknown archive.")
    return os.fdopen(fd, "rb")


def write_json(path, value):
    temporary = path.with_suffix(".new")
    with temporary.open("w") as handle:
        json.dump(value, handle)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    temporary.chmod(0o600)
    temporary.replace(path)


def lock_backups(folder):
    import fcntl
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle = (folder / ".backup.lock").open("a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException:
        handle.close()
        raise
    return handle


def rotate(folder, keep, newest):
    retention(keep)
    if newest.parent != folder or newest not in archives(folder):
        raise ValueError("The newly verified backup is missing.")
    removed = []
    # Always retain this successful run, even when the host clock has moved backwards.
    previous = [p for p in archives(folder) if p != newest]
    for path in previous[keep - 1:]:
        path.unlink()
        removed.append(path.name)
    return removed


def create_and_rotate(folder, password, keep, upload_settings=None, b2_retention_days=90):
    """Caller holds lock_backups for the complete create/upload/rotation transaction."""
    retention(keep)
    cloud_retention(b2_retention_days)
    archive = create(folder, password)
    if upload_settings is not None:
        upload(archive, upload_settings)
        removed_cloud = rotate_cloud(upload_settings, b2_retention_days, archive.name)
        print(f"B2 retention: {b2_retention_days} days; removed {removed_cloud} expired versions.", flush=True)
    removed = rotate(folder, keep, archive)
    print(f"Local retention: {keep}; removed {len(removed)} older archives.", flush=True)
    return archive


def config(path):
    return dict(line.split("=", 1) for line in path.read_text().splitlines() if line.strip() and not line.lstrip().startswith("#"))


def copy_hash(stream, target=None, prefix=b""):
    if prefix and stream.read(len(prefix)) != prefix:
        raise ValueError("Source returned an unexpected archive or dump format.")
    digest = hashlib.sha256(prefix)
    if target and prefix:
        target.write(prefix)
    while chunk := stream.read(1024 * 1024):
        digest.update(chunk)
        if target:
            target.write(chunk)
    return digest.hexdigest()


@contextmanager
def output(args, stdin=None):
    # Callers supply only a short HTTP header through stdin. Large dumps are streamed from stdout.
    with subprocess.Popen(args, stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
                          stdout=subprocess.PIPE) as proc:
        try:
            if stdin:
                proc.stdin.write(stdin)
                proc.stdin.close()
            yield proc.stdout
            if proc.wait() != 0:
                raise RuntimeError(f"{args[0]} failed. Backup incomplete.")
        finally:
            proc.stdout.close()
            if proc.poll() is None:
                proc.kill()


@contextmanager
def portainer_backup(domain, config_dir):
    # Pin the request to local Caddy and validate its TLS certificate. Credentials stay off argv.
    url = f"https://{domain}/portainer/api/"
    curl = ["curl", "--fail", "--silent", "--show-error", "--noproxy", "*", "--connect-timeout", "10",
            "--resolve", f"{domain}:443:127.0.0.1", "-H", "Content-Type: application/json"]
    if os.getenv("X_CRM_AI_MAINTENANCE") == "1":
        # The maintenance container reaches Portainer on the private Compose network.
        url = "http://portainer:9000/api/"
        curl = ["curl", "--fail", "--silent", "--show-error", "--noproxy", "*", "--connect-timeout", "10",
                "-H", "Content-Type: application/json"]
    api_key = config_dir / "portainer.api-key"
    if api_key.exists():
        header = "X-API-Key: " + api_key.read_text().strip()
    else:
        body = json.dumps({"Username": "admin", "Password": (STACK / "secrets/portainer_password").read_text().strip()})
        auth = subprocess.run([*curl, "--data-binary", "@-", url + "auth"], input=body.encode(), stdout=subprocess.PIPE)
        if auth.returncode:
            raise RuntimeError(f"Portainer login failed. Configure {api_key} with an administrator API key.")
        header = "Authorization: Bearer " + json.loads(auth.stdout)["jwt"]
    with output([*curl, "-H", "@-", "--data-binary", "{}", url + "backup"], (header + "\n").encode()) as stream:
        yield stream


def verify(path, password, dest=None):
    with pyzipper.AESZipFile(path, "r") as archive:
        archive.setpassword(password)
        files = archive.infolist()
        names = {f.filename for f in files}
        if (MANIFEST not in names or len(files) not in (len(BASE_MEMBERS) + 1, len(MEMBERS) + 1) or len(files) != len(names)
                or any(not (f.flag_bits & 1) or f.wz_aes_strength != 3 for f in files)):
            raise ValueError("Unexpected ZIP format, entries or encryption.")
        if archive.getinfo(MANIFEST).file_size > 65536:
            raise ValueError("Oversized recovery manifest.")
        manifest = json.loads(archive.read(MANIFEST))
        members = names - {MANIFEST}
        expected = MEMBERS if manifest['format'] == FORMAT else BASE_MEMBERS
        if manifest["format"] == 2:
            # Earlier archives used the installation's own authentication database name.
            common = BASE_MEMBERS - {f"rag/db/{DBS[1]}.dump"}
            extra = members - common
            if len(extra) != 1 or not re.fullmatch(r"rag/db/[a-z][a-z0-9_]{0,62}\.dump", next(iter(extra))):
                raise ValueError("Invalid recovery database entry.")
            expected = common | extra
        if manifest["format"] not in (2, 3, FORMAT) or members != expected or set(manifest["sha256"]) != members:
            raise ValueError("Invalid recovery manifest.")
        for name in sorted(members):
            with archive.open(name) as stream:
                if dest:
                    out = dest / name
                    out.parent.mkdir(parents=True, exist_ok=True)
                    with out.open("xb") as handle:
                        digest = copy_hash(stream, handle)
                else:
                    digest = copy_hash(stream)
            if digest != manifest["sha256"][name]:
                raise ValueError(f"Checksum mismatch for {name}.")
        if dest:
            (dest / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n")
        return manifest


@contextmanager
def workspace_snapshot():
    """Freeze only calendar/agent writers during the short file capture, never during upload."""
    cfg = json.loads(subprocess.check_output([*COMPOSE, 'config', '--format', 'json']))
    image = cfg['services']['workspace']['image']
    writers = ['workspace', 'radicale', 'hermes', 'hermes-client']
    if 'work-accounts' in cfg['services']:
        writers.append('work-accounts')
    ids = subprocess.check_output([*COMPOSE, 'ps', '-q', *writers], text=True).split()
    paused = []
    try:
        for cid in ids:
            state = json.loads(subprocess.check_output(['docker', 'inspect', '--format', '{{json .State}}', cid]))
            if state['Running'] and not state['Paused']:
                subprocess.run(['docker', 'pause', cid], check=True, stdout=subprocess.DEVNULL)
                paused.append(cid)
        yield {archive: ['docker', 'run', '--rm', '--network', 'none', '--user', '0:0',
                         '--mount', 'type=volume,src=' + cfg['volumes'][volume]['name'] + ',dst=/source,readonly',
                         '--entrypoint', 'python3', image, '-m', 'workspace.snapshot']
               for volume, archive in WORKSPACE_VOLUMES.items()}
    finally:
        failures = []
        for cid in reversed(paused):
            if subprocess.run(['docker', 'unpause', cid], stdout=subprocess.DEVNULL).returncode:
                failures.append(cid)
        if failures:
            raise RuntimeError('Could not resume calendar/agent containers after snapshot.')


def create(folder, password, deployment_locked=False):
    import fcntl
    if os.geteuid() != 0:
        raise ValueError("Run create as the Docker host administrator.")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    name = f"x-crm-ai-{now:%Y%m%dT%H%M%SZ}-{secrets.token_hex(6)}.zip"
    with (nullcontext() if deployment_locked else (Path("/run/lock") / "x-crm-ai-container-deploy.lock").open("a")) as lock, \
            tempfile.TemporaryDirectory(prefix=".backup-", dir=folder) as tmp:
        # Prevent a code/config switch halfway through capture. Normal database writes continue.
        if lock is not None:
            fcntl.flock(lock, fcntl.LOCK_SH)
        env = config(STACK / ".env")
        release, domain = env["RELEASE_ID"], env["MCP_DOMAIN"]
        if not re.fullmatch(r"r-[A-Za-z0-9-]+", release) or not re.fullmatch(r"[A-Za-z0-9.-]+", domain):
            raise ValueError("Invalid release or domain.")
        live = subprocess.check_output([*COMPOSE, "exec", "-T", "hindsight", "printenv", "RELEASE_ID"], text=True).strip()
        if live != release:
            raise ValueError("Recorded release differs from the running MCP.")
        zipped = Path(tmp) / name
        hashes = {}
        with pyzipper.AESZipFile(zipped, "w", compression=pyzipper.ZIP_STORED, encryption=pyzipper.WZ_AES) as archive:
            archive.setpassword(password)
            archive.setencryption(pyzipper.WZ_AES, nbits=256)

            def add(name, source):
                with source as stream, archive.open(name, "w", force_zip64=True) as target:
                    hashes[name] = copy_hash(stream, target, b"PGDMP" if name.endswith(".dump") else b"\x1f\x8b")

            add("repository.tar.gz", (Path("/var/lib/x-crm-ai-releases") / (release + ".tar.gz")).open("rb"))
            with workspace_snapshot() as snapshots:
                for part, command in snapshots.items():
                    add(f'rag/{part}.tar.gz', output(command))
                # The connector journal and the CRM cursor must share the same snapshot cutoff.
                add("rag/config.tar.gz", output(["tar", "--numeric-owner", "--exclude=*/hindsight-codex/.sign-in-*",
                    "--exclude=*/hindsight-codex/.model-*", "--exclude=*/hindsight-codex/tmp", "--exclude=*/hindsight-codex/models_cache.json",
                    "--exclude=etc/x-crm-ai-backup/zip.password",
                    "-czf", "-", "-C", "/",
                    "etc/x-crm-ai-stack", "etc/x-crm-ai-backup", "etc/x-crm-ai-mcp/issuer.pub", "etc/x-crm-ai-auth/container.yml",
                    "etc/x-crm-ai-auth/settings.json", "etc/x-crm-ai-auth/signing.pem", "etc/x-crm-ai-auth/directory/users.json",
                    "usr/local/lib/x-crm-ai/stack.sh", "usr/local/sbin/x-crm-ai-backup",
                    "usr/local/sbin/x-crm-ai-container-deploy", "etc/sudoers.d/x-crm-ai-deploy"]))
            for db in DBS:
                add(f"rag/db/{db}.dump", output([*COMPOSE, "exec", "-T", "db", "pg_dump", "-U", "postgres", "-Fc", "-d", db]))
            add("rag/caddy-data.tar.gz", output([*COMPOSE, "exec", "-T", "caddy", "tar", "-czf", "-", "-C", "/data", "caddy"]))
            add("rag/portainer.tar.gz", portainer_backup(domain, Path("/etc/x-crm-ai-backup")))
            archive.writestr(MANIFEST, json.dumps({"format": FORMAT, "created_utc": now.isoformat(), "domain": domain,
                              "release": release, "sha256": hashes}, indent=2) + "\n")
        if lock is not None:
            fcntl.flock(lock, fcntl.LOCK_UN)
        verify(zipped, password)
        # Publish only a closed, verified archive. A concurrent run cannot replace an existing backup.
        os.link(zipped, folder / name)
    print(f"Verified local backup: {folder / name}", flush=True)
    return folder / name


def s3_client(settings):
    import boto3
    from botocore.config import Config
    match = re.fullmatch(r"https://s3\.([a-z0-9-]+)\.backblazeb2\.com/?", settings["B2_ENDPOINT_URL"])
    if not match:
        raise ValueError("Expected the HTTPS S3 endpoint of your B2 region.")
    return boto3.client("s3", endpoint_url=settings["B2_ENDPOINT_URL"], region_name=match[1],
        aws_access_key_id=settings["AWS_ACCESS_KEY_ID"], aws_secret_access_key=settings["AWS_SECRET_ACCESS_KEY"],
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}, retries={"mode": "standard"},
                      connect_timeout=10, read_timeout=60,
                      request_checksum_calculation="when_required", response_checksum_validation="when_required"))


def object_key(settings, name):
    if not ARCHIVE_NAME.fullmatch(name):
        raise ValueError("Invalid archive name.")
    return "/".join(filter(None, (settings.get("B2_PREFIX", "x-crm-ai").strip("/"), name)))


def rotate_cloud(settings, days, newest, now=None):
    """After a verified upload, delete only expired managed versions in this exact prefix."""
    cloud_retention(days)
    protected = object_key(settings, newest)
    prefix = protected[:-len(newest)]
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    s3, bucket = s3_client(settings), settings["B2_BUCKET"]
    # Read all pages before deleting: removal must not invalidate pagination markers.
    versions, markers, found = [], [], False
    for page in s3.get_paginator("list_object_versions").paginate(Bucket=bucket, Prefix=prefix):
        for kind, candidates in (("Versions", versions), ("DeleteMarkers", markers)):
            for item in page.get(kind, []):
                key = item["Key"]
                if key == protected:
                    found |= kind == "Versions" and item.get("IsLatest", False)
                    continue
                if not key.startswith(prefix):
                    continue
                name = key[len(prefix):]
                if not ARCHIVE_NAME.fullmatch(name):
                    continue
                try:
                    created = datetime.strptime(name[9:25], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
                except ValueError:
                    continue
                modified, version = item["LastModified"], item.get("VersionId")
                if not isinstance(version, str) or not version or version == "null" or modified.utcoffset() is None:
                    raise ValueError("B2 returned an invalid version record; retention stopped.")
                # A recently uploaded older archive must still get the full retention period.
                if max(created, modified) < cutoff:
                    candidates.append({"Key": key, "VersionId": version})
    if not found:
        raise ValueError("The newly verified B2 archive is missing; retention stopped.")
    # Delete real versions first. A failure must not reveal them by removing their markers.
    for item in versions + markers:
        s3.delete_object(Bucket=bucket, **item)
    return len(versions) + len(markers)


def upload(path, settings):
    from botocore.exceptions import ClientError
    s3 = s3_client(settings)
    bucket = settings["B2_BUCKET"]
    key = object_key(settings, path.name)
    with path.open("rb") as handle:
        digest = copy_hash(handle)
    size = path.stat().st_size
    def matches(head):
        return head["ContentLength"] == size and head["Metadata"].get("sha256") == digest
    try:
        head = s3.head_object(Bucket=bucket, Key=key)
    except ClientError as exc:
        if exc.response["ResponseMetadata"]["HTTPStatusCode"] != 404:
            raise
        s3.upload_file(str(path), bucket, key, ExtraArgs={"ContentType": "application/zip", "Metadata": {"sha256": digest}})
        head = s3.head_object(Bucket=bucket, Key=key)
    if not matches(head):
        raise ValueError("Object size or SHA-256 metadata differs. Local archive retained.")
    print("Verified B2 archive size and SHA-256 metadata.", flush=True)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--password-file", type=Path, default=Path("/etc/x-crm-ai-backup/zip.password"))
    parser.add_argument("--b2-env", type=Path, default=Path("/etc/x-crm-ai-backup/b2.env"))
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("create")
    new.add_argument("--output-dir", type=Path, default=Path("/var/backups/x-crm-ai"))
    new.add_argument("--upload", action="store_true")
    new.add_argument("--keep", type=int, help="Number of local archives to keep (default: saved setting or 2)")
    new.add_argument("--b2-retention-days", type=int, help="B2 retention in days (default: saved setting or 90)")
    for command in ("verify", "extract", "upload"):
        sub = commands.add_parser(command)
        sub.add_argument("archive", type=Path)
        if command == "extract":
            sub.add_argument("destination", type=Path)
    args = parser.parse_args()
    password = args.password_file.read_bytes().rstrip(b"\r\n")
    if not password:
        raise ValueError("Empty ZIP password file.")
    if args.command == "create":
        settings = load_settings()
        keep = settings["keep"] if args.keep is None else retention(args.keep)
        days = settings["b2_retention_days"] if args.b2_retention_days is None else cloud_retention(args.b2_retention_days)
        folder = args.output_dir.resolve()
        with lock_backups(folder):
            create_and_rotate(folder, password, keep, config(args.b2_env) if args.upload else None, days)
    elif args.command == "extract":
        dest = args.destination.resolve()
        if dest.exists():
            raise ValueError("Choose a new extraction directory.")
        with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
            stage = Path(tmp) / "restored"
            stage.mkdir()
            verify(args.archive, password, stage)
            stage.rename(dest)
        print(f"Verified and extracted: {dest}")
    else:
        verify(args.archive, password)
        if args.command == "upload":
            upload(args.archive, config(args.b2_env))
        else:
            print("All encrypted entries and checksums verified.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, KeyError, pyzipper.BadZipFile, subprocess.SubprocessError) as error:
        sys.exit(str(error))
