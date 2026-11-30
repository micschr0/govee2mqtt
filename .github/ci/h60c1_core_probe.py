"""Verify the candidate's H60C1 scene with real Core and Mosquitto in the sidecar."""

import asyncio
from contextlib import asynccontextmanager
import itertools
import json
from pathlib import Path
import subprocess
import sys
import time


IP = "127.0.0.2"  # Leave the sidecar's H6072 at 127.0.0.1 alone.
DEVICE = "00:00:00:00:00:00:00:AB"
ID = DEVICE.replace(":", "").lower()
UID = f"gv2mqtt-h60c1-palette-{ID}-evening"
ENTITY = f"scene.gv2mqtt_h60c1_palette_{ID}_evening"
DISCOVERY = f"homeassistant/scene/{UID}/config"
COMMAND = f"gv2mqtt/light/{ID}/palettes/evening/command"
BIRTH = "homeassistant/status"
AVAILABILITY = "gv2mqtt/availability"
PALETTE = {"device": DEVICE, "key": "evening", "name": "QA Evening", "segment_2": "#00ff00"}
EXPECTED_PACKET = {"cmd": "ptReal", "data": {"command": ["MwUVAQD/AAAAAAAAAgAAAAAAAN8="]}}
HELPER = "qa-h60c1-core-probe"
EVENTS = Path("/tmp/qa-h60c1-events.jsonl")
FIXTURE = Path("tests/fixtures/addon/options.json")


def control_packets(events):
    return [event[1] for event in events if event[0] == "udp"]


def verify_udp(events, expected=()):
    actual = control_packets(events)
    assert actual == list(expected), f"unexpected control UDP history: {actual!r}"


def record(*event):
    with EVENTS.open("ab", buffering=0) as stream:
        stream.write(json.dumps(event).encode() + b"\n")


class Lamp(asyncio.DatagramProtocol):
    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, packet, sender):
        try:
            msg = json.loads(packet)["msg"]
            command = msg["cmd"]
        except (ValueError, KeyError, TypeError):
            record("udp", {"unparsed": packet.hex()})
            return
        if command == "scan":
            data = {"device": DEVICE, "sku": "H60C1", "ip": IP}
            data.update(dict.fromkeys(
                ("bleVersionHard", "bleVersionSoft", "wifiVersionHard", "wifiVersionSoft"), "1"
            ))
        elif command == "devStatus":
            data = {"onOff": 1, "brightness": 27, "color": {"r": 0, "g": 0, "b": 0},
                    "colorTemInKelvin": 3000}
        else:
            record("udp", msg)
            return
        self.transport.sendto(json.dumps({"msg": {"cmd": command, "data": data}}).encode(),
                              (sender[0], 4002))


def mqtt_client(fixture):
    from paho.mqtt.client import CallbackAPIVersion, Client

    client = Client(CallbackAPIVersion.VERSION2)
    client.username_pw_set(fixture["mqtt_username"], fixture["mqtt_password"])
    return client


async def observe(fixture):
    loop = asyncio.get_running_loop()
    for port in (4001, 4003):
        await loop.create_datagram_endpoint(Lamp, local_addr=(IP, port))
    client = mqtt_client(fixture)

    def connected(conn, _userdata, _flags, reason, _props):
        if not reason.is_failure:
            conn.subscribe([(topic, 1) for topic in (DISCOVERY, COMMAND, BIRTH, AVAILABILITY)])

    def subscribed(_conn, _userdata, _mid, reasons, _props):
        if all(not reason.is_failure for reason in reasons):
            record("subscribed")

    client.on_connect = connected
    client.on_subscribe = subscribed
    client.on_disconnect = lambda *_: record("disconnected")
    client.on_message = lambda _conn, _userdata, msg: record(
        "mqtt", msg.topic, msg.payload.decode(errors="replace")
    )
    client.connect_async("127.0.0.1", 1883)
    client.loop_start()
    await asyncio.Event().wait()


def publish(fixture, payload, retain):
    from paho.mqtt.publish import single

    single(COMMAND, payload=payload, qos=1, retain=retain, hostname="127.0.0.1",
           auth={"username": fixture["mqtt_username"], "password": fixture["mqtt_password"]})


@asynccontextmanager
async def socket_for(session, token):
    async with session.ws_connect("/api/websocket") as ws:
        assert (await ws.receive_json(timeout=10))["type"] == "auth_required"
        await ws.send_json({"type": "auth", "access_token": token})
        assert (await ws.receive_json(timeout=10))["type"] == "auth_ok"
        ids = itertools.count(1)

        async def call(kind, **params):
            number = next(ids)
            await ws.send_json({"id": number, "type": kind, **params})
            result = await ws.receive_json(timeout=10)
            assert result["id"] == number, kind
            return result

        yield call


