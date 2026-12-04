#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")"

[[ $# == 1 && $1 == --approved-disposable ]] || {
  echo 'Use only on a fresh and approved native Linux amd64 VM with no operator data or credentials.' >&2
  exit 2
}

harness=b951b881c37850f529b8fb61c77f854aa24319c2
baseline=83dd57c069d8527fc399e8124235f7a6a4ef36e6
apps_sha=ac9f22370ca74abf565d720817c9fe6106242a94
devcontainer=ghcr.io/home-assistant/devcontainer:6-apps@sha256:e6f269912a1af89a1c1509201296f9754f96a99a1cfce99cd992ffbc7fc689ae
supervisor_version=2026.12.0
supervisor="ghcr.io/home-assistant/amd64-hassio-supervisor:$supervisor_version"
supervisor_digest=sha256:2a28b0c7e0b06d695c01234a8211acff034fdf49a221d7d08c230d9b989da934
core_version=2026.12.0
core="ghcr.io/home-assistant/qemux86-64-homeassistant:$core_version"
core_digest=sha256:fcb5d7fa03f87c9f06f5ed73ede7e9e6fdfd53a3469769bbd4d1b46e5143172e
broker=ghcr.io/home-assistant/app-mosquitto:7.1.3
broker_digest=sha256:14c17f198c1be7d5632f003fbcb48b546f8ebadba4a3ac26d5119a266bad0d0a
broker_app=app_core_mosquitto
base_probe=app_local_mqtt_need_probe
api_probe=app_local_mqtt_api_probe
lab=
scratch=$(mktemp -d)
stage=preflight

fail() { printf 'FAIL stage=%s\n' "$stage" >&2; exit 1; }
d() { docker --context default "$@"; }
lab_exec() { timeout --kill-after=5 "$1" docker --context default exec "$lab" "${@:2}"; }
inner() { local seconds=$1; shift; lab_exec "$seconds" docker "$@"; }
ha() { local seconds=$1; shift; lab_exec "$seconds" ha "$@" --raw-json; }
ha_ok() { ha "$@" | jq -e '.result == "ok"' >/dev/null; }
app_state() {
  ha 8 apps info "$1" | jq -e --arg state "$2" \
    '.result == "ok" and .data.state == $state' >/dev/null
}
check_store_revision() {
  local revision
  stage="store-revision"
  revision=$(inner 10 exec hassio_supervisor git -C /data/apps/core rev-parse HEAD 2>/dev/null) || fail
  [[ $revision == "$apps_sha" ]] || fail
}
broker_installed_manifest() {
  stage="broker-installed-manifest"
  # A tag can point to an index; compare the selected platform manifest.
  { inner 8 image inspect --platform linux/amd64 \
      --format '{{json .Os}} {{json .Architecture}} {{json .Descriptor}}' "$broker" |
    jq -es --arg digest "$broker_digest" '
      length == 3 and .[0] == "linux" and .[1] == "amd64" and .[2].digest == $digest'; } \
    >/dev/null 2>&1 || fail
  printf 'broker_installed_manifest=%s platform=linux/amd64\n' "$broker_digest"
}
broker_running_manifest() {
  stage="broker-running-manifest"
  { inner 8 container inspect --format '{{json .State.Running}} {{json .ImageManifestDescriptor}}' "$broker_app" |
    jq -es --arg digest "$broker_digest" '
      length == 2 and .[0] == true and (.[1] |
        .digest == $digest and .platform.os == "linux" and .platform.architecture == "amd64")'; } \
    >/dev/null 2>&1 || fail
  printf 'broker_running_manifest=%s platform=linux/amd64\n' "$broker_digest"
}
start_provider() {
  stage="broker-start"
  quiet ha_ok 60 apps start core_mosquitto --no-progress
  stage="broker-state"
  retry 8 app_state core_mosquitto started || fail
  broker_running_manifest
}
profile_loaded() {
  lab_exec 8 grep -Fxq 'hassio-supervisor (enforce)' /sys/kernel/security/apparmor/profiles
}
stable_feed_matches() {
  curl --disable -fsS --proto '=https' --max-time 20 https://version.home-assistant.io/stable.json |
    jq -es --arg supervisor "$supervisor_version" --arg core "$core_version" '
      length == 1 and (.[0] | .supervisor == $supervisor and .homeassistant["qemux86-64"] == $core)' \
      >/dev/null
}
quiet() { "$@" >/dev/null 2>&1 || fail; }

launcher_path=/tmp/qa_supervisor_run
stage_launcher() {
  # docker cp does not write into the running container's tmpfs view.
  timeout --kill-after=5 8 docker --context default exec -i "$lab" tee "$launcher_path" <"$1" >/dev/null &&
    lab_exec 8 test -s "$launcher_path" && lab_exec 8 bash -n "$launcher_path"
}

boot_diagnostics() {
  local launcher name state network ip http
  # Only emit fixed states or numeric exit codes; the launcher log stays private.
  # shellcheck disable=SC2016
  launcher=$(lab_exec 5 bash -c '
    if read -r status </tmp/qa-supervisor.exit && [[ $status =~ ^[0-9]{1,3}$ ]]; then
      printf "exited:%s" "$status"
    elif read -r pid </tmp/qa-supervisor.pid && [[ $pid =~ ^[1-9][0-9]*$ ]] && kill -0 "$pid"; then
      printf "running"
    else
      printf "unobserved"
    fi
  ' 2>/dev/null) || launcher=unavailable
  [[ $launcher =~ ^(running|unobserved|unavailable|exited:[0-9]{1,3})$ ]] || launcher=unavailable
  printf 'boot_launcher=%s\n' "$launcher" >&2
  for name in hassio_supervisor hassio_cli; do
    state=$(inner 5 container inspect --format '{{.State.Status}} {{.State.Running}} {{.State.ExitCode}}' "$name" 2>/dev/null) || state=unavailable
    [[ $state =~ ^(created|running|paused|restarting|removing|exited|dead)\ (true|false)\ [0-9]+$ ]] || state=unavailable
    printf 'boot_container=%s state=%s\n' "$name" "$state" >&2
  done
  # Probe only the pinned Supervisor's reserved address on the private hassio network.
  network=$(inner 5 network inspect --format '{{.Id}}' hassio 2>/dev/null) || network=
  ip=$(inner 5 container inspect --format '{{with index .NetworkSettings.Networks "hassio"}}{{.NetworkID}} {{.IPAddress}}{{end}}' hassio_supervisor 2>/dev/null) || ip=
  http=unavailable
  if [[ $network =~ ^[0-9a-f]{64}$ && $ip == "$network 172.30.32.2" ]]; then
    http=$(lab_exec 5 curl --disable --noproxy '*' -s --max-time 3 -o /dev/null \
      -w '%{http_code}' http://172.30.32.2/supervisor/ping 2>/dev/null) || http=unavailable
    [[ $http =~ ^[1-5][0-9]{2}$ ]] || http=unavailable
  fi
  printf 'boot_api_ping_http=%s\n' "$http" >&2
}

cleanup() {
  local result=$? removal=0
  trap - ERR
  if [[ -n $lab ]]; then
    if (( result != 0 )) && [[ $stage == supervisor-launcher-start || $stage == supervisor-cli-readiness || $stage == supervisor-runtime-identity ]]; then
      boot_diagnostics || true
    fi
    { timeout --kill-after=5 20 docker --context default rm --force --volumes "$lab"; } \
      >/dev/null 2>&1 || removal=$?
    case $removal in
      0) ;;
      124) echo 'cleanup=timeout operation=remove-owned-lab' >&2 ;;
      137) echo 'cleanup=killed operation=remove-owned-lab exit=137' >&2 ;;
      *) printf 'cleanup=failed operation=remove-owned-lab exit=%s\n' "$removal" >&2 ;;
    esac
    if (( result == 0 )); then result=$removal; fi
  fi
  if ! rm -rf -- "$scratch" >/dev/null 2>&1; then
    echo 'cleanup=failed operation=remove-scratch' >&2
    if (( result == 0 )); then result=1; fi
  fi
  exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap fail ERR

retry() {
  local attempts=$1
  shift
  for ((i = 0; i < attempts; i++)); do
    if "$@" >/dev/null 2>&1; then return 0; fi
    sleep 5
  done
  return 1
}

for tool in curl docker jq git python3 timeout systemd-detect-virt; do quiet command -v "$tool"; done
[[ -z ${DOCKER_HOST-}${DOCKER_CONTEXT-} ]] || fail
[[ $(d context inspect default --format '{{.Endpoints.docker.Host}}') == unix:///var/run/docker.sock ]] || fail
[[ $(timeout 12 docker --context default info --format '{{.OSType}}/{{.Architecture}}/{{.CgroupVersion}}') == linux/x86_64/2 ]] || fail
[[ $(systemd-detect-virt --container || true) == none ]] || fail
sha256sum --strict --quiet -c SHA256SUMS
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -q test_diagnostic.py
printf 'reference baseline=%s harness=%s official_index=%s\n' "$baseline" "$harness" "$apps_sha"
printf 'pin devcontainer=%s supervisor=%s@%s core=%s@%s broker=%s@%s\n' \
  "$devcontainer" "$supervisor" "$supervisor_digest" "$core" "$core_digest" "$broker" "$broker_digest"

stage=official-stable-feed
quiet stable_feed_matches
printf 'stable_feed supervisor=%s core_qemux86_64=%s\n' "$supervisor_version" "$core_version"

stage=prepare-official-index
index="$scratch/qa-official-apps.git"
quiet git init --bare --initial-branch=master "$index"
quiet timeout 120 git --git-dir="$index" -c credential.helper= fetch --no-tags --depth=1 \
  https://github.com/home-assistant/apps "$apps_sha"
[[ $(git --git-dir="$index" rev-parse FETCH_HEAD) == "$apps_sha" ]] || fail
quiet git --git-dir="$index" update-ref refs/heads/master "$apps_sha"
git --git-dir="$index" show "$apps_sha:mosquitto/config.yaml" | grep -Fx 'version: 7.1.3' >/dev/null || fail

stage="stage-probes"
for variant in need api; do
  dest="$scratch/apps/mqtt_${variant}_probe"
  mkdir -p "$dest"
  cp Dockerfile diagnostic.py "$dest/"
  cp "$variant.yaml" "$dest/config.yaml"
done

stage=private-docker-and-dbus
quiet timeout --kill-after=10 180 docker --context default pull --platform linux/amd64 "$devcontainer"
lab=$(d create --privileged --network bridge --env SUPERVISOR_CHANNEL=stable \
  --volume /var/lib/docker --volume /var/lib/containerd --volume /mnt/supervisor \
  --tmpfs /tmp "$devcontainer")
d inspect "$lab" | jq -e '.[0] | .HostConfig.NetworkMode == "bridge"
  and (.HostConfig.PortBindings | length == 0) and all(.Mounts[]; .Type != "bind")' >/dev/null
quiet timeout 45 docker --context default start "$lab"
retry 18 lab_exec 8 systemctl is-active --quiet docker.service || fail
quiet lab_exec 8 systemctl is-active --quiet dbus.service
inner 12 info --format 'nested_docker engine={{.ServerVersion}} runtime={{.DefaultRuntime}} cgroup={{.CgroupVersion}}'

stage="supervisor-apparmor"
# The enabled image service can succeed even when apparmor_parser rejected the profile.
retry 12 profile_loaded || fail
echo 'supervisor_apparmor=hassio-supervisor mode=enforce'

stage=pin-supervisor-and-core
pin_image() {
  quiet inner 180 pull --platform linux/amd64 "$1@$2"
  quiet inner 8 tag "$1@$2" "$1"
}
assert_image() {
  local wanted actual
  wanted=$(inner 8 image inspect --format '{{.Id}}' "$2@$3")
  actual=$(inner 8 container inspect --format '{{.Image}}' "$1")
  [[ $wanted =~ ^sha256:[0-9a-f]{64}$ && $actual == "$wanted" ]] || fail
  printf 'image container=%s id=%s manifest=%s\n' "$1" "$actual" "$3"
}
pin_image "$supervisor" "$supervisor_digest"
pin_image "$core" "$core_digest"
pin_image "$broker" "$broker_digest"
python_base=$(awk '$1 == "FROM" {print $2}' Dockerfile)
quiet inner 180 pull --platform linux/amd64 "$python_base"
# The Supervisor version variable exists only inside the disposable container.
# shellcheck disable=SC2016
quiet lab_exec 12 bash -ec 'expected=$1; source /etc/supervisor_scripts/common
  test "$SUPERVISOR_VERSION" = "$expected"' bash "$supervisor_version"

stage="supervisor-launcher-setup"
quiet lab_exec 8 mkdir -p /mnt/supervisor/apps/local
quiet d cp "$index" "$lab:/mnt/supervisor/"
quiet d cp "$scratch/apps/." "$lab:/mnt/supervisor/apps/local"
quiet d cp "$lab:/usr/bin/supervisor_run" "$scratch/supervisor_run"
python3 - "$scratch/supervisor_run" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
source = path.read_text()
anchor = "        -e SUPERVISOR_NAME=hassio_supervisor \\" + "\n"
env = {
    "GIT_CONFIG_COUNT": "2",
    "GIT_CONFIG_KEY_0": "url.file:///data/qa-official-apps.git.insteadOf",
    "GIT_CONFIG_VALUE_0": "https://github.com/home-assistant/apps",
    "GIT_CONFIG_KEY_1": "url.file:///data/qa-official-apps.git.insteadOf",
    "GIT_CONFIG_VALUE_1": "https://github.com/home-assistant/addons",
}
assert source.count(anchor) == 1
path.write_text(source.replace(anchor, anchor + "".join(
    f"        -e {key}={value} \\" + "\n" for key, value in env.items()
)))
PY
quiet stage_launcher "$scratch/supervisor_run"
echo 'supervisor_launcher_checked=live'
stage="supervisor-launcher-start"
# shellcheck disable=SC2016
quiet timeout --kill-after=5 8 docker --context default exec --detach "$lab" bash -c '
  printf "%s\n" "$$" >/tmp/qa-supervisor.pid || exit
  bash "$1" >/tmp/qa-supervisor-boot.log 2>&1
  printf "%s\n" "$?" >/tmp/qa-supervisor.exit
' bash "$launcher_path"
stage="supervisor-cli-readiness"
ha_matches() { ha 8 "${@:2}" | jq -e --arg version "$1" '.result == "ok" and .data.version == $version'; }
retry 65 ha_matches "$supervisor_version" supervisor info || fail
stage="supervisor-runtime-identity"
assert_image hassio_supervisor "$supervisor" "$supervisor_digest"
[[ $(inner 8 inspect --format '{{.AppArmorProfile}}' hassio_supervisor) == hassio-supervisor ]] || fail

stage=boot-core
core_ready() {
  local port
  port=$(ha 8 core info | jq -er --arg version "$core_version" \
    'select(.result == "ok") | .data | select(.version == $version) |
     .port | numbers | select(. >= 1 and . <= 65535)') || return 1
  lab_exec 8 curl -fsS "http://127.0.0.1:$port/api/onboarding" | jq -e 'type == "array"'
}
retry 72 core_ready || fail
assert_image homeassistant "$core" "$core_digest"

stage="store-readiness"
store_ready() {
  ha 8 store apps | jq -e '.result == "ok" and
    any(.data.addons[]; .slug == "core_mosquitto" and .version_latest == "7.1.3") and
    any(.data.addons[]; .slug == "local_mqtt_api_probe") and
    any(.data.addons[]; .slug == "local_mqtt_need_probe")'
}
retry 18 store_ready || fail
check_store_revision
stage="broker-install"
quiet ha_ok 180 apps install core_mosquitto --no-progress
broker_installed_manifest
start_provider
stage="broker-stock-options"
{ ha 8 apps info core_mosquitto | jq -e '.result == "ok" and (.data |
  .version == "7.1.3" and .state == "started" and .host_network == false and
  .options.logins == [] and .options.customize.active == false and
  .options.require_certificate == false)'; } >/dev/null 2>&1 || fail
echo 'provider_setup version=7.1.3 stock_options=true host_network=false'

stage=install-probes
for app in local_mqtt_need_probe local_mqtt_api_probe; do
  quiet ha_ok 180 apps install "$app" --no-progress
  quiet ha_ok 60 apps start "$app" --no-progress
  retry 8 app_state "$app" started || fail
  inner 8 inspect "app_$app" | jq -e '.[0] | .State.Running and
    .HostConfig.NetworkMode == "host" and .HostConfig.Privileged == false and
    ((.HostConfig.CapAdd // []) | length == 0) and
    all(.Mounts[]; (.Destination | test("docker\\.sock$") | not))' >/dev/null
done

probe() {
  local app=$1
  shift
  inner 32 exec "$app" python -I /diagnostic.py "$@" 2>/dev/null
}

stage="baseline-permissions"
retry 15 probe "$base_probe" baseline || { probe "$base_probe" baseline || true; fail; }
probe "$base_probe" baseline

observe_and_check_route() {
  local lines wanted ip iface gateway docker_net member route broker_hostname
  if ! lines=$(probe "$api_probe" observe); then
    printf '%s\n' "$lines" >&2
    return 1
  fi
  printf '%s\n' "$lines" >&2
  wanted=$(jq -sc -e 'map(select(.event == "candidate")) | select(length == 1) | .[0] |
    {family, ip, port, interface, subnet, gateway}' <<<"$lines") || return 1
  ip=$(jq -er .ip <<<"$wanted") || return 1
  iface=$(jq -er .interface <<<"$wanted") || return 1
  gateway=$(jq -er .gateway <<<"$wanted") || return 1
  docker_net=$(inner 10 network inspect hassio | jq -c -e '.[0] | {
    Name, Driver, EnableIPv6, Config: [.IPAM.Config[] | {Subnet, Gateway, IPRange}],
    broker: [.Containers[] | select(.Name == "app_core_mosquitto") |
      {IPv4Address, IPv6Address}]}') || return 1
  jq -e --argjson target "$wanted" '
    .Name == $target.interface and .Driver == "bridge" and
    any(.Config[]; .Subnet == $target.subnet and .Gateway == $target.gateway) and
    (.broker | length == 1) and .broker[0].IPv4Address ==
      ($target.ip + "/" + ($target.subnet | split("/")[1]))' <<<"$docker_net" >/dev/null || return 1
  member=$(inner 10 inspect "$broker_app" | jq -c -e '.[0] |
    select(.State.Running and .HostConfig.NetworkMode != "host") |
    {hostname: .Config.Hostname, ip: .NetworkSettings.Networks.hassio.IPAddress}') || return 1
  broker_hostname=$(jq -er .hostname <<<"$member") || return 1
  [[ $broker_hostname == core-mosquitto && $(jq -er .ip <<<"$member") == "$ip" ]] || return 1
  lab_exec 8 ip -d -j link show dev "$iface" |
    jq -e 'length == 1 and .[0].linkinfo.info_kind == "bridge"' >/dev/null || return 1
  route=$(lab_exec 8 ip -j -4 route get "$ip" uid 65534 ipproto tcp dport 1883 |
    jq -c -e --arg iface "$iface" --arg ip "$ip" --arg source "$gateway" '
      select(length == 1) | .[0] |
      select(.dst == $ip and .dev == $iface and .prefsrc == $source and (.gateway | not)) |
      {dst, dev, prefsrc}') || return 1
  jq -cn --argjson docker "$docker_net" --argjson route "$route" \
    '{event:"lab_route", docker:$docker, route:$route}' >&2
  printf '%s\n' "$wanted"
}

dial() {
  local lines
  if ! lines=$(probe "$api_probe" connect "$1"); then
    printf '%s\n' "$lines" >&2
    return 1
  fi
  printf '%s\n' "$lines"
  jq -se '[.[] | select(.event == "connack" and .code == 0)] | length == 1' <<<"$lines" >/dev/null
}

stage=default-role-first-dial
first=$(observe_and_check_route)
dial "$first"

stop_provider() {
  stage=provider-stopped
  quiet ha_ok 60 apps stop core_mosquitto --no-progress
  retry 8 app_state core_mosquitto stopped || fail
  retry 8 probe "$api_probe" stopped || { probe "$api_probe" stopped || true; fail; }
  probe "$api_probe" stopped
}

restart_provider() {
  start_provider
  stage=provider-restarted
  retry 15 probe "$api_probe" observe || { probe "$api_probe" observe || true; fail; }
}

stop_provider
restart_provider
second=$(observe_and_check_route)
if [[ $first == "$second" ]]; then
  dial "$second"
  stage=post-restart-cross-check
  [[ $(observe_and_check_route) == "$second" ]] || fail
  echo 'restart_address=unchanged stage=ordinary'
  stop_provider
  stage=add-idle-network-participant
  # Ordinary Docker IPAM allocation; no selected address, listener, or alias
  # for the provider. This increases the chance of a natural address change.
  quiet inner 30 run --detach --pull never --network hassio --name qa-idle-participant \
    --read-only --user 65534:65534 --cap-drop ALL --security-opt no-new-privileges \
    "$python_base" python -I -c 'import time; time.sleep(3600)'
  restart_provider
  second=$(observe_and_check_route)
fi
address_changed=false
if [[ $(jq -er .ip <<<"$first") != "$(jq -er .ip <<<"$second")" ]]; then
  stage=reject-stale-expectation
  status=0
  refused=$(probe "$api_probe" connect "$first") || status=$?
  printf '%s\n' "$refused"
  [[ $status == 3 ]] || fail
  jq -se 'any(.[]; .event == "refused" and .dial == false) and
    all(.[]; .event != "dial")' <<<"$refused" >/dev/null
  address_changed=true
  echo 'restart_address=changed stale_expectation=refused'
else
  echo 'restart_address=unchanged address_change_evidence=missing'
fi
stage="dial-restarted-provider"
dial "$second"
stage=post-dial-cross-check
[[ $(observe_and_check_route) == "$second" ]] || fail
stage=final-image-identity
assert_image hassio_supervisor "$supervisor" "$supervisor_digest"
assert_image homeassistant "$core" "$core_digest"
broker_running_manifest
summary='permission_matrix=true stopped_no_dial=true authenticated_direct_ipv4=true restart=true'
if ! $address_changed; then
  printf 'INCONCLUSIVE %s address_change=false\n' "$summary"
  exit 4
fi
printf 'PASS %s address_change=true stale_expectation_refused=true\n' "$summary"
