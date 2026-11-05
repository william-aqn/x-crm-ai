import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient

from fastapi import FastAPI
from auth import auth_routes


class AuthorizationTest(unittest.TestCase):
    def test_discovery_and_scoped_authelia_tokens(self):
        origin = "https://mcp.example.test"
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        now = int(time.time())
        claims = dict(iss=origin, aud=origin + "/mcp", sub="owner", client_id="registered-client",
                      scp=["memory"], iat=now, exp=now + 300)
        with tempfile.TemporaryDirectory() as directory:
            pem = Path(directory) / "issuer.pub"
            pem.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM,
                                                          serialization.PublicFormat.SubjectPublicKeyInfo))
            app = FastAPI()
            with patch.dict(os.environ, MCP_CLIENT_ID="registered-client"):
                app.include_router(auth_routes(origin, pem))
            with TestClient(app, base_url=origin) as client:
                metadata = client.get("/.well-known/oauth-protected-resource/mcp").json()
                self.assertEqual(metadata["authorization_servers"], [origin])
                self.assertEqual(metadata["resource"], origin + "/mcp")
                self.assertIn("offline_access", metadata["scopes_supported"])
                headers = {"Accept": "application/json, text/event-stream"}
                challenge = client.get("/internal/mcp-authorize", headers=headers)
                self.assertEqual(challenge.status_code, 401)
                self.assertIn('scope="memory offline_access"', challenge.headers["WWW-Authenticate"])
                for changes, typ, expected in [
                    ({}, "at+jwt", 204), ({"aud": origin}, "at+jwt", 401), ({}, "JWT", 401),
                    ({"scp": ["openid"]}, "at+jwt", 403), ({"exp": now - 1}, "at+jwt", 401),
                    ({"client_id": "x-crm-ai-chatgpt"}, "at+jwt", 401), ({"iss": origin + "/"}, "at+jwt", 401),
                    ({"scp": ["memory", "offline_access"]}, "at+jwt", 204),
                    ({"scp": ["offline_access"]}, "at+jwt", 403),
                ]:
                    with self.subTest(changes=changes, typ=typ):
                        token = jwt.encode({**claims, **changes}, key, algorithm="RS256", headers={"typ": typ})
                        response = client.get("/internal/mcp-authorize", headers={**headers, "Authorization": "Bearer " + token})
                        self.assertEqual(response.status_code, expected)
                public = "https://public.example.test"
                with patch.dict(os.environ, MCP_PUBLIC_DOMAIN="public.example.test"):
                    metadata = client.get(public + "/.well-known/oauth-protected-resource/mcp").json()
                    self.assertEqual(metadata["authorization_servers"], [public])
                    self.assertEqual(metadata["resource"], public + "/mcp")
                    self.assertIn("offline_access", metadata["scopes_supported"])
                    for issuer, audience, expected in [(public, public, 204), (origin, public, 401), (public, origin, 401)]:
                        token = jwt.encode({**claims, "iss": issuer, "aud": audience + "/mcp"}, key,
                                           algorithm="RS256", headers={"typ": "at+jwt"})
                        response = client.get(public + "/internal/mcp-authorize", headers={"Authorization": "Bearer " + token})
                        self.assertEqual(response.status_code, expected)
