"""Read-only Supervisor permissions and one optional numeric MQTT 3.1.1 dial."""

import http.client
import ipaddress
import json
import os
import socket
import struct
import sys
import uuid


PROVIDER = "core_mosquitto"
SERVICE_PATH = "/services/mqtt"
PROVIDER_PATH = f"/addons/{PROVIDER}/info"
NETWORK_PATH = "/network/info"
EXPECTED_SERVICE = {
    "addon": PROVIDER, "host": "core-mosquitto", "port": 1883,
    "ssl": False, "protocol": "3.1.1",
}


class Rejected(Exception):
    """A fixed diagnostic code, never a response or credentials."""


def require(condition, reason):
    if not condition:
        raise Rejected(reason)


def get(path, token=None):
    # http.client uses no proxy or redirect; this is the documented app API.
    conn = http.client.HTTPConnection("supervisor", timeout=5)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        conn.request("GET", path, headers=headers)
        response = conn.getresponse()
        if response.status != 200:
            return response.status, {}
        body = response.read(1_048_577)
        require(len(body) <= 1_048_576, "oversize-api-response")
        envelope = json.loads(body)
        require(envelope.get("result") == "ok" and isinstance(envelope.get("data"), dict),
                "invalid-api-envelope")
        return 200, envelope["data"]
    finally:
        conn.close()


def validate_service(service):
    require(all(service.get(key) == value for key, value in EXPECTED_SERVICE.items())
            and service["ssl"] is False and type(service["port"]) is int,
            "unexpected-service")
    require(service.get("username") == "addons"
            and isinstance(service.get("password"), str) and service["password"],
            "unexpected-service-credentials")


def target(service, provider, network):
    validate_service(service)
    require(provider.get("slug") == service["addon"] and
            provider.get("hostname") == service["host"] and
            provider.get("version") == "7.1.3", "provider-mismatch")
    require(provider.get("host_network") is False, "provider-host-network")
    require(provider.get("state") == "started", "provider-not-started")
    require(provider.get("options") == {}, "provider-options-not-redacted")
    ports = provider.get("network")
    # The key is the container port; the value is only the host mapping.
    # For unmodified 7.1.3 the value is also 1883; it is never the dial port.
    mapping = ports.get(f'{service["port"]}/tcp') if isinstance(ports, dict) else None
    require(type(mapping) is int and mapping == 1883, "provider-port-mismatch")
    declared = network.get("docker")
    require(isinstance(declared, dict) and declared.get("interface") == "hassio",
            "missing-supervisor-network")
    subnet_text = declared.get("address")
    gateway_text = declared.get("gateway")
    peer_text = provider.get("ip_address")
    require(all(isinstance(value, str) for value in (subnet_text, gateway_text, peer_text)),
            "invalid-network-address")
    try:
        subnet = ipaddress.IPv4Network(subnet_text)
        gateway = ipaddress.IPv4Address(gateway_text)
        peer = ipaddress.IPv4Address(peer_text)
    except ValueError:
        raise Rejected("invalid-network-address") from None
    require(subnet.prefixlen not in (0, 31, 32) and gateway in subnet and peer in subnet
            and peer not in (subnet.network_address, subnet.broadcast_address, gateway)
            and not (peer.is_unspecified or peer.is_loopback or peer.is_link_local
                     or peer.is_multicast or peer.is_reserved), "provider-off-declared-network")
    return {
        "family": "IPv4", "ip": str(peer), "port": service["port"],
        "interface": declared["interface"], "subnet": str(subnet), "gateway": str(gateway),
    }


def emit(event, **fields):
    print(json.dumps({"event": event, **fields}, sort_keys=True), flush=True)


