"""Root-only initial provisioning. Standard output never contains credentials."""

import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
from pathlib import Path
from string import Template
from textwrap import indent


def password_hash(password):
    def encode(value):
        return base64.b64encode(value).decode().rstrip("=").replace("+", ".")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha512", password.encode(), salt, 310_000)
    return f"$pbkdf2-sha512$310000${encode(salt)}${encode(digest)}"


domain = sys.argv[1]
domains = [domain]
public_domain = os.getenv("MCP_PUBLIC_DOMAIN")
if public_domain:
    if public_domain == domain or not re.fullmatch(r"[a-z0-9]+(?:[.-][a-z0-9]+)+", public_domain):
        sys.exit("Invalid public domain.")
    domains.append(public_domain)
cfg = Path("/etc/x-crm-ai-auth")
private = cfg / "settings.json"
handoff = Path("/root/x-crm-ai-first-login.json")
os.umask(0o077)


def write_config(path, value):
    staging = path.with_suffix(".new")
    staging.write_text(value, encoding="utf-8")
    shutil.chown(staging, "root", "x-crm-ai-auth")
    staging.chmod(0o640)
    staging.replace(path)


directory = cfg / "directory/users.json"
if not private.exists():
    if handoff.exists() or directory.exists():
        sys.exit("Existing login files. Restore settings.json before provisioning.")
    password, client_secret = secrets.token_urlsafe(27), secrets.token_urlsafe(48)
    handoff.write_text(json.dumps(dict(client_id="x-crm-ai-chatgpt", client_secret=client_secret,
                                       username="owner", password=password), indent=2) + "\n")
    users = {"owner": {"displayname": "x-crm-ai", "password": password_hash(password),
                           "email": f"owner@{domain}", "groups": []}}
    write_config(directory, json.dumps({"users": users}, ensure_ascii=False, indent=2))
    settings = {key: secrets.token_urlsafe(64) for key in ("session_secret", "storage_secret", "hmac_secret")}
    settings["client_hash"] = password_hash(client_secret)
    settings["callbacks"] = ["https://chatgpt.com/connector_platform_oauth_redirect"]
    private.write_text(json.dumps(settings, indent=2) + "\n")

if not directory.is_file():
    sys.exit("Restore the OAuth login file before provisioning.")

settings = json.loads(private.read_text())
users = json.loads(directory.read_text())["users"]
if len(users) != 1:
    sys.exit("Exactly one owner account is required.")
owner = next(iter(users))
client_id = settings.setdefault("oauth_client_id", "x-crm-ai-chatgpt")
key_id = settings.setdefault("oauth_key_id", "x-crm-ai-rsa")
if (not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", owner)
        or any(not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", value) for value in (client_id, key_id))):
    sys.exit("Invalid owner, OAuth client or signing key identifier.")
callbacks = settings.pop("callbacks")
if not callbacks or any(not re.fullmatch(
    r"https://chatgpt\.com/(?:connector_platform_oauth_redirect|connector/oauth/[A-Za-z0-9_-]+)", url
) for url in callbacks):
    sys.exit("Expected exact ChatGPT HTTPS callbacks in settings.json")
key = cfg / "signing.pem"
if not key.exists():
    subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:3072",
                    "-out", str(key)], check=True, stderr=subprocess.DEVNULL)
subprocess.run(["openssl", "pkey", "-in", str(key), "-pubout", "-out",
                "/etc/x-crm-ai-mcp/issuer.pub"], check=True)
Path("/etc/x-crm-ai-mcp/issuer.pub").chmod(0o644)
template = Path(__file__).with_name("authelia.yml.in").read_text(encoding="utf-8")
destination = cfg / "container.yml"
write_config(destination, Template(template).substitute(
    session_cookies=json.dumps([{"domain": host, "authelia_url": f"https://{host}"} for host in domains]),
    audiences=json.dumps([f"https://{host}/mcp" for host in domains]),
    signing_key=indent(key.read_text().strip(), " " * 10),
    redirect_uris="\n".join(" " * 10 + "- " + json.dumps(url) for url in callbacks), **settings))
identity = Path("/etc/x-crm-ai-stack/secrets/identity.env")
staged = identity.with_suffix(".new")
staged.write_text(f"MCP_OWNER={owner}\nMCP_CLIENT_ID={client_id}\n")
staged.chmod(0o600)
staged.replace(identity)
