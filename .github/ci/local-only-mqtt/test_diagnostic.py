import copy
import contextlib
import io
import os
import unittest
from unittest.mock import patch

from diagnostic import Rejected, run, target


class ValidationTest(unittest.TestCase):
    def setUp(self):
        self.service = {
            "addon": "core_mosquitto", "host": "core-mosquitto", "port": 1883,
            "ssl": False, "protocol": "3.1.1", "username": "addons", "password": "test",
        }
        self.provider = {
            "slug": "core_mosquitto", "hostname": "core-mosquitto", "version": "7.1.3",
            "host_network": False, "state": "started", "options": {},
            "network": {"1883/tcp": 1883}, "ip_address": "172.30.33.4",
        }
        self.network = {"docker": {
            "interface": "hassio", "address": "172.30.32.0/23", "gateway": "172.30.32.1",
        }}

    def test_numeric_target(self):
        candidate = target(self.service, self.provider, self.network)
        self.assertEqual((candidate["family"], candidate["ip"], candidate["port"]),
                         ("IPv4", "172.30.33.4", 1883))

    def test_fail_closed(self):
        examples = [
            (0, "host", "elsewhere", "unexpected-service"),
            (0, "port", 0, "unexpected-service"),
            (0, "ssl", True, "unexpected-service"),
            (1, "state", "stopped", "provider-not-started"),
            (1, "host_network", True, "provider-host-network"),
            (1, "hostname", "other", "provider-mismatch"),
            (1, "options", {"unexpected": True}, "provider-options-not-redacted"),
            (1, "network", {"1884/tcp": 1883}, "provider-port-mismatch"),
            (1, "ip_address", "172.30.32.1", "provider-off-declared-network"),
            (1, "ip_address", "192.168.10.2", "provider-off-declared-network"),
            (1, "ip_address", "fd0c:ac1e:2100::6", "invalid-network-address"),
            (2, "docker", {"interface": "other"}, "missing-supervisor-network"),
        ]
        for index, key, value, reason in examples:
            with self.subTest(key=key, value=value):
                args = copy.deepcopy((self.service, self.provider, self.network))
                args[index][key] = value
                with self.assertRaisesRegex(Rejected, f"^{reason}$"):
                    target(*args)

    def test_old_expectation_refuses_before_socket(self):
        own = {
            "slug": "local_mqtt_api_probe", "services": ["mqtt:need"],
            "hassio_role": "default", "hassio_api": True, "host_network": True,
            "docker_api": False, "protected": True,
        }
        expected = target(self.service, self.provider, self.network)
        self.provider["ip_address"] = "172.30.33.5"
        responses = [(200, own), (401, {}), (200, self.service), (200, self.provider),
                     (200, self.network), (200, self.service)]
        output = io.StringIO()
        with patch.dict(os.environ, {"SUPERVISOR_TOKEN": "synthetic-token"}):
            with patch("diagnostic.get", side_effect=responses), \
                    patch("diagnostic.socket.socket") as sock, contextlib.redirect_stdout(output):
                self.assertEqual(run("connect", expected), 3)
                sock.assert_not_called()
        self.assertIn('"dial": false', output.getvalue())
        self.assertNotIn('"password"', output.getvalue())
        self.assertNotIn("synthetic-token", output.getvalue())


if __name__ == "__main__":
    unittest.main()
