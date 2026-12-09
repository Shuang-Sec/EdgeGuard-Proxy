"""多节点摘要：区分服务异常、采集失败和真实的健康读数。"""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tests.cli_fixture import invoke, load_cli

fleet = load_cli("multi-node-check")


class FleetObservations(unittest.TestCase):
    def test_fleet_keeps_client_switches_unknown_for_both_report_versions(self):
        for reported in (614, None):
            with self.subTest(reported=reported):
                row = fleet.summarize_node_report("sample", {"healthy": True,
                    "services": {"sample": {"status": "active"}}, "real_fallback_sessions_in_window": reported})
                self.assertTrue(row["healthy"])
                self.assertIsNone(row["fallbacks_24h"])
                self.assertIn("n/a", fleet.format_table([row]))

    def test_empty_or_untyped_observations_are_never_healthy(self):
        for data in ({"healthy": True}, {"healthy": "false", "services": {"sample": {"status": "active"}}},
                     {"healthy": True, "services": {"sample": {}}}):
            with self.subTest(data=data):
                row = fleet.summarize_node_report("local", data)
                self.assertFalse(row["healthy"])
                self.assertTrue(row["error"])

    def test_readonly_collector_distinguishes_degraded_from_command_failure(self):
        healthy = {"healthy": True, "services": {"sample": {"status": "active"}}}
        degraded = {"healthy": False, "services": {"sample": {"status": "failed"}}}
        for rc, body, expected in [(0, healthy, True), (1, degraded, False), (255, healthy, False),
                                   (1, healthy, False), (1, None, False)]:
            for via_stdin in (False, True):
                with self.subTest(rc=rc, body=body, stdin=via_stdin):
                    raw = json.dumps(body) if body else ""
                    proc = subprocess.CompletedProcess([], rc, raw.encode() if via_stdin else raw, "")
                    with patch.object(fleet.subprocess, "run", return_value=proc):
                        row = fleet.fetch_via_ssh("sample", "fixture", "collect", 3,
                                                  "fixture" if via_stdin else None)
                    self.assertEqual(row["healthy"], expected)
                    self.assertEqual(bool(row["error"]), (rc, body) not in [(0, healthy), (1, degraded)])
        with patch.object(fleet.subprocess, "run", side_effect=subprocess.TimeoutExpired("private-marker", 1)):
            row = fleet.fetch_via_ssh("sample", "fixture", "collect", 1)
        self.assertFalse(row["healthy"])
        self.assertNotIn("private-marker", row["error"])

    def test_table_distinguishes_unreadable_file_from_unhealthy_service(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "reading.json"
            path.write_text(json.dumps({"services": {"sample": {"status": "active"}}, "healthy": True}),
                            encoding="utf-8")
            rc, table, _ = invoke(fleet, "--json-files", f"working={path},missing={path}.missing")
            self.assertEqual(rc, 1)
            self.assertIn("1/2 healthy", table)
            self.assertIn("FileNotFoundError", table)
            self.assertIn("HEALTHY", table)
            rc, table, _ = invoke(fleet, "--json-files", f"working={path}")
            self.assertEqual(rc, 0)
            self.assertIn("ALL HEALTHY", table)
        for args in ((), ("--json-files", "missing-separator"), ("--json-files", "=private-marker")):
            rc, _, err = invoke(fleet, *args)
            self.assertEqual(rc, 2)
            self.assertNotIn("private-marker", err)
