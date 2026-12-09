"""只用保留地址、合成读数和本机替身，验证客户端诊断的成功、失败与证据不足。"""
from contextlib import ExitStack
import json
import socket
import struct
import subprocess
import unittest
from unittest.mock import MagicMock, patch

from tests.cli_fixture import invoke, load_cli

verify = load_cli("verify-client")
dash = load_cli("edgeguard-dash")
IP = "192.0.2.10"


class ClientObservations(unittest.TestCase):
    def sample(self, *, dns=(), literal=7, trace_rc=0, csp=False, v6_dns=None, own_rc=0):
        records = iter(dns or [{"dns": {"geo": "Fixture"}}])
        def run(cmd, **kwargs):
            url = cmd[-1]
            if "-D" in cmd:
                out = "Content-Security-Policy: connect-src telemetry.example.test" if csp == "valid" else ""
                return subprocess.CompletedProcess(cmd, 0, out, "")
            if "-6" in cmd:
                return subprocess.CompletedProcess(cmd, literal, "", "")
            if ".edns." in url:
                item = next(records)
                return subprocess.CompletedProcess(cmd, 0, item if isinstance(item, str) else json.dumps(item), "")
            if "fixture.example.test" in url:
                return subprocess.CompletedProcess(cmd, own_rc, "200", "")
            return subprocess.CompletedProcess(cmd, trace_rc, f"ip={IP}\nloc=XX\n", "")

        def resolve(host):
            return IP if host.startswith(("www.", "fixture.")) else "198.18.0.10"
        with ExitStack() as stack:
            stack.enter_context(patch.object(verify, "AI_AND_ANTIFRAUD_DOMAINS", ["service.example.test"]))
            stack.enter_context(patch.object(verify.socket, "gethostbyname", side_effect=resolve))
            stack.enter_context(patch.object(verify.socket, "getaddrinfo",
                                side_effect=socket.gaierror(v6_dns or socket.EAI_NONAME, "fixture")))
            stack.enter_context(patch.object(verify, "stun_probe", return_value=IP))
            stack.enter_context(patch.object(verify.subprocess, "run", side_effect=run))
            return invoke(verify, "--expected-vps-ip", IP, "--dns-rounds", len(dns) or 1,
                          "--proxy-domain", "fixture.example.test", *(["--check-csp"] if csp else []))

    def test_complete_positive_observations_include_optional_csp_and_homepage(self):
        code, out, _ = self.sample(csp="valid")
        self.assertEqual(code, 0, out)
        self.assertIn("ALL CHECKS PASSED", out)
        self.assertIn("1/1", out)

    def test_blank_partial_and_unreadable_observations_never_mean_all_passed(self):
        for opts in ({"dns": [{}]}, {"dns": ["bad JSON"]}, {"dns": [{"dns": {"geo": "Fixture"}}, {}]},
                     {"dns": [{"dns": {"geo": "unknown"}}]}, {"csp": True}, {"literal": 2},
                     {"v6_dns": socket.EAI_AGAIN}, {"trace_rc": 28}, {"own_rc": 28}):
            with self.subTest(opts=opts):
                code, out, _ = self.sample(**opts)
                self.assertEqual(code, 1, out)
                self.assertNotIn("ALL CHECKS PASSED", out)

    def test_unavailable_curl_is_reported_without_unhandled_exception(self):
        with patch.object(verify.subprocess, "run", side_effect=FileNotFoundError):
            rc, _, _ = verify.curl_get("http://localhost/example")
        self.assertNotEqual(rc, 0)

    def test_stun_readings_only_report_a_returned_ipv4_and_close_the_socket(self):
        # 只构造正常的本地固定应答；无网络请求。
        for module, call in ((verify, verify.stun_probe), (dash, dash._stun_probe_host)):
            for attr in ("mapped", "xor-mapped", "empty"):
                with self.subTest(module=module.__name__, attr=attr):
                    sock = MagicMock()
                    def reply(size):
                        sent = sock.sendto.call_args.args[0]
                        value = int.from_bytes(socket.inet_aton(IP), "big")
                        if attr == "xor-mapped":
                            value ^= 0x2112A442
                        attrs = (struct.pack("!HHBBHI", 32 if attr == "xor-mapped" else 1,
                                            8, 0, 1, 12345, value) if attr != "empty" else b"")
                        return struct.pack("!HH", 0x0101, len(attrs)) + sent[4:20] + attrs, ("127.0.0.1", 8150)
                    sock.recvfrom.side_effect = reply
                    with patch.object(module.socket, "gethostbyname", return_value="127.0.0.1"), \
                            patch.object(module.socket, "socket", return_value=sock):
                        self.assertEqual(call("localhost", 8150), None if attr == "empty" else IP)
                    sock.close.assert_called_once()

    def test_quick_check_does_not_treat_tool_or_nameserver_failure_as_a_block(self):
        with patch.object(dash, "AI_CANARY_DOMAINS", ["service.example.test"]), \
                patch.object(dash.socket, "gethostbyname", return_value="198.18.0.10"), \
                patch.object(dash.socket, "getaddrinfo", side_effect=socket.gaierror(socket.EAI_AGAIN, "fixture")), \
                patch.object(dash, "_stun_probe_host", return_value=IP), \
                patch.object(dash.subprocess, "run", side_effect=[subprocess.CompletedProcess([], 0, f"ip={IP}", ""),
                                                                  FileNotFoundError()]):
            report = dash.run_quick_leak_audit(IP)
        self.assertFalse(report["all_pass"])
        checks = {item["name"]: item for item in report["checks"]}
        for name in ("IPv6 AAAA DNS Block", "Literal IPv6 Packet Block"):
            self.assertFalse(checks[name]["pass"])
            self.assertIn("unavailable", checks[name]["detail"].lower())
