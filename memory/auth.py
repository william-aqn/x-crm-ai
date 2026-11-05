import os

import jwt
from fastapi import APIRouter, Request
from starlette.responses import JSONResponse, Response


def request_origin(request, primary):
    public_domain = os.getenv("MCP_PUBLIC_DOMAIN")
    if public_domain and request.url.hostname == public_domain:
        return "https://" + public_domain
    return primary


def auth_routes(origin, public_key):
    router = APIRouter()
    client_id = os.getenv("MCP_CLIENT_ID", "x-crm-ai-chatgpt")

    @router.get("/.well-known/oauth-protected-resource/mcp")
    async def discovery(request: Request):
        host = request_origin(request, origin)
        return JSONResponse({"resource": host + "/mcp", "authorization_servers": [host],
                             "scopes_supported": ["memory", "offline_access"], "bearer_methods_supported": ["header"]})

    @router.get("/internal/mcp-authorize")
    async def authorize(request: Request):
        host = request_origin(request, origin)
        resource = host + "/mcp"
        metadata = host + "/.well-known/oauth-protected-resource/mcp"
        header = request.headers.get("authorization", "").split()
        try:
            if len(header) != 2 or header[0].lower() != "bearer":
                raise ValueError
            token = jwt.decode_complete(header[1], public_key.read_bytes(), algorithms=["RS256"], issuer=host,
                audience=resource, options={"require": ["exp", "iat", "sub", "client_id", "scp"]})
            claims = token["payload"]
            if (token["header"].get("typ", "").lower() != "at+jwt" or not claims["sub"]
                    or claims["client_id"] != client_id or not isinstance(claims["scp"], list)):
                raise ValueError
        except (jwt.InvalidTokenError, ValueError, TypeError, AttributeError):
            return Response(status_code=401, headers={"WWW-Authenticate": f'Bearer resource_metadata="{metadata}", scope="memory offline_access"'})
        if "memory" not in claims["scp"]:
            return Response(status_code=403, headers={"WWW-Authenticate": 'Bearer error="insufficient_scope", scope="memory"'})
        return Response(status_code=204)

    @router.get("/healthz")
    async def health():
        return JSONResponse({"status": "ok", "release": os.getenv("RELEASE_ID", "local")})

    return router
