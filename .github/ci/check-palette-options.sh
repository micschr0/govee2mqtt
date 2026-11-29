#!/usr/bin/env bash
set -euo pipefail

lab=${1:?disposable lab container name required}
slug=local_h60c1_palette_form_probe
fixture=.github/ci/h60c1_palette_form_probe
options_endpoint="addons/$slug/options"

api() {
  # Expand the disposable Supervisor token only inside its CLI container.
  # shellcheck disable=SC2016
  timeout 12 docker exec -i "$lab" docker exec -i hassio_cli sh -eu -c '
    endpoint=$1
    shift
    curl --silent --show-error --header "Authorization: Bearer $SUPERVISOR_TOKEN" \
      --header "Content-Type: application/json" "http://supervisor/$endpoint" "$@"
  ' sh "$@"
}

read_palettes() {
  api "addons/$slug/info" |
    jq -ce 'select(.result == "ok") | .data.options.h60c1_palettes | arrays'
}

save_palettes() {
  jq -cn --argjson values "$1" '{options:{temperature_scale:"C",h60c1_palettes:$values}}' |
    api "$options_endpoint" --data-binary @-
}

expect_saved() {
  save_palettes "$1" | jq -e '.result == "ok"' >/dev/null
  read_palettes | jq -e --argjson expected "$1" '. == $expected' >/dev/null
}

timeout 12 docker exec "$lab" mkdir -p /mnt/supervisor/apps/local
timeout 12 docker cp "$fixture" "$lab:/mnt/supervisor/apps/local/"
timeout 70 docker exec "$lab" ha store reload
timeout 180 docker exec "$lab" ha apps install "$slug" --no-progress
timeout 60 docker exec "$lab" ha apps start "$slug" --no-progress
echo 'Checking the synthetic device log.'
for ((attempt=0; attempt<10; attempt++)); do
  probe_logs=$(timeout 8 docker exec "$lab" docker logs "app_$slug" 2>&1)
  if [[ "$probe_logs" == *'Synthetic device: Desk lamp (H60C1), ID 00:00:00:00:00:00:00:02'* ]]; then
    break
  fi
  sleep 1
done
test "$attempt" -lt 10

echo 'Checking options metadata and defaults.'
api "addons/$slug/info" | jq -e '
  .result == "ok" and
  any(.data.schema[]; .name == "h60c1_palettes" and .type == "schema" and .multiple) and
  .data.translations.en.configuration.h60c1_palettes.fields.device.name == "Govee device ID"
' >/dev/null
test "$(read_palettes)" = '[]'

first='[{"device":"00:00:00:00:00:00:00:02","key":"evening","name":"Evening","segment_1":"#D04020","segment_2":"#208040"}]'
echo 'Checking valid and invalid saves.'
expect_saved "$first"
invalid=$(jq -c '.[0].segment_2 = "#badhex"' <<< "$first")
save_palettes "$invalid" | jq -e '.result == "error"' >/dev/null
read_palettes | jq -e --argjson expected "$first" '. == $expected' >/dev/null

renamed=$(jq -c '.[0].name = "Quiet evening" | del(.[0].segment_2)' <<< "$first")
echo 'Checking edit, restart, and deletion.'
expect_saved "$renamed"
timeout 60 docker exec "$lab" ha apps restart "$slug" --no-progress
read_palettes | jq -e --argjson expected "$renamed" '. == $expected' >/dev/null
expect_saved '[]'
echo 'PASS: live Supervisor schema, options validation, save/readback, restart, and deletion.'
