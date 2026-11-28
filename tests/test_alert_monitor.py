import base64
import hashlib
import hmac
import importlib.util
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mon_mod = load_module("alert_monitor", "scripts/alert-monitor.py")


def healthy_report(**overrides):
    base = {
        "services": {
            "caddy": {"status": "active", "ram_mb": 14.2},
            "hysteria2": {"status": "active", "ram_mb": 24.8},
            "xray-fallback": {"status": "active", "ram_mb": 8.4},
            "hysteria2-firewall": {"status": "active"},
            "sync-caddy-hysteria2-cert.timer": {"status": "active"},
        },
        "sysctl": {"rmem_max": 16777216, "wmem_max": 16777216, "tcp_congestion_control": "bbr"},
        "fallback_transport": "ws",
        "tls_cert_days_remaining": 62,
        "xray_errors_in_window": 0,
        "kernel_udp_rcvbuf_errors": 0,
        "iptables_nat_port_hop_packets": 1200,
        "masquerade_root_http": "200",
        "ws_plain_get_http": "404",
        "real_fallback_sessions_in_window": 1,
        "healthy": True,
    }
    base.update(overrides)
    return base


class TestAlertMonitor(unittest.TestCase):
    def test_healthy_report_triggers_zero_alerts(self):
        self.assertEqual(mon_mod.evaluate_alerts(healthy_report()), [])
        # Exact boundary values just safe (15 days cert, 9 fallbacks, 4 errors)
        borderline = healthy_report(
            tls_cert_days_remaining=15,
            real_fallback_sessions_in_window=9,
            xray_errors_in_window=4,
        )
        self.assertEqual(mon_mod.evaluate_alerts(borderline), [])

    def test_threshold_and_degraded_service_alerts(self):
        rep = healthy_report(
            tls_cert_days_remaining=14,
            real_fallback_sessions_in_window=12,
            xray_errors_in_window=5,
            masquerade_root_http="502",
            healthy=False,
        )
        rep["services"]["hysteria2"]["status"] = "failed"
        alerts = mon_mod.evaluate_alerts(rep)
        codes = {a["code"]: a["severity"] for a in alerts}
        self.assertEqual(codes["SERVICE_DEGRADED:hysteria2"], "critical")
        self.assertEqual(codes["TLS_CERT_EXPIRING_SOON"], "warning")
        self.assertEqual(codes["HIGH_FALLBACK_TAKEOVERS"], "warning")
        self.assertEqual(codes["XRAY_FALLBACK_ERRORS"], "warning")
        self.assertEqual(codes["MASQUERADE_HTTP_DEGRADED"], "critical")

        # Critical TLS cert threshold (< 7 days)
        crit_cert = mon_mod.evaluate_alerts(healthy_report(tls_cert_days_remaining=5))
        self.assertEqual(crit_cert[0]["code"], "TLS_CERT_EXPIRING_CRITICAL")
        self.assertEqual(crit_cert[0]["severity"], "critical")

        # Missing cert (-1)
        miss_cert = mon_mod.evaluate_alerts(healthy_report(tls_cert_days_remaining=-1))
        self.assertEqual(miss_cert[0]["code"], "TLS_CERT_UNREADABLE")

    def test_payload_sanitization_strips_accidental_pii(self):
        fake_ip = ".".join(["198", "51", "101", "99"])
        fake_hex = "ab" * 20
        fake_uuid = "11111111-2222-3333-4444-555555555555"
        rep = healthy_report(tls_cert_days_remaining=10)
        alerts = mon_mod.evaluate_alerts(rep)
        payload = mon_mod.build_sanitized_payload(
            node_label=f"node-{fake_ip}-{fake_uuid}-{fake_hex}",
            report=rep,
            alerts=alerts,
            event_type="alert",
        )
        serialized = json.dumps(payload) + "\n" + mon_mod.format_human_message(payload)
        self.assertNotIn(fake_ip, serialized)
        self.assertNotIn(fake_hex, serialized)
        self.assertNotIn(fake_uuid, serialized)
        self.assertIn("[redacted-ip]", serialized)

    def test_cooldown_deduplication_and_recovery_lifecycle(self):
        a1 = mon_mod.evaluate_alerts(healthy_report(tls_cert_days_remaining=12))
        a2 = mon_mod.evaluate_alerts(healthy_report(tls_cert_days_remaining=12, real_fallback_sessions_in_window=20))

        # 1. First occurrence fires immediately
        act, st = mon_mod.decide_notification(a1, {}, now_ts=1000.0, cooldown_seconds=3600)
        self.assertEqual(act, "alert")
        self.assertTrue(st["active"])

        # 2. Same alert within cooldown is suppressed
        act, st = mon_mod.decide_notification(a1, st, now_ts=1900.0, cooldown_seconds=3600)
        self.assertEqual(act, "skip")

        # 3. Escalated/changed alert fingerprint fires immediately even inside cooldown
        act, st = mon_mod.decide_notification(a2, st, now_ts=2000.0, cooldown_seconds=3600)
        self.assertEqual(act, "alert")

        # 4. Same alert re-notifies after cooldown elapses
        act, st = mon_mod.decide_notification(a2, st, now_ts=6000.0, cooldown_seconds=3600)
        self.assertEqual(act, "alert")

        # 5. Recovery fires once, then stays silent while healthy
        act, st = mon_mod.decide_notification([], st, now_ts=6300.0, cooldown_seconds=3600, notify_recovery=True)
        self.assertEqual(act, "recovery")
        self.assertFalse(st["active"])
        act, st = mon_mod.decide_notification([], st, now_ts=6600.0, cooldown_seconds=3600, notify_recovery=True)
        self.assertEqual(act, "skip")

    def test_feishu_hmac_signature_and_https_enforcement(self):
        ts = "1700000000"
        secret = "unit-test-secret"
        expected = base64.b64encode(
            hmac.new(f"{ts}\n{secret}".encode("utf-8"), b"", digestmod=hashlib.sha256).digest()
        ).decode("utf-8")
        self.assertEqual(mon_mod.compute_feishu_sign(ts, secret), expected)

        with self.assertRaises(ValueError):
            mon_mod.validate_webhook_url("http://hooks.example.com/alert", allow_http=False)
        self.assertEqual(
            mon_mod.validate_webhook_url("https://hooks.example.com/alert", allow_http=False),
            "https://hooks.example.com/alert",
        )

    def test_dispatch_generic_telegram_and_feishu_mock_server(self):
        received = []

        class CaptureHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                return

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                received.append(
                    {
                        "path": self.path,
                        "auth": self.headers.get("Authorization"),
                        "body": body,
                    }
                )
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

        srv = HTTPServer(("127.0.0.1", 0), CaptureHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            rep = healthy_report(tls_cert_days_remaining=10)
            alerts = mon_mod.evaluate_alerts(rep)
            payload = mon_mod.build_sanitized_payload("tokyo-edge", rep, alerts, "alert")
            msg = mon_mod.format_human_message(payload)
            cfg = {
                "ALERT_WEBHOOK_URL": f"http://127.0.0.1:{port}/webhook",
                "ALERT_WEBHOOK_BEARER_TOKEN": "demo-bearer",
                "ALERT_TELEGRAM_API_BASE": f"http://127.0.0.1:{port}",
                "ALERT_TELEGRAM_BOT_TOKEN": "12345:demo-tg-token",
                "ALERT_TELEGRAM_CHAT_ID": "-100999",
                "ALERT_FEISHU_WEBHOOK_URL": f"http://127.0.0.1:{port}/feishu",
                "ALERT_FEISHU_SECRET": "demo-feishu-sec",
            }
            sent, errors = mon_mod.dispatch_notifications(cfg, payload, msg, allow_http=True, dry_run=False)
            self.assertEqual(errors, [])
            self.assertEqual(sent, ["webhook", "telegram", "feishu"])
            self.assertEqual(len(received), 3)

            self.assertEqual(received[0]["path"], "/webhook")
            self.assertEqual(received[0]["auth"], "Bearer demo-bearer")
            self.assertEqual(received[0]["body"]["node"], "tokyo-edge")

            self.assertEqual(received[1]["path"], "/bot12345:demo-tg-token/sendMessage")
            self.assertEqual(received[1]["body"]["chat_id"], "-100999")
            self.assertIn("TLS certificate expires in 10 day(s)", received[1]["body"]["text"])

            self.assertEqual(received[2]["path"], "/feishu")
            self.assertEqual(received[2]["body"]["msg_type"], "text")
            self.assertIn("sign", received[2]["body"])
            self.assertEqual(
                received[2]["body"]["sign"],
                mon_mod.compute_feishu_sign(received[2]["body"]["timestamp"], "demo-feishu-sec"),
            )
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
