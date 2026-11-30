"""Set up and observe the real Core API inside the disposable CI lab."""

import asyncio
import json
import sys

from aiohttp import ClientSession, ClientTimeout


LAMP_ID = "00:00:00:00:00:00:00:01"
ENTITY_UID = "gv2mqtt-0000000000000001"
DISCOVERY_IDS = {
    ENTITY_UID,
    f"sensor-0000000000000001-gv2mqtt-status",
    f"{ENTITY_UID}-request-platform-data",
    "global-version",
    "global-purge_caches",
}
FLOW = "/api/config/config_entries/flow"


class Lamp(asyncio.DatagramProtocol):
    def __init__(self, brightness):
        self.brightness = brightness

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, packet, sender):
        message = json.loads(packet)["msg"]["cmd"]
        if message == "scan":
            data = dict(device=LAMP_ID, sku="H6072", ip="127.0.0.1")
            data.update(dict.fromkeys(
                ("bleVersionHard", "bleVersionSoft", "wifiVersionHard", "wifiVersionSoft"), "1"
            ))
        elif message == "devStatus":
            data = dict(onOff=1, brightness=self.brightness, color={"r": 0, "g": 0, "b": 0},
                        colorTemInKelvin=3000)
        else:
            return
        response = {"msg": {"cmd": message, "data": data}}
        self.transport.sendto(json.dumps(response).encode(), (sender[0], 4002))


async def run_lamp(brightness):
    loop = asyncio.get_running_loop()
    for port in (4001, 4003):
        await loop.create_datagram_endpoint(lambda: Lamp(brightness),
                                            local_addr=("127.0.0.1", port))
    await asyncio.Event().wait()


async def request(session, path, *, token=None, **kwargs):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with session.post(path, headers=headers, **kwargs) as response:
        if not response.ok:
            raise RuntimeError(f"{path}: HTTP {response.status}")
        return await response.json()


async def setup_mqtt(session, client, fixture):
    user = await request(session, "/api/onboarding/users", json={
        "name": "QA Fixture", "username": "qa-fixture",
        "password": fixture["mqtt_password"], "client_id": client, "language": "en",
    })
    auth = await request(session, "/auth/token", data={
        "grant_type": "authorization_code", "code": user["auth_code"], "client_id": client,
    })
    token = auth["access_token"]
    flow = await request(session, FLOW, token=token, json={"handler": "mqtt"})
    endpoint = f"{FLOW}/{flow['flow_id']}"
    if flow["type"] == "menu":
        flow = await request(session, endpoint, token=token, json={"next_step_id": "broker"})
    assert flow["step_id"] == "broker", flow["type"]
    flow = await request(session, endpoint, token=token, json={
        "broker": "127.0.0.1", "port": 1883, "protocol": "3.1.1",
        "username": fixture["mqtt_username"], "password": fixture["mqtt_password"],
        "other_settings": {"set_client_cert": False, "set_ca_cert": "off", "transport": "tcp"},
    })
    assert flow["type"] == "create_entry", (flow["type"], flow.get("errors"))
    print(auth["refresh_token"])


async def entities(session, client, refresh_token, brightness=None):
    auth = await request(session, "/auth/token", data={
        "grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": client,
    })
    async with session.ws_connect("/api/websocket") as ws:
        assert (await ws.receive_json(timeout=10))["type"] == "auth_required"
        await ws.send_json({"type": "auth", "access_token": auth["access_token"]})
        assert (await ws.receive_json(timeout=10))["type"] == "auth_ok"

        async def call(kind, number, **params):
            await ws.send_json({"id": number, "type": kind, **params})
            result = await ws.receive_json(timeout=10)
            assert result["id"] == number and result["success"], kind
            return result["result"]

        attempts = 30 if brightness is not None else 20
        for attempt in range(1, attempts + 1):
            rows = await call("config/entity_registry/list", attempt * 100)
            current = []
            for index, row in enumerate(rows, start=1):
                if row["platform"] == "mqtt":
                    result = await call("config/entity_registry/get", attempt * 100 + index,
                                        entity_id=row["entity_id"])
                    uid = result["unique_id"]
                    if uid in DISCOVERY_IDS or ENTITY_UID in uid:
                        current.append((uid, row["entity_id"]))
            states = await call("get_states", attempt * 100 + 99)
            main = [entity for uid, entity in current if uid == ENTITY_UID]
            if {uid for uid, _ in current} >= DISCOVERY_IDS and any(
                state["entity_id"] in main and state["state"] not in {"unknown", "unavailable"}
                and (brightness is None or state["attributes"].get("brightness") == brightness)
                for state in states
            ):
                print(json.dumps(sorted(current)))
                return
            await asyncio.sleep(3)
    raise RuntimeError("HA did not discover the expected bridge entities or report the synthetic lamp state")


async def main():
    mode, *args = sys.argv[1:]
    if mode == "lamp":
        await run_lamp(int(args[0]) if args else 27)
        return
    client = f"http://127.0.0.1:{int(args[0])}"
    data = json.load(sys.stdin)
    async with ClientSession(base_url=client, timeout=ClientTimeout(total=20)) as session:
        if mode == "setup":
            await setup_mqtt(session, client + "/", data)
        elif mode == "entities":
            await entities(session, client + "/", data, int(args[1]) if len(args) > 1 else None)
        else:
            raise ValueError("unknown mode")


asyncio.run(main())