def numbers_only_connect(candidate, service):
    # This fixture supports exactly the official provider's plaintext service.
    # A TLS request must fail validation before reaching this function.
    def field(value):
        data = value.encode("utf-8")
        require(len(data) <= 127 and b"\0" not in data, "invalid-mqtt-field")
        return struct.pack("!H", len(data)) + data

    payload = (b"\x00\x04MQTT\x04\xc2\x00\x05"
               + field("qa-" + uuid.uuid4().hex[:16])
               + field(service["username"]) + field(service["password"]))
    require(len(payload) < 128, "unexpected-mqtt-packet-length")
    _, _, _, _, address = socket.getaddrinfo(
        candidate["ip"], str(candidate["port"]), socket.AF_INET, socket.SOCK_STREAM,
        flags=socket.AI_NUMERICHOST | socket.AI_NUMERICSERV,
    )[0]
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(5)
        emit("dial", family="IPv4", ip=candidate["ip"], port=candidate["port"],
             tls=False, numeric_only=True)
        sock.connect(address)
        peer = sock.getpeername()
        require(peer == address, "connected-peer-mismatch")
        sock.sendall(b"\x10" + bytes([len(payload)]) + payload)
        with sock.makefile("rb") as stream:
            reply = stream.read(4)
        require(len(reply) == 4 and reply[:3] == b"\x20\x02\x00", "invalid-connack")
        emit("connack", code=reply[3], family="IPv4", ip=peer[0], port=peer[1])
        require(reply[3] == 0, "broker-auth-failed")
        sock.sendall(b"\xe0\x00")


def run(mode, expected=None):
    token = os.environ.get("SUPERVISOR_TOKEN")
    require(token, "missing-app-token")
    has_api = mode != "baseline"
    self_status, own = get("/addons/self/info", token)
    require(self_status == 200 and own.get("slug") ==
            ("local_mqtt_api_probe" if has_api else "local_mqtt_need_probe")
            and own.get("services") == ["mqtt:need"]
            and own.get("hassio_role") == "default"
            and own.get("hassio_api") is has_api and own.get("host_network") is True
            and own.get("docker_api") is False and own.get("protected") is True,
            "wrong-app-permissions")
    no_token, _ = get(SERVICE_PATH)
    service_code, service = get(SERVICE_PATH, token)
    provider_code, provider = get(PROVIDER_PATH, token)
    network_code, network = get(NETWORK_PATH, token)
    emit("api", mode=mode, no_token=no_token, self=self_status, service=service_code,
         provider=provider_code, network=network_code)
    require(no_token == 401, "anonymous-status")
    if mode == "baseline":
        require((service_code, provider_code, network_code) == (200, 403, 403),
                "baseline-status")
        validate_service(service)
        emit("baseline", service=EXPECTED_SERVICE)
        return
    require((provider_code, network_code) == (200, 200), "default-role-status")
    if mode == "stopped":
        require(service_code in (200, 400) and provider.get("state") == "stopped",
                "stop-not-confirmed")
        if service_code == 200:
            try:
                target(service, provider, network)
            except Rejected as error:
                require(str(error) == "provider-not-started", "bad-stop-evidence")
            else:
                raise Rejected("accepted-stopped-provider")
        emit("refused", reason="provider-not-started", dial=False, service_status=service_code)
        return
    require(service_code == 200 and get(SERVICE_PATH, token) == (200, service),
            "service-unavailable-or-changed")
    candidate = target(service, provider, network)
    emit("candidate", **candidate, service=EXPECTED_SERVICE, provider_state="started",
         provider_host_network=False, provider_version="7.1.3", provider_options_redacted=True,
         provider_port_key="1883/tcp", provider_host_mapping=1883)
    if mode == "observe":
        return
    require(mode == "connect", "unknown-mode")
    if not all(candidate[key] == expected[key] for key in candidate):
        emit("refused", reason="changed-since-harness-observation", dial=False)
        return 3
    numbers_only_connect(candidate, service)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(run(sys.argv[1], json.loads(sys.argv[2]) if len(sys.argv) > 2 else None))
    except Rejected as error:
        emit("failure", reason=str(error))
        sys.exit(1)
    except Exception as error:
        # Exception messages or tracebacks could contain API response data.
        emit("failure", reason=type(error).__name__)
        sys.exit(1)
