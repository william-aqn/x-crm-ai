"""Copy the official static Codex device-login client from its pinned npm release."""
import base64
import hashlib
import platform
import shutil
import tarfile
import tempfile
from pathlib import Path
from urllib.request import urlopen

version = "0.166.0"
machine = platform.machine()
arch, integrity = {
    "x86_64": ("x64", "CxDm3+D1cpbGJeHrdzINoG+3wn9BVncP4qpZaaNYkxe8iPtRJOYyCJnnPoVjWRIBvI9vPKbRoifsMSA5xDaUpw=="),
    "aarch64": ("arm64", "w0ScAsBr9aZKtIFrh6HN6KU2yjKKeSCzYfbb7DB0Ccj4BYPzeZtUeQprbycLCwuX3AFQdbdjapmLho2iot74jQ=="),
}[machine]
url = f"https://registry.npmjs.org/@openai/codex/-/codex-{version}-linux-{arch}.tgz"
with tempfile.TemporaryFile() as archive:
    with urlopen(url, timeout=90) as response:
        shutil.copyfileobj(response, archive)
    archive.seek(0)
    if hashlib.file_digest(archive, "sha512").digest() != base64.b64decode(integrity):
        raise ValueError("Unexpected Codex package checksum.")
    archive.seek(0)
    with tarfile.open(fileobj=archive, mode="r:gz") as tar:
        member = tar.getmember(f"package/vendor/{machine}-unknown-linux-musl/bin/codex")
        with tar.extractfile(member) as binary, Path("/tmp/codex").open("wb") as out:
            shutil.copyfileobj(binary, out)
Path("/tmp/codex").chmod(0o755)
