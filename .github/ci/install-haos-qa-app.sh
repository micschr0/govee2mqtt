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

docker exec hassio_supervisor sh -ec '
  git init -q --bare --initial-branch=main /data/qa-store.git
  git --git-dir=/data/qa-store.git fetch --quiet /data/govee-qa.bundle \
    refs/heads/candidate:refs/heads/main
  git config --system url.file:///data/qa-store.git.insteadOf "$1"
' sh "$store"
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

ha apps install "$slug" --no-progress --raw-json | ok
jq -c '{boot:"auto",options:(.mqtt_host = "127.0.0.1" | .scan = "127.0.0.1")}' "$fixture" |
  api "addons/$slug/options" --data-binary @- | ok
echo 'Supervisor installed and configured the candidate; no app start was requested.'
