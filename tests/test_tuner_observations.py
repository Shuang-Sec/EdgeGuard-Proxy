"""以本地读数检查带宽报告、内核计数和配置备份；不访问互联网或真实 SSH 目标。"""
from contextlib import nullcontext
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tests.cli_fixture import invoke, load_cli

tuner = load_cli("tune-brutal")
PROC = "4194304\n8388608\ncubic\nUdp: InDatagrams RcvbufErrors OutDatagrams\nUdp: 20 7 10\n"


class TunerObservations(unittest.TestCase):
    def test_switch_count_or_tcp_probe_alone_cannot_write_udp_caps(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / "settings"
            env.write_text("PC_DOWN_MBPS=200\n", encoding="utf-8")
            with patch.object(tuner, "probe_tcp_baseline", return_value={"samples": 6, "ok": 6,
                    "loss_pct": 0.0, "jitter_ms": 1.0}):
                for extra in (("--fallback-24h", "614"), ("--probe-host", "localhost")):
                    rc, _, _ = invoke(tuner, "--skip-download", "--apply", "--env", env, *extra)
                    self.assertEqual(rc, 2)
                    self.assertEqual(env.read_text(), "PC_DOWN_MBPS=200\n")
            self.assertEqual(list(Path(tmp).iterdir()), [env])

    def test_tcp_connection_loss_does_not_label_isp_policing(self):
        reading = tuner.recommend_brutal_profile(300, 50, 500, loss_pct=12.0)
        self.assertEqual(reading["risk_tier"], "HIGH_LINK_INSTABILITY")
        self.assertTrue(any("TCP" in reason for reason in reading["reasons"]))

    def test_proc_counters_are_read_by_column_name_and_incomplete_reads_are_unknown(self):
        for raw, good in ((PROC, True), (PROC.replace("RcvbufErrors", "Other"), False),
                          ("", False), ("4194304\n8388608\ncubic\n", False)):
            with self.subTest(raw=raw), patch.object(tuner.subprocess, "run",
                    return_value=subprocess.CompletedProcess([], 0, raw, "")):
                result = tuner.fetch_vps_udp_telemetry("local-fixture")
                self.assertEqual(result["ok"], good)
                if good:
                    self.assertEqual((result["rmem_max"], result["wmem_max"], result["tcp_cc"],
                                      result["udp_rcvbuf_errors"]), (4194304, 8388608, "cubic", 7))
        with patch.object(tuner.subprocess, "run", side_effect=subprocess.TimeoutExpired("fixture", 1)):
            self.assertFalse(tuner.fetch_vps_udp_telemetry("local-fixture")["ok"])

    def test_unavailable_or_reset_counter_is_not_reported_as_zero(self):
        def snap(value):
            return {"ok": True, "udp_rcvbuf_errors": value, "rmem_max": 4194304}
        for observations, status, delta in (([snap(7), snap(9)], "measured", 2),
                                             ([snap(7), snap(7)], "measured", 0),
                                             ([snap(7), snap(1)], "counter_reset", None),
                                             ([{"ok": False}, snap(9)], "unavailable", None)):
            with self.subTest(status=status, delta=delta), patch.object(tuner, "fetch_vps_udp_telemetry",
                                                                       side_effect=observations):
                rc, raw, _ = invoke(tuner, "--skip-download", "--vps-ssh", "fixture", "--json")
            self.assertEqual(rc, 0)
            reading = json.loads(raw)["vps_telemetry"]
            self.assertEqual(reading.get("status"), status)
            self.assertEqual(reading.get("delta_udp_rcvbuf_errors"), delta)
        _, raw, _ = invoke(tuner, "--skip-download", "--json")
        reading = json.loads(raw)
        self.assertEqual(reading["vps_telemetry"].get("status"), "not_requested")
        self.assertIsNone(reading["vps_telemetry"]["rmem_max"])
        self.assertEqual(reading["recommendation"]["risk_tier"], "UNMEASURED")

    def test_estimate_cannot_overwrite_settings_and_simulation_is_labeled(self):
        with tempfile.TemporaryDirectory() as tmp:
            env, sample = Path(tmp) / "settings", Path(tmp) / "sample.json"
            env.write_text("PC_DOWN_MBPS=10\n", encoding="utf-8")
            rc, _, _ = invoke(tuner, "--skip-download", "--apply", "--env", env)
            self.assertEqual(rc, 2)
            self.assertEqual(env.read_text(), "PC_DOWN_MBPS=10\n")
            self.assertEqual(list(Path(tmp).iterdir()), [env])
            sample.write_text(json.dumps({"download": {"ok": True, "mbps": 43}, "delta_udp_rcvbuf_errors": 3}),
                              encoding="utf-8")
            rc, raw, _ = invoke(tuner, "--simulate-json", sample, "--env", env, "--apply", "--json")
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(raw)["vps_telemetry"]["status"], "simulated")
            self.assertEqual(Path(json.loads(raw)["backup_env"]).read_text(), "PC_DOWN_MBPS=10\n")

    def test_repeated_apply_preserves_each_original_and_no_stale_duplicate_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / "settings"
            original = b"# fixture\nPC_DOWN_MBPS=5\nOTHER=kept\nPC_DOWN_MBPS=10\n"
            env.write_bytes(original)
            first = tuner.apply_caps_to_env(env, {"PC_DOWN_MBPS": 50})
            intermediate = env.read_bytes()
            second = tuner.apply_caps_to_env(env, {"PC_DOWN_MBPS": 70})
            self.assertNotEqual(first, second)
            self.assertEqual(first.read_bytes(), original)
            self.assertEqual(second.read_bytes(), intermediate)
            self.assertEqual([line for line in env.read_text().splitlines() if line.startswith("PC_DOWN_MBPS=")],
                             ["PC_DOWN_MBPS=70"])
            self.assertIn("OTHER=kept", env.read_text())

    def test_probe_distinguishes_no_samples_and_mixed_success(self):
        with patch.object(tuner.time, "sleep"), patch.object(tuner.socket, "create_connection",
                side_effect=[TimeoutError(), nullcontext(), nullcontext()]):
            result = tuner.probe_tcp_baseline("localhost", samples=3)
        self.assertEqual((result["ok"], result["loss_pct"]), (2, 33.3))
        with patch.object(tuner.time, "sleep"), patch.object(tuner.socket, "create_connection", side_effect=TimeoutError()):
            self.assertEqual(tuner.probe_tcp_baseline("localhost", samples=2)["loss_pct"], 100.0)
        for rc, out, good in ((0, "200 20000 1000000 0.1 0.2", True), (0, "200", False), (28, "", False)):
            with patch.object(tuner.subprocess, "run", return_value=subprocess.CompletedProcess([], rc, out, "")):
                transfer = tuner.measure_download_mbps("http://localhost/example", proxy="http://127.0.0.1")
            self.assertEqual(transfer["ok"], good)
            if good:
                self.assertEqual((transfer["mbps"], transfer["bytes"], transfer["ttfb_ms"]), (8, 20000, 100))

    def test_download_tool_failure_never_produces_a_usable_measurement(self):
        for effect in (FileNotFoundError(), subprocess.TimeoutExpired("fixture", 1),
                       subprocess.CompletedProcess([], 0, "200 NaN 150 0.1 0.2", ""),
                       subprocess.CompletedProcess([], 0, "200 10 -150 0.1 0.2", ""),
                       subprocess.CompletedProcess([], 28, "", "private-marker")):
            with self.subTest(effect=type(effect).__name__), \
                    patch.object(tuner.subprocess, "run", side_effect=[effect]):
                result = tuner.measure_download_mbps("http://localhost/example")
                self.assertFalse(result["ok"])
                self.assertIn("error", result)
                self.assertNotIn("private-marker", str(result))

    def test_text_output_explains_when_no_telemetry_was_collected(self):
        rc, out, _ = invoke(tuner, "--skip-download")
        self.assertEqual(rc, 0)
        self.assertIn("delta_UdpRcvbufErrors=n/a", out)
        self.assertIn("Risk Assessment    : UNMEASURED", out)
        self.assertIn("Capacity estimate only", out)
