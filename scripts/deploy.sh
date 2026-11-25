#!/usr/bin/env bash
# Same entry point on a workstation (including Git Bash) and in GitHub Actions.
set -Eeuo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
root=$PWD
[[ $# -le 1 ]] || { echo 'Usage: bash scripts/deploy.sh HOST' >&2; exit 2; }
host=${1:-${DEPLOY_HOST:?Pass the deployment host or set DEPLOY_HOST}}
user=${DEPLOY_USER:-x-crm-ai-deploy}
port=${DEPLOY_PORT:-22}
key=${DEPLOY_SSH_KEY_FILE:-$root/prod/id_ed25519_deploy}
[[ $host =~ ^[A-Za-z0-9][A-Za-z0-9.-]*$ && $user =~ ^[a-z_][a-z0-9_-]*$ && $port =~ ^[0-9]+$ ]]
[[ -s $key ]] || { echo 'Missing SSH private key. See readme.md.' >&2; exit 1; }
ssh_opts=(-p "$port" -i "$key" -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=no
          -o UserKnownHostsFile=/dev/null -o GlobalKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=15
          -o ServerAliveInterval=15 -o ServerAliveCountMax=3)
# Send only application sources. The root-owned Compose configuration and secrets are provisioned separately.
bash scripts/package.sh | ssh -T "${ssh_opts[@]}" "$user@$host" \
    'sudo -n /usr/local/sbin/x-crm-ai-container-deploy'
