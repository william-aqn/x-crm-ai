#!/usr/bin/env bash
# Shared by the two root-owned entry points. Compose and its mounts live outside the SSH user's home.
stack=/etc/x-crm-ai-stack
compose() { docker compose --env-file "$stack/.env" -p x-crm-ai -f "$stack/compose.yaml" "$@"; }

use_release() {
    RELEASE_ID=$1
    HINDSIGHT_IMAGE="x-crm-ai-hindsight:$RELEASE_ID"
    MAINTENANCE_IMAGE="x-crm-ai-maintenance:$RELEASE_ID"
    WORKSPACE_IMAGE="x-crm-ai-workspace:$RELEASE_ID"
    HERMES_IMAGE="x-crm-ai-hermes:$RELEASE_ID"
    export RELEASE_ID HINDSIGHT_IMAGE MAINTENANCE_IMAGE WORKSPACE_IMAGE HERMES_IMAGE
}
build_release() {
    use_release "r-$(date -u +%Y%m%dT%H%M%SZ)-$(openssl rand -hex 4)"
    save_source_and_build
    docker run --rm --network none --entrypoint python3 -e PUBLIC_ORIGIN=https://mcp.example.test \
        "$HINDSIGHT_IMAGE" -m unittest discover -s /opt/x-crm-ai/tests -v
    docker run --rm --network none --entrypoint /usr/bin/python3 \
        "$MAINTENANCE_IMAGE" -m unittest discover -s /opt/x-crm-ai/tests -v
    docker run --rm --network none --entrypoint python3 "$WORKSPACE_IMAGE" -m unittest discover -s /app/tests -v
}
save_source_and_build() (
    umask 077
    local dir=/var/lib/x-crm-ai-releases file
    install -d -m 0700 "$dir"
    file=$(mktemp "$dir/.incoming-XXXXXXXX")
    trap 'rm -f -- "$file"' EXIT
    cat > "$file"
    docker build --tag "$HINDSIGHT_IMAGE" - < "$file"
    docker build --target maintenance --tag "$MAINTENANCE_IMAGE" - < "$file"
    docker build --target workspace --tag "$WORKSPACE_IMAGE" - < "$file"
    docker build --target hermes --tag "$HERMES_IMAGE" - < "$file"
    mv -T "$file" "$dir/$RELEASE_ID.tar.gz"
)
check_release() {
    local attempts=${1:-20} i
    compose exec -T hindsight python3 /opt/x-crm-ai/tests/probe_hindsight.py || return 1
    compose exec -T workspace python3 -c 'from urllib.request import urlopen; urlopen("http://127.0.0.1:8090/health", timeout=5).close()' || return 1
    compose exec -T hermes /opt/hermes/.venv/bin/python /opt/x-crm-ai/probe_hermes.py || return 1
    compose exec -T hermes-client /opt/hermes/.venv/bin/python /opt/x-crm-ai/probe_hermes.py || return 1
    for ((i=0; i<attempts; i++)); do
        if curl -fsS --max-time 3 --resolve "$MCP_DOMAIN:443:127.0.0.1" "https://$MCP_DOMAIN/healthz" 2>/dev/null |
            python3 -c 'import json,sys; sys.exit(json.load(sys.stdin)["release"] != sys.argv[1])' "$RELEASE_ID" 2>/dev/null &&
            [[ $(curl -s --max-time 3 --resolve "$MCP_DOMAIN:8443:127.0.0.1" -H 'Accept: application/json' \
                -o /dev/null -w '%{http_code}' "https://$MCP_DOMAIN:8443/api/banks?limit=1") == 401 ]]; then return 0; fi
        sleep 1
    done
    return 1
}
record_release() {
    printf 'MCP_DOMAIN=%s\nMCP_PUBLIC_DOMAIN=%s\nPORTAINER_TRUSTED_ORIGINS=%s\nAUTH_UID=%s\nAUTH_GID=%s\nRELEASE_ID=%s\nHINDSIGHT_IMAGE=%s\nMAINTENANCE_IMAGE=%s\nWORKSPACE_IMAGE=%s\nHERMES_IMAGE=%s\n' \
        "$MCP_DOMAIN" "${MCP_PUBLIC_DOMAIN:-}" "https://$MCP_DOMAIN${MCP_PUBLIC_DOMAIN:+,https://$MCP_PUBLIC_DOMAIN}" \
        "$AUTH_UID" "$AUTH_GID" "$RELEASE_ID" "$HINDSIGHT_IMAGE" "$MAINTENANCE_IMAGE" "$WORKSPACE_IMAGE" "$HERMES_IMAGE" > "$stack/.env.new"
    printf 'PASEO_RELAY_BIND_IP=%s\n' "${PASEO_RELAY_BIND_IP:-127.0.0.1}" >> "$stack/.env.new"
    mv -f "$stack/.env.new" "$stack/.env"
}
