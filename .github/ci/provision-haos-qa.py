"""Restore the verified candidate on a disposable HAOS guest over its private agent."""

from pathlib import Path
import sys
import time

from probe_haos_reboot import agent, copy_to_guest, guest_shell, wait_for_boot


ROOT = Path(__file__).resolve().parents[2]
APP = "5f8616cb_govee2mqtt_security_local"

PIN_SUPERVISOR = r'''
set -o pipefail
repo=ghcr.io/home-assistant/amd64-hassio-supervisor
image="$repo:2026.11.0@sha256:d05746deeda1a03e3e319bc022ab2e029c0d336bd4aa5094802bf8286ed10395"
docker pull "$image" >/dev/null
docker tag "$image" "$repo:latest"
systemctl restart --no-block haos-supervisor
'''

READY = r'''
set -o pipefail
wanted() {
  if [ "$2" != "$3" ]; then
    printf '%s: expected %s, got %s\n' "$1" "$3" "${2:-unavailable}" >&2
    exit 1
  fi
}
supervisor=$(ha supervisor info --raw-json | jq -r '.data.version // empty')
wanted Supervisor "$supervisor" 2026.11.0
core=$(ha core info --raw-json)
wanted Core "$(printf '%s' "$core" | jq -r '.data.version // empty')" 2026.11.3
port=$(printf '%s' "$core" | jq -er '.data.port | numbers')
if ! curl -fsS --max-time 5 "http://127.0.0.1:$port/api/onboarding" | jq -e 'type == "array"' >/dev/null; then
  echo "Core onboarding not available on port $port" >&2
  exit 1
fi
broker=$(docker exec hassio_cli sh -ec '
  curl --silent --show-error --header "Authorization: Bearer $SUPERVISOR_TOKEN" \
    http://supervisor/store/addons/core_mosquitto
' | jq -r '.data.version_latest // empty')
wanted Mosquitto "$broker" 7.1.3
'''


def main(socket, bundle, candidate, version, backup_sha, image_id):
    boot, _ = wait_for_boot(socket, timeout=240)
    print(f"HAOS provision boot ID: {boot}; installing the pinned Supervisor image.", flush=True)
    guest_shell(socket, "systemctl start docker", timeout=90)
    guest_shell(socket, PIN_SUPERVISOR, timeout=240)
    print("Waiting for Supervisor, Core and the broker catalog.", flush=True)
    deadline = time.monotonic() + 600
    while True:
        try:
            guest_shell(socket, READY, timeout=20)
            print("Supervisor 2026.11.0, Core 2026.11.3 and Mosquitto 7.1.3 catalog are ready.", flush=True)
            break
        except (OSError, EOFError, RuntimeError, ValueError):
            if time.monotonic() >= deadline:
                # Show container names, not logs or environment variables that may contain tokens.
                print(*guest_shell(socket, """
                  docker ps -a --format '{{.Names}} {{.Image}} {{.Status}}'
                  docker logs --tail 130 hassio_supervisor 2>&1 |
                    grep -Ei 'cloning|repository|app store|store.*git|checkonline' | tail -15 || true
                """),
                      sep="\n", flush=True)
                raise TimeoutError("Pinned Supervisor/Core/broker catalog did not become ready")
            time.sleep(5)

    files = [
        (Path(bundle), "/mnt/data/supervisor/govee-qa.bundle"),
        (ROOT / ".github/ci/store-core-probe.py", "/mnt/data/govee-qa-core.py"),
        (ROOT / "tests/fixtures/addon/options.json", "/mnt/data/govee-qa-options.json"),
        (ROOT / ".github/ci/install-haos-qa-app.sh", "/mnt/data/govee-qa-install.sh"),
        (ROOT / "tests/fixtures/addon/data/persistence-marker.txt", "/mnt/data/govee-qa-data-marker"),
        (ROOT / "tests/fixtures/addon/addon_config/persistence-marker.txt", "/mnt/data/govee-qa-config-marker"),
    ]
    for source, target in files:
        copy_to_guest(socket, source, target)
    print("Restoring the exact runner-built candidate under the private Store ID.", flush=True)
    print(*guest_shell(socket, '/bin/sh /mnt/data/govee-qa-install.sh "$@"',
                       candidate, version, backup_sha, image_id, timeout=360),
          sep="\n", flush=True)
    print("Preparing the two markers on the installed guest.", flush=True)
    # This start is setup only; the verification boot and reboot never request app start.
    guest_shell(socket, r'''
      set -o pipefail
      slug=$1
      ha apps start "$slug" --no-progress --raw-json | jq -e '.result == "ok"' >/dev/null
      docker exec -i "app_$slug" sh -ec 'cat > /data/persistence-marker.txt' < /mnt/data/govee-qa-data-marker
      docker exec -i "app_$slug" sh -ec 'cat > /app/config/persistence-marker.txt' < /mnt/data/govee-qa-config-marker
      sync
    ''', APP, timeout=90)
    print("Provisioned. Shutting down the guest before removing its virtual NIC.", flush=True)
    agent(socket, "guest-shutdown", mode="powerdown", reply=False)


if __name__ == "__main__":
    main(*sys.argv[1:])
