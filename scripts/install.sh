#!/usr/bin/env bash
# Install from a local checkout. The first connection uses the VPS administrator's SSH access.
set -Eeuo pipefail
umask 077
cd "$(dirname "${BASH_SOURCE[0]}")/.."
[[ $# == 1 && $1 =~ ^[a-z0-9]+([.-][a-z0-9]+)+$ ]] || { echo 'Usage: bash scripts/install.sh mcp.example.org' >&2; exit 2; }
domain=$1
host=${INSTALL_HOST:-$domain}
port=${DEPLOY_PORT:-22}
[[ $host =~ ^[A-Za-z0-9][A-Za-z0-9.-]*$ && $port =~ ^[0-9]+$ ]] || exit 2
key=${DEPLOY_SSH_KEY_FILE:-$PWD/prod/id_ed25519_deploy}
mkdir -p -- "$(dirname "$key")"
if [[ ! -e $key ]]; then
    [[ ! -e $key.pub ]] || { echo 'Private deployment key is missing; restore it first.' >&2; exit 1; }
    ssh-keygen -q -t ed25519 -N '' -C x-crm-ai-deploy -f "$key" </dev/null
fi
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
ssh-keygen -y -f "$key" > "$work/deploy.pub"
printf '%s\n' "$domain" > "$work/domain"
bash scripts/package.sh > "$work/source.tgz"
tar -czf - -C "$work" source.tgz deploy.pub domain | ssh -T -p "$port" \
    -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o GlobalKnownHostsFile=/dev/null \
    -o LogLevel=ERROR -o ConnectTimeout=15 -o ServerAliveInterval=15 "root@$host" '
    set -eu
    umask 077
    dir=$(mktemp -d)
    trap '\''rm -rf -- "$dir"'\'' EXIT
    cd "$dir"
    tar -xzf - -- source.tgz deploy.pub domain
    IFS= read -r domain < domain
    mkdir source
    tar -xzf source.tgz -C source
    bash source/scripts/bootstrap.sh "$domain" "$dir/deploy.pub"'
