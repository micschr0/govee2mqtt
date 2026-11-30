#!/usr/bin/env bash
set -euo pipefail

lab=${1:?disposable lab container name required}
core_port=${2:?Core port required}
scratch=${3:?verified mirror directory required}
before_sha=${4:?baseline SHA required}
before_version=${5:?baseline version required}
after_sha=${6:?candidate SHA required}
after_version=${7:?candidate version required}
# shellcheck source=.github/ci/supervisor-api.sh
source .github/ci/supervisor-api.sh
slug=$regular_app_id
app="app_$slug"
package=govee2mqtt_security_local
fixtures=tests/fixtures/addon
mirror=/mnt/supervisor/qa-store.git
case "${QA_REQUIRE_H60C1_CORE_PROBE:-0}" in
  0|1) ;;
  *) echo 'QA_REQUIRE_H60C1_CORE_PROBE must be 0 or 1.' >&2; exit 2 ;;
esac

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

assert_build() {
  local revision=$1 version=$2 archived="$scratch/$3-package/$package"
  local image
  image=$(timeout 8 docker exec "$lab" docker inspect --format '{{.Image}}' "$app")
  test "$(timeout 8 docker exec "$lab" docker image inspect --format \
    '{{.Os}}/{{.Architecture}} {{index .Config.Labels "io.hass.version"}}' "$image")" = "linux/amd64 $version"
  test "$(timeout 8 docker exec "$lab" docker exec "$app" /app/govee --version)" = "govee $version"
  timeout 8 docker exec "$lab" docker exec "$app" cat /app/SOURCE.json |
    cmp "$archived/SOURCE.json" -
  timeout 8 docker exec "$lab" docker exec "$app" cat /app/BUILD-INPUT-SHA256SUMS |
    cmp "$archived/SHA256SUMS" -
  printf 'Running %s at %s; verified image %s and exact package metadata.\n' "$version" "$revision" "$image"
}

wait_for_mqtt() {
  local version=$1 output started_at
  started_at=$(timeout 8 docker exec "$lab" docker inspect --format '{{.State.StartedAt}}' "$app")
  for ((attempt=0; attempt<24; attempt++)); do
    output=$(timeout 8 docker exec "$lab" docker logs --since "$started_at" "$app" 2>&1)
    if [[ "$output" == *"Starting service. version $version"* &&
          "$output" == *'Connected to mqtt broker 127.0.0.1:1883, status='* ]]; then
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
    jq -Se 'select(.result == "ok") | .data.options | objects' > "$target/options.json"
  api "addons/$slug/info" |
    jq -e '.result == "ok" and (.data | .boot_config == "auto" and .boot == "manual")' >/dev/null
  docker exec "$lab" docker exec "$app" cat /data/persistence-marker.txt \
    > "$target/data/persistence-marker.txt"
  docker exec "$lab" docker exec "$app" cat /app/config/persistence-marker.txt \
    > "$target/addon_config/persistence-marker.txt"
  printf '%s' "$refresh_token" | jq -Rs . |
    timeout 150 docker exec -i "$lab" docker exec -i homeassistant \
      python3 /config/qa_core_probe.py entities "$core_port" > "$target/entities.json"
}

set_mirror_head() {
  local actual
  docker exec "$lab" git --git-dir="$mirror" \
    update-ref refs/heads/main "$1"
  actual=$(timeout 15 docker exec "$lab" docker exec hassio_supervisor \
    git ls-remote "$regular_store_url" refs/heads/main)
  test "$actual" = "$1"$'\t'refs/heads/main
  printf 'Private mirror serves %s for the unchanged store URL.\n' "$1"
}

start_lamp() {
  docker exec "$lab" docker exec --detach homeassistant python3 /config/qa_core_probe.py lamp
}

docker cp "$scratch/qa-store.git" "$lab:/mnt/supervisor/"
set_mirror_head "$before_sha"
register_regular_store
assert_regular_store "$before_sha" "$before_version" false

echo 'Configuring synthetic credentials on the disposable broker.'
api addons/core_mosquitto/info |
  jq -ce --slurpfile fixture "$fixtures/options.json" '
    select(.result == "ok") | .data.options | objects
    | {options: (. + {logins:[{username:$fixture[0].mqtt_username,password:$fixture[0].mqtt_password}]})}
  ' |
  save_options core_mosquitto
timeout 60 docker exec "$lab" ha apps restart core_mosquitto --no-progress

echo 'Configuring MQTT in actual Core and starting the loopback lamp fixture.'
docker exec -i "$lab" docker exec -i homeassistant sh -c 'cat > /config/qa_core_probe.py' \
  < .github/ci/store-core-probe.py
