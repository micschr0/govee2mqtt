#!/usr/bin/env python3
"""Run the Linux bridge against disposable MQTT, LAN and HTTPS proxy fixtures."""

import argparse
from contextlib import contextmanager, ExitStack
import json
import os
from pathlib import Path
from queue import Empty, Queue
from select import select
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

IP = "127.0.0.1"
ID = "00:00:00:00:00:00:00:01"
DISCOVERY_LAMP = (IP, ID, "H6072")
DISCOVERY_PREFIX = "homeassistant"
VERSION_TOPIC = "homeassistant/sensor/global-version/config"
CONFIG_TOPIC = "homeassistant/light/gv2mqtt-0000000000000001/config"
DISCOVERY_IDENTITIES = {
    VERSION_TOPIC: ("global-version", ["gv2mqtt"]),
    "homeassistant/button/global-purge_caches/config": ("global-purge_caches", ["gv2mqtt"]),
    "homeassistant/sensor/sensor-0000000000000001-gv2mqtt-status/config": (
        "sensor-0000000000000001-gv2mqtt-status", ["gv2mqtt-0000000000000001"]),
    "homeassistant/button/gv2mqtt-0000000000000001-request-platform-data/config": (
        "gv2mqtt-0000000000000001-request-platform-data", ["gv2mqtt-0000000000000001"]),
    CONFIG_TOPIC: ("gv2mqtt-0000000000000001", ["gv2mqtt-0000000000000001"]),
}
SECRET = "synthetic-cloud-key"
TIMEOUT = 45
ASSETS = Path(__file__).resolve().parents[1] / "govee2mqtt_security_local/local-source/assets"


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def receive(stream, *, flags=False):
    header = stream.read(1)
    check(header, "bridge closed MQTT")
    size = 0
    for shift in range(0, 28, 7):
        byte = stream.read(1)[0]
        size |= (byte & 127) << shift
        if byte < 128:
            return (header[0] if flags else header[0] >> 4), stream.read(size)
    raise AssertionError("invalid MQTT packet length")


def publish(conn, topic, message):
    publish_raw(conn, topic, json.dumps(message).encode())


def publish_raw(conn, topic, message, *, retain=False):
    topic = topic.encode()
    payload = struct.pack(">H", len(topic)) + topic + message
    check(len(payload) < 128, "fixture MQTT packet too large")
    conn.sendall(bytes([0x30 | retain, len(payload)]) + payload)


def udp(port, address=IP):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((address, port))
    sock.settimeout(0.25)
    return sock


def lamp_data(address, device, sku):
    scan = {"device": device, "sku": sku, "ip": address}
    for key in ("bleVersionHard", "bleVersionSoft", "wifiVersionHard", "wifiVersionSoft"):
        scan[key] = "1"
    state = {"onOff": 1, "brightness": 27, "color": {"r": 0, "g": 0, "b": 0},
             "colorTemInKelvin": 3000}
    return scan, state


