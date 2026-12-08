#!/usr/bin/env bash
# Exercise the deployed panel proxy rules inside an isolated Caddy container.
set -euo pipefail
cd "$(dirname "$0")/.."
image=$(awk '$1 == "image:" && $2 ~ /^caddy:/ {print $2}' compose.yaml)
docker run --rm -i --network none \
    --add-host auth:127.0.0.1 --add-host workspace:127.0.0.1 --add-host hindsight:127.0.0.1 \
    -e MCP_DOMAIN=localhost -e PASEO_RELAY_DOMAIN=localhost -e WORKSPACE_PROXY_KEY=synthetic \
    -v "$PWD/ops/Caddyfile:/etc/caddy/Caddyfile:ro" --entrypoint sh "$image" -eu <<'SH'
mkdir -p /etc/caddy/extra-sites
cat > /etc/caddy/extra-sites/test.caddy <<'CADDY'
http://:8080 {
    import public_site localhost
}
http://:9091 {
    @owner header Cookie *authelia_session=synthetic*
    handle @owner {
        header Remote-User owner
        respond 200
    }
    respond 401
}
http://:8090, http://:8888 {
    respond "{header.Remote-User}|{header.Cookie}|{header.Authorization}"
}
CADDY
caddy start --config /etc/caddy/Caddyfile
for path in /board/ /board/api/agenda /settings/openai/; do
    for lang in en ru; do
        reply=$(wget -qO- --header "Cookie: authelia_session=synthetic; x_crm_ai_lang=$lang; other=private" \
            --header "Authorization: Bearer synthetic" "http://127.0.0.1:8080$path")
        if [ "$reply" != "owner|x_crm_ai_lang=$lang|" ]; then
            echo "Unexpected upstream headers for $path ($lang)" >&2
            exit 1
        fi
    done
done
SH
