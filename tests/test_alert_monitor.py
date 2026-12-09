import base64
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import hmac
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent


def load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mon_mod = load_module("alert_monitor", "scripts/alert-monitor.py")


def without_alert_environment():
    # 只替换告警器看到的环境；Windows 进程环境里的空值无法通过清空后重建来保留。
    return patch.object(mon_mod, "os", SimpleNamespace(**(vars(os) | {"environ": {}})))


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
    def test_legacy_traffic_count_does_not_report_client_takeover(self):
        report = healthy_report(real_fallback_sessions_in_window=614)
        self.assertEqual(mon_mod.evaluate_alerts(report), [])
        payload = mon_mod.build_sanitized_payload("fixture", report, [], "test")
        self.assertIsNone(payload["metrics"]["real_fallback_sessions_in_window"])
        self.assertNotIn("614", mon_mod.format_human_message(payload))

    def test_unobserved_takeover_count_does_not_mask_service_failure(self):
        report = healthy_report(real_fallback_sessions_in_window=None, healthy=False)
        report["services"]["hysteria2"]["status"] = "failed"
        self.assertIn("SERVICE_DEGRADED:hysteria2", {alert["code"] for alert in mon_mod.evaluate_alerts(report)})

    def test_partial_measurement_cannot_be_evaluated_as_healthy(self):
        complete = healthy_report()
        no_timer = dict(complete["services"])
        del no_timer["sync-caddy-hysteria2-cert.timer"]
        for report in ({"tls_cert_days_remaining": 30}, healthy_report(services=no_timer),
                       healthy_report(healthy="false"), healthy_report(services={}),
                       healthy_report(xray_errors_in_window=None),
                       healthy_report(real_fallback_sessions_in_window=-1),
                       {k: v for k, v in complete.items() if k != "masquerade_root_http"}):
            with self.subTest(fields=list(report)), self.assertRaises(ValueError):
                mon_mod.evaluate_alerts(report)

    def test_only_a_complete_healthy_sample_can_clear_an_active_incident(self):
        # 发送边界用替身；实际运行 CLI 的采集、阈值、持久化和去重逻辑。
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            state, sample = folder / "state.json", folder / "report.json"
            old = b'{"active":true,"fingerprint":"previous","last_sent_ts":1}'
            state.write_bytes(old)
            argv = ["monitor", "--env-file", str(folder / "unused"), "--state-file", str(state),
                    "--input-json", str(sample)]
            with without_alert_environment(), patch.object(sys, "argv", argv), \
                    patch.object(mon_mod, "dispatch_notifications", return_value=(["fixture"], [])) as send:
                for raw in ('{"tls_cert_days_remaining":30}', '[true]', '{"private-marker"'):
                    sample.write_text(raw, encoding="utf-8")
                    out = io.StringIO()
                    with redirect_stdout(out), redirect_stderr(out):
                        self.assertEqual(mon_mod.main(), 2)
                    self.assertIn("report_unavailable", out.getvalue())
                    self.assertNotIn("private-marker", out.getvalue())
                    self.assertNotIn("HEALTHY", out.getvalue())
                    self.assertEqual(state.read_bytes(), old)
                    send.assert_not_called()
                sample.write_text(json.dumps(healthy_report()), encoding="utf-8")
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(mon_mod.main(), 0)
                    self.assertEqual(mon_mod.main(), 0)
                send.assert_called_once()
                self.assertEqual(send.call_args.kwargs["payload"]["event"], "recovery")
                self.assertFalse(json.loads(state.read_text("utf-8"))["active"])

    def test_collector_errors_and_timeout_never_send_recovery(self):
        # 正常巡检用退出码 1 携带异常报告；执行错误、矛盾的报告或超时不能当成健康。
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            old = b'{"active":true,"fingerprint":"previous","last_sent_ts":1}'
            state.write_bytes(old)
            argv = ["monitor", "--state-file", str(state), "--env-file", str(Path(tmp) / "unused")]
            with without_alert_environment(), patch.object(sys, "argv", argv), \
                    patch.object(mon_mod, "dispatch_notifications", return_value=(["fixture"], [])) as send:
                for item in (subprocess.CompletedProcess([], 255, json.dumps(healthy_report()), ""),
                             subprocess.CompletedProcess([], 1, json.dumps(healthy_report()), ""),
                             subprocess.CompletedProcess([], 1, "", ""),
                             subprocess.TimeoutExpired("private-marker", 60)):
                    out = io.StringIO()
                    with patch.object(mon_mod.subprocess, "run", side_effect=[item]), redirect_stdout(out), redirect_stderr(out):
                        self.assertEqual(mon_mod.main(), 2)
                    self.assertIn("report_unavailable", out.getvalue())
                    self.assertNotIn("private-marker", out.getvalue())
                    self.assertEqual(state.read_bytes(), old)
                    send.assert_not_called()
                degraded = subprocess.CompletedProcess([], 1, json.dumps(healthy_report(healthy=False)), "")
                with patch.object(mon_mod.subprocess, "run", return_value=degraded), redirect_stdout(io.StringIO()):
                    self.assertEqual(mon_mod.main(), 0)
                self.assertEqual(send.call_args.kwargs["payload"]["event"], "alert")
                self.assertTrue(json.loads(state.read_text("utf-8"))["active"])

    def test_healthy_report_triggers_zero_alerts(self):
        self.assertEqual(mon_mod.evaluate_alerts(healthy_report()), [])
        # 证书与 Xray 错误均在阈值边界的健康一侧。
        borderline = healthy_report(
            tls_cert_days_remaining=15,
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
        fake_ipv6 = "2001:db8::42"
        fake_email = "ops@example.com"
        fake_hex = "ab" * 20
        fake_uuid = "11111111-2222-3333-4444-555555555555"
        rep = healthy_report(tls_cert_days_remaining=10)
        alerts = mon_mod.evaluate_alerts(rep)
        payload = mon_mod.build_sanitized_payload(
            node_label=f"node-{fake_ip}-{fake_ipv6}-{fake_email}-{fake_uuid}-{fake_hex}",
            report=rep,
            alerts=alerts,
            event_type="alert",
            now_utc="2026-11-28T10:00:00Z",
        )
        human = mon_mod.format_human_message(payload)
        serialized = json.dumps(payload) + "\n" + human
        self.assertNotIn(fake_ip, serialized)
        self.assertNotIn(fake_ipv6, serialized)
        self.assertNotIn(fake_email, serialized)
        self.assertNotIn(fake_hex, serialized)
        self.assertNotIn(fake_uuid, serialized)
        self.assertIn("[redacted-ip]", serialized)
        self.assertIn("[redacted-email]", serialized)
        # Ensure ISO UTC timestamp HH:MM:SS is NOT mangled by IPv6 redaction
        self.assertIn("2026-11-28T10:00:00Z", human)

    def test_cooldown_deduplication_and_recovery_lifecycle(self):
        a1 = mon_mod.evaluate_alerts(healthy_report(tls_cert_days_remaining=12))
        a2 = mon_mod.evaluate_alerts(healthy_report(tls_cert_days_remaining=12, xray_errors_in_window=5))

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
                if self.path == "/feishu":
                    self.wfile.write(b'{"code":0,"msg":"success"}')
                else:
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

    def test_detects_feishu_and_telegram_http200_api_errors_and_zero_channel_state_safety(self):
        class ApiErrorHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                return

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                self.rfile.read(length)
                self.send_response(200)
                self.end_headers()
                if self.path == "/feishu":
                    self.wfile.write(b'{"code":19021,"msg":"sign match fail"}')
                else:
                    self.wfile.write(b'{"ok":false,"error_code":400,"description":"Bad Request"}')

        srv = HTTPServer(("127.0.0.1", 0), ApiErrorHandler)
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
                "ALERT_WEBHOOK_BEARER_TOKEN": "bad\r\nX-Injected: yes",
                "ALERT_TELEGRAM_API_BASE": f"http://127.0.0.1:{port}",
                "ALERT_TELEGRAM_BOT_TOKEN": "12345:demo-tg-token",
                "ALERT_TELEGRAM_CHAT_ID": "-100999",
                "ALERT_FEISHU_WEBHOOK_URL": f"http://127.0.0.1:{port}/feishu",
            }
            sent, errors = mon_mod.dispatch_notifications(cfg, payload, msg, allow_http=True, dry_run=False)
            self.assertEqual(sent, [])
            self.assertEqual(len(errors), 3)
        finally:
            srv.shutdown()
            srv.server_close()

        # Zero configured channels must NOT lock out cooldown state in state.json
        with tempfile.TemporaryDirectory() as tmp:
            rep_p = Path(tmp) / "rep.json"
            env_p = Path(tmp) / "alert.env"
            st_p = Path(tmp) / "state.json"
            rep_p.write_text(json.dumps(healthy_report(tls_cert_days_remaining=10)), encoding="utf-8")
            env_p.write_text("NODE_LABEL=edge-1\n", encoding="utf-8")
            proc = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/alert-monitor.py"),
                    "--env-file",
                    str(env_p),
                    "--input-json",
                    str(rep_p),
                    "--state-file",
                    str(st_p),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0)
            self.assertFalse(st_p.exists(), "Zero-channel run must not lock out cooldown state")

    def test_synthetic_test_alert_cli_preserves_state_and_redacts_pii(self):
        received = []

        class CaptureHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                return

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                received.append({"path": self.path, "body": body})
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":true,"code":0}')

        srv = HTTPServer(("127.0.0.1", 0), CaptureHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                env_p = Path(tmp) / "alert.env"
                st_p = Path(tmp) / "state.json"
                env_p.write_text(
                    f"NODE_LABEL=node-203.0.113.99\n"
                    f"ALERT_WEBHOOK_URL=http://127.0.0.1:{port}/webhook\n"
                    f"ALERT_FEISHU_WEBHOOK_URL=http://127.0.0.1:{port}/feishu\n",
                    encoding="utf-8",
                )
                proc = subprocess.run(
                    [
                        sys.executable,
                        str(ROOT / "scripts/alert-monitor.py"),
                        "--env-file",
                        str(env_p),
                        "--state-file",
                        str(st_p),
                        "--test-alert",
                        "--allow-http",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertFalse(st_p.exists(), "--test-alert must not create or mutate cooldown state.json")
                self.assertEqual(len(received), 2)
                self.assertEqual(received[0]["body"]["event"], "test")
                self.assertEqual(received[0]["body"]["severity"], "info")
                self.assertNotIn("203.0.113.99", json.dumps(received))
                self.assertIn("[EdgeGuard-Proxy TEST]", received[1]["body"]["content"]["text"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_systemd_unit_hardening_and_healthcheck_error_filter(self):
        unit_txt = (ROOT / "server/monitoring/edgeguard-monitor.service").read_text(encoding="utf-8")
        for directive in (
            "StateDirectory=edgeguard-monitor",
            "NoNewPrivileges=true",
            "ProtectSystem=strict",
            "ProtectHome=true",
            "PrivateTmp=true",
            "PrivateDevices=true",
            "ProtectKernelModules=true",
            "ProtectKernelLogs=true",
            "ProtectControlGroups=true",
            "LockPersonality=true",
        ):
            self.assertIn(directive, unit_txt)

        hc_txt = (ROOT / "scripts/healthcheck-server.sh").read_text(encoding="utf-8")
        self.assertIn(r"/\[(Error|Fatal)\]/ || /Failed to start/", hc_txt)
        self.assertIn('"fallback_mode"', hc_txt)


if __name__ == "__main__":
    unittest.main()