@contextmanager
def fixtures(proxy_mode, devices=(DISCOVERY_LAMP,)):
    with udp(4001) as scans, socket.create_server((IP, 0)) as proxy, ExitStack() as stack:
        stop = threading.Event()
        requests, cloud = Queue(), Queue()
        lamps = {}
        for address, device, sku in devices:
            sock = stack.enter_context(udp(4003, address))
            lamps[sock] = lamp_data(address, device, sku)

        def lamp():
            while not stop.is_set():
                ready, _, _ = select((scans, *lamps), (), (), 0.25)
                for sock in ready:
                    packet, sender = sock.recvfrom(4096)
                    msg = json.loads(packet)["msg"]
                    kind = msg["cmd"]
                    if sock == scans:
                        check(kind == "scan", "unexpected packet on the LAN scan port")
                        for lamp_socket, (scan_data, _) in lamps.items():
                            lamp_socket.sendto(
                                json.dumps({"msg": {"cmd": "scan", "data": scan_data}}).encode(),
                                (sender[0], 4002),
                            )
                        continue
                    scan_data, state = lamps[sock]
                    if kind == "devStatus":
                        sock.sendto(json.dumps({"msg": {"cmd": kind, "data": state}}).encode(),
                                    (sender[0], 4002))
                    else:
                        requests.put((scan_data["ip"], msg))
                        if kind == "brightness":
                            state["brightness"] = msg["data"]["value"]
                            state["onOff"] = 1
                        elif kind == "turn":
                            state["onOff"] = msg["data"]["value"]
                        elif kind == "colorwc":
                            state.update(msg["data"])

        def unavailable_cloud():
            proxy.settimeout(0.25)
            while not stop.is_set():
                try:
                    conn, _ = proxy.accept()
                except TimeoutError:
                    continue
                with conn:
                    conn.settimeout(3)
                    cloud.put(conn.recv(4096))
                    if proxy_mode == "stall":
                        stop.wait()
                    elif proxy_mode != "disconnect":
                        conn.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n")

        workers = [threading.Thread(target=fn, daemon=True) for fn in (lamp, unavailable_cloud)]
        for worker in workers:
            worker.start()
        try:
            yield requests, cloud, f"http://{IP}:{proxy.getsockname()[1]}"
        finally:
            stop.set()
            for worker in workers:
                worker.join(4)


def listeners(pid):
    owned = set()
    for fd in Path(f"/proc/{pid}/fd").iterdir():
        try:
            owned.add(os.readlink(fd))
        except FileNotFoundError:
            pass  # The bridge can close a socket while we inspect the table.
    return {
        (path, entry[1]) for path in ("/proc/net/tcp", "/proc/net/tcp6")
        for line in Path(path).read_text().splitlines()[1:]
        if (entry := line.split())[3] == "0A" and f"socket:[{entry[9]}]" in owned
    }


def assert_http(pid, port):
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + 5
    while True:
        try:
            with client.open(f"http://{IP}:{port}/", timeout=1) as response:
                check(response.status == 200, "HTTP opt-in did not serve the WebUI")
            break
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)
    check(listeners(pid) == {("/proc/net/tcp", f"0100007F:{port:04X}")},
          "bridge did not bind HTTP exclusively to the selected loopback address")


def verify_http_bind_errors(binary):
    with tempfile.TemporaryDirectory() as cwd, socket.create_server((IP, 0)) as reserved, \
            socket.create_server((IP, 0)) as broker, tempfile.TemporaryFile() as logs:
        args = [binary, "serve", "--no-multicast"]
        env = {"GOVEE_MQTT_HOST": IP, "GOVEE_MQTT_PORT": str(broker.getsockname()[1])}
        invalid = "not-an-address"
        for flags, settings, diagnostic in [
            (["--http-bind", invalid], env, invalid.encode()),
            ([], {**env, "GOVEE_HTTP_BIND": invalid},
             b"parsing $GOVEE_HTTP_BIND: invalid socket address syntax"),
        ]:
            result = subprocess.run(args + flags, cwd=cwd, env=settings,
                                    capture_output=True, timeout=5)
            check(result.returncode > 0 and diagnostic in result.stderr,
                  f"invalid HTTP bind did not fail at startup: {result.stderr!r}")
            # A pending TCP connection is detectable even without an MQTT packet.
            check(not select((broker,), (), (), 0)[0], "invalid HTTP bind reached the MQTT broker")

        bind = f"{IP}:{reserved.getsockname()[1]}"
        broker.settimeout(5)
        with subprocess.Popen(args, cwd=cwd, env={**env, "GOVEE_HTTP_BIND": bind},
                              stdout=logs, stderr=subprocess.STDOUT) as process:
            try:
                conn, _ = broker.accept()
                with conn, conn.makefile("rb") as stream:
                    conn.settimeout(5)
                    check(receive(stream)[0] == 1, "HTTP conflict fixture did not see MQTT CONNECT")
                    conn.sendall(b"\x20\x02\x00\x00")
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        pass  # The diagnostic matters, not the process exit policy.
                    logs.seek(0)
                    output = logs.read()
                    check(f"run_http_server: binding to {bind}".encode() in output
                          and b"Address already in use" in output,
                          f"occupied HTTP port did not report the bind error: {output!r}")
            finally:
                if process.poll() is None:
                    process.kill()


