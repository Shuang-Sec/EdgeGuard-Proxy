import importlib.util
import ipaddress
import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parent.parent


def load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


render_mod = load_module("v3_render", "scripts/render-configs.py")
tuner_mod = load_module("v3_tuner", "scripts/tune-brutal.py")
fleet_mod = load_module("v3_fleet", "scripts/multi-node-check.py")
dash_mod = load_module("v3_dash", "scripts/edgeguard-dash.py")
qr_mod = load_module("v3_qr", "scripts/lan-qr-share.py")


class TestV3Suite(unittest.TestCase):
    # =========================================================================
    # Direction A: Sing-box Native Desktop & Mobile Configs
    # =========================================================================
    def test_singbox_security_invariants_single_multi_and_xhttp(self):
        ai_domains = set(render_mod.load_canonical_ai_domains())
        self.assertGreaterEqual(len(ai_domains), 77)

        with tempfile.TemporaryDirectory() as tmp:
            for label, cfg in [
                ("single-ws", render_mod.example_values("ws", with_backup_node=False)),
                ("multi-ws", render_mod.example_values("ws", with_backup_node=True)),
                ("multi-xhttp", render_mod.example_values("xhttp", "stream-one", with_backup_node=True)),
            ]:
                out = Path(tmp) / label
                render_mod.render_all(cfg, out, with_cn_games=True, is_example=True)

                for fname in ("desktop-tun.json", "mobile-tun.json"):
                    doc = json.loads((out / "client/sing-box" / fname).read_text(encoding="utf-8"))

                    # 1. Modern v1.14+ schema: no deprecated independent_cache, final != fakeip, ipv4_only
                    self.assertNotIn("independent_cache", doc["dns"], f"{label}/{fname}")
                    self.assertNotEqual(doc["dns"]["final"], "fakeip", f"{label}/{fname}")
                    self.assertEqual(doc["dns"]["strategy"], "ipv4_only", f"{label}/{fname}")

                    # 2. AAAA DNS reject + route IPv6 reject
                    self.assertIn({"query_type": ["AAAA"], "action": "reject"}, doc["dns"]["rules"])
                    self.assertIn({"ip_version": 6, "action": "reject"}, doc["route"]["rules"])

                    # 3. Pure IPv4 endpoints & strict TLS verification across all proxy outbounds
                    outbounds = {o["tag"]: o for o in doc["outbounds"]}
                    for o in doc["outbounds"]:
                        if o["type"] in ("hysteria2", "vless"):
                            self.assertEqual(ipaddress.ip_address(o["server"]).version, 4)
                            self.assertIs(o["tls"]["insecure"], False)
                        if o["type"] == "vless":
                            self.assertEqual(o["transport"]["type"], "ws", "Official sing-box must only emit supported ws transport")

                    # 4. AI selector NEVER allows direct and ALWAYS defaults to Primary Auto-Failover
                    ai_sel = outbounds["AI"]
                    self.assertEqual(ai_sel["default"], "Auto-Failover", f"{label}/{fname}")
                    self.assertNotIn("direct", ai_sel["outbounds"], f"{label}/{fname}")
                    self.assertNotIn("Multi-Node-Failover", ai_sel["outbounds"], f"{label}/{fname}")

                    if "multi" in label:
                        self.assertIn("Multi-Node-Failover", outbounds)
                        self.assertEqual(outbounds["PROXY"]["default"], "Multi-Node-Failover")
                        self.assertIn("198.51.100.20/32", doc["inbounds"][0]["route_exclude_address"])
                        self.assertIn("backup.example.com", doc["dns"]["servers"][2]["predefined"])
                    else:
                        self.assertNotIn("Multi-Node-Failover", outbounds)

                    # 5. All 77 AI/anti-fraud domains pinned ABOVE domestic rules & WebRTC STUN lock
                    route_rules = doc["route"]["rules"]
                    ai_rule_idx = next(i for i, r in enumerate(route_rules) if r.get("outbound") == "AI")
                    stun_rule_idx = next(i for i, r in enumerate(route_rules) if r.get("network") == "udp" and 3478 in (r.get("port") or []))
                    cn_rule_idx = next(i for i, r in enumerate(route_rules) if "geosite-cn" in (r.get("rule_set") or []))
                    self.assertEqual(set(route_rules[ai_rule_idx]["domain_suffix"]), ai_domains)
                    self.assertLess(ai_rule_idx, stun_rule_idx)
                    self.assertLess(stun_rule_idx, cn_rule_idx)

                    # 6. Desktop exposes local Clash API on 127.0.0.1:9090
                    if fname == "desktop-tun.json":
                        self.assertEqual(doc["experimental"]["clash_api"]["external_controller"], "127.0.0.1:9090")

    # =========================================================================
    # Direction B: Multi-Node AI Exit Matrix & Fleet Health Aggregator
    # =========================================================================
    def test_multi_node_mihomo_invariants_and_backup_server_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "multi"
            cfg = render_mod.example_values("ws", with_backup_node=True)
            render_mod.render_all(cfg, out, with_cn_games=True, is_example=True)

            # Backup server bundle generated with isolated credentials & backup domain
            self.assertTrue((out / "server-backup/caddy/Caddyfile").is_file())
            self.assertTrue((out / "server-backup/hysteria2/server.yaml").is_file())
            self.assertTrue((out / "server-backup/xray/config.json").is_file())
            self.assertTrue((out / "server-backup/docker/docker-compose.yml").is_file())
            bk_caddy = (out / "server-backup/caddy/Caddyfile").read_text(encoding="utf-8")
            self.assertIn("backup.example.com", bk_caddy)
            self.assertNotIn("proxy.example.com", bk_caddy)

            # All 5 Mihomo client profiles pin AI strictly to Primary Auto-Failover while PROXY gets Multi-Node-Failover
            for rel in (
                "client/windows-clash-verge/profile.yaml",
                "client/macos-clash-verge/profile.yaml",
                "client/linux-clash-verge/profile.yaml",
                "client/android-flclash/flclash-android.yaml",
                "client/ios-clash-mi/clashmi-ios.yaml",
            ):
                doc = yaml.safe_load((out / rel).read_text(encoding="utf-8"))
                groups = {g["name"]: g for g in doc["proxy-groups"]}
                self.assertIn("Multi-Node-Failover", groups, rel)
                self.assertIn("Backup-Auto-Failover", groups, rel)
                self.assertEqual(groups["PROXY"]["proxies"][0], "Multi-Node-Failover", rel)
                self.assertEqual(groups["AI"]["proxies"][0], "Auto-Failover", rel)
                self.assertNotIn("DIRECT", groups["AI"]["proxies"], rel)
                self.assertNotIn("Multi-Node-Failover", groups["AI"]["proxies"], rel)
                self.assertNotIn("Multi-Node-Auto", groups["AI"]["proxies"], rel)
                self.assertIn("DOMAIN,backup.example.com,DIRECT", doc["rules"], rel)
                self.assertIn("IP-CIDR,198.51.100.20/32,DIRECT,no-resolve", doc["rules"], rel)

            # Desktop config.yaml.example excludes BOTH primary & backup VPS IPs
            for rel in (
                "client/windows-clash-verge/config.yaml.example",
                "client/macos-clash-verge/config.yaml.example",
                "client/linux-clash-verge/config.yaml.example",
            ):
                cfg_doc = yaml.safe_load((out / rel).read_text(encoding="utf-8"))
                excl = cfg_doc["tun"]["route-exclude-address"]
                self.assertIn("203.0.113.10/32", excl, rel)
                self.assertIn("198.51.100.20/32", excl, rel)

        # Validation must reject duplicate primary/backup IP/domain or partial backup config
        base = render_mod.example_values("ws", with_backup_node=True)
        for bad in [
            {"BACKUP_VPS_IP": "203.0.113.10"},
            {"BACKUP_PROXY_DOMAIN": "proxy.example.com"},
            {"BACKUP_PROXY_DOMAIN": ""},
        ]:
            with self.assertRaises(ValueError, msg=f"Should reject {bad}"):
                render_mod.validate_and_fill(dict(base, **bad), is_example=True)

    def test_multi_node_health_aggregator_cli_and_sanitization(self):
        with tempfile.TemporaryDirectory() as tmp:
            p1 = Path(tmp) / "us.json"
            p2 = Path(tmp) / "jp.json"
            p1.write_text(
                json.dumps(
                    {
                        "services": {"caddy": {"status": "active", "ram_mb": 20.0}, "hysteria2": {"status": "active", "ram_mb": 18.0}},
                        "fallback_transport": "xhttp",
                        "fallback_mode": "stream-one",
                        "tls_cert_days_remaining": 70,
                        "real_fallback_sessions_in_window": 1,
                        "xray_errors_in_window": 0,
                        "healthy": True,
                    }
                ),
                encoding="utf-8",
            )
            p2.write_text(
                json.dumps(
                    {
                        "services": {"caddy": {"status": "active", "ram_mb": 15.0}, "hysteria2": {"status": "failed", "ram_mb": 0.0}},
                        "fallback_transport": "ws",
                        "fallback_mode": "ws",
                        "tls_cert_days_remaining": 10,
                        "real_fallback_sessions_in_window": 14,
                        "xray_errors_in_window": 2,
                        "healthy": False,
                    }
                ),
                encoding="utf-8",
            )
            proc = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/multi-node-check.py"),
                    "--json-files",
                    f"us-203.0.113.10={p1},jp-backup={p2}",
                    "--json",
                ],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 1)
            out = json.loads(proc.stdout)
            self.assertFalse(out["all_healthy"])
            self.assertEqual(out["nodes_total"], 2)
            self.assertEqual(out["nodes_healthy"], 1)
            self.assertNotIn("203.0.113.10", proc.stdout)
            self.assertIn("[redacted-ip]", proc.stdout)

    # =========================================================================
    # Direction C: Automated Brutal Bandwidth & Peak-Hour Jitter Auto-Tuner
    # =========================================================================
    def test_brutal_auto_tuner_risk_tiers_and_safe_env_apply(self):
        clean = tuner_mod.recommend_brutal_profile(300, 50, 500, measured_down_mbps=90.0, loss_pct=0.0, jitter_ms=10.0)
        self.assertEqual(clean["risk_tier"], "LOW")
        self.assertEqual(clean["recommended_env"]["PC_DOWN_MBPS"], 150)

        policing = tuner_mod.recommend_brutal_profile(500, 100, 500, measured_down_mbps=40.0, loss_pct=12.0, fallback_24h_sessions=10)
        self.assertEqual(policing["risk_tier"], "HIGH_ISP_POLICING")
        self.assertLessEqual(policing["recommended_env"]["PC_DOWN_MBPS"], 100)
        self.assertLessEqual(policing["recommended_env"]["MOBILE_DOWN_MBPS"], 80)

        buf_drop = tuner_mod.recommend_brutal_profile(300, 50, 500, delta_udp_rcvbuf_errors=15, rmem_max=4194304)
        self.assertEqual(buf_drop["risk_tier"], "HIGH_BUFFER_DROP")
        self.assertLessEqual(buf_drop["recommended_env"]["PC_DOWN_MBPS"], 100)

        # CLI --simulate-json + --apply must back up .env and update only bandwidth keys
        with tempfile.TemporaryDirectory() as tmp:
            env_p = Path(tmp) / ".env"
            sim_p = Path(tmp) / "sim.json"
            env_p.write_text(
                "# keep comment\nVPS_IP=203.0.113.10\nPROXY_DOMAIN=proxy.example.com\n"
                "PC_DOWN_MBPS=500\nPC_UP_MBPS=100\nMOBILE_DOWN_MBPS=300\nMOBILE_UP_MBPS=80\n"
                "SERVER_UP_MBPS=1000\nSERVER_DOWN_MBPS=1000\nHY2_PASSWORD=keep-secret\n",
                encoding="utf-8",
            )
            sim_p.write_text(
                json.dumps({"baseline": {"loss_pct": 12.0, "jitter_ms": 90.0}, "download": {"ok": True, "mbps": 35.0}, "delta_udp_rcvbuf_errors": 0, "fallback_24h_sessions": 9}),
                encoding="utf-8",
            )
            proc = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/tune-brutal.py"),
                    "--simulate-json",
                    str(sim_p),
                    "--apply",
                    "--env",
                    str(env_p),
                    "--json",
                ],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            res = json.loads(proc.stdout)
            self.assertTrue(res["applied"])
            self.assertTrue(Path(res["backup_env"]).is_file())
            updated = env_p.read_text(encoding="utf-8")
            self.assertIn("# keep comment", updated)
            self.assertIn("HY2_PASSWORD=keep-secret", updated)
            self.assertIn("PC_DOWN_MBPS=100", updated)
            self.assertNotIn("\r\n", env_p.read_bytes().decode("utf-8"))

    # =========================================================================
    # Direction D: Docker Compose, Ansible IaC & Weekly Upstream Watchdog CI
    # =========================================================================
    def test_docker_compose_ansible_and_upstream_workflow_hardening(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "dist"
            render_mod.render_all(render_mod.example_values("ws"), out, is_example=True)
            dc_path = out / "server/docker/docker-compose.yml"
            dc_txt = dc_path.read_text(encoding="utf-8")
            # Every $SRC/$DST inside command must be escaped as $$SRC/$$DST for Docker Compose
            self.assertIn("$$SRC/proxy.example.com.crt", dc_txt)
            self.assertNotIn('"$SRC/', dc_txt)
            self.assertNotIn('"$DST/', dc_txt)

            dc = yaml.safe_load(dc_txt)
            for svc_name in ("caddy", "xray-fallback", "cert-sync", "hysteria2"):
                svc = dc["services"][svc_name]
                self.assertTrue(svc["read_only"], svc_name)
                self.assertIn("ALL", svc["cap_drop"], svc_name)
                self.assertIn("no-new-privileges:true", svc["security_opt"], svc_name)
                expected_net = "none" if svc_name == "cert-sync" else "host"
                self.assertEqual(svc["network_mode"], expected_net, svc_name)
                self.assertIn("mem_limit", svc, svc_name)

        playbook = yaml.safe_load((ROOT / "deploy/ansible/playbook.yml").read_text(encoding="utf-8"))
        self.assertIsInstance(playbook, list)
        self.assertEqual(playbook[0]["hosts"], "edgeguard_nodes")
        task_names = [t["name"] for t in playbook[0]["tasks"]]
        self.assertTrue(any("staging" in n.lower() and "clean" in n.lower() for n in task_names))
        self.assertTrue(any("healthy" in n.lower() for n in task_names))

        up_ci = yaml.safe_load((ROOT / ".github/workflows/upstream-compat.yml").read_text(encoding="utf-8"))
        # PyYAML parses `on:` key as True in YAML 1.1
        triggers = up_ci.get("on") or up_ci.get(True)
        self.assertIn("schedule", triggers)
        self.assertEqual(up_ci["permissions"]["issues"], "write")

    # =========================================================================
    # Direction E: Offline Local Diagnostic Dashboard, TUI & Sing-box QR Share
    # =========================================================================
    def test_edgeguard_dash_security_leak_audit_and_live_http_api(self):
        # 1. Strict loopback-only enforcement
        self.assertEqual(dash_mod.validate_loopback_bind("127.0.0.1"), "127.0.0.1")
        for bad_ip in ("0.0.0.0", "192.168.1.50", "203.0.113.10", "::1"):
            with self.assertRaises(ValueError):
                dash_mod.validate_loopback_bind(bad_ip)

        # 2. Live connection AI leak detection
        ai_doms = dash_mod.load_canonical_ai_domains()
        audit = dash_mod.audit_connections(
            {
                "uploadTotal": 1048576,
                "downloadTotal": 5242880,
                "connections": [
                    {"metadata": {"host": "claude.ai", "network": "tcp", "process": "chrome.exe"}, "chains": ["Primary-Hysteria2", "Auto-Failover", "AI"], "rule": "DomainSuffix(claude.ai)"},
                    {"metadata": {"host": "api.sift.com", "network": "tcp", "process": "chrome.exe"}, "chains": ["DIRECT"], "rule": "Match"},
                    {"metadata": {"host": "www.baidu.com", "network": "tcp", "process": "chrome.exe"}, "chains": ["DIRECT"], "rule": "GeoSite(cn)"},
                ],
            },
            ai_doms,
        )
        self.assertEqual(audit["ai_protected_count"], 1)
        self.assertEqual(audit["ai_leak_count"], 1)
        self.assertEqual(audit["ai_leaks"][0]["host"], "api.sift.com")

        # 3. End-to-end mock Clash API + Dashboard HTTP server + CSRF protection
        class MockClashAPI(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_GET(self):  # noqa: N802
                payloads = {
                    "/version": {"meta": True, "version": "v1.19.33"},
                    "/configs": {"mode": "rule"},
                    "/proxies": {
                        "proxies": {
                            "Auto-Failover": {"type": "Fallback", "now": "Primary-Hysteria2", "all": ["Primary-Hysteria2", "Fallback-VLESS-TCP443"]},
                            "AI": {"type": "Selector", "now": "Auto-Failover", "all": ["Auto-Failover"]},
                            "Primary-Hysteria2": {"type": "Hysteria2", "alive": True, "history": [{"delay": 195}]},
                        }
                    },
                    "/connections": {
                        "uploadTotal": 2097152,
                        "downloadTotal": 10485760,
                        "connections": [
                            {"metadata": {"host": "claude.ai", "network": "tcp"}, "chains": ["Primary-Hysteria2", "AI"], "rule": "DomainSuffix"}
                        ],
                    },
                }
                body = json.dumps(payloads.get(self.path, {})).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        mock_api = HTTPServer(("127.0.0.1", 0), MockClashAPI)
        api_port = mock_api.server_address[1]
        t_api = threading.Thread(target=mock_api.serve_forever, daemon=True)
        t_api.start()

        client = dash_mod.ControllerClient("http", f"http://127.0.0.1:{api_port}")
        dash_srv, csrf_tok = dash_mod.create_dashboard_server("127.0.0.1", 0, client, ai_doms)
        dash_port = dash_srv.server_address[1]
        t_dash = threading.Thread(target=dash_srv.serve_forever, daemon=True)
        t_dash.start()

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(f"http://127.0.0.1:{dash_port}/", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("default-src 'self'", resp.headers.get("Content-Security-Policy", ""))
                self.assertEqual(resp.headers.get("X-Frame-Options"), "DENY")

            with opener.open(f"http://127.0.0.1:{dash_port}/api/status", timeout=5) as resp:
                st = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(st["connected"])
                self.assertEqual(st["groups"]["Auto-Failover"]["now"], "Primary-Hysteria2")
                self.assertEqual(st["traffic"]["ai_protected_count"], 1)
                self.assertEqual(st["traffic"]["ai_leak_count"], 0)

            with self.assertRaises(urllib.error.HTTPError) as ctx:
                opener.open(urllib.request.Request(f"http://127.0.0.1:{dash_port}/api/audit", method="POST"), timeout=5)
            self.assertEqual(ctx.exception.code, 403)

            fake_audit = {"timestamp": "2026-11-28 00:00:00", "all_pass": True, "checks": [{"name": "Mock", "pass": True, "detail": "ok"}]}
            with mock.patch.object(dash_mod, "run_quick_leak_audit", return_value=fake_audit):
                req = urllib.request.Request(
                    f"http://127.0.0.1:{dash_port}/api/audit",
                    method="POST",
                    headers={"X-EdgeGuard-Token": csrf_tok},
                )
                with opener.open(req, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertTrue(json.loads(resp.read().decode("utf-8"))["all_pass"])

            tui_out = dash_mod.render_tui(dash_mod.collect_snapshot(client, ai_doms), fake_audit)
            self.assertIn("Primary-Hysteria2", tui_out)
            self.assertIn("ALL PASSED", tui_out)
        finally:
            dash_srv.shutdown()
            dash_srv.server_close()
            mock_api.shutdown()
            mock_api.server_close()

    def test_lan_qr_share_serves_singbox_json_with_json_content_type(self):
        with tempfile.TemporaryDirectory() as tmp:
            sb_file = Path(tmp) / "mobile-tun.json"
            body = b'{"log":{"level":"warn"}}\n'
            sb_file.write_bytes(body)
            srv = qr_mod.EphemeralProfileServer(sb_file, "127.0.0.1", port=0, timeout_sec=10, max_downloads=1, allow_loopback=True)
            t = threading.Thread(target=srv.serve, daemon=True)
            t.start()
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                with opener.open(srv.url, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertIn("application/json", resp.headers.get("Content-Type", ""))
                    self.assertEqual(resp.read(), body)
                t.join(timeout=3)
                self.assertFalse(t.is_alive())
            finally:
                srv.stop()


if __name__ == "__main__":
    unittest.main()
