#!/usr/bin/env bash
set -euo pipefail

lab=${1:?disposable lab container name required}
core_port=${2:?Core port required}
source .github/ci/supervisor-api.sh
slug=5f8616cb_govee2mqtt_security_local
app="app_$slug"
package=govee2mqtt_security_local
fixtures=tests/fixtures/addon
before_sha=d0508859b54b68bb530bb3bf1c2f9dcb70857ed7
after_sha=791f4df9cd8af6e998be9f193fcb59d67c57efa0
before_version=2026.11.25
after_version=2026.11.26
store_url=https://github.com/micschr0/govee2mqtt
mirror=/data/qa-store.git
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT

archive_package() {
  local revision=$1 destination=$2 expected_version=$3
  mkdir -p "$destination"
  git --git-dir="$scratch/qa-store.git" archive "$revision" "$package" | tar -xf - -C "$destination"
  (
    cd "$destination/$package"
    sha256sum --strict --quiet -c SHA256SUMS
    test "$(cat SOURCE_TAG)" = "$expected_version"
    grep -Fx "version: \"$expected_version\"" config.yaml >/dev/null
    grep -F 'ARG CARGO_PROFILE=verification' Dockerfile >/dev/null
  )
  printf 'Verified %s at %s\n' "$expected_version" "$revision"
}

save_options() {
  if ! api "addons/$1/options" --data-binary @- | jq -e '.result == "ok"' >/dev/null; then
    printf 'Supervisor rejected the options for %s.\n' "$1" >&2
    return 1
  fi
}

assert_app() {
  api "addons/$slug/info" | jq -e --arg slug "$slug" --arg version "$1" \
    '.result == "ok" and (.data | .slug == $slug and .version == $version and .state == "started")' >/dev/null
}

wait_for_mqtt() {
  local output
  for ((attempt=0; attempt<24; attempt++)); do
    output=$(timeout 8 docker exec "$lab" docker logs "$app" 2>&1)
    if [[ "$output" == *'Connected to mqtt broker 127.0.0.1:1883, status='* ]]; then
      return
    fi
    sleep 2
  done
  echo 'Govee did not log a completed connection to the local broker.' >&2
  return 1
}

capture() {
  local target=$1
  mkdir -p "$target/data" "$target/addon_config"
  api "addons/$slug/info" |
    jq -e 'select(.result == "ok") | .data.options | objects' > "$target/options.json"
  api "addons/$slug/info" |
    jq -ce 'select(.result == "ok") | .data.boot | strings' > "$target/boot.json"
  docker exec "$lab" docker exec "$app" cat /data/persistence-marker.txt \
    > "$target/data/persistence-marker.txt"
  docker exec "$lab" docker exec "$app" cat /app/config/persistence-marker.txt \
    > "$target/addon_config/persistence-marker.txt"
  printf '%s' "$refresh_token" | jq -Rs . |
    timeout 150 docker exec -i "$lab" docker exec -i homeassistant \
      python3 /config/qa_core_probe.py entities "$core_port" > "$target/entities.json"
}

set_mirror_head() {
  docker exec "$lab" docker exec hassio_supervisor git --git-dir="$mirror" \
    update-ref refs/heads/main "$1"
  actual=$(timeout 15 docker exec "$lab" docker exec hassio_supervisor \
    git ls-remote "$store_url" refs/heads/main)
  test "$actual" = "$1"$'\t'refs/heads/main
  printf 'Private mirror serves %s for the unchanged store URL.\n' "$1"
}

start_lamp() {
  docker exec "$lab" docker exec --detach homeassistant python3 /config/qa_core_probe.py lamp
}

git init -q --bare --initial-branch=main "$scratch/qa-store.git"
timeout 60 git --git-dir="$scratch/qa-store.git" fetch --no-tags "$store_url" "$before_sha" "$after_sha"
git --git-dir="$scratch/qa-store.git" update-ref refs/heads/candidate "$after_sha"
archive_package "$before_sha" "$scratch/before-package" "$before_version"
archive_package "$after_sha" "$scratch/after-package" "$after_version"
docker cp "$scratch/qa-store.git" "$lab:/mnt/supervisor/"
docker exec "$lab" docker exec hassio_supervisor git config --system \
  "url.file://$mirror.insteadOf" "$store_url"
