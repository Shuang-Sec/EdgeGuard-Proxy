"""复核命令行与本机状态页：断开的控制器不能产生成功退出码，恢复后刷新应能看到。"""
import json
from contextlib import ExitStack
import threading
import unittest
from unittest.mock import MagicMock, patch
import urllib.request

from tests.cli_fixture import invoke, load_cli

dash = load_cli("edgeguard-dash")


def controller():
    client = MagicMock()
    client.display_endpoint = "local-fixture"
    def read(path):
        payload = {"/version": {"version": "fixture"}, "/proxies": {"proxies": {
            "Local group": {"type": "Fallback", "now": "node", "all": ["node"]},
            "node": {"type": "Hysteria2", "alive": True, "history": [{"delay": 12}]}}},
            "/connections": {"connections": []}}
        if path == "/configs":
            raise OSError("optional")
        return payload[path]
    client.get_json.side_effect = read
    return client


class DashboardObservations(unittest.TestCase):
    def test_missing_routes_are_counted_separately_from_observed_routes(self):
        cases = [
            {"metadata": {"host": "service.example.test", "network": "TCP"}, "chains": ["LOCAL", "DIRECT"]},
            {"metadata": {"host": "service.example.test", "network": "UDP"}, "chains": ["node", "Fallback"]},
            {"metadata": {"host": "service.example.test", "network": "TCP"}},
            {"metadata": {"host": "service.example.test", "network": "TCP"}, "chains": "unavailable"},
        ]
        report = dash.audit_connections({"connections": cases}, ["service.example.test"])
        self.assertEqual(report["ai_leak_count"], 1)
        self.assertEqual(report["ai_protected_count"], 1)
        self.assertEqual(report.get("ai_unknown_count"), 2)
        view = dash.render_tui({"connected": True, "traffic": report})
        self.assertIn("2 routes unknown", view)

    def test_single_snapshot_exit_code_matches_what_the_user_observed(self):
        for client, expected in ((None, 1), (controller(), 0)):
            with patch.object(dash, "discover_controller", return_value=client):
                code, raw, _ = invoke(dash, "--tui", "--json")
            self.assertEqual(code, expected)
            snap = json.loads(raw)["snapshot"]
            self.assertEqual(snap["connected"], not expected)
            if client is not None:
                self.assertEqual(snap["mode"], "unknown")
                self.assertEqual(snap["groups"]["Local group"]["now"], "node")
                self.assertEqual(snap["nodes"]["node"]["delay_ms"], 12)
        with patch.object(dash, "discover_controller", return_value=controller()), \
                patch.object(dash, "run_quick_leak_audit", return_value={"all_pass": False, "checks": []}):
            code, out, _ = invoke(dash, "--tui", "--run-audit")
        self.assertEqual(code, 1)
        self.assertIn("ISSUES FOUND", out)

    def test_web_refresh_recovers_after_controller_started_later(self):
        srv, _ = dash.create_dashboard_server("127.0.0.1", 0, None, [])
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        url = f"http://127.0.0.1:{srv.server_port}/api/status"
        try:
            with patch.object(dash, "discover_controller", side_effect=[None, controller()]):
                for expected in (False, True):
                    with opener.open(url, timeout=3) as resp:
                        self.assertEqual(json.load(resp)["connected"], expected)
        finally:
            srv.shutdown()
            srv.server_close()
            thread.join(timeout=3)

    def test_local_ipc_response_carries_valid_snapshot_or_error(self):
        raw = b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n4;v=1\r\n{"a"\r\n3\r\n:1}\r\n0\r\n\r\n'
        self.assertEqual(dash._parse_http_json_response(raw), {"a": 1})
        for raw in (b"unavailable", b"HTTP/1.1 503 Busy\r\n\r\n{}"):
            with self.assertRaises(RuntimeError):
                dash._parse_http_json_response(raw)
        for mode in ("winpipe", "unix"):
            client = dash.ControllerClient(mode, "fixture", secret="fixture")
            if mode == "winpipe":
                pipe = MagicMock()
                pipe.__enter__.return_value = pipe
                pipe.read.side_effect = [b"HTTP/1.1 200 OK\r\n\r\n{}", b""]
                boundary = patch("builtins.open", return_value=pipe)
            else:
                sock = MagicMock()
                sock.recv.side_effect = [b"HTTP/1.1 200 OK\r\n\r\n{}", b""]
                boundary = patch.object(dash.socket, "socket", return_value=sock)
            with ExitStack() as stack:
                stack.enter_context(boundary)
                if mode == "unix":
                    # 某些 Windows Python 没有 AF_UNIX；这里测试协议适配器而非主机能力。
                    stack.enter_context(patch.object(dash.socket, "AF_UNIX", 1, create=True))
                self.assertEqual(client.get_json("/version"), {})
            self.assertTrue(client.display_endpoint.startswith("windows-named-pipe://" if mode == "winpipe" else "unix://"))
        client = controller()
        client.get_json.side_effect = TimeoutError("private-marker")
        reading = dash.collect_snapshot(client, [])
        self.assertFalse(reading["connected"])
        self.assertNotIn("private-marker", str(reading))

    def test_loopback_discovery_checks_version_and_recovers_from_a_non_answering_port(self):
        from types import SimpleNamespace
        fake_os = SimpleNamespace(name="posix")
        result = controller()
        with patch.object(dash, "os", fake_os), patch.object(dash.Path, "exists", return_value=False), \
                patch.object(dash, "ControllerClient") as create:
            first = MagicMock()
            first.get_json.side_effect = TimeoutError
            create.side_effect = [first, result]
            self.assertIs(dash.discover_controller(secret="fixture"), result)
        self.assertTrue(create.call_args_list[0].args[1].endswith(":9097"))
        self.assertTrue(create.call_args_list[1].args[1].endswith(":9090"))
        first.get_json.assert_called_once_with("/version")
        result.get_json.assert_called_once_with("/version")

    def test_browser_command_handles_start_failure_and_shuts_down_on_interrupt(self):
        with patch.object(dash, "discover_controller", return_value=None):
            code, _, err = invoke(dash, "--bind", "0.0.0.0")
            self.assertEqual(code, 1)
            self.assertIn("127.0.0.1", err)
            server = MagicMock(server_address=("127.0.0.1", 18088))
            server.serve_forever.side_effect = KeyboardInterrupt
            with patch.object(dash, "create_dashboard_server", return_value=(server, "fixture")), \
                    patch.object(dash.webbrowser, "open") as launch:
                code, out, _ = invoke(dash, "--open")
            self.assertEqual(code, 0)
            self.assertIn("Stopped.", out)
            launch.assert_called_once_with("http://127.0.0.1:18088/")
            server.server_close.assert_called_once()
