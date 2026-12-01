#!/bin/sh
set -eu
set -o pipefail
umask 077

candidate=$1
slug=5f8616cb_govee2mqtt_security_local
store=https://github.com/micschr0/govee2mqtt
fixture=/mnt/data/govee-qa-options.json

api() {
  docker exec -i hassio_cli sh -ec '
    endpoint=$1
    shift
    curl --silent --show-error --header "Authorization: Bearer $SUPERVISOR_TOKEN" \
      --header "Content-Type: application/json" "http://supervisor/$endpoint" "$@"
  ' sh "$@"
}

ok() {
  jq -e 'if .result == "ok" then true else error(.message // "Supervisor operation failed") end' \
    >/dev/null
}

# Keep the mirror inside Supervisor's AppArmor-approved apps data tree.
mirror=/data/apps/qa-store.git
docker exec hassio_supervisor git init -q --bare --initial-branch=main "$mirror"
docker exec hassio_supervisor git --git-dir="$mirror" fetch --quiet /data/govee-qa.bundle \
  refs/heads/candidate:refs/heads/main
gitconfig=/mnt/data/govee-qa-gitconfig
if docker exec hassio_supervisor test -f /etc/gitconfig; then
  docker cp hassio_supervisor:/etc/gitconfig "$gitconfig"
fi
# Git may read /etc/gitconfig, but the confined Git process may not write it.
printf '\n[url "file://%s"]\n\tinsteadOf = %s\n' "$mirror" "$store" >> "$gitconfig"
docker cp "$gitconfig" hassio_supervisor:/etc/gitconfig
test "$(docker exec hassio_supervisor git ls-remote "$store" refs/heads/main | cut -f1)" = "$candidate"
jq -cn --arg repository "$store" '{repository:$repository}' |
  api store/repositories --data-binary @- | ok
test "$(docker exec hassio_supervisor git -C /data/apps/git/5f8616cb rev-parse HEAD)" = "$candidate"
echo 'Supervisor registered the regular Store ID from the private candidate mirror.'

ha apps install core_mosquitto --no-progress --raw-json | ok
api addons/core_mosquitto/info |
  jq -ce --slurpfile fixture "$fixture" '
    select(.result == "ok") | .data.options | objects |
    {boot:"auto",options:(. + {logins:[{username:$fixture[0].mqtt_username,password:$fixture[0].mqtt_password}]})}
  ' |
  api addons/core_mosquitto/options --data-binary @- | ok
ha apps start core_mosquitto --no-progress --raw-json | ok
echo 'The synthetic MQTT broker is running.'

port=$(ha core info --raw-json | jq -er 'select(.result == "ok") | .data.port | numbers')
docker cp /mnt/data/govee-qa-core.py homeassistant:/config/qa_core_probe.py
docker exec -i homeassistant python3 /config/qa_core_probe.py setup "$port" < "$fixture" |
  jq -Rce 'select(length > 0)' > /mnt/data/govee-qa-refresh.json
test -s /mnt/data/govee-qa-refresh.json

engine=$(docker version --format '{{.Server.Version}}')
test "$engine" = 29.8.2
docker load -i /dev/disk/by-id/virtio-govee-qa-builder >/dev/null
docker image inspect "docker:$engine-cli" >/dev/null
if ! curl -fsSL --max-time 25 -o /dev/null \
  https://snapshot.debian.org/archive/debian/20261122T000000Z/dists/trixie/InRelease; then
  echo 'The HAOS guest cannot fetch the pinned Debian InRelease over HTTPS.' >&2
  getent ahostsv4 snapshot.debian.org >&2 || true
  exit 1
fi

if ! ha apps install "$slug" --no-progress --raw-json | ok; then
  # This is the build stage, before the bridge receives any MQTT settings.
  docker logs --tail 200 hassio_supervisor 2>&1 |
    grep -Ei 'build|failed|error|timeout|lookup|no space' |
    sed -E 's#(https?://[^ ?"]+)\?[^ "]+#\1?[redacted]#g' |
    grep -viE 'authorization|password|credential' | tail -35 >&2 || true
  exit 1
fi
jq -c '{boot:"auto",options:(.mqtt_host = "127.0.0.1" | .scan = "127.0.0.1")}' "$fixture" |
  api "addons/$slug/options" --data-binary @- | ok
echo 'Supervisor installed and configured the candidate; no app start was requested.'
