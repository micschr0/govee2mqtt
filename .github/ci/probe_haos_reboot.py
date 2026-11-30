"""Verify an offline HAOS guest really reboots and keeps its data partition."""

import base64
import json
import secrets
import socket
import sys
import time
import uuid


def agent(socket_path, command, *, reply=True, **arguments):
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(4)
        connection.connect(socket_path)
        with connection.makefile("rb") as stream:
            nonce = secrets.randbits(63)
            sync = {"execute": "guest-sync-delimited", "arguments": {"id": nonce}}
            connection.sendall(b"\xff" + json.dumps(sync).encode() + b"\n")
            for line in stream:
                _, sentinel, payload = line.rpartition(b"\xff")
                if sentinel and json.loads(payload).get("return") == nonce:
                    break
            else:
                raise EOFError("Guest agent closed before synchronization")
            request = {"execute": command, "arguments": arguments}
            connection.sendall(json.dumps(request).encode() + b"\n")
            if not reply:
                return None
            response = json.loads(stream.readline())
    if "error" in response:
        raise RuntimeError(f"{command}: {response['error']}")
    return response["return"]


def guest_shell(path, script, *args, timeout=7):
    pid = agent(path, "guest-exec", path="/bin/sh", arg=["-ec", script, "sh", *args],
                **{"capture-output": True})["pid"]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = agent(path, "guest-exec-status", pid=pid)
        if state["exited"]:
            if state.get("exitcode") != 0:
                message = base64.b64decode(state.get("err-data", "")).decode()
                raise RuntimeError(f"HAOS guest command failed ({state.get('exitcode')}): {message}")
            return base64.b64decode(state.get("out-data", "")).decode().splitlines()
        time.sleep(0.25)
    raise TimeoutError("HAOS guest command timed out")


def copy_to_guest(path, source, destination):
    handle = agent(path, "guest-file-open", path=destination, mode="wb")
    try:
        with source.open("rb") as stream:
            while chunk := stream.read(48 * 1024):
                result = agent(path, "guest-file-write", handle=handle,
                               **{"buf-b64": base64.b64encode(chunk).decode()})
                if result["count"] != len(chunk):
                    raise IOError(f"Short guest write: {destination}")
    finally:
        agent(path, "guest-file-close", handle=handle)


def wait_for_boot(path, previous=None, timeout=180):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os_id, boot, machine = guest_shell(
                path, '. /etc/os-release; printf "%s\\n" "$ID"; '
                'grep -Fq " /mnt/data " /proc/self/mountinfo; '
                'cat /proc/sys/kernel/random/boot_id /etc/machine-id',
            )
            uuid.UUID(boot)
        except (OSError, EOFError, RuntimeError, ValueError):
            pass
        else:
            if os_id != "haos":
                raise RuntimeError(f"Expected a Home Assistant OS guest, found ID={os_id}")
            if machine and boot != previous:
                return boot, machine
        time.sleep(2)
    raise TimeoutError("No new HAOS boot with the data partition mounted")


def main(path, timeout):
    before, machine = wait_for_boot(path, timeout=timeout)
    marker = secrets.token_hex(16)
    guest_shell(path, 'umask 077; printf "%s\\n" "$1" > /mnt/data/govee-qa-reboot; sync',
                marker)
    print(f"HAOS boot before reboot: {before}", flush=True)
    agent(path, "guest-shutdown", mode="reboot", reply=False)
    after, machine_after = wait_for_boot(path, before, timeout=timeout)
    if machine_after != machine or guest_shell(path, "cat /mnt/data/govee-qa-reboot") != [marker]:
        raise RuntimeError("HAOS guest identity or persistent marker changed")
    print(f"HAOS boot after reboot: {after}", flush=True)
    print("PASS: real HAOS reboot; same machine, persistent data, changed Linux boot ID.")


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]))
