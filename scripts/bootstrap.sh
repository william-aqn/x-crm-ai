#!/usr/bin/env bash
# Administrator entry point. Run from a root-owned checkout on Debian 13.
set -Eeuo pipefail
umask 077
cd "$(dirname "${BASH_SOURCE[0]}")/.."
domain=${1:?Usage: bootstrap.sh domain /absolute/path/deploy.pub}
pub=${2:?Provide a public deployment key}
[[ $EUID == 0 && $# == 2 && $domain =~ ^[a-z0-9]+([.-][a-z0-9]+)+$ ]]
[[ -f $pub && $(wc -l < "$pub") -le 1 ]]
ssh-keygen -lf "$pub" >/dev/null
# shellcheck source=scripts/stack.sh
source scripts/stack.sh
if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get -q -o APT::Update::Error-Mode=any update
    apt-get -qy install docker.io docker-cli docker-compose ca-certificates curl openssl python3 sudo
fi
# Docker bind-mounts the deploy lock. Recreate the regular file before Docker at every boot.
printf '%s\n' 'f /run/lock/x-crm-ai-container-deploy.lock 0600 root root -' > /etc/tmpfiles.d/x-crm-ai-deploy.conf
lock_path=/run/lock/x-crm-ai-container-deploy.lock
if [[ -d $lock_path && ! -L $lock_path ]]; then rmdir -- "$lock_path"; fi
systemd-tmpfiles --create /etc/tmpfiles.d/x-crm-ai-deploy.conf
systemctl enable --now docker
if ! /usr/bin/python3 -c 'import pyzipper, boto3, yaml' 2>/dev/null; then
    apt-get -q -o APT::Update::Error-Mode=any update
    DEBIAN_FRONTEND=noninteractive apt-get -qy install python3-pyzipper python3-boto3 python3-yaml
fi
exec 9>/run/lock/x-crm-ai-container-deploy.lock
flock -w 600 9
backup=$(mktemp -d "/root/x-crm-ai-compose-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXXXX")
previous=''
if [[ -f $stack/.env ]]; then
    previous=$(sed -n 's/^RELEASE_ID=//p' "$stack/.env")
    cp -a "$stack" "$backup/stack"
fi
if [[ ! -v MCP_PUBLIC_DOMAIN && -f $stack/.env ]]; then
    MCP_PUBLIC_DOMAIN=$(sed -n 's/^MCP_PUBLIC_DOMAIN=//p' "$stack/.env")
fi
export MCP_PUBLIC_DOMAIN=${MCP_PUBLIC_DOMAIN:-}
if [[ ! -v PASEO_RELAY_BIND_IP && -f $stack/.env ]]; then
    PASEO_RELAY_BIND_IP=$(sed -n 's/^PASEO_RELAY_BIND_IP=//p' "$stack/.env")
fi
export PASEO_RELAY_BIND_IP=${PASEO_RELAY_BIND_IP:-127.0.0.1}
python3 -c 'import ipaddress,sys; assert not ipaddress.IPv4Address(sys.argv[1]).is_unspecified' "$PASEO_RELAY_BIND_IP"
[[ -z $MCP_PUBLIC_DOMAIN || ( $MCP_PUBLIC_DOMAIN != "$domain" && $MCP_PUBLIC_DOMAIN =~ ^[a-z0-9]+([.-][a-z0-9]+)+$ ) ]]
export PORTAINER_TRUSTED_ORIGINS="https://$domain${MCP_PUBLIC_DOMAIN:+,https://$MCP_PUBLIC_DOMAIN}"
for cfg in /etc/x-crm-ai-auth /etc/x-crm-ai-mcp; do
    if [[ -d $cfg ]]; then cp -a "$cfg" "$backup/"; fi
done
id x-crm-ai-auth &>/dev/null || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin x-crm-ai-auth
id x-crm-ai-deploy &>/dev/null || useradd --create-home --user-group --shell /bin/bash x-crm-ai-deploy
deploy_home=$(getent passwd x-crm-ai-deploy | cut -d: -f6)
install -d -m 0700 -o x-crm-ai-deploy -g x-crm-ai-deploy "$deploy_home/.ssh"
# shellcheck disable=SC2016
printf 'restrict %s\n' "$(cat "$pub")" | runuser -u x-crm-ai-deploy -- bash -c '
    set -eu; umask 077; read -r line; touch "$HOME/.ssh/authorized_keys"
    grep -Fqx -- "$line" "$HOME/.ssh/authorized_keys" || printf "%s\n" "$line" >> "$HOME/.ssh/authorized_keys"'
install -d -m 0750 -g x-crm-ai-auth /etc/x-crm-ai-auth
install -d -m 0700 -o x-crm-ai-auth -g x-crm-ai-auth /etc/x-crm-ai-auth/directory
install -d -m 0755 /etc/x-crm-ai-mcp /usr/local/lib/x-crm-ai
install -d -m 0700 "$stack" "$stack/secrets"
install -d -m 0700 -o 1000 -g 1000 "$stack/secrets/hindsight-codex"
install -d -m 0700 -o 1000 -g 1000 "$stack/secrets/work-accounts"
install -d -m 0755 "$stack/proxy" "$stack/proxy/discovery" "$stack/proxy/extra-sites"
install -d -o x-crm-ai-auth -g x-crm-ai-auth -m 0700 "$stack/notifications"
AUTH_UID=$(id -u x-crm-ai-auth); AUTH_GID=$(id -g x-crm-ai-auth); MCP_DOMAIN=$domain
if [[ -z $previous ]]; then
    printf 'MCP_DOMAIN=%s\nAUTH_UID=%s\nAUTH_GID=%s\n' "$domain" "$AUTH_UID" "$AUTH_GID" > "$stack/.env"
fi
export MCP_DOMAIN AUTH_UID AUTH_GID
for secret in postgres_password auth_password; do
    file="$stack/secrets/$secret"
    if [[ ! -s $file ]]; then
        if docker volume inspect x-crm-ai_postgres_data >/dev/null 2>&1; then
            echo "Restore missing database credential $secret before starting the existing volume." >&2; exit 1
        fi
        openssl rand -hex 40 > "$file"
    fi
    # The host parent is root-only. Compose bind-mounts each file into just the containers that need it.
    chmod 0444 "$file"
done
if [[ ! -s $stack/secrets/hindsight_password ]]; then
    if [[ -f $stack/compose.yaml ]] && grep -q 'HINDSIGHT_API_DATABASE_URL' "$stack/compose.yaml"; then
        echo 'Restore the Hindsight password for this stack before continuing.' >&2; exit 1
    fi
    openssl rand -hex 40 > "$stack/secrets/hindsight_password"
fi
if [[ ! -s $stack/secrets/pdf_ticket_key ]]; then openssl rand -hex 32 > "$stack/secrets/pdf_ticket_key"; fi
for secret in workspace_key workspace_client_key; do
    if [[ ! -s $stack/secrets/$secret ]]; then openssl rand -hex 32 > "$stack/secrets/$secret"; fi
    chmod 0444 "$stack/secrets/$secret"
done
if [[ ! -e $stack/secrets/hindsight-model.env ]]; then
    printf '%s\n' 'HINDSIGHT_API_LLM_PROVIDER=none' > "$stack/secrets/hindsight-model.env"
fi
chmod 0600 "$stack/secrets/hindsight-model.env"
chmod 0444 "$stack/secrets/hindsight_password" "$stack/secrets/pdf_ticket_key"
if [[ ! -s $stack/secrets/portainer_password ]]; then
    if docker volume inspect x-crm-ai_portainer_data >/dev/null 2>&1; then
        echo 'Restore the Portainer bootstrap credential for the existing volume.' >&2; exit 1
    fi
    openssl rand -hex 30 | tr -d '\n' > "$stack/secrets/portainer_password"
fi
chmod 0400 "$stack/secrets/portainer_password"
python3 ops/configure_auth.py "$domain"
install -m 0644 compose.yaml "$stack/"
python3 ops/volumes.py "$stack"
install -m 0755 ops/init-postgres.sh "$stack/init-postgres.sh"
if [[ $(realpath "$pub") != "$stack/deploy.pub" ]]; then install -m 0644 "$pub" "$stack/deploy.pub"; fi
install -m 0644 ops/Caddyfile "$stack/proxy/Caddyfile"
install -m 0644 ops/paseo-relay.cfg "$stack/proxy/"
alias_file="$stack/proxy/extra-sites/public.caddy"
if [[ -n $MCP_PUBLIC_DOMAIN ]]; then
    printf '%s {\n import public_site %s\n}\nhttps://%s:8443 {\n import control_site %s\n}\n' \
        "$MCP_PUBLIC_DOMAIN" "$MCP_PUBLIC_DOMAIN" "$MCP_PUBLIC_DOMAIN" "$MCP_PUBLIC_DOMAIN" > "$alias_file.new"
    chmod 0644 "$alias_file.new"; mv -f "$alias_file.new" "$alias_file"
else
    rm -f -- "$alias_file"
fi
install -m 0644 scripts/stack.sh /usr/local/lib/x-crm-ai/stack.sh
install -m 0755 scripts/activate.sh /usr/local/sbin/x-crm-ai-container-deploy
install -m 0755 scripts/backup.py /usr/local/sbin/x-crm-ai-backup
install -d -m 0700 /etc/x-crm-ai-backup /var/backups/x-crm-ai
if [[ ! -e /etc/x-crm-ai-backup/zip.password ]]; then
    openssl rand -hex 32 > /etc/x-crm-ai-backup/zip.password
fi
printf '%s\n' 'x-crm-ai-deploy ALL=(root) NOPASSWD: /usr/local/sbin/x-crm-ai-container-deploy ""' > "$backup/new-sudoers"
visudo -cf "$backup/new-sudoers" >/dev/null
install -m 0440 "$backup/new-sudoers" /etc/sudoers.d/x-crm-ai-deploy

rollback() {
    local status=$?
    trap - EXIT
    if (( status != 0 )); then
        if [[ -n $previous ]]; then
            cp -a "$backup/stack/." "$stack/"
            cp -a "$backup/x-crm-ai-auth/container.yml" /etc/x-crm-ai-auth/container.yml
            use_release "$previous"
            mapfile -t services < <(compose config --services | grep -vx db)
            compose up -d --force-recreate --remove-orphans --no-deps --wait "${services[@]}"
        fi
    fi
    exit "$status"
}
trap rollback EXIT
bash scripts/package.sh > "$backup/build.tgz"
build_release < "$backup/build.tgz"
rm -f "$backup/build.tgz"
compose up -d --wait --wait-timeout 150 db
compose exec -T db bash /docker-entrypoint-initdb.d/10-project.sh
compose up -d --wait --wait-timeout 360 hindsight
compose up -d --wait --wait-timeout 180 workspace hermes hermes-client work-accounts dialog-model
if [[ -z $previous ]]; then
    compose exec -T hindsight python3 -m bank_defaults
fi
compose up -d --wait --wait-timeout 120 control-plane
compose up -d --wait --wait-timeout 120 paseo-gate
compose up -d --wait --wait-timeout 120 --force-recreate --no-deps auth portainer
for site in "$domain" ${MCP_PUBLIC_DOMAIN:+"$MCP_PUBLIC_DOMAIN"}; do
    install -d -m 0755 "$stack/proxy/discovery/$site" "$stack/proxy/discovery/$site/.well-known"
    for doc in oauth-authorization-server openid-configuration; do
        dest="$stack/proxy/discovery/$site/.well-known/$doc"
        compose run --rm --no-deps -T --entrypoint wget caddy -qO- --header="Host: $site" --header='X-Forwarded-Proto: https' \
            "http://auth:9091/.well-known/$doc" | python3 ops/discovery.py "$site" > "$dest.new"
        chmod 0644 "$dest.new"; mv -f "$dest.new" "$dest"
    done
done
compose up -d --wait --wait-timeout 120 --force-recreate --remove-orphans caddy
# A fresh hostname may still be in an ACME resolver's negative DNS cache.
check_release 600
trap - EXIT
record_release
install -m 0440 "$backup/new-sudoers" /etc/sudoers.d/x-crm-ai-deploy
printf 'Compose release %s at https://%s/mcp. Administrator backup %s\n' "$RELEASE_ID" "$domain" "$backup"
