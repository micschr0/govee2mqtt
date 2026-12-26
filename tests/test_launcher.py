import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

LAUNCHER = Path(__file__).resolve().parents[1] / "govee2mqtt_security_local/run.sh"
STUB = """
bashio::config.has_value() { [[ -n "${!1}" ]]; }
bashio::config() {
    [[ "$1" != "${fail_option:-}" ]] || return 1
    printf '%s' "${!1}"
}
bashio::services.available() {
    printf 'service availability\\n' >> "$events"
    [[ "$broker" = available ]]
}
bashio::services() {
    printf 'service data\\n' >> "$events"
    printf 'supervisor-secret\\n' >&"${LOG_FD:-1}"
    [[ "$#" = 1 && -z "${fail_service:-}" ]] || return 1
    printf '%s' "$service_response"
}
bashio::log.info() { printf '%s\\n' "$*"; }
bashio::log.error() { printf '%s\\n' "$*" >&2; }
bashio::exit.nok() { printf '%s\\n' "$*" >&2; exit 1; }
sleep() { :; }
timeout() {
    printf 'probe %s %s\\n' "$6" "$7" >> "$events"
    [[ "$6" = broker.fixture && "$7" = "$reachable_port" ]]
}
cd() { [[ "$1" = /app ]]; }
exec() {
    [[ "$*" = "/app/govee serve" ]] || exit 2
    python3 -c 'import json, os, sys; json.dump(dict(os.environ), sys.stdout)' > "$observed"
    # Recording app mirrors the documented fail-closed env parse for the port.
    if [[ "${validate_port:-}" = true && ! "${GOVEE_MQTT_PORT:-}" =~ ^[0-9]+$ ]]; then
        printf 'parsing $GOVEE_MQTT_PORT: invalid digit found in string\n' >&2
        exit 1
    fi
}
"""


