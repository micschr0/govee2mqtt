"""Install the reviewed source on a disposable HAOS guest over its private agent."""

import json
from pathlib import Path
import sys
import time

from probe_haos_reboot import agent, copy_to_guest, guest_shell, wait_for_boot


ROOT = Path(__file__).resolve().parents[2]
APP = "5f8616cb_govee2mqtt_security_local"

READY = r'''
set -o pipefail
ha supervisor info --raw-json | jq -e 'select(.result == "ok") | .data | .version == "2026.11.0"'
port=$(ha core info --raw-json | jq -er '
  select(.result == "ok") | .data | select(.version == "2026.11.3") | .port | numbers')
curl -fsS --max-time 5 "http://127.0.0.1:$port/api/onboarding" | jq -e 'type == "array"'
ha store apps --raw-json | jq -e '
  select(.result == "ok") | any(.data.addons[]; .slug == "core_mosquitto" and .version_latest == "7.1.3")'
'''


def main(socket, bundle, candidate):
    boot, _ = wait_for_boot(socket, timeout=240)
    print(f"HAOS provision boot ID: {boot}; waiting for Supervisor, Core and the broker catalog.", flush=True)
    deadline = time.monotonic() + 600
    while True:
        try:
            guest_shell(socket, READY, timeout=20)
            break
        except (OSError, EOFError, RuntimeError, ValueError):
            if time.monotonic() >= deadline:
                # Show container names, not logs or environment variables that may contain tokens.
                print(*guest_shell(socket, "docker ps -a --format '{{.Names}} {{.Image}} {{.Status}}'"),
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
    print("Installing the exact candidate from the private Store mirror.", flush=True)
    print(*guest_shell(socket, "/bin/sh /mnt/data/govee-qa-install.sh \"$1\"", candidate, timeout=1200),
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
