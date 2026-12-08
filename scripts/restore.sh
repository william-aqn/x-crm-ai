#!/usr/bin/env bash
# Disaster recovery on an empty Debian Docker host. Never replace an existing stack.
set -Eeuo pipefail
umask 077
[[ $EUID == 0 && $# == 2 ]] || { echo 'Usage (root): restore.sh backup.zip password-file' >&2; exit 2; }
archive=$(realpath -e "$1"); pass=$(realpath -e "$2")
cd "$(dirname "${BASH_SOURCE[0]}")/.."
stack=/etc/x-crm-ai-stack
exec 9>/run/lock/x-crm-ai-container-deploy.lock
flock -w 60 9
for path in "$stack" /etc/x-crm-ai-auth /etc/x-crm-ai-mcp /var/lib/x-crm-ai-releases \
    /etc/sudoers.d/x-crm-ai-deploy /usr/local/lib/x-crm-ai/stack.sh /usr/local/sbin/x-crm-ai-{backup,container-deploy}; do
    [[ ! -e $path && ! -L $path ]] || { echo "Already present: $path. Use a new host." >&2; exit 1; }
done
docker info >/dev/null; docker compose version >/dev/null
occupied=$(docker ps -aq --filter label=com.docker.compose.project=x-crm-ai)
volumes=$(docker volume ls --format '{{.Name}}' | grep '^x-crm-ai_' || true)
[[ -z $occupied && -z $volumes ]] || { echo 'Existing project containers or volumes. Refusing to restore.' >&2; exit 1; }
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
/usr/bin/python3 scripts/backup.py --password-file "$pass" extract "$archive" "$work/recovery"
if [[ $(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["format"])' "$work/recovery/manifest.json") == 2 ]]; then
    mkdir "$work/source"
    tar -xzf "$work/recovery/repository.tar.gz" --no-same-owner -C "$work/source"
    flock -u 9
    bash "$work/source/scripts/restore.sh" "$archive" "$pass"
    exit
fi
data="$work/recovery/rag"
tar -xzf "$data/config.tar.gz" --no-same-owner --same-permissions -C /
# This file came from the authenticated host configuration, independently of the app build context.
# shellcheck source=/dev/null
source "$stack/.env"
install -d -m 0700 -o 1000 -g 1000 "$stack/secrets/hindsight-codex"
# The Codex client also needs to update its own cache and working directories after restore.
chown -hR 1000:1000 "$stack/secrets/hindsight-codex"
if [[ -d $stack/secrets/work-accounts ]]; then chown -hR 1000:1000 "$stack/secrets/work-accounts"; fi
for name in auth.json x-crm-ai-model.json; do
    if [[ -f "$stack/secrets/hindsight-codex/$name" ]]; then
        chmod 0600 "$stack/secrets/hindsight-codex/$name"
    fi
done
[[ $RELEASE_ID =~ ^r-[A-Za-z0-9-]+$ && $HINDSIGHT_IMAGE == "x-crm-ai-hindsight:$RELEASE_ID" ]]
id x-crm-ai-auth &>/dev/null || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin x-crm-ai-auth
id x-crm-ai-deploy &>/dev/null || useradd --create-home --user-group --shell /bin/bash x-crm-ai-deploy
chown root:x-crm-ai-auth /etc/x-crm-ai-auth /etc/x-crm-ai-auth/container.yml
chmod 0750 /etc/x-crm-ai-auth
chown -R x-crm-ai-auth:x-crm-ai-auth /etc/x-crm-ai-auth/directory "$stack/notifications"
chmod 0700 /etc/x-crm-ai-auth/directory
sed -i -e "s/^AUTH_UID=.*/AUTH_UID=$(id -u x-crm-ai-auth)/" -e "s/^AUTH_GID=.*/AUTH_GID=$(id -g x-crm-ai-auth)/" "$stack/.env"
visudo -cf /etc/sudoers.d/x-crm-ai-deploy >/dev/null
ssh-keygen -lf "$stack/deploy.pub" >/dev/null
# shellcheck disable=SC2016
printf 'restrict %s\n' "$(cat "$stack/deploy.pub")" | runuser -u x-crm-ai-deploy -- sh -ec '
    umask 077; mkdir -p "$HOME/.ssh"; read -r line; touch "$HOME/.ssh/authorized_keys"
    grep -Fqx -- "$line" "$HOME/.ssh/authorized_keys" || printf "%s\n" "$line" >> "$HOME/.ssh/authorized_keys"'
install -d -m 0700 /etc/x-crm-ai-backup /var/lib/x-crm-ai-releases /var/backups/x-crm-ai
if [[ ! -e /etc/x-crm-ai-backup/zip.password ]]; then install -m 0600 "$pass" /etc/x-crm-ai-backup/zip.password; fi
install -m 0600 "$work/recovery/repository.tar.gz" "/var/lib/x-crm-ai-releases/$RELEASE_ID.tar.gz"
docker build -t "$HINDSIGHT_IMAGE" - < "$work/recovery/repository.tar.gz"
if grep -q '^  maintenance:' "$stack/compose.yaml"; then
    docker build --target maintenance -t "${MAINTENANCE_IMAGE:?}" - < "$work/recovery/repository.tar.gz"
fi
if [[ -n ${WORKSPACE_IMAGE:-} ]]; then
    docker build --target workspace -t "$WORKSPACE_IMAGE" - < "$work/recovery/repository.tar.gz"
    docker build --target hermes -t "${HERMES_IMAGE:?}" - < "$work/recovery/repository.tar.gz"
fi
cd "$stack"
python3 - <<'PY'
import json, subprocess
config = json.loads(subprocess.check_output(['docker', 'compose', 'config', '--format', 'json']))
for value in config.get('volumes', {}).values():
    if value.get('external'):
        subprocess.run(['docker', 'volume', 'create', value['name']], check=True, stdout=subprocess.DEVNULL)
PY
docker compose up -d --wait db
for db in hindsight x_crm_ai_auth; do
    docker compose exec -T db pg_restore -U postgres --exit-on-error --single-transaction -d "$db" < "$data/db/$db.dump"
done
for service in caddy portainer; do
    volume=$(docker compose config --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["volumes"][sys.argv[1]+"_data"]["name"])' "$service")
    file="$data/$service.tar.gz"
    if [[ $service == caddy ]]; then file="$data/caddy-data.tar.gz"; fi
    docker volume create "$volume" >/dev/null
    docker run --rm -i --network none --user 0:0 -v "$volume:/data" --entrypoint tar \
        "$HINDSIGHT_IMAGE" -xzf - --no-same-owner -C /data < "$file"
done
if [[ -n ${WORKSPACE_IMAGE:-} ]]; then
    for pair in calendar_data:calendar hermes_staff_data:hermes-staff hermes_client_data:hermes-client; do
        key=${pair%%:*}; part=${pair#*:}
        volume=$(docker compose config --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["volumes"][sys.argv[1]]["name"])' "$key")
        docker volume create "$volume" >/dev/null
        docker run --rm -i --network none --user 0:0 -v "$volume:/data" --entrypoint tar \
            "$HINDSIGHT_IMAGE" -xzf - --no-same-owner -C /data < "$data/$part.tar.gz"
        docker run --rm --network none --user 0:0 -v "$volume:/data" --entrypoint chown \
            "$HINDSIGHT_IMAGE" -R 1000:1000 /data
    done
fi
docker compose up -d --wait --wait-timeout 360
docker compose exec -T hindsight python3 /opt/x-crm-ai/tests/probe_hindsight.py
printf 'Restored release %s. Check https://%s/healthz, OAuth login and a known Hindsight file.\n' "$RELEASE_ID" "$MCP_DOMAIN"
