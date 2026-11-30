#!/usr/bin/env bash
set -euo pipefail

lab=${1:?disposable lab container ID required}
slug=${2:?installed app ID required}
saved=${3:?captured synthetic options required}
fixture=${4:?candidate-specific fixture JSON required}
# shellcheck source=.github/ci/supervisor-api.sh
source .github/ci/supervisor-api.sh

if ! jq -e '(.option | strings | test("^h60c1_[a-z0-9_]+$")) and
    has("activate") and has("withdraw") and (.activate != .withdraw)' "$fixture" >/dev/null; then
  echo 'Expected a candidate fixture with one h60c1_ option and distinct activate and withdraw values.' >&2
  exit 2
fi
option=$(jq -r .option "$fixture")
for step in activate withdraw; do
  printf 'Checking candidate palette %s option persistence.\n' "$step"
  value=$(jq -c --arg step "$step" '.[$step]' "$fixture")
  jq -c --arg option "$option" --argjson value "$value" \
    '{options:(. + {($option):$value})}' "$saved" |
    api "addons/$slug/options" --data-binary @- |
    jq -e '.result == "ok"' >/dev/null
  timeout 90 docker exec "$lab" ha apps restart "$slug" --no-progress
  api "addons/$slug/info" |
    jq -e --arg option "$option" --argjson value "$value" '
      .result == "ok" and
      (.data | .state == "started" and (.options | has($option) and .[$option] == $value))
    ' >/dev/null
  timeout 8 docker exec "$lab" docker exec "app_$slug" cat /data/options.json |
    jq -e --arg option "$option" --argjson value "$value" \
      'has($option) and .[$option] == $value' >/dev/null
  printf 'PASS: candidate palette %s value survives restart and reaches /data/options.json.\n' "$step"
done