set_mirror_head "$before_sha"
timeout 60 docker exec "$lab" ha store repositories add "$store_url" --no-progress
api store |
  jq -e --arg url "$store_url" --arg slug "$slug" --arg version "$before_version" '
    .result == "ok" and
    any(.data.repositories[]; .source == $url and .slug == "5f8616cb") and
    any(.data.addons[]; .slug == $slug and .version_latest == $version and .installed == false)
  ' >/dev/null

echo 'Configuring synthetic credentials on the disposable broker.'
api addons/core_mosquitto/info |
  jq -ce --slurpfile fixture "$fixtures/options.json" '
    select(.result == "ok") | .data.options | objects
    | {options: (. + {logins:[{username:$fixture[0].mqtt_username,password:$fixture[0].mqtt_password}]})}
  ' |
  save_options core_mosquitto
timeout 60 docker exec "$lab" ha apps restart core_mosquitto --no-progress

echo 'Configuring MQTT in actual Core and starting the loopback lamp fixture.'
docker cp .github/ci/store-core-probe.py "$lab:/tmp/qa_core_probe.py"
docker exec "$lab" docker cp /tmp/qa_core_probe.py homeassistant:/config/qa_core_probe.py
refresh_token=$(timeout 90 docker exec -i "$lab" docker exec -i homeassistant \
  python3 /config/qa_core_probe.py setup "$core_port" < "$fixtures/options.json")
test -n "$refresh_token"
start_lamp

echo 'Installing and starting the published baseline under the regular store ID.'
timeout 720 docker exec "$lab" ha apps install "$slug" --no-progress
jq -c '{options:(.mqtt_host = "127.0.0.1" | .scan = "127.0.0.1")}' "$fixtures/options.json" |
  save_options "$slug"
timeout 90 docker exec "$lab" ha apps start "$slug" --no-progress
assert_app "$before_version"
wait_for_mqtt
docker exec -i "$lab" docker exec -i "$app" sh -ec 'cat > /data/persistence-marker.txt' \
  < "$fixtures/data/persistence-marker.txt"
docker exec -i "$lab" docker exec -i "$app" sh -ec 'cat > /app/config/persistence-marker.txt' \
  < "$fixtures/addon_config/persistence-marker.txt"
capture "$scratch/before"
echo 'Core discovered the baseline lamp and bridge entities.'

echo 'Creating a full baseline backup in the disposable lab.'
backup_slug=$(timeout 180 docker exec "$lab" ha backups new --name govee-qa-baseline \
  --raw-json --no-progress | jq -er 'select(.result == "ok") | .data.slug | strings')

echo 'Updating the installed app without uninstalling or changing its ID.'
set_mirror_head "$after_sha"
timeout 60 docker exec "$lab" ha store reload
api "addons/$slug/info" | jq -e --arg version "$after_version" \
  '.result == "ok" and (.data | .update_available and .version_latest == $version)' >/dev/null
timeout 720 docker exec "$lab" ha apps update "$slug" --no-progress
timeout 90 docker exec "$lab" ha apps restart "$slug" --no-progress
assert_app "$after_version"
wait_for_mqtt
capture "$scratch/after"
python3 scripts/verify-addon-fixtures.py "$scratch/after" --baseline "$scratch/before"
cmp "$scratch/before/boot.json" "$scratch/after/boot.json"
cmp "$scratch/before/entities.json" "$scratch/after/entities.json"
echo 'PASS: regular store app ID, real update, options, both mounts, boot setting, MQTT, HA entity identities.'

echo 'Changing both markers to prove the backup restores their original bytes.'
docker exec "$lab" docker exec "$app" sh -ec '
  printf "%s\n" post-update > /data/persistence-marker.txt
  printf "%s\n" post-update > /app/config/persistence-marker.txt
'
set_mirror_head "$before_sha"
timeout 60 docker exec "$lab" ha store reload
echo 'Restoring the full baseline backup in the disposable lab.'
timeout 240 docker exec "$lab" ha backups restore "$backup_slug" --no-progress
if ! assert_app "$before_version"; then
  timeout 90 docker exec "$lab" ha apps start "$slug" --no-progress
fi
assert_app "$before_version"
start_lamp
wait_for_mqtt
capture "$scratch/restored"
python3 scripts/verify-addon-fixtures.py "$scratch/restored" --baseline "$scratch/before"
cmp "$scratch/before/boot.json" "$scratch/restored/boot.json"
cmp "$scratch/before/entities.json" "$scratch/restored/entities.json"
echo 'PASS: regular store full restore recovered baseline version, options, original markers, boot setting, MQTT and HA entity identities.'