def record_publish(header, packet, configs):
    check(not header & 0x07, "expected a non-retained QoS 0 publication")
    size = int.from_bytes(packet[:2], "big")
    topic, payload = packet[2:2+size].decode(), packet[2+size:]
    if topic.startswith(f"{DISCOVERY_PREFIX}/") and topic.endswith("/config"):
        check(configs.setdefault(topic, payload) == payload,
              f"inconsistent discovery configuration for {topic}")
    return topic, payload


def mqtt_connect(conn, stream):
    conn.settimeout(TIMEOUT)
    kind, packet = receive(stream)
    check(kind == 1 and packet.startswith(b"\x00\x04MQTT\x04"),
          "broker fixture did not see MQTT 3.1.1 CONNECT")
    conn.sendall(b"\x20\x02\x00\x00")  # No existing MQTT session.


def read_discovery(conn, stream, *, missing=(), replays=()):
    missing = set(missing)
    configs, removed = {}, set()
    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        header, packet = receive(stream, flags=True)
        kind = header >> 4
        if kind == 8:
            offset, grants = 2, bytearray()
            subscriptions = set()
            while offset < len(packet):
                size = int.from_bytes(packet[offset:offset+2], "big")
                subscriptions.add(packet[offset+2:offset+2+size])
                grants.append(0)
                offset += size + 3
            missing -= subscriptions
            conn.sendall(bytes([0x90, 2 + len(grants)]) + packet[:2] + grants)
            if b"gv2mqtt/light/+/palettes/+/command" in subscriptions:
                for topic in replays:
                    publish_raw(conn, topic, b"APPLY", retain=True)
        elif kind == 12:
            conn.sendall(b"\xd0\x00")
        elif kind == 3:
            if header & 0x06:
                pos = 2 + int.from_bytes(packet[:2], "big")
                topic = packet[2:pos].decode()
                check(header == 0x33 and not packet[pos+2:]
                      and topic.startswith(f"{DISCOVERY_PREFIX}/scene/") and topic.endswith("/config"),
                      "scene cleanup must be an empty retained QoS 1 publish")
                removed.add(topic)
                conn.sendall(b"\x40\x02" + packet[pos:pos+2])
            else:
                topic, payload = record_publish(header, packet, configs)
                if topic == "gv2mqtt/availability" and payload == b"online":
                    check(not missing, f"MQTT connection missing SUBSCRIBE for {sorted(missing)!r}")
                    return configs, removed
    raise AssertionError("bridge did not announce discovery online")


def discovery_identities(configs):
    identities = {}
    for topic, payload in configs.items():
        config = json.loads(payload)
        identities[topic] = (config["unique_id"], config["device"]["identifiers"])
    return identities


def exchange(conn, requests, *, brightness=42, cloud=None):
    with conn.makefile("rb") as stream:
        mqtt_connect(conn, stream)
        if cloud is not None:
            check(b"CONNECT openapi.api.govee.com:443" in cloud.get(timeout=5),
                  "cloud fixture did not receive the expected opt-in request")
        configs, removed = read_discovery(
            conn, stream, missing=[b"homeassistant/status", b"gv2mqtt/light/+/command"],
        )
        check(not removed and CONFIG_TOPIC in configs, "missing ordinary light or unexpected cleanup")
        config = json.loads(configs[CONFIG_TOPIC])
        check(not config["effect"], "unexpected online scenes in fixture")
        for message, command in [
            ({"state": "OFF"}, {"cmd": "turn", "data": {"value": 0}}),
            ({"state": "ON", "brightness": brightness},
             {"cmd": "brightness", "data": {"value": brightness}}),
            ({"state": "ON", "color_temp": 250}, {
                "cmd": "colorwc", "data": {"color": {"r": 0, "g": 0, "b": 0},
                                           "colorTemInKelvin": 4000},
            }),
        ]:
            publish(conn, config["command_topic"], message)
            check(requests.get(timeout=5) == (IP, command), f"incorrect LAN encoding for {message!r}")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            header, packet = receive(stream, flags=True)
            if header >> 4 == 3:
                topic, payload = record_publish(header, packet, configs)
                if topic == config["state_topic"]:
                    state = json.loads(payload)
                    if state.get("brightness") == brightness and state.get("color_temp") == 250:
                        break
        else:
            raise AssertionError("bridge did not publish the LAN fixture's updated status")
        identities = discovery_identities(configs)
        check(len({unique_id for unique_id, _ in identities.values()}) == len(identities),
              f"duplicate MQTT discovery unique IDs: {identities!r}")
        check(identities == DISCOVERY_IDENTITIES, f"unexpected MQTT discovery identities: {identities!r}")
        return configs


