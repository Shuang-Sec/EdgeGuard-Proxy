"""验证临时分享服务的真实回环请求、并发配额及 CLI 前置条件。"""
from http.client import HTTPConnection
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from tests.cli_fixture import invoke, load_cli

share = load_cli("lan-qr-share")


class LanShareLifecycle(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "example profile.yaml"
        self.payload = b"mode: rule\n"
        self.path.write_bytes(self.payload)

    def test_shutdown_waits_until_both_reserved_downloads_finish(self):
        server = share.EphemeralProfileServer(self.path, "127.0.0.1", allow_loopback=True, max_downloads=2)
        entered, release = threading.Event(), threading.Event()
        original = server._httpd.RequestHandlerClass._send_common_headers

        def send(handler, code, length):
            if handler.headers.get("X-Fixture-Delay"):
                entered.set()
                if not release.wait(5):
                    raise TimeoutError("test did not release blocked transfer")
            original(handler, code, length)

        def get(method="GET", headers=None):
            conn = HTTPConnection("127.0.0.1", server.port, timeout=5)
            try:
                conn.request(method, server.expected_path, headers=headers or {})
                response = conn.getresponse()
                return response.status, response.read()
            finally:
                conn.close()

        out = []
        def slow():
            try:
                out.append(get(headers={"X-Fixture-Delay": "yes"}))
            except OSError as exc:
                out.append(type(exc).__name__)

        with patch.object(server._httpd.RequestHandlerClass, "_send_common_headers", new=send):
            web = threading.Thread(target=server.serve, daemon=True)
            client = threading.Thread(target=slow, daemon=True)
            web.start()
            client.start()
            try:
                self.assertTrue(entered.wait(3), "慢速客户端下载已分配名额")
                self.assertEqual(get(), (200, self.payload))
                self.assertEqual(get("HEAD")[0], 410)
                web.join(timeout=0.5)
                self.assertTrue(web.is_alive(), "还有传输未完成，进程不应关闭")
                self.assertEqual(server.served_count, 1, "在途请求尚未完成，不能计为送达")
                release.set()
                client.join(timeout=3)
                self.assertEqual(out, [(200, self.payload)])
                web.join(timeout=3)
                self.assertFalse(web.is_alive())
                self.assertEqual(server.served_count, 2)
            finally:
                release.set()
                client.join(timeout=3)
                if web.is_alive():
                    server.stop()
                web.join(timeout=3)

    def test_cli_explains_prerequisites_and_produces_a_decodable_link(self):
        for args, expected in (((self.path.with_suffix(".missing"),), "profile not found"),
                               ((self.path, "--bind", "0.0.0.0"), "Failed to start"),
                               ((self.path, "--bind", "127.0.0.1", "--allow-loopback", "--timeout", 0), "timeout_sec"),
                               ((self.path, "--bind", "127.0.0.1", "--allow-loopback", "--max-downloads", 0), "max_downloads")):
            code, _, err = invoke(share, "--file", *args)
            self.assertEqual(code, 1)
            self.assertIn(expected, err)
        with patch.object(share, "detect_lan_ipv4_candidates", return_value=[]):
            code, _, err = invoke(share, "--file", self.path)
        self.assertEqual(code, 1)
        self.assertIn("--bind", err)
        with patch.object(share, "stdout_supports_unicode_blocks", return_value=False):
            code, out, _ = invoke(share, "--file", self.path, "--bind", "127.0.0.1",
                                  "--allow-loopback", "--clash-scheme", "--timeout", 1)
        self.assertEqual(code, 0, out)
        self.assertIn("Auto-switched to ASCII", out)
        self.assertIn("timer (1s) expired", out)
        server = share.EphemeralProfileServer(self.path, "127.0.0.1", allow_loopback=True, token="fixture")
        self.addCleanup(server._httpd.server_close)
        link = urlsplit(server.clash_deep_link("示例配置"))
        self.assertEqual((link.scheme, link.netloc), ("clash", "install-config"))
        self.assertEqual(parse_qs(link.query), {"url": [server.url], "name": ["示例配置"]})
