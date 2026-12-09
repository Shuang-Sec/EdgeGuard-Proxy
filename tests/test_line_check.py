"""测试固定通道的线路采样、对照判断与脱敏契约。"""
from copy import deepcopy
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

from tests.cli_fixture import ROOT, invoke, load_cli


def profile():
    return {
        "mixed-port": 7897, "tun": {"enable": True}, "external-controller": "0.0.0.0:9090",
        "secret": "ignore-example-controller-secret",
        "proxy-groups": [{"name": "Auto-Failover", "type": "fallback"}],
        "proxies": [
            {"name": "Primary-Hysteria2", "type": "hysteria2", "server": "192.0.2.10",
             "port": 24443, "sni": "proxy.example.test", "password": "example-test-password"},
            {"name": "Fallback-VLESS-TCP443", "type": "vless", "server": "192.0.2.10",
             "port": 443, "servername": "proxy.example.test", "network": "ws", "tls": True,
             "uuid": "11111111-2222-3333-4444-555555555555", "ws-opts": {"path": "/example"}},
        ],
    }


def sample(state="ok", total=200):
    return {"status": state, "http": 200 if state == "ok" else None,
            "ttfb_ms": total if state == "ok" else None, "total_ms": total if state == "ok" else None}


def row(index, udp=200, tcp=200, direct=200):
    def outcome(value):
        return sample(total=value) if isinstance(value, (int, float)) else sample(value)
    return {"round": index, "utc": "2026-12-09T00:00:00Z",
            "direct": outcome(direct), "udp": outcome(udp), "tcp": outcome(tcp)}