@contextmanager
def bridge_fixture():
    with tempfile.TemporaryDirectory() as tmp, socket.create_server((IP, 0)) as broker:
        (Path(tmp) / "govee2mqtt-cache.sqlite").touch(mode=0o600)  # Valid empty SQLite database.
        broker.settimeout(TIMEOUT)
        yield Path(tmp), broker


def bridge(binary, tmp, broker, *, proxy_mode=None, http=False, blank_key=False, reconnect=False,
           invalid_palette_options=False):
    with fixtures(proxy_mode) as (requests, cloud, proxy), tempfile.TemporaryFile() as logs, \
            ExitStack() as connections:
        env = {"GOVEE_CACHE_DIR": tmp, "HTTPS_PROXY": proxy, "NO_PROXY": IP,
               "GOVEE_MQTT_HOST": IP, "GOVEE_MQTT_PORT": str(broker.getsockname()[1])}
        if invalid_palette_options:
            options = Path(tmp) / "options.json"
            options.write_text("[]")
            env["GOVEE_H60C1_PALETTE_OPTIONS"] = str(options)
            journal = Path(tmp) / "h60c1-palette-discovery.json"
            journal_before = b'["homeassistant/scene/gv2mqtt-h60c1-palette-0000000000000001-evening/config"]\n'
            journal.write_bytes(journal_before)
        legacy_cache = Path(tmp) / "govee2mqtt-cache.sqlite"
        cache = legacy_cache.with_name("govee2mqtt-cache-v2.sqlite")
        if proxy_mode:
            env["GOVEE_API_KEY"] = SECRET
            cache.write_text("synthetic invalid database")
            cache.chmod(0o600)
        elif blank_key:
            env["GOVEE_API_KEY"] = " "
        args = [binary, "serve", "--no-multicast", "--scan", IP]
        if http:
            with socket.create_server((IP, 0)) as reservation:
                http_port = reservation.getsockname()[1]
            args += ["--http-bind", f"{IP}:{http_port}"]
            (tmp / "assets").symlink_to(ASSETS)
        with subprocess.Popen(args, cwd=tmp, env=env,
                              stdout=logs, stderr=subprocess.STDOUT) as process:
            try:
                conn, _ = broker.accept()
                # Keep the last connection open until the process exits, to avoid a stray reconnect.
                connections.enter_context(conn)
                configs = exchange(conn, requests, cloud=cloud if proxy_mode else None)
                if http:
                    assert_http(process.pid, http_port)
                else:
                    check(not listeners(process.pid), "unexpected default TCP listener")
                if reconnect:
                    conn.shutdown(socket.SHUT_RDWR)
                    try:
                        conn, _ = broker.accept()
                    except TimeoutError as err:
                        raise AssertionError("bridge did not reconnect after MQTT TCP shutdown") from err
                    connections.enter_context(conn)
                    # A different brightness rules out pre-disconnect state as readback.
                    check(exchange(conn, requests, brightness=63) == configs,
                          "MQTT discovery changed after TCP reconnect")
                    check(process.poll() is None, "bridge exited during MQTT reconnect")
                if not proxy_mode:
                    check(cloud.empty(), "cloud request without opt-in")
                if invalid_palette_options:
                    check(journal.read_bytes() == journal_before, "invalid options changed the discovery journal")
            finally:
                if process.poll() is None:
                    process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
                logs.seek(0)
                output = logs.read().decode(errors="replace")
                if sys.exc_info()[0] is not None:
                    print(output.replace(SECRET, "[redacted]"), file=sys.stderr)
                check(SECRET not in output, "cloud key appeared in bridge logs")
                check(legacy_cache.read_bytes() == b"", "bridge modified the legacy cache")
                if proxy_mode:
                    check(("Platform API refresh failed;" in output) == (proxy_mode != "stall"),
                          "cloud failure handling did not match the proxy mode")
                    check("Cloud cache unavailable; continuing without a disk cache" in output,
                          "bridge did not fall back when opening the invalid v2 cache")
                    check(cache.read_text() == "synthetic invalid database",
                          "bridge overwrote the invalid v2 cache")
                else:
                    check(not any(cache.parent.glob(f"{cache.name}*")),
                          "bridge created a cache without cloud opt-in")
            return configs


