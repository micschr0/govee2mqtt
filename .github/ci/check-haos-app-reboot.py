"""Verify exact-candidate autostart over the private agent of a prepared HAOS VM."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import time

from probe_haos_reboot import agent, guest_shell, wait_for_boot


SNAPSHOT = r'''
set -o pipefail
. /etc/os-release
test "$ID" = haos
for nic in /sys/class/net/*; do
  [ -e "$nic/device" ] || continue
  case "$(cat "$nic/operstate")" in
    down|lowerlayerdown|notpresent) ;;
    *) echo "Guest NIC is not disconnected: $nic" >&2; exit 1 ;;
  esac
done
test -z "$(ip route show default)"
test -z "$(ip -6 route show default)"

slug=5f8616cb_govee2mqtt_security_local
app="app_$slug"
store=/data/apps/git/5f8616cb
test "$(docker exec hassio_supervisor git -C "$store" rev-parse HEAD)" = "$1"
test "$(docker exec hassio_supervisor git -C "$store" config --local --get remote.origin.url)" \
  = https://github.com/micschr0/govee2mqtt
options=$(ha apps info "$slug" --raw-json | jq -ceS --arg version "$2" '
  select(.result == "ok") | .data |
  select(.slug == "5f8616cb_govee2mqtt_security_local" and .version == $version and
    .boot == "auto" and .state == "started") | .options |
  select(.mqtt_host == "127.0.0.1" and .mqtt_port == 1883 and .scan == "127.0.0.1" and
    .no_multicast == true and .broadcast_all == false and .global_broadcast == false and
    .mqtt_username == "fixture-user" and .mqtt_password == "fixture-only-not-a-secret" and
    (.govee_email // "") == "" and (.govee_password // "") == "" and (.govee_api_key // "") == "")
')
printf '%s' "$options" | sha256sum | cut -d ' ' -f1
test "$(docker inspect --format '{{.HostConfig.RestartPolicy.Name}}' "$app")" = no
image=$(docker inspect --format '{{.Image}}' "$app")
test "$(docker image inspect --format \
  '{{.Os}}/{{.Architecture}} {{index .Config.Labels "io.hass.type"}} {{index .Config.Labels "io.hass.arch"}} {{index .Config.Labels "io.hass.version"}}' \
  "$image")" = "linux/amd64 app amd64 $2"
printf '%s\n' "$image"
test "$(docker exec "$app" /app/govee --version)" = "govee $2"
test "$(docker exec "$app" sha256sum /app/SOURCE.json | cut -d ' ' -f1)" = "$3"
test "$(docker exec "$app" sha256sum /app/BUILD-INPUT-SHA256SUMS | cut -d ' ' -f1)" = "$4"
docker exec "$app" sha256sum /data/persistence-marker.txt /app/config/persistence-marker.txt
test "$(docker exec homeassistant sha256sum /config/qa_core_probe.py | cut -d ' ' -f1)" = "$5"
test -s /mnt/data/govee-qa-refresh.json
'''

RUNTIME = r'''
set -o pipefail
app=app_5f8616cb_govee2mqtt_security_local
started=$(docker inspect --format '{{.State.StartedAt}}' "$app")
logs=$(docker logs --since "$started" "$app" 2>&1)
printf '%s\n' "$logs" | grep -Fq "Starting service. version $1"
port=$(ha core info --raw-json | jq -er 'select(.result == "ok") | .data.port | numbers')
test "$(curl -sS --max-time 4 -o /dev/null -w '%{http_code}' "http://127.0.0.1:$port/api/")" = 401
printf '%s\n' "$logs" | grep -F 'Connected to mqtt broker 127.0.0.1:1883, status='
'''

AUTOSTART = r'''
set -o pipefail
app=app_5f8616cb_govee2mqtt_security_local
image=$(docker inspect --format '{{.Config.Image}}' "$app")
boot_time=$(awk '$1 == "btime" {print $2}' /proc/stat)
test -n "$boot_time"
docker logs --since "$boot_time" hassio_supervisor 2>&1 |
  awk -v phase="Phase 'services' starting" -v start="Starting Docker app ${image%:*} with version $1" '
    { gsub(/\033\[[0-9;]*m/, "") }
    /\[supervisor.apps.manager\] Phase .* starting [0-9]+ apps$/ {
      services = index($0, phase)
      print > "/dev/stderr"
    }
    /\[supervisor.docker.app\] Starting Docker app / {
      print > "/dev/stderr"
      if (services && index($0, start) && substr($0, index($0, start)) == start) {
        print
        found = 1
      }
    }
    END {
      if (!found) print "No exact Supervisor services-phase start for: " start > "/dev/stderr"
      exit !found
    }
  '
'''

CORE_ENTITIES = r'''
set -o pipefail
port=$(ha core info --raw-json | jq -er 'select(.result == "ok") | .data.port | numbers')
docker exec -i homeassistant python3 /config/qa_core_probe.py entities "$port" "$@" \
  < /mnt/data/govee-qa-refresh.json
'''


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def wait_for_runtime(path, version):
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        try:
            return guest_shell(path, RUNTIME, version, timeout=15)
        except (OSError, RuntimeError, ValueError):
            time.sleep(3)
    raise TimeoutError("App startup, a fresh MQTT connection or readiness of the Core API was not observed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("socket")
    parser.add_argument("candidate")
    parser.add_argument("version")
    parser.add_argument("archived_app", type=Path)
    parser.add_argument("--image-id", help="expected immutable ID from the runner build")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-f0-9]{40}", args.candidate):
        parser.error("Expected a complete candidate SHA")
    if args.image_id is not None and not re.fullmatch(r"sha256:[a-f0-9]{64}", args.image_id):
        parser.error("Expected a complete SHA-256 image ID")
    metadata = args.archived_app / "SOURCE.json"
    if json.loads(metadata.read_text())["version"] != args.version:
        parser.error("Archived SOURCE.json does not match the candidate version")
    hashes = (digest(metadata), digest(args.archived_app / "SHA256SUMS"),
              digest(Path(__file__).with_name("store-core-probe.py")))

    before, machine = wait_for_boot(args.socket)
    mqtt = wait_for_runtime(args.socket, args.version)
    snapshot = guest_shell(args.socket, SNAPSHOT, args.candidate, args.version, *hashes, timeout=25)
    if args.image_id is not None and snapshot[1] != args.image_id:
        raise RuntimeError("The installed image does not match the verified runner build")
    guest_shell(args.socket,
                "docker exec --detach homeassistant python3 /config/qa_core_probe.py lamp 27")
    entities = guest_shell(args.socket, CORE_ENTITIES, "69", timeout=120)
    print(f"Candidate {args.candidate} ({args.version}), installed image {snapshot[1]}", flush=True)
    print(f"HAOS boot before reboot: {before}", flush=True)
    print(*mqtt, sep="\n", flush=True)
    agent(args.socket, "guest-shutdown", mode="reboot", reply=False)

    after, machine_after = wait_for_boot(args.socket, before)
    if machine_after != machine:
        raise RuntimeError("The reboot did not return to the same HAOS guest")
    print(f"HAOS boot after reboot: {after}", flush=True)
    mqtt = wait_for_runtime(args.socket, args.version)
    print(*mqtt, sep="\n", flush=True)
    startup = guest_shell(args.socket, AUTOSTART, args.version)
    if guest_shell(args.socket, SNAPSHOT, args.candidate, args.version, *hashes,
                   timeout=25) != snapshot:
        raise RuntimeError("The candidate image, options or persistent markers changed")
    # Only the synthetic lamp starts here; Supervisor has already started the bridge.
    guest_shell(args.socket,
                "docker exec --detach homeassistant python3 /config/qa_core_probe.py lamp 100")
    if guest_shell(args.socket, CORE_ENTITIES, "255", timeout=120) != entities:
        raise RuntimeError("Fresh HA MQTT state did not return under the original entity IDs")
    print(*startup, sep="\n")
    print(f"Core observed fresh 100% lamp brightness under the original MQTT entity IDs: {entities[0]}")
    print("PASS: Supervisor booted the same candidate and MQTT reconnected without a manual start.")
    print("PASS: Same image, options and both markers; fresh fixture state under the same HA IDs.")


if __name__ == "__main__":
    main()