async def core_api(port, refresh_token, action, password=None):
    from aiohttp import ClientSession, ClientTimeout

    base = f"http://127.0.0.1:{port}"
    client = base + "/"
    async with ClientSession(base_url=base, timeout=ClientTimeout(total=15)) as session:
        async def post(path, **kwargs):
            async with session.post(path, **kwargs) as response:
                assert response.ok, f"{path}: HTTP {response.status}"
                return await response.json()

        auth = await post("/auth/token", data={
            "grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": client,
        })
        async with socket_for(session, auth["access_token"]) as call:
            async def get(kind, **params):
                result = await call(kind, **params)
                assert result["success"], f"{kind}: {result.get('error', {}).get('code')}"
                return result["result"]

            if action == "user":
                username = "qa-palette-user"
                user = (await get("config/auth/create", name="QA Palette User",
                                  group_ids=["system-users"]))["user"]
                await get("config/auth_provider/homeassistant/create",
                          user_id=user["id"], username=username, password=password)
                flow = await post("/auth/login_flow", json={
                    "client_id": client, "redirect_uri": client, "handler": ["homeassistant", None],
                })
                login = await post(f"/auth/login_flow/{flow['flow_id']}", json={
                    "client_id": client, "username": username, "password": password,
                })
                assert login["type"] == "create_entry", "ordinary user login failed"
                tokens = await post("/auth/token", data={
                    "grant_type": "authorization_code", "code": login["result"], "client_id": client,
                })
                return tokens["refresh_token"]
            if action == "activate":
                user = await get("auth/current_user")
                assert not user["is_owner"] and not user["is_admin"]
                result = await call("call_service", domain="scene", service="turn_on",
                                    target={"entity_id": ENTITY})
                if result["success"]:
                    assert result["result"]["context"]["user_id"] == user["id"]
                return result["success"]
            if action == "remove":
                await get("config/entity_registry/remove", entity_id=ENTITY)
                return None

            assert action == "status"
            row = (await get("config/entity_registry/get_entries", entity_ids=[ENTITY]))[ENTITY]
            sources = await get("entity/source")
            states = await get("get_states")
            scene = next((state["state"] for state in states if state["entity_id"] == ENTITY), None)
            device = None
            if row:
                devices = await get("config/device_registry/list")
                device = next((item for item in devices if item["id"] == row["device_id"]), None)
            return {"row": row, "loaded": sources.get(ENTITY), "state": scene, "device": device}