def verify_discovery_restarts(binary):
    observed = []
    with bridge_fixture() as fixture:
        for restart in range(4):
            http = restart == 3
            configs = bridge(binary, *fixture, reconnect=restart == 0, http=http, blank_key=http,
                             invalid_palette_options=restart == 1)
            if restart == 0:
                initial = configs
            check(configs == initial, f"MQTT discovery payloads changed after restart {restart}")
            observed.append({
                "restart": restart,
                "http": "loopback" if http else "disabled",
                "cloud_key": "blank" if http else "unset",
                "identities": discovery_identities(configs),
            })
    scan, state = lamp_data(*DISCOVERY_LAMP)
    evidence = {
        "bridge_version": json.loads(initial[VERSION_TOPIC])["device"]["sw_version"],
        "broker": "verify-runtime.py MQTT 3.1.1 fixture; no session persistence",
        "home_assistant": "not exercised",
        "discovery_prefix": DISCOVERY_PREFIX,
        "lan_fixture": {"scan": scan, "initial_state": state},
        "expected_identities": DISCOVERY_IDENTITIES,
        "observed_starts": observed,
        "non_retained_qos0_payloads_identical_at_each_start": {
            topic: payload.decode() for topic, payload in initial.items()
        },
    }
    print("MQTT_DISCOVERY_EVIDENCE", json.dumps(evidence, sort_keys=True))
    return initial