class LineCheck(unittest.TestCase):
    def setUp(self):
        self.assertTrue((ROOT / "scripts" / "check-line.py").exists(), "尚无固定通道采样命令")
        self.cli = load_cli("check-line")

    def test_same_source_profile_yields_two_pinned_listeners_without_normal_client_settings(self):
        source = profile()
        initial = deepcopy(source)
        isolated, transport = self.cli.prepare_profile(source, "primary", {"udp": 32481, "tcp": 32482})
        self.assertEqual(source, initial)
        self.assertEqual(transport, "ws")
        listeners = [dict(type=x["type"], port=x["port"], listen=x["listen"], proxy=x["proxy"])
                     for x in isolated["listeners"]]
        self.assertEqual(listeners, [
            {"type": "mixed", "port": 32481, "listen": "127.0.0.1", "proxy": "Primary-Hysteria2"},
            {"type": "mixed", "port": 32482, "listen": "127.0.0.1", "proxy": "Fallback-VLESS-TCP443"},
        ])
        self.assertEqual(isolated["rules"], ["MATCH,REJECT"])
        self.assertTrue({"tun", "external-controller", "secret", "proxy-groups", "mixed-port"}.isdisjoint(isolated))

    def test_mobile_profile_pins_port_hopping_and_rejects_ambiguous_primary(self):
        cfg = profile()
        udp = cfg["proxies"][0]
        udp.update(name="Primary-Hy2-PortHop", ports="24000-25000")
        cfg["proxies"].append(dict(udp, name="Backup-Hy2-FixedPort", ports=""))
        ports = {"udp": 32481, "tcp": 32482}
        result, transport = self.cli.prepare_profile(cfg, "primary", ports)
        self.assertEqual(transport, "ws")
        self.assertEqual(result["listeners"][0]["proxy"], "Primary-Hy2-PortHop")
        self.assertEqual(result["proxies"][0]["ports"], "24000-25000")
        with self.assertRaises(ValueError):
            self.cli.prepare_profile(cfg, "backup", ports)
        cfg["proxies"].append(dict(udp, name="Primary-Hysteria2"))
        with self.assertRaises(ValueError):
            self.cli.prepare_profile(cfg, "primary", ports)

    def test_missing_duplicated_insecure_or_different_host_nodes_fail_before_probe(self):
        for problem in ("missing", "duplicate", "insecure", "different", "detour"):
            with self.subTest(problem=problem):
                source = profile()
                if problem == "missing":
                    source["proxies"].pop()
                elif problem == "duplicate":
                    source["proxies"].append(deepcopy(source["proxies"][0]))
                elif problem == "insecure":
                    source["proxies"][1]["skip-cert-verify"] = True
                elif problem == "different":
                    source["proxies"][1]["server"] = "192.0.2.11"
                else:
                    source["proxies"][0]["dialer-proxy"] = "some-other-outbound"
                with self.assertRaises(ValueError):
                    self.cli.prepare_profile(source, "primary", {"udp": 32481, "tcp": 32482})

    def test_slower_udp_requires_repeated_same_round_success_not_one_spike(self):
        samples = [row(i, udp=800 if i < 5 else 200, tcp=300) for i in range(1, 7)]
        report, code = self.cli.summarize(samples, 150, 6)
        self.assertEqual(code, 1)
        self.assertIn("udp_slower", report["signals"])
        self.assertEqual(report["paired"]["both_success"], 6)
        self.assertEqual(report["paired"]["udp_slower_rounds"], 4)
        quiet, code = self.cli.summarize([row(i, udp=4000 if i == 3 else 200) for i in range(1, 7)], 150, 6)
        self.assertEqual(code, 0)
        self.assertNotIn("udp_slower", quiet["signals"])

    def test_loss_accounting_separates_one_tunnel_both_tunnels_and_all_paths(self):
        samples = [row(1, udp="timeout"), row(2, tcp="connect_failed"), row(3, udp="timeout", tcp="timeout"),
                   row(4, udp="timeout", tcp="timeout", direct="timeout"), row(5), row(6)]
        report, code = self.cli.summarize(samples, 150, 6)
        self.assertEqual(code, 1)
        self.assertEqual(report["paired"]["udp_failed_tcp_ok"], 1)
        self.assertEqual(report["paired"]["tcp_failed_udp_ok"], 1)
        self.assertEqual(report["paired"]["tunnels_failed_direct_ok"], 1)
        self.assertEqual(report["paired"]["all_failed"], 1)
        self.assertEqual(report["routes"]["udp"]["failures"], {"timeout": 3})
        self.assertNotIn("udp_slower", report["signals"])

    def test_unavailable_measurements_and_truncated_runs_are_never_healthy(self):
        for rows, planned in (([row(1)], 3), ([row(1), row(2, udp="unavailable"), row(3)], 3)):
            with self.subTest(rows=len(rows)):
                report, code = self.cli.summarize(rows, 150, planned)
                self.assertEqual(code, 2)
                self.assertEqual(report["verdict"], "incomplete")

    def test_curl_pins_loopback_and_only_reports_verified_measurement_metadata(self):
        def check(cmd, **kwargs):
            self.assertEqual(cmd[1], "-q")
            self.assertIn("http://127.0.0.1:32481", cmd)
            self.assertEqual(cmd[cmd.index("--noproxy") + 1], "")
            self.assertNotIn("-k", cmd)
            self.assertNotIn("--location", cmd)
            self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
            return subprocess.CompletedProcess(cmd, 0, stdout=b"200;204;0;0.175;0.200")
        with patch.object(self.cli.subprocess, "run", side_effect=check):
            item = self.cli.probe("curl", "https://fixture.example.test/", 32481, 204, 3)
            self.assertEqual(item, sample(total=200) | {"http": 204, "ttfb_ms": 175})

    def test_failed_connect_http_and_unparseable_success_remain_distinct(self):
        outcomes = [
            (28, b"", "timeout"), (60, b"", "tls_error"), (7, b"", "unavailable"),
            (0, b"503;000;0;0.000;0.120", "proxy_error"),
            (0, b"200;503;0;0.080;0.120", "unexpected_http"),
            (0, b"200;204;0;nan;0.120", "unavailable"),
        ]
        for rc, data, status in outcomes:
            with self.subTest(status=status):
                with patch.object(self.cli.subprocess, "run",
                                  return_value=subprocess.CompletedProcess([], rc, stdout=data)):
                    item = self.cli.probe("curl", "https://fixture.example.test/", 32481, 204, 3)
                    self.assertEqual(item["status"], status)
                    self.assertIsNone(item["total_ms"])

    def test_json_cli_has_requested_counts_but_no_input_location_or_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "private-profile.yaml"
            cfg.write_text(yaml.safe_dump(profile()), encoding="utf-8")
            with patch.object(self.cli.shutil, "which", return_value="fixture-tool"), \
                    patch.object(self.cli, "capture", return_value=([row(i) for i in range(1, 4)], "ws")):
                code, stdout, stderr = invoke(self.cli, "--profile", cfg, "--url",
                                              "https://fixture.example.test/my-private-path", "--rounds", 3, "--json")
        self.assertEqual((code, stderr), (0, ""))
        report = json.loads(stdout)
        self.assertEqual(report["requested_rounds"], 3)
        self.assertEqual(len(report["rounds"]), 3)
        for private in ("192.0.2.10", "example-test-password", "fixture.example.test",
                        "my-private-path", "private-profile.yaml", "proxy.example.test"):
            self.assertNotIn(private, stdout)

    def test_no_explicit_proxy_on_direct_and_unavailable_when_curl_cannot_start(self):
        def direct(cmd, **_):
            self.assertEqual(cmd[cmd.index("--proxy") + 1], "")
            self.assertEqual(cmd[cmd.index("--noproxy") + 1], "*")
            return subprocess.CompletedProcess(cmd, 0, stdout=b"000;200;0;0.080;0.120")
        with patch.object(self.cli.subprocess, "run", side_effect=direct):
            self.assertEqual(self.cli.probe("curl", "https://fixture.example.test", None, 200, 3)["status"], "ok")
        with patch.object(self.cli.subprocess, "run", side_effect=FileNotFoundError):
            self.assertEqual(self.cli.probe("curl", "https://fixture.example.test", None, 200, 3)["status"],
                             "unavailable")
        with patch.object(self.cli.subprocess, "run", side_effect=subprocess.TimeoutExpired("curl", 3)):
            self.assertEqual(self.cli.probe("curl", "https://fixture.example.test", None, 200, 3)["status"],
                             "unavailable")
        with patch.object(self.cli.subprocess, "run", return_value=subprocess.CompletedProcess([], 7, stdout=b"")):
            self.assertEqual(self.cli.probe("curl", "https://fixture.example.test", None, 200, 3)["status"],
                             "connect_failed")

    def test_backup_pair_and_port_assignment_comes_from_the_same_node(self):
        cfg = profile()
        cfg["proxies"].extend([
            dict(cfg["proxies"][0], name="Backup-Node-Hysteria2", server="192.0.2.20"),
            dict(cfg["proxies"][1], name="Backup-Node-VLESS-TCP443", server="192.0.2.20", network="xhttp"),
        ])
        result, transport = self.cli.prepare_profile(cfg, "backup", {"udp": 32481, "tcp": 32482})
        self.assertEqual(transport, "xhttp")
        self.assertEqual([p["server"] for p in result["proxies"]], ["192.0.2.20"] * 2)
        self.assertEqual([i["proxy"] for i in result["listeners"]],
                         ["Backup-Node-Hysteria2", "Backup-Node-VLESS-TCP443"])

    def test_capture_starts_two_loopback_listeners_and_removes_isolated_config_on_exit(self):
        class LoopbackCore:
            def __init__(self, args):
                self.path = Path(args[-1])
                isolation = yaml.safe_load(self.path.read_text(encoding="utf-8"))
                self.sockets = []
                self.ports = []
                for listener in isolation["listeners"]:
                    sock = socket.socket()
                    self.sockets.append(sock)
                    sock.bind((listener["listen"], listener["port"]))
                    sock.listen()
                    self.ports.append(listener["port"])
                self.terminated = False

            def poll(self):
                return 0 if self.terminated else None

            def terminate(self):
                self.terminated = True
                for sock in self.sockets:
                    sock.close()

            def wait(self, timeout=None):
                return 0

        cores = []

        def start(args, **_):
            core = LoopbackCore(args)
            cores.append(core)
            return core

        requests = []

        def request(curl, url, port, expected, timeout):
            requests.append(port)
            return sample(total=100 if port is None else 250)

        with patch.object(self.cli.subprocess, "Popen", side_effect=start), \
                patch.object(self.cli, "probe", side_effect=request), \
                patch.object(self.cli.time, "sleep"):
            rows, transport = self.cli.capture(profile(), "primary", "mihomo", "curl",
                                               "https://fixture.example.test", 3, 1, 3, 200)
        self.assertEqual(transport, "ws")
        self.assertEqual([r["round"] for r in rows], [1, 2, 3])
        self.assertEqual(requests.count(None), 3)
        self.assertEqual([requests.count(port) for port in cores[0].ports], [3, 3])
        self.assertTrue(cores[0].terminated)
        self.assertFalse(cores[0].path.exists())

    def test_missing_or_malformed_configuration_and_tool_errors_are_actionable(self):
        with patch.object(self.cli.shutil, "which", return_value=None):
            code, out, err = invoke(self.cli, "--profile", ".env.example", "--url", "https://fixture.example.test/")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("Mihomo", err)
        with tempfile.TemporaryDirectory() as tmp, patch.object(self.cli.shutil, "which", return_value="tool"):
            cfg = Path(tmp) / "private-profile.yaml"
            cfg.write_text("invalid yaml: [", encoding="utf-8")
            code, out, err = invoke(self.cli, "--profile", cfg, "--url", "https://fixture.example.test/")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("无法读取配置", err)
        self.assertNotIn("private-profile", err)

    def test_terminal_report_does_not_call_incomplete_data_normal(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "demo.yaml"
            cfg.write_text(yaml.safe_dump(profile()), encoding="utf-8")
            with patch.object(self.cli.shutil, "which", return_value="tool"), \
                    patch.object(self.cli, "capture", return_value=([row(1)], "ws")):
                code, stdout, stderr = invoke(self.cli, "--profile", cfg, "--url",
                                              "https://fixture.example.test", "--rounds", 3)
        self.assertEqual((code, stderr), (2, ""))
        self.assertIn("采样不完整", stdout)
        self.assertIn("1/3", stdout)


if __name__ == "__main__":
    unittest.main()
