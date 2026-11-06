#!/usr/bin/env bash
# Installed by bootstrap as /usr/local/sbin/x-crm-ai-container-deploy. Input is a Docker build context.
set -Eeuo pipefail
umask 077
[[ $EUID == 0 && $# == 0 ]]
# shellcheck source=scripts/stack.sh
source /usr/local/lib/x-crm-ai/stack.sh
exec 9>/run/lock/x-crm-ai-container-deploy.lock
flock -w 600 9
# shellcheck source=/dev/null
source "$stack/.env"
previous=${RELEASE_ID:?Bootstrap the containers before using the deployment key}
build_release
if compose up -d --wait --wait-timeout 360 && check_release && record_release; then
    printf 'Deployed %s\n' "$RELEASE_ID"
else
    use_release "$previous"
    if ! compose up -d --wait --wait-timeout 120 || ! check_release; then
        echo 'Rollback needs attention.' >&2; exit 1
    fi
    echo 'Previous container image restored.' >&2
    exit 1
fi
# Keep recent app images. Only remove this project's older release tags.
mapfile -t old < <(docker image ls x-crm-ai-hindsight --format '{{.Tag}}' | sed -n '/^r-/p' | sort -r | tail -n +4)
for tag in "${old[@]}"; do
    if [[ $tag != "$RELEASE_ID" && $tag != "$previous" ]]; then
        docker image rm "x-crm-ai-hindsight:$tag" >/dev/null
        for component in maintenance workspace hermes; do
            if docker image inspect "x-crm-ai-$component:$tag" >/dev/null 2>&1; then
                docker image rm "x-crm-ai-$component:$tag" >/dev/null
            fi
        done
        rm -f -- "/var/lib/x-crm-ai-releases/$tag.tar.gz"
    fi
done
