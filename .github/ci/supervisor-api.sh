# shellcheck shell=bash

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
