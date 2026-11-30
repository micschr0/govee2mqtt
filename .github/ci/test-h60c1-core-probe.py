"""Local regression checks for the probe's event window and UDP oracle."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from h60c1_core_probe import (
    AVAILABILITY, BIRTH, COMMAND, DEVICE, EXPECTED_PACKET, Lab, Lamp, control_packets, verify_udp,
)


class EventOracleTest(unittest.TestCase):
    def test_birth_barrier_ignores_availability_from_before_birth(self):
        lab = Lab.__new__(Lab)
        birth = ["mqtt", BIRTH, "online"]
        online = ["mqtt", AVAILABILITY, "online"]
        lab.events = lambda: [online, birth, online]
        after_birth = lab.wait_event(0, birth)
        self.assertEqual(after_birth, 2)
        self.assertEqual(lab.wait_event(after_birth, online), 3)

    def test_only_new_packets_count_and_duplicates_fail(self):
        events = [["udp", EXPECTED_PACKET], ["mqtt", COMMAND, "APPLY"]]
        self.assertEqual(control_packets(events[1:]), [])
        self.assertEqual(control_packets(events), [EXPECTED_PACKET])
        verify_udp(events[1:])
        with self.assertRaisesRegex(AssertionError, "control UDP"):
            verify_udp(events)
        with self.assertRaisesRegex(AssertionError, "control UDP"):
            verify_udp(events + events, [EXPECTED_PACKET])

    def test_lamp_logs_control_and_malformed_traffic_but_not_discovery_or_status(self):
        lamp = Lamp()
        transport = Mock()
        lamp.connection_made(transport)
        sender = ("127.0.0.1", 42000)
        with TemporaryDirectory() as scratch:
            path = Path(scratch) / "events.jsonl"
            with patch("h60c1_core_probe.EVENTS", path):
                for msg in ({"cmd": "scan"}, {"cmd": "devStatus"}, EXPECTED_PACKET):
                    lamp.datagram_received(json.dumps({"msg": msg}).encode(), sender)
                lamp.datagram_received(b"not-json", sender)
            events = [json.loads(line) for line in path.read_text().splitlines()]
        scan, status = transport.sendto.call_args_list
        self.assertEqual(scan.args[1], ("127.0.0.1", 4002))
        self.assertEqual(json.loads(scan.args[0])["msg"]["data"]["device"], DEVICE)
        self.assertEqual(json.loads(status.args[0])["msg"]["cmd"], "devStatus")
        self.assertEqual(control_packets(events), [EXPECTED_PACKET, {"unparsed": b"not-json".hex()}])


if __name__ == "__main__":
    unittest.main()