def verify_palettes(binary):
    other_ip = "127.0.0.2"
    other_id = "00:00:00:00:00:00:00:AB"
    wrong_model = "00:00:00:00:00:00:00:03"
    ambiguous = "00:00:00:00:00:00:00:04"
    invalid_device = "00:00:00:00:00:00:00:05"
    devices = [
        (IP, ID, "H60C1"), (other_ip, other_id, "H60C1"), ("127.0.0.3", wrong_model, "H6072"),
        ("127.0.0.4", ambiguous, "H60C1"), ("127.0.0.5", ambiguous, "H60C1"),
        ("127.0.0.6", invalid_device, "H60C1"),
    ]
    first = {"device": ID, "key": "evening", "name": "Evening", "segment_2": "#00ff00"}
    second = {"device": other_id.lower(), "key": "evening", "name": "Desk",
              "segment_1": "#ff0000", "segment_3": "#0000FF"}
    topics = {
        f"homeassistant/scene/gv2mqtt-h60c1-palette-{id}-evening/config":
        f"gv2mqtt/light/{id}/palettes/evening/command"
        for id in ("0000000000000001", "00000000000000ab")
    }
    replay_topics = tuple(topics.values())

    def wait_for_scenes(conn, stream, expected=(), removed=(), *, replays=(), subscribe=False):
        subscriptions = [b"gv2mqtt/light/+/palettes/+/command"] if subscribe else []
        configs, cleanup = read_discovery(conn, stream, missing=subscriptions, replays=replays)
        configs = {topic: json.loads(payload) for topic, payload in configs.items()}
        scenes = {topic: config for topic, config in configs.items()
                  if topic.startswith(f"{DISCOVERY_PREFIX}/scene/")}
        check(scenes.keys() == set(expected), f"unexpected palette discovery: {scenes!r}")
        check(cleanup == set(removed), f"unexpected palette cleanup topics: {cleanup!r}")
        return scenes

    def no_commands():
        try:
            command = requests.get(timeout=0.6)
        except Empty:
            return
        raise AssertionError(f"unexpected control datagram: {command!r}")

    frames = ("MwUVAf8AAAAAAAAAAQAAAAAAANw=", "MwUVAQD/AAAAAAAAAgAAAAAAAN8=",
              "MwUVAQAA/wAAAAAABAAAAAAAANk=")

    def apply(conn, topic, destination, colors):
        publish_raw(conn, topic, b"APPLY")
        command = (destination, {"cmd": "ptReal", "data": {"command": list(colors)}})
        check(requests.get(timeout=5) == command,
              f"palette did not send the expected LAN batch to {destination}")
        no_commands()

    with fixtures(None, devices) as (requests, cloud, proxy), \
            tempfile.TemporaryDirectory() as tmp, socket.create_server((IP, 0)) as broker:
        options = Path(tmp) / "options.json"
        journal = Path(tmp) / "h60c1-palette-discovery.json"
        args = [binary, "serve", "--no-multicast", "--scan", IP]
        env = {"GOVEE_CACHE_DIR": tmp, "HTTPS_PROXY": proxy, "NO_PROXY": IP,
               "GOVEE_MQTT_HOST": IP, "GOVEE_MQTT_PORT": str(broker.getsockname()[1]),
               "GOVEE_H60C1_PALETTE_OPTIONS": str(options)}
        broker.settimeout(TIMEOUT)

        @contextmanager
        def boot(rows):
            options.write_text(json.dumps({"h60c1_palettes": rows}))
            with tempfile.TemporaryFile() as logs, subprocess.Popen(
                args, cwd=tmp, env=env, stdout=logs, stderr=subprocess.STDOUT,
            ) as process:
                try:
                    yield
                finally:
                    if process.poll() is None:
                        process.terminate()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=3)
                    if sys.exc_info()[0] is not None:
                        logs.seek(0)
                        print(logs.read().decode(errors="replace"), file=sys.stderr)

        @contextmanager
        def connection():
            conn, _ = broker.accept()
            with conn, conn.makefile("rb") as stream:
                mqtt_connect(conn, stream)
                yield conn, stream
                conn.shutdown(socket.SHUT_RDWR)

        invalid = [
            {**first, "device": wrong_model}, {**first, "device": ambiguous},
            {**first, "device": "00:00:00:00:00:00:00:99"},
            {**first, "key": "duplicate"}, {**first, "key": "duplicate", "segment_2": "#bad"},
            {**first, "device": invalid_device, "key": "invalid", "segment_2": "#xyzxyz"},
        ]
        with boot([first, second, *invalid]), connection() as (conn, stream):
            original = wait_for_scenes(conn, stream, topics, subscribe=True, replays=replay_topics)
            for topic, scene in original.items():
                id = topics[topic].split("/")[2]
                check(scene["unique_id"] == topic.split("/")[2]
                      and scene["default_entity_id"] == f"scene.gv2mqtt_h60c1_palette_{id}_evening"
                      and scene["device"]["identifiers"] == [f"gv2mqtt-{id.upper()}"]
                      and scene["command_topic"] == topics[topic] and scene["payload_on"] == "APPLY"
                      and not scene.get("retain", False),
                      f"palette discovery is not linked to its device and revocable: {scene!r}")
            check(set(json.loads(journal.read_text())) == topics.keys(), "journal missed advertised scenes")
            check(wait_for_scenes(conn, stream, topics) == original,
                  "LAN discovery refresh changed palette identity")
            publish_raw(conn, "homeassistant/status", b"online")
            check(wait_for_scenes(conn, stream, topics) == original, "HA birth changed palette discovery")
            for id, key in [("0000000000000003", "evening"), ("0000000000000004", "evening"),
                            ("0000000000000099", "evening"), ("0000000000000001", "duplicate"),
                            ("0000000000000005", "invalid"), ("H60C1_0001", "evening")]:
                publish_raw(conn, f"gv2mqtt/light/{id}/palettes/{key}/command", b"APPLY")
            publish_raw(conn, replay_topics[0], b"APPLY\n")
            no_commands()
            apply(conn, replay_topics[0], IP, frames[1:2])
            apply(conn, replay_topics[1], other_ip, (frames[0], frames[2]))

        renamed = {**first, "name": "Quiet evening", "segment_1": "#FF0000", "segment_3": "#0000ff"}
        with boot([second, renamed]), connection() as (conn, stream):
            scenes = wait_for_scenes(conn, stream, topics, subscribe=True)
            first_topic = next(iter(topics))
            check(scenes == {**original, first_topic: {**original[first_topic], "name": "Quiet evening"}},
                  "renaming/reordering changed more than the scene name")
            no_commands()
            apply(conn, replay_topics[0], IP, frames)

        with boot([]):
            with connection() as (conn, stream):
                wait_for_scenes(conn, stream, removed=topics, subscribe=True, replays=replay_topics)
                for topic in replay_topics:
                    publish_raw(conn, topic, b"APPLY")
                no_commands()
                check(json.loads(journal.read_text()) == [], "acknowledged cleanup was not persisted")
            with connection() as (conn, stream):
                wait_for_scenes(conn, stream, subscribe=True, replays=replay_topics)
                for topic in replay_topics:
                    publish_raw(conn, topic, b"APPLY")
                no_commands()
        with boot([first]), connection() as (conn, stream):
            restored = wait_for_scenes(conn, stream, [first_topic], subscribe=True, replays=replay_topics)
            check(restored == {first_topic: original[first_topic]}, "restore changed scene identity")
            no_commands()
            apply(conn, replay_topics[0], IP, frames[1:2])
        check(cloud.empty(), "palette caused a cloud request")
    print("PASS: H60C1 palette save, stable rename/reorder, exact LAN batches, invalid and retained "
          "commands silent, scoped cleanup across restart/reconnect, and explicit restore")


