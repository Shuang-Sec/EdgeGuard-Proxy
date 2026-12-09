"""核对路径证据、阶段门槛以及仅拦截测试套接字的 UDP 演练。"""
import socket
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import urlsplit
from unittest.mock import patch

from tests.cli_fixture import ROOT, invoke, load_cli
from tests.test_line_check import profile


class Rehearsal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not (ROOT / "scripts/rehearse-failover.py").is_file():
            raise AssertionError("缺少能验证实际连接链的回退演练命令")
        cls.cli = load_cli("rehearse-failover")

    def test_routes_are_attributed_only_to_this_connections_source_port(self):
        def entry(port, *chain, source="127.0.0.1"):
            return {"metadata": {"sourceIP": source, "sourcePort": port}, "chains": list(chain)}
        candidates = [entry("43210", "vless", "the-group"),
                      entry("43209", "hy2", "the-group"),
                      entry("43209", "DIRECT", "the-group", source="192.0.2.10")]
        self.assertEqual(self.cli.observed_route(candidates, 43209, "the-group", ("hy2", "vless")), "udp")
        for chains in (("DIRECT", "the-group"), ("hy2", "vless", "the-group"), ("hy2",)):
            self.assertIsNone(self.cli.observed_route([entry(43209, *chains)], 43209,
                                                      "the-group", ("hy2", "vless")))
        self.assertIsNone(self.cli.observed_route(candidates + [candidates[1]], 43209,
                                                  "the-group", ("hy2", "vless")))

    def test_generated_group_policy_is_preserved_and_only_requested_target_is_allowed(self):
        source = profile()
        source["proxies"][0].update(ports="24000-25000", **{"hop-interval": 30})
        source["proxy-groups"][0].update(type="url-test", url="https://discard.example.test/", interval=15,
                                          lazy=False, timeout=5000, tolerance=150,
                                          proxies=["Primary-Hysteria2", "Fallback-VLESS-TCP443"])
        dest = urlsplit("https://health.example.test:8443/health")
        cfg, info = self.cli.build_config(source, "primary", {"proxy": 32081, "api": 32082},
                                          32083, dest, 204, "test-secret")
        self.assertEqual(cfg["proxy-groups"][0]["type"], "url-test")
        self.assertEqual(cfg["proxy-groups"][0]["tolerance"], 150)
        self.assertEqual(cfg["proxy-groups"][0]["url"], dest.geturl())
        self.assertEqual(cfg["proxy-groups"][0]["expected-status"], "204")
        self.assertEqual(cfg["proxies"][0]["server"], "127.0.0.1")
        self.assertNotIn("ports", cfg["proxies"][0])
        self.assertEqual(source["proxies"][0]["ports"], "24000-25000")
        self.assertEqual(cfg["bind-address"], "127.0.0.1")
        self.assertEqual(cfg["external-controller"], "127.0.0.1:32082")
        self.assertIn("health.example.test", cfg["rules"][0])
        self.assertIn("DST-PORT,8443", cfg["rules"][0])
        self.assertEqual(cfg["rules"][-1], "MATCH,REJECT")
        self.assertTrue({"tun", "proxy-providers", "rule-providers"}.isdisjoint(cfg))
        self.assertEqual(info["mode"], "url-test")
        source["proxy-groups"][0]["proxies"].append("DIRECT")
        with self.assertRaises(ValueError):
            self.cli.build_config(source, "primary", {"proxy": 32081, "api": 32082},
                                  32083, dest, 204, "test-secret")

    def test_unverified_and_wrong_route_responses_do_not_confirm_a_switch(self):
        class Clock:
            now = 0

            def monotonic(self):
                return self.now

            def sleep(self, seconds):
                self.now += seconds

        clock = Clock()
        outcomes = iter([("route_unverified", None), ("ok", "tcp"), ("ok", "udp"),
                         ("ok", "tcp"), ("ok", "tcp")])
        report = self.cli.run_phase("tcp", 6, 1, lambda _: next(outcomes),
                                    clock=clock.monotonic, sleep=clock.sleep)
        self.assertTrue(report["confirmed"])
        self.assertEqual(report["first_ms"], 3000)
        self.assertEqual(report["confirmed_ms"], 4000)
        clock.now = 0
        report = self.cli.run_phase("tcp", 3, 1, lambda _: ("route_unverified", None),
                                    clock=clock.monotonic, sleep=clock.sleep)
        self.assertFalse(report["confirmed"])
        self.assertIsNone(report["first_ms"])

    def test_udp_gate_actually_blocks_and_other_loopback_socket_stays_untouched(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as backend, \
             socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
            backend.bind(("127.0.0.1", 0))
            backend.settimeout(1)
            client.settimeout(1)
            with self.cli.UdpGate(*backend.getsockname()) as gate:
                entrance = ("127.0.0.1", gate.port)
                client.sendto(b"before", entrance)
                msg, reply_to = backend.recvfrom(50)
                self.assertEqual(msg, b"before")
                backend.sendto(b"echo", reply_to)
                self.assertEqual(client.recv(50), b"echo")
                gate.cut(True)
                client.sendto(b"drop", entrance)
                client.sendto(b"direct", backend.getsockname())
                self.assertEqual(backend.recv(50), b"direct")
                backend.settimeout(0.2)
                with self.assertRaises(TimeoutError):
                    backend.recv(50)
                self.assertGreater(gate.dropped, 0)
                gate.cut(False)
                client.sendto(b"after", entrance)
                self.assertEqual(backend.recv(50), b"after")

    def test_missing_drop_evidence_and_missing_connection_proof_are_incomplete(self):
        yes = {"confirmed": True, "attempts": [{"status": "ok"}]}
        phases = {"baseline": yes, "cut": yes, "restored": yes}
        self.assertEqual(self.cli.phase_result(phases, 9), ("verified", "all_phases_verified", 0))
        self.assertEqual(self.cli.phase_result(phases, 0), ("incomplete", "no_udp_drop_observed", 2))
        phases["cut"] = {"confirmed": False, "attempts": [{"status": "route_unverified"}]}
        self.assertEqual(self.cli.phase_result(phases, 9), ("incomplete", "route_unverified", 2))
        phases["cut"]["attempts"][0]["status"] = "timeout"
        self.assertEqual(self.cli.phase_result(phases, 9), ("not_observed", "tcp_not_observed", 1))

    def test_invalid_inputs_do_not_disclose_the_profile_location_or_user_target(self):
        with patch.object(self.cli.shutil, "which", return_value="test-core"), TemporaryDirectory() as folder:
            for url in ("https://secret.example.test:private-value/", "http://secret.example.test/path"):
                with self.subTest(url=url):
                    code, out, err = invoke(self.cli, "--profile", folder, "--url", url)
                    self.assertEqual((code, out), (2, ""))
                    self.assertNotIn("secret.example", err)
                    self.assertNotIn("private-value", err)
            code, out, err = invoke(self.cli, "--profile", folder, "--url", "https://probe.example.test")
            self.assertEqual((code, out), (2, ""))
            self.assertNotIn(folder, err)


if __name__ == "__main__":
    unittest.main()