class LauncherTest(unittest.TestCase):
    def launch(self, **options):
        options.setdefault("service_response", json.dumps({
            "host": "broker.fixture", "port": 2883, "ssl": False,
            "username": "fixture-account", "password": "supervisor-secret",
        }))
        options.setdefault("reachable_port", "2883")
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            stub = root / "bashio.sh"
            stub.write_text(STUB)
            observed = root / "observed.json"
            events = root / "events"
            events.touch()
            result = subprocess.run(
                ["bash", LAUNCHER],
                env={"PATH": os.environ["PATH"], "BASH_ENV": str(stub),
                     "observed": str(observed), "events": str(events), **options},
                capture_output=True, text=True, timeout=10,
            )
            env = json.loads(observed.read_text()) if observed.exists() else {}
            return result, env, events.read_text().splitlines()

    def assert_no_secrets(self, result, *values):
        output = result.stdout + result.stderr
        for value in values:
            self.assertNotIn(value, output)

    def test_explicit_options_keep_credentials_out_of_logs(self):
        result, env, events = self.launch(
            mqtt_host="mqtt.fixture", mqtt_port="1889", mqtt_username="explicit-user",
            mqtt_password="mqtt-secret", govee_email="private-email",
            govee_password="line-one\nline-two", govee_api_key="private-key",
            http_bind="127.0.0.1:8056", no_multicast="true", temperature_scale="F",
            debug_level="govee=trace", broadcast_all="false", global_broadcast="true",
            scan="192.0.2.10",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(events, [])
        self.assertEqual({key: value for key, value in env.items()
                          if key.startswith("GOVEE_")}, {
            "GOVEE_MQTT_HOST": "mqtt.fixture", "GOVEE_MQTT_PORT": "1889",
            "GOVEE_MQTT_USER": "explicit-user", "GOVEE_MQTT_PASSWORD": "mqtt-secret",
            "GOVEE_EMAIL": "private-email", "GOVEE_PASSWORD": "line-one\nline-two",
            "GOVEE_API_KEY": "private-key", "GOVEE_HTTP_BIND": "127.0.0.1:8056",
            "GOVEE_LAN_NO_MULTICAST": "true", "GOVEE_TEMPERATURE_SCALE": "F",
            "GOVEE_LAN_BROADCAST_ALL": "false", "GOVEE_LAN_BROADCAST_GLOBAL": "true",
            "GOVEE_LAN_SCAN": "192.0.2.10",
            "GOVEE_H60C1_PALETTE_OPTIONS": "/data/options.json",
        })
        self.assertEqual(env["RUST_LOG"], "govee=trace")
        self.assert_no_secrets(result, "mqtt-secret", "private-email", "line-one",
                               "line-two", "private-key")

    def test_secret_leak_check_detects_a_deliberate_leak(self):
        leaked = subprocess.CompletedProcess(
            [], 0, stdout="",
            stderr="Cannot read add-on option govee_password: supervisor-secret",
        )
        with self.assertRaises(AssertionError):
            self.assert_no_secrets(leaked, "supervisor-secret")

    def test_supervisor_default_temperature_scale_maps(self):
        result, env, events = self.launch(broker="available", temperature_scale="C")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(env["GOVEE_TEMPERATURE_SCALE"], "C")
        self.assertNotIn("GOVEE_HTTP_BIND", env)

    def test_invalid_option_type_reaches_app_parser_without_crash(self):
        result, env, events = self.launch(
            mqtt_host="mqtt.fixture", mqtt_port="not-a-port", validate_port="true",
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(env["GOVEE_MQTT_PORT"], "not-a-port")
        self.assertIn("parsing $GOVEE_MQTT_PORT: invalid digit found in string", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_supervisor_settings_allow_explicit_overrides_and_no_cloud(self):
        result, env, events = self.launch(
            broker="available", mqtt_port="2884", reachable_port="2884",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(env["GOVEE_MQTT_HOST"], "broker.fixture")
        self.assertEqual(env["GOVEE_MQTT_PORT"], "2884")
        self.assertEqual(events, ["service availability", "service data", "probe broker.fixture 2884"])
        self.assertEqual(env["GOVEE_MQTT_PASSWORD"], "supervisor-secret")
        self.assert_no_secrets(result, "supervisor-secret")
        self.assertNotIn("GOVEE_HTTP_BIND", env)
        self.assertNotIn("GOVEE_API_KEY", env)
        self.assertNotIn("GOVEE_MQTT_TLS_CA", env)

    def test_supervisor_port_is_used_without_override(self):
        result, env, events = self.launch(broker="available")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(env["GOVEE_MQTT_PORT"], "2883")
        self.assertEqual(events, ["service availability", "service data", "probe broker.fixture 2883"])

    def test_unreachable_override_is_not_replaced_by_the_service_port(self):
        result, env, events = self.launch(broker="available", mqtt_port="2884")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(env, {})
        self.assertEqual(events, ["service availability", "service data"] + ["probe broker.fixture 2884"] * 30)

    def test_invalid_port_overrides_stop_before_probe_or_launch(self):
        for port in ("0", "-1", "65536", "18446744073709551617", "1883.5"):
            with self.subTest(port=port):
                result, env, events = self.launch(broker="available", mqtt_port=port)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(env, {})
                self.assertEqual(events, ["service availability", "service data"])
                self.assertEqual(
                    result.stderr.strip(),
                    "MQTT port must be a whole number from 1 to 65535; "
                    "check mqtt_port or the Supervisor MQTT service",
                )
                self.assertNotIn("supervisor-secret", result.stdout + result.stderr)

    def test_port_boundaries_and_leading_zero_use_decimal(self):
        for port in ("1", "65535", "00089"):
            with self.subTest(port=port):
                result, env, events = self.launch(
                    broker="available", mqtt_port=port, reachable_port=port,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(env["GOVEE_MQTT_PORT"], port)
                self.assertEqual(
                    events, ["service availability", "service data", f"probe broker.fixture {port}"],
                )

    def test_explicit_broker_can_opt_into_tls(self):
        result, env, events = self.launch(
            mqtt_host="broker.fixture", mqtt_tls_ca="/app/config/local CA.pem",
            broker="available", fail_service="1",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(env["GOVEE_MQTT_HOST"], "broker.fixture")
        self.assertEqual(env["GOVEE_MQTT_TLS_CA"], "/app/config/local CA.pem")
        self.assertNotIn("GOVEE_MQTT_PORT", env)
        self.assertNotIn("GOVEE_MQTT_PASSWORD", env)
        self.assertEqual(events, [])

    def test_tls_without_explicit_host_does_not_use_supervisor_broker(self):
        result, env, events = self.launch(broker="available", mqtt_tls_ca="/app/config/ca.pem")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(env, {})
        self.assertIn("mqtt_tls_ca requires mqtt_host", result.stderr)
        self.assertEqual(events, [])

    def test_supervisor_tls_requires_an_explicit_host_and_ca(self):
        result, env, events = self.launch(
            broker="available",
            service_response='{"host":"broker.fixture","port":2883,"ssl":true,"password":"supervisor-secret"}',
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(env, {})
        self.assertEqual(events, ["service availability", "service data"])
        self.assertIn("requires TLS; configure mqtt_host and mqtt_tls_ca", result.stderr)
        self.assertNotIn("supervisor-secret", result.stdout + result.stderr)

    def test_invalid_supervisor_tls_setting_stops_before_probe(self):
        for service in ('{"ssl":"false"}', '{"ssl":null}', '{}', '{"ssl":'):
            with self.subTest(service=service):
                result, env, events = self.launch(broker="available", service_response=service)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(env, {})
                self.assertEqual(events, ["service availability", "service data"])
                self.assertIn("MQTT service TLS setting", result.stderr)
                self.assertIn("configure mqtt_host and mqtt_tls_ca", result.stderr)
                self.assertNotIn("supervisor-secret", result.stdout + result.stderr)

    def test_missing_broker_fails_before_starting_bridge(self):
        result, env, events = self.launch()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(env, {})
        self.assertIn("Mosquitto MQTT broker is not available", result.stderr)
        self.assertEqual(set(events), {"service availability"})

    def test_failed_option_read_stops_without_leaking_credentials(self):
        result, env, _ = self.launch(
            mqtt_host="mqtt.fixture", mqtt_password="mqtt-secret",
            govee_password="cloud-secret", fail_option="govee_password",
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(env, {})
        self.assertIn("Cannot read add-on option govee_password", result.stderr)
        self.assert_no_secrets(result, "mqtt-secret", "cloud-secret")

    def test_failed_service_read_stops_before_probe_or_launch(self):
        result, env, events = self.launch(broker="available", fail_service="1")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(env, {})
        self.assertIn("Cannot read the MQTT service configuration", result.stderr)
        self.assertEqual(events, ["service availability", "service data"])
        self.assert_no_secrets(result, "supervisor-secret")