def verify_mqtt_tls(binary):
    with tempfile.TemporaryDirectory() as cwd:
        root = Path(cwd)

        def openssl(*args):
            subprocess.run(["openssl", *args], cwd=cwd, capture_output=True, check=True, timeout=10)

        for name in ("ca", "other-ca"):
            openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                    "-nodes", "-subj", f"/CN=MQTT fixture {name}", "-days", "1",
                    "-addext", "basicConstraints=critical,CA:TRUE",
                    "-addext", "keyUsage=critical,keyCertSign,cRLSign",
                    "-keyout", f"{name}.key", "-out", f"{name}.pem")
        openssl("req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                "-nodes", "-subj", "/CN=mqtt.fixture.invalid",
                "-keyout", "server.key", "-out", "server.csr")
        (root / "server.ext").write_text("subjectAltName=DNS:localhost\nextendedKeyUsage=serverAuth\n")
        openssl("x509", "-req", "-in", "server.csr", "-CA", "ca.pem", "-CAkey", "ca.key",
                "-CAcreateserial", "-days", "1", "-extfile", "server.ext", "-out", "server.pem")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(root / "server.pem", root / "server.key")
        args = [binary, "serve", "--no-multicast"]
        env = {"GOVEE_CACHE_DIR": cwd, "GOVEE_MQTT_HOST": "localhost"}

        (root / "malformed.pem").write_text("not a PEM certificate")
        with socket.create_server((IP, 0)) as broker:
            invalid_port = str(broker.getsockname()[1])
            for ca, error in (("missing.pem", b"MQTT TLS CA file"),
                              ("", b"MQTT TLS CA file"),
                              (".", b"MQTT TLS CA file"),
                              ("malformed.pem", b"MQTT TLS connection failed")):
                result = subprocess.run(args, cwd=cwd,
                                        env={**env, "GOVEE_MQTT_TLS_CA": ca,
                                             "GOVEE_MQTT_PORT": invalid_port},
                                        capture_output=True, timeout=5)
                check(result.returncode == 1 and error in result.stderr,
                      f"invalid TLS CA {ca!r} did not fail startup: {result.stderr!r}")
        result = subprocess.run(args, cwd=cwd, env={**env, "GOVEE_MQTT_TLS_CA": "ca.pem",
                                                   "GOVEE_MQTT_PORT": "0"},
                                capture_output=True, timeout=5)
        check(result.returncode == 1 and b"MQTT TLS requires a nonzero TCP port" in result.stderr,
              "MQTT TLS permitted port 0")

        for label, host, ca, cli in [
            ("trusted CA", "localhost", "missing.pem", ["--mqtt-tls-ca", "ca.pem"]),
            ("wrong CA", "localhost", "other-ca.pem", []),
            ("hostname mismatch", IP, "ca.pem", []),
            ("plaintext listener", "localhost", "ca.pem", []),
        ]:
            with socket.create_server((IP, 0)) as broker:
                broker.settimeout(5)
                config = {**env, "GOVEE_MQTT_TLS_CA": ca, "GOVEE_MQTT_HOST": host,
                          "GOVEE_MQTT_PORT": str(broker.getsockname()[1])}
                with subprocess.Popen(args + cli, cwd=cwd, env=config, stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT) as process:
                    try:
                        conn, _ = broker.accept()
                        with conn:
                            conn.settimeout(5)
                            check(conn.recv(1, socket.MSG_PEEK) == b"\x16",
                                  f"{label}: connection did not start with TLS")
                            if cli:
                                with context.wrap_socket(conn, server_side=True) as secure, \
                                        secure.makefile("rb") as stream:
                                    check(receive(stream)[0] == 1, "TCP/TLS did not carry MQTT CONNECT")
                                    secure.sendall(b"\x20\x02\x00\x00")
                                    secure.settimeout(10)  # MQTT starts after a 5-second LAN grace period.
                                    check(receive(stream)[0] == 8, "TLS did not carry MQTT SUBSCRIBE")
                            elif label != "plaintext listener":
                                try:
                                    with context.wrap_socket(conn, server_side=True):
                                        raise AssertionError(f"{label}: TLS handshake succeeded")
                                except ssl.SSLError:
                                    pass
                        if not cli:
                            output, _ = process.communicate(timeout=15)
                            check(process.returncode == 1 and b"MQTT TLS" in output,
                                  f"{label}: did not fail MQTT TLS startup\n{output.decode()}")
                            broker.setblocking(False)
                            while True:
                                try:
                                    retry, _ = broker.accept()
                                except BlockingIOError:
                                    break
                                with retry:
                                    retry.settimeout(1)
                                    check(retry.recv(1) in (b"", b"\x16"),
                                          f"{label}: plaintext MQTT retry")
                    finally:
                        if process.poll() is None:
                            process.kill()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    args = parser.parse_args()
    binary = args.binary.resolve(strict=True)
    verify_http_bind_errors(binary)
    verify_mqtt_tls(binary)
    print("PASS: HTTP bind errors and MQTT TLS fixture")
    expected = verify_discovery_restarts(binary)
    print("PASS: MQTT reconnect and five discovery configurations across three restarts; "
          "invalid palette options preserve the discovery journal")
    print("PASS: HTTP disabled with MQTT ready on initial start and after restart; explicit loopback only")
    for failure in ["503", "disconnect", "stall"]:
        with bridge_fixture() as fixture:
            check(bridge(binary, *fixture, proxy_mode=failure) == expected,
                  "MQTT discovery changed on cloud failure")
    print("PASS: LAN commands/readback, MQTT TCP reconnect with fresh subscriptions, "
          "five stable discovery configs across three bridge restarts, HTTP opt-in and port conflict, "
          "cloud 503, disconnect and unanswered CONNECT, corrupt cache preserved, MQTT TLS without fallback")
    verify_palettes(binary)


if __name__ == "__main__":
    main()
