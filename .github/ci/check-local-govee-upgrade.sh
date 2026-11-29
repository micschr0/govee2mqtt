#!/usr/bin/env bash
set -euo pipefail

lab=${1:?disposable lab container name required}
source .github/ci/supervisor-api.sh
slug=local_govee2mqtt_security_local
app="app_$slug"
package=govee2mqtt_security_local
local_apps=/mnt/supervisor/apps/local
fixtures=tests/fixtures/addon
before_sha=cc5eb5f8d697bba947309f2e99712bc461e0a96b
after_sha=5769efa74ac67bd17f9b204fb79249c5ca063f50
before_version=0.3.0-local-dc4394b28690
after_version=2026.11.22
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT

archive_package() {
  local revision=$1 destination=$2 expected_version=$3
  mkdir -p "$destination"
  git archive "$revision" "$package" | tar -xf - -C "$destination"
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
  docker exec "$lab" docker exec "$app" cat /data/persistence-marker.txt \
    > "$target/data/persistence-marker.txt"
  docker exec "$lab" docker exec "$app" cat /app/config/persistence-marker.txt \
    > "$target/addon_config/persistence-marker.txt"
}

timeout 60 git fetch --no-tags --depth=1 origin "$before_sha" "$after_sha"
archive_package "$before_sha" "$scratch/before-package" "$before_version"
archive_package "$after_sha" "$scratch/after-package" "$after_version"

echo 'Configuring synthetic credentials on the disposable broker.'
api addons/core_mosquitto/info |
  jq -ce --slurpfile fixture "$fixtures/options.json" '
    select(.result == "ok") | .data.options | objects
    | {options: (. + {logins:[{username:$fixture[0].mqtt_username,password:$fixture[0].mqtt_password}]})}
  ' |
  save_options core_mosquitto
timeout 60 docker exec "$lab" ha apps restart core_mosquitto --no-progress

echo 'Installing and starting the baseline under the local app ID.'
docker cp "$scratch/before-package/$package" "$lab:$local_apps/"
timeout 60 docker exec "$lab" ha store reload
timeout 720 docker exec "$lab" ha apps install "$slug" --no-progress
jq -c '{options:(.mqtt_host = "127.0.0.1")}' "$fixtures/options.json" | save_options "$slug"
timeout 90 docker exec "$lab" ha apps start "$slug" --no-progress
assert_app "$before_version"
wait_for_mqtt
docker exec -i "$lab" docker exec -i "$app" sh -ec 'cat > /data/persistence-marker.txt' \
  < "$fixtures/data/persistence-marker.txt"
docker exec -i "$lab" docker exec -i "$app" sh -ec 'cat > /app/config/persistence-marker.txt' \
  < "$fixtures/addon_config/persistence-marker.txt"
capture "$scratch/before"

echo 'Creating a full baseline backup in the disposable lab.'
backup_slug=$(timeout 180 docker exec "$lab" ha backups new --name govee-qa-baseline \
  --raw-json --no-progress | jq -er 'select(.result == "ok") | .data.slug | strings')

echo 'Updating the installed app without uninstalling or changing its ID.'
docker exec "$lab" mv "$local_apps/$package" /mnt/supervisor/verification-baseline
docker cp "$scratch/after-package/$package" "$lab:$local_apps/"
timeout 60 docker exec "$lab" ha store reload
api "addons/$slug/info" | jq -e --arg version "$after_version" \
  '.result == "ok" and (.data | .update_available and .version_latest == $version)' >/dev/null
timeout 720 docker exec "$lab" ha apps update "$slug" --no-progress
timeout 90 docker exec "$lab" ha apps restart "$slug" --no-progress
assert_app "$after_version"
wait_for_mqtt
capture "$scratch/after"
python3 scripts/verify-addon-fixtures.py "$scratch/after" --baseline "$scratch/before"
echo 'PASS: same local app ID, real update, options and both mounts, MQTT reconnect.'

echo 'Changing both markers to prove the backup restores their original bytes.'
docker exec "$lab" docker exec "$app" sh -ec '
  printf "%s\n" post-update > /data/persistence-marker.txt
  printf "%s\n" post-update > /app/config/persistence-marker.txt
'
docker exec "$lab" mv "$local_apps/$package" /mnt/supervisor/verification-candidate
docker exec "$lab" mv /mnt/supervisor/verification-baseline "$local_apps/$package"
timeout 60 docker exec "$lab" ha store reload
echo 'Restoring the full baseline backup in the disposable lab.'
timeout 240 docker exec "$lab" ha backups restore "$backup_slug" --no-progress
if ! assert_app "$before_version"; then
  timeout 90 docker exec "$lab" ha apps start "$slug" --no-progress
fi
assert_app "$before_version"
wait_for_mqtt
capture "$scratch/restored"
python3 scripts/verify-addon-fixtures.py "$scratch/restored" --baseline "$scratch/before"
echo 'PASS: full backup restored baseline version, typed options, both original markers and MQTT.'