refresh_token=$(timeout 90 docker exec -i "$lab" docker exec -i homeassistant \
  python3 /config/qa_core_probe.py setup "$core_port" < "$fixtures/options.json")
test -n "$refresh_token"
start_lamp

echo 'Installing and starting the published baseline under the regular store ID.'
timeout 720 docker exec "$lab" ha apps install "$slug" --no-progress
jq -c '{boot:"manual", options:(.mqtt_host = "127.0.0.1" | .scan = "127.0.0.1")}' "$fixtures/options.json" |
  save_options "$slug"
timeout 90 docker exec "$lab" ha apps start "$slug" --no-progress
assert_app "$before_version"
assert_build "$before_sha" "$before_version" before
wait_for_mqtt "$before_version"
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
assert_regular_store "$after_sha" "$after_version" true
api "addons/$slug/info" | jq -e --arg version "$after_version" \
  '.result == "ok" and (.data | .update_available and .version_latest == $version)' >/dev/null
timeout 720 docker exec "$lab" ha apps update "$slug" --no-progress
timeout 90 docker exec "$lab" ha apps restart "$slug" --no-progress
assert_app "$after_version"
assert_build "$after_sha" "$after_version" after
wait_for_mqtt "$after_version"
capture "$scratch/after"
python3 scripts/verify-addon-fixtures.py "$scratch/after" --baseline "$scratch/before"
cmp "$scratch/before/entities.json" "$scratch/after/entities.json"
echo 'PASS: regular store app ID, real update, options, both mounts, saved manual boot override, MQTT, HA entity identities.'

palette_status=0
if [[ -n ${PALETTE_OPTIONS_FIXTURE:-} ]]; then
  bash .github/ci/check-candidate-palette-options.sh "$lab" "$slug" "$scratch/after/options.json" \
    "$PALETTE_OPTIONS_FIXTURE" || palette_status=$?
else
  echo 'SKIP: optional candidate-specific palette options smoke.'
fi
if [[ ${QA_REQUIRE_H60C1_CORE_PROBE:-0} == 1 ]]; then
  core_probe_log="$scratch/h60c1-core-probe.log"
  if printf '%s' "$refresh_token" | jq -Rs . |
      timeout --kill-after=30s 12m python3 .github/ci/h60c1_core_probe.py lab \
        "$lab" "$core_port" "$slug" | tee "$core_probe_log" &&
      grep -Fxq 'PASS: H60C1 scene lifecycle in real Core and Mosquitto.' "$core_probe_log"; then
    :
  else
    palette_status=$?
    echo "FAIL: required H60C1 Core/Broker probe (exit $palette_status); attempting the full backup restore." >&2
  fi
else
  echo 'SKIP: H60C1 Core/Broker probe is not required for this upgrade replay.'
fi

if (( palette_status == 0 )); then
  echo 'Changing options, boot and both markers before restoring the backup.'
  jq -c '{boot:"auto", options:(.temperature_scale = "F")}' "$scratch/after/options.json" |
    save_options "$slug"
  api "addons/$slug/info" | jq -e \
    '.result == "ok" and (.data | .boot == "auto" and .options.temperature_scale == "F")' >/dev/null
  docker exec "$lab" docker exec "$app" sh -ec '
    printf "%s\n" post-update > /data/persistence-marker.txt
    printf "%s\n" post-update > /app/config/persistence-marker.txt
  '
else
  echo 'Skipping pre-restore writes because the palette check may have left services stopped.'
fi
set_mirror_head "$before_sha"
timeout 60 docker exec "$lab" ha store reload
assert_regular_store "$before_sha" "$before_version" true
echo 'Restoring the full baseline backup in the disposable lab.'
timeout 240 docker exec "$lab" ha backups restore "$backup_slug" --no-progress --raw-json |
  jq -e '.result == "ok"' >/dev/null
if ! assert_app "$before_version"; then
  timeout 90 docker exec "$lab" ha apps start "$slug" --no-progress
fi
assert_app "$before_version"
assert_regular_store "$before_sha" "$before_version" true
assert_build "$before_sha" "$before_version" before
start_lamp
wait_for_mqtt "$before_version"
capture "$scratch/restored"
python3 scripts/verify-addon-fixtures.py "$scratch/restored" --baseline "$scratch/before"
cmp "$scratch/before/options.json" "$scratch/restored/options.json"
cmp "$scratch/before/entities.json" "$scratch/restored/entities.json"
echo 'PASS: regular store full restore recovered baseline build, options, original markers, saved manual boot override, MQTT and HA entity identities.'
exit "$palette_status"
