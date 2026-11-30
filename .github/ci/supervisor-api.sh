# shellcheck shell=bash

api() {
  # Expand the disposable Supervisor token only inside its CLI container.
  # shellcheck disable=SC2016
  timeout "${api_timeout:-12}" docker exec -i "$lab" docker exec -i hassio_cli sh -eu -c '
    endpoint=$1
    shift
    curl --silent --show-error --header "Authorization: Bearer $SUPERVISOR_TOKEN" \
      --header "Content-Type: application/json" "http://supervisor/$endpoint" "$@"
  ' sh "$@"
}

regular_store_url=https://github.com/micschr0/govee2mqtt
regular_store_id=5f8616cb
regular_app_id="${regular_store_id}_govee2mqtt_security_local"

register_regular_store() {
  jq -cn --arg repository "$regular_store_url" '{repository:$repository}' |
    api_timeout=60 api store/repositories --data-binary @- |
    jq -e 'if .result == "ok" then true else error(.message // "Repository registration failed") end' >/dev/null
}

assert_regular_store() {
  local revision=$1 version=$2 installed=$3 cache="/data/apps/git/$regular_store_id"
  api store |
    jq -e --arg url "$regular_store_url" --arg repo "$regular_store_id" --arg app "$regular_app_id" \
      --arg version "$version" --argjson installed "$installed" '
      .result == "ok" and
      any(.data.repositories[]; .source == $url and .slug == $repo) and
      any(.data.addons[]; .slug == $app and .version_latest == $version and .installed == $installed)
    ' >/dev/null
  test "$(timeout 8 docker exec "$lab" docker exec hassio_supervisor \
    git -C "$cache" config --local --get remote.origin.url)" = "$regular_store_url"
  test "$(timeout 8 docker exec "$lab" docker exec hassio_supervisor \
    git -C "$cache" rev-parse HEAD)" = "$revision"
}
