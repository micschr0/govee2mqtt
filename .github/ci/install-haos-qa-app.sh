#!/bin/sh
set -eu
set -o pipefail
umask 077

candidate=$1
version=$2
backup_sha=$3
image_id=$4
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

backup_disk=/dev/disk/by-id/virtio-govee-qa-backup
test "$(cat "/sys/class/block/$(basename "$(readlink -f "$backup_disk")")/ro")" = 1
printf '%s  %s\n' "$backup_sha" "$backup_disk" | sha256sum -c
backup=$(docker exec -i hassio_cli sh -ec '
  curl --silent --show-error --fail --header "Authorization: Bearer $SUPERVISOR_TOKEN" \
    --form "file=@-;filename=govee-qa-candidate.tar" http://supervisor/backups/new/upload
' < "$backup_disk" | jq -er 'select(.result == "ok") | .data.slug | strings')
case "$backup" in
  *[!0-9a-f]*|'') echo 'Supervisor returned an invalid backup slug.' >&2; exit 1 ;;
esac
test "${#backup}" -eq 8
ha backups restore "$backup" --app "$slug" --homeassistant=false --no-progress --raw-json | ok
image="5f8616cb/amd64-addon-govee2mqtt_security_local:$version"
test "$(docker image inspect --format '{{.Id}}' "$image")" = "$image_id"
api "addons/$slug/info" | jq -e --arg version "$version" --arg slug "$slug" '
  .result == "ok" and (.data | .slug == $slug and .version == $version and .state == "stopped")
' >/dev/null
printf 'Supervisor restored the candidate with the verified runner image %s.\n' "$image_id"
jq -c '{boot:"auto",options:(.mqtt_host = "127.0.0.1" | .scan = "127.0.0.1" | .h60c1_palettes = [])}' "$fixture" |
  api "addons/$slug/options" --data-binary @- | ok