class Lab:
    def __init__(self, lab, port, slug, owner_token):
        self.lab, self.port, self.slug = lab, port, slug
        self.owner = owner_token
        self.user = None
        self.fixture = json.loads(FIXTURE.read_text())
        self.expected_udp = []

    def docker(self, *args, data=None, timeout=35):
        result = subprocess.run(
            ["docker", "exec", "-i", self.lab, *args], input=data or "", text=True,
            stdout=subprocess.PIPE, check=True, timeout=timeout,
        )
        return result.stdout

    def helper(self, *args, data=None):
        return self.docker("docker", "exec", "-i", HELPER, *args, data=data)

    def probe(self, *args, data=None):
        return self.helper("python3", "/probe.py", *args, data=json.dumps(data))

    def ha(self, *args):
        response = self.docker("ha", *args, "--no-progress", "--raw-json", timeout=120)
        assert json.loads(response)["result"] == "ok", f"Supervisor action failed: {args}"

    def core(self, action):
        token = self.user if action == "activate" else self.owner
        args = {"refresh_token": token}
        if action == "user":
            args["password"] = self.fixture["mqtt_password"]
        return json.loads(self.probe("core", str(self.port), action, data=args))

    def events(self):
        output = self.helper("sh", "-ec", '[ ! -e "$1" ] || cat "$1"', "sh", str(EVENTS))
        return [json.loads(line) for line in output.splitlines()]

    def wait(self, label, predicate, *, seconds=85):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if value := predicate():
                return value
            time.sleep(1)
        raise AssertionError(f"timed out: {label}")

    def wait_event(self, mark, event):
        def find():
            return next((index + 1 for index, row in enumerate(self.events()[mark:], start=mark)
                         if row == event), None)

        return self.wait(repr(event), find)

    def wait_config(self, mark, name):
        def find():
            return next((json.loads(e[2]) for e in self.events()[mark:]
                         if e[:2] == ["mqtt", DISCOVERY] and e[2]
                         and json.loads(e[2]).get("name") == name), None)

        config = self.wait(f"MQTT scene discovery for {name}", find)
        assert config["unique_id"] == UID and config["command_topic"] == COMMAND
        assert config["payload_on"] == "APPLY" and not config.get("retain", False)

    def quiet(self, label):
        # Check the whole ledger, including UDP during restarts and across phase boundaries.
        time.sleep(3)
        verify_udp(self.events(), self.expected_udp)
        print(f"PASS: UDP history matches ({label}).", flush=True)

    def activate(self):
        mark = len(self.events())
        assert self.core("activate"), "scene.turn_on denied or failed for ordinary user"
        self.wait_event(mark, ["mqtt", COMMAND, "APPLY"])
        self.expected_udp.append(EXPECTED_PACKET)
        self.wait("LAN batch", lambda: len(control_packets(self.events())) >= len(self.expected_udp))
        self.quiet("exactly one expected LAN batch for ordinary user activation")

    def revoked(self, label):
        mark = len(self.events())
        # Core may reject the call or accept it without dispatching to an entity.
        self.core("activate")
        self.quiet(label)
        assert ["mqtt", COMMAND, "APPLY"] not in self.events()[mark:], "stale Core scene dispatched APPLY"
        mark = len(self.events())
        self.probe("publish", "APPLY", "false", data=self.fixture)
        self.wait_event(mark, ["mqtt", COMMAND, "APPLY"])
        self.quiet(f"{label}: stale command reached real broker")

    def save(self, rows):
        options = self.fixture | {
            "mqtt_host": "127.0.0.1",
            "scan": f"127.0.0.1,{IP}",
            "h60c1_palettes": rows,
        }
        response = self.docker(
            "docker", "exec", "-i", "hassio_cli", "sh", "-eu", "-c",
            'curl -fsS -H "Authorization: Bearer $SUPERVISOR_TOKEN" '
            '-H "Content-Type: application/json" --data-binary @- "http://supervisor/addons/$1/options"',
            "sh", self.slug, data=json.dumps({"options": options}),
        )
        assert json.loads(response)["result"] == "ok", "Supervisor rejected palette options"

    def running(self, container):
        # Supervisor may remove a stopped app container.
        names = self.docker("docker", "ps", "--filter", f"name=^/{container}$",
                            "--format", "{{.Names}}")
        return names.strip() == container

    def stop_core(self):
        self.ha("core", "stop")
        assert not self.running("homeassistant")

    def start_core(self, mark):
        self.ha("core", "start")
        birth = self.wait_event(mark, ["mqtt", BIRTH, "online"])
        self.wait_event(birth, ["mqtt", AVAILABILITY, "online"])

    def live_scene(self, name):
        def find():
            status = self.core("status")
            row = status["row"]
            if (not row or row.get("original_name") != name or not status["loaded"]
                    or status["state"] in (None, "unavailable")):
                return None
            assert row["entity_id"] == ENTITY and row["unique_id"] == UID
            assert row["platform"] == "mqtt"
            assert ["mqtt", f"gv2mqtt-{ID.upper()}"] in status["device"]["identifiers"]
            return row["id"]

        return self.wait(f"live registry scene with name {name}", find)

    def absent(self):
        status = self.core("status")
        return status["row"] is None and not status["loaded"] and status["state"] is None

    def lifecycle(self):
        self.wait_event(0, ["subscribed"])
        self.user = self.core("user")
        mark = len(self.events())
        self.save([PALETTE])
        self.ha("apps", "restart", self.slug)
        self.wait_config(mark, PALETTE["name"])
        registry_id = self.live_scene(PALETTE["name"])
        self.quiet("Core before bridge")
        self.activate()

        renamed = PALETTE | {"name": "QA Quiet Evening"}
        mark = len(self.events())
        self.save([renamed])
        self.ha("apps", "restart", self.slug)
        self.wait_config(mark, renamed["name"])
        assert self.live_scene(renamed["name"]) == registry_id, "rename replaced the registry entry"
        self.quiet("stable rename")

        mark = len(self.events())
        self.ha("apps", "stop", "core_mosquitto")
        self.wait_event(mark, ["disconnected"])
        self.ha("apps", "start", "core_mosquitto")
        subscribed = self.wait_event(mark, ["subscribed"])
        self.wait_event(subscribed, ["mqtt", AVAILABILITY, "online"])
        assert self.live_scene(renamed["name"]) == registry_id
        self.quiet("broker reconnect")
        self.activate()

        mark = len(self.events())
        # Supervisor accepts the row shape; the candidate disables it without a color.
        self.save([{key: renamed[key] for key in ("device", "key", "name")}])
        self.ha("apps", "restart", self.slug)
        self.wait_event(mark, ["mqtt", DISCOVERY, ""])
        self.wait("online Core removed the disabled scene", self.absent)
        self.revoked("live Core after disabled palette")

        mark = len(self.events())
        self.save([PALETTE])
        self.ha("apps", "restart", self.slug)
        self.wait_config(mark, PALETTE["name"])
        registry_id = self.live_scene(PALETTE["name"])
        self.quiet("re-add after online removal")

        self.stop_core()
        mark = len(self.events())
        self.save([])
        self.ha("apps", "restart", self.slug)
        tombstone = self.wait_event(mark, ["mqtt", DISCOVERY, ""])
        self.wait_event(tombstone, ["mqtt", AVAILABILITY, "online"])
        assert not self.running("homeassistant")
        self.quiet("withdraw while Core offline")
        cold_start = len(self.events())
        self.start_core(cold_start)
        status = self.core("status")
        assert status["row"] and status["row"]["id"] == registry_id, "missing stale registry row"
        assert not status["loaded"], "cold Core loaded the withdrawn scene"
        assert status["state"] in (None, "unavailable"), status["state"]
        self.revoked("cold Core with registry-only scene")
        assert not any(e[:2] == ["mqtt", DISCOVERY] for e in self.events()[cold_start:]), (
            "removed discovery or tombstone was published again on Core birth"
        )
        self.core("remove")
        self.wait("administrator removed stale registry row", self.absent)
        self.revoked("after manual registry deletion")

        self.stop_core()
        self.ha("apps", "stop", self.slug)
        assert not self.running(f"app_{self.slug}")
        self.probe("publish", "APPLY", "true", data=self.fixture)
        mark = len(self.events())
        self.save([PALETTE])
        self.ha("apps", "start", self.slug)
        self.wait_config(mark, PALETTE["name"])
        self.wait_event(mark, ["mqtt", AVAILABILITY, "online"])
        self.quiet("bridge before cold Core, with retained APPLY in Mosquitto")
        self.start_core(len(self.events()))
        self.live_scene(PALETTE["name"])
        self.quiet("Core birth and explicit re-add do not replay retained APPLY")
        self.probe("publish", "", "true", data=self.fixture)
        self.activate()

        # Leave Core and the broker running; the original harness still restores the baseline.
        mark = len(self.events())
        self.save([])
        self.ha("apps", "restart", self.slug)
        self.wait_event(mark, ["mqtt", DISCOVERY, ""])
        self.wait("online Core removed the emptied palette list", self.absent)
        self.revoked("online empty reset before restore")
        print("PASS: H60C1 scene lifecycle in real Core and Mosquitto.", flush=True)

    def run(self):
        image = self.docker("docker", "inspect", "-f", "{{.Image}}", "homeassistant").strip()
        self.docker("docker", "create", "--network", "host", "--name", HELPER,
                    "--entrypoint", "python3", image, "/probe.py", "observe")
        try:
            self.docker("sh", "-ec", 'cat > /tmp/qa-h60c1-core-probe.py; '
                        'docker cp /tmp/qa-h60c1-core-probe.py "$1:/probe.py"', "sh", HELPER,
                        data=Path(__file__).read_text())
            self.docker("sh", "-ec", 'cat >/tmp/qa-h60c1-broker.json; '
                        'docker cp /tmp/qa-h60c1-broker.json "$1:/broker.json"', "sh", HELPER,
                        data=json.dumps(self.fixture))
            self.docker("docker", "start", HELPER)
            self.lifecycle()
        except Exception:
            self.docker("docker", "logs", "--tail", "20", HELPER)
            if not self.running("app_core_mosquitto"):
                self.ha("apps", "start", "core_mosquitto")
            if not self.running("homeassistant"):
                self.ha("core", "start")
            raise
        finally:
            self.docker("docker", "rm", "-f", "-v", HELPER)


if __name__ == "__main__":
    mode, *args = sys.argv[1:]
    if mode == "observe":
        asyncio.run(observe(json.loads(Path("/broker.json").read_text())))
    elif mode == "publish":
        publish(json.load(sys.stdin), args[0], args[1] == "true")
    elif mode == "core":
        print(json.dumps(asyncio.run(core_api(int(args[0]), action=args[1], **json.load(sys.stdin)))))
    elif mode == "lab":
        lab, port, slug = args
        Lab(lab, int(port), slug, json.load(sys.stdin)).run()
    else:
        raise SystemExit("unknown probe mode")
