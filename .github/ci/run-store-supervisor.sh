#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/../.."

discovery=false
candidate_backup=false
if [[ $# == 3 && $1 == --public-discovery && $2 =~ ^[0-9a-f]{40}$ &&
      $3 =~ ^[0-9]{4}\.[0-9]{2}\.[0-9]{2}$ ]]; then
  discovery=true
elif [[ $# == 5 && $1 == --candidate-backup && $2 == /* &&
        $3 =~ ^[0-9a-f]{40}$ && $4 =~ ^[0-9]{4}\.[0-9]{2}\.[0-9]{2}$ && $5 == /* ]]; then
  candidate_backup=true
elif [[ $# != 5 || $1 == --public-discovery || $1 == --candidate-backup ]]; then
  echo "Usage: $0 LOCAL_ABSOLUTE_REPO BASE_SHA BASE_VERSION CANDIDATE_SHA CANDIDATE_VERSION" >&2
  echo "       $0 --public-discovery CANDIDATE_SHA CANDIDATE_VERSION" >&2
  echo "       $0 --candidate-backup VERIFIED_MIRROR_DIR CANDIDATE_SHA VERSION BACKUP_PATH" >&2
  exit 2
fi

devcontainer=ghcr.io/home-assistant/devcontainer:6-apps@sha256:e6f269912a1af89a1c1509201296f9754f96a99a1cfce99cd992ffbc7fc689ae
supervisor=ghcr.io/home-assistant/amd64-hassio-supervisor:2026.11.0
supervisor_digest=sha256:d05746deeda1a03e3e319bc022ab2e029c0d336bd4aa5094802bf8286ed10395
core_version=${QA_CORE_VERSION:-2026.11.3}
broker_version=${QA_MOSQUITTO_VERSION:-7.1.3}
for version in "$core_version" "$broker_version"; do
  if [[ ! $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "Expected a stable version for Core and Mosquitto: $version" >&2
    exit 2
  fi
done
lab=
scratch=$(mktemp -d)
cleanup() {
  local status=$?
  if [[ -n $lab ]]; then
    if (( status != 0 )); then
      timeout 8 docker exec "$lab" tail -n 30 /tmp/qa-supervisor-boot.log || true
      timeout 12 docker exec "$lab" systemctl show docker.service dbus.service \
        -p Id -p ActiveState -p Result -p ExecMainStatus || true
      timeout 12 docker exec "$lab" docker ps -a \
        --format '{{.Names}} {{.Image}} {{.Status}}' || true
    fi
    # Let systemd stop the nested Docker daemon before removing its volumes.
    timeout 45 docker stop --timeout 30 "$lab" >/dev/null || true
    if ! timeout 120 docker rm --force --volumes "$lab" >/dev/null; then
      echo "Could not remove the disposable lab container $lab." >&2
      status=1
    fi
  fi
  rm -rf -- "$scratch"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

if [[ -n $(git status --porcelain --untracked-files=no) ]]; then
  echo 'Run from a clean harness commit so the log identifies the actual scripts.' >&2
  exit 2
fi
printf 'Supervisor harness SHA: %s\n' "$(git rev-parse HEAD)"
if $discovery; then
  printf 'Public discovery candidate SHA/version: %s %s\n' "$2" "$3"
elif $candidate_backup; then
  printf 'Backup source SHA/version: %s %s\n' "$3" "$4"
else
  printf 'Baseline SHA/version: %s %s\nCandidate SHA/version: %s %s\n' "$2" "$3" "$4" "$5"
  bash .github/ci/prepare-store-mirror.sh "$scratch/source" "$@"
fi

retry() {
  local attempts=$1
  shift
  for ((i=0; i<attempts; i++)); do
    if "$@" >/dev/null 2>&1; then
      return
    fi
    sleep 5
  done
  return 1
}

ha_check() {
  local predicate=$1
  shift
  # CLI 5.6 raw JSON may exit zero on a Supervisor API error.
  timeout 8 docker exec "$lab" ha "$@" --raw-json |
    jq -e "select(.result == \"ok\") | .data | $predicate"
}

core_http_ready() {
  timeout 8 docker exec "$lab" curl --fail --silent \
    "http://127.0.0.1:$1/api/onboarding" | jq -e 'type == "array"'
}

test "$(timeout 15 docker info --format '{{.OSType}}/{{.Architecture}}')" = linux/x86_64
docker info --format 'Engine {{.ServerVersion}}, cgroup {{.CgroupVersion}}'
timeout 180 docker pull --platform linux/amd64 "$devcontainer"
lab=$(docker create --privileged --network bridge \
  --env SUPERVISOR_CHANNEL=stable \
  --volume /var/lib/docker --volume /var/lib/containerd \
  --volume /mnt/supervisor --tmpfs /tmp "$devcontainer")
docker inspect "$lab" | jq -e '.[0] |
  (.HostConfig.NetworkMode == "bridge") and
  (.HostConfig.PortBindings | length == 0) and
  (.Mounts | all(.Type != "bind"))' >/dev/null
timeout 45 docker start "$lab" >/dev/null

echo 'Waiting for the private Docker daemon and D-Bus.'
retry 18 timeout 8 docker exec "$lab" systemctl is-active --quiet docker.service
docker exec "$lab" systemctl is-active --quiet dbus.service
timeout 120 docker exec "$lab" docker pull "$supervisor@$supervisor_digest"
docker exec "$lab" docker tag "$supervisor@$supervisor_digest" "$supervisor"
docker exec "$lab" bash -ec \
  'source /etc/supervisor_scripts/common; test "$SUPERVISOR_VERSION" = 2026.11.0'
launcher=/usr/bin/supervisor_run
if ! $discovery; then
  # Only the disposable Supervisor process sees this private Git rewrite.
  docker cp "$lab:$launcher" "$scratch/supervisor_run"
  python3 - "$scratch/supervisor_run" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
startup = path.read_text()
anchor = '        -e SUPERVISOR_NAME=hassio_supervisor \\' + '\n'
rewrite = (
    '        -e GIT_CONFIG_COUNT=1 \\\n'
    '        -e GIT_CONFIG_KEY_0=url.file:///data/qa-store.git.insteadOf \\\n'
    '        -e GIT_CONFIG_VALUE_0=https://github.com/micschr0/govee2mqtt \\\n'
)
assert startup.count(anchor) == 1
path.write_text(startup.replace(anchor, anchor + rewrite))
PY
  launcher=/tmp/qa_supervisor_run
  docker exec -i "$lab" tee "$launcher" <"$scratch/supervisor_run" >/dev/null
  docker exec "$lab" bash -n "$launcher"
fi
docker exec --detach "$lab" bash -c 'bash "$1" >/tmp/qa-supervisor-boot.log 2>&1' bash "$launcher"

echo 'Waiting for Supervisor and Home Assistant Core.'
retry 65 ha_check '.version == "2026.11.0"' supervisor info
echo 'Supervisor 2026.11.0 ready.'
# Fresh supervised Core defaults to port 80, not the legacy appPort 8123.
core_port_query='.port | numbers | select(. >= 1 and . <= 65535)'
if ! $discovery; then
  core_port_query="select(.version == \"$core_version\") | $core_port_query"
fi
retry 48 ha_check "$core_port_query" core info
core_port=$(ha_check "$core_port_query" core info)
echo "Core reports port $core_port; checking its onboarding API."
if ! retry 55 core_http_ready "$core_port"; then
  timeout 8 docker exec "$lab" curl --silent --show-error --output /dev/null \
    --write-out 'Core onboarding HTTP status: %{http_code}\n' \
    "http://127.0.0.1:$core_port/api/onboarding" || true
  exit 1
fi
echo 'Core onboarding API ready.'

if $candidate_backup; then
  # shellcheck source=.github/ci/supervisor-api.sh
  source .github/ci/supervisor-api.sh
  docker cp "$2/qa-store.git" "$lab:/mnt/supervisor/"
  docker exec "$lab" git --git-dir=/mnt/supervisor/qa-store.git update-ref refs/heads/main "$3"
  register_regular_store
  assert_regular_store "$3" "$4" false
  timeout 720 docker exec "$lab" ha apps install "$regular_app_id" --no-progress --raw-json |
    jq -e 'if .result == "ok" then true else error(.message) end' >/dev/null
  assert_regular_store "$3" "$4" true

  image="$regular_store_id/amd64-addon-govee2mqtt_security_local:$4"
  image_id=$(docker exec "$lab" docker image inspect --format '{{.Id}}' "$image")
  test "$(docker exec "$lab" docker image inspect --format \
    '{{.Os}}/{{.Architecture}} {{index .Config.Labels "io.hass.type"}} {{index .Config.Labels "io.hass.arch"}} {{index .Config.Labels "io.hass.version"}}' \
    "$image")" = "linux/amd64 app amd64 $4"
  metadata=$(timeout 60 docker exec "$lab" docker run --rm --network none \
    --entrypoint /bin/sh "$image" -ec '
      test "$(/app/govee --version)" = "govee $1"
      /app/govee --help >/dev/null
      dpkg --compare-versions "$(dpkg-query -W -f="\${Version}" zlib1g)" ge "1:1.3.dfsg+really1.3.1-1+deb13u1"
      sha256sum /app/SOURCE.json /app/BUILD-INPUT-SHA256SUMS | cut -d " " -f1
    ' sh "$4")
  expected=$(cd "$2/after-package/govee2mqtt_security_local" &&
    sha256sum SOURCE.json SHA256SUMS | cut -d ' ' -f1)
  test "$metadata" = "$expected"
  echo "Verified runner image: $image ($image_id)"

  # A source-app backup includes the locally built image and original Store configuration.
  backup=$(timeout 180 docker exec "$lab" ha backups new --name govee-qa-candidate \
    --app "$regular_app_id" --raw-json --no-progress |
    jq -er 'select(.result == "ok") | .data.slug | select(test("^[a-f0-9]{8}$"))')
  api_timeout=120 api "backups/$backup/download" --fail > "$5"
  test -s "$5"
  printf '%s\n' "$image_id" > "$5.image-id"
  echo 'Exported the candidate-only Supervisor backup.'
  exit
fi

if $discovery; then
  # shellcheck source=.github/ci/supervisor-api.sh
  source .github/ci/supervisor-api.sh
  echo 'Reading the public store from the unmodified Supervisor Git process.'
  advertised=$(timeout 30 docker exec "$lab" docker exec hassio_supervisor \
    git ls-remote --symref "$regular_store_url" HEAD refs/heads/main)
  printf -v expected 'ref: refs/heads/main\tHEAD\n%s\tHEAD\n%s\trefs/heads/main' "$2" "$2"
  if [[ $advertised != "$expected" ]]; then
    echo 'Public HEAD/main does not resolve to the pinned candidate.' >&2
    exit 1
  fi
  register_regular_store
  assert_regular_store "$2" "$3" false
  printf 'PASS: public Store %s discovered %s at %s (%s); no app installed.\n' \
    "$regular_store_url" "$regular_app_id" "$2" "$3"
  exit
fi

echo 'Installing the Supervisor-managed test MQTT broker.'
retry 12 ha_check \
  "any(.addons[]; .slug == \"core_mosquitto\" and .version_latest == \"$broker_version\")" store apps
timeout 160 docker exec "$lab" ha apps install core_mosquitto --no-progress
timeout 60 docker exec "$lab" ha apps start core_mosquitto --no-progress
retry 16 timeout 8 docker exec "$lab" bash -c ': </dev/tcp/127.0.0.1/1883'
ha_check ".state == \"started\" and .version == \"$broker_version\"" apps info core_mosquitto
echo "Mosquitto $broker_version started and its local TCP listener is reachable."
timeout 8 docker exec "$lab" docker inspect --format '{{.Name}} {{.Config.Image}} {{.Image}}' \
  hassio_supervisor homeassistant app_core_mosquitto
bash .github/ci/check-store-govee-upgrade.sh "$lab" "$core_port" "$scratch/source" "$2" "$3" "$4" "$5"
