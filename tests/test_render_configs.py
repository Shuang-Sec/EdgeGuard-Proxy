import importlib.util
import json
import tempfile
import unittest
import uuid
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


render_mod = load_module("render_configs", "scripts/render-configs.py")


class TestRenderConfigs(unittest.TestCase):
    def test_latency_failover_keeps_mihomo_groups_and_runtime_settings_in_sync(self):
        profile_paths = [
            "client/windows-clash-verge/profile.yaml",
            "client/macos-clash-verge/profile.yaml",
            "client/linux-clash-verge/profile.yaml",
            "client/android-flclash/flclash-android.yaml",
            "client/ios-clash-mi/clashmi-ios.yaml",
        ]
        with tempfile.TemporaryDirectory() as temp:
            baseline, latency = (Path(temp) / name for name in ("baseline", "latency"))
            specs = render_mod.example_values(with_backup_node=True)
            render_mod.render_all(specs, baseline, is_example=True)
            render_mod.render_all({**specs, "MIHOMO_FAILOVER_MODE": "latency"}, latency, is_example=True)
            for rel in profile_paths:
                with self.subTest(profile=rel):
                    old = yaml.safe_load((baseline / rel).read_text(encoding="utf-8"))
                    new = yaml.safe_load((latency / rel).read_text(encoding="utf-8"))
                    self.assertIs(new["unified-delay"], False)
                    old_groups = {row["name"]: row for row in old["proxy-groups"]}
                    new_groups = {row["name"]: row for row in new["proxy-groups"]}
                    for group in ("Auto-Failover", "Backup-Auto-Failover"):
                        self.assertEqual(old_groups[group]["type"], "fallback")
                        self.assertEqual(old_groups[group]["timeout"], 3000)
                        self.assertEqual(new_groups[group]["type"], "url-test")
                        self.assertEqual(new_groups[group]["timeout"], 5000)
                        self.assertEqual(new_groups[group]["tolerance"], 150)
                        self.assertEqual(new_groups[group]["interval"], 15)
                        self.assertIs(new_groups[group]["lazy"], False)
                        self.assertEqual(new_groups[group]["proxies"], old_groups[group]["proxies"])
                    self.assertEqual(new_groups["Multi-Node-Failover"], old_groups["Multi-Node-Failover"])
                    if rel.endswith("/profile.yaml"):
                        runtime = latency / Path(rel).parent / "config.yaml.example"
                        self.assertIs(yaml.safe_load(runtime.read_text(encoding="utf-8"))["unified-delay"], False)
            for rel in ("server/caddy/Caddyfile", "server/hysteria2/server.yaml", "server/xray/config.json",
                        "server-backup/xray/config.json", "client/sing-box/desktop-tun.json"):
                self.assertEqual((latency / rel).read_bytes(), (baseline / rel).read_bytes(), rel)

    def test_unrecognized_mihomo_mode_preserves_existing_output(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "dist"
            render_mod.render_all(render_mod.example_values(), out, is_example=True)
            profile = out / "client/windows-clash-verge/profile.yaml"
            before = profile.read_bytes()
            with self.assertRaisesRegex(ValueError, "MIHOMO_FAILOVER_MODE"):
                render_mod.render_all({**render_mod.example_values(), "MIHOMO_FAILOVER_MODE": "invalid"},
                                      out, is_example=True)
            self.assertEqual(profile.read_bytes(), before)

    def test_example_render_standard_and_cn_games_all_platforms(self):
        with tempfile.TemporaryDirectory() as tmp:
            std_dir = Path(tmp) / "std"
            game_dir = Path(tmp) / "games"

            render_mod.render_all(render_mod.example_values(), std_dir, with_cn_games=False, is_example=True)
            render_mod.render_all(render_mod.example_values(), game_dir, with_cn_games=True, is_example=True)

            # iOS 不做进程匹配；经 YAML 工具读取或再次导出后，Mihomo 仍需接收字符串模式。
            ios = yaml.safe_load((std_dir / "client/ios-clash-mi/clashmi-ios.yaml").read_text(encoding="utf-8"))
            self.assertEqual(yaml.safe_load(yaml.safe_dump(ios))["find-process-mode"], "off")

            # Expected files across server + 5 client platforms + monitoring have LF-only endings
            expected = [
                "server/caddy/Caddyfile",
                "server/caddy/edgeguard-site-snippet.caddy",
                "server/hysteria2/server.yaml",
                "server/xray/config.json",
                "server/firewall/hysteria2-firewall",
                "server/firewall/hysteria2-firewall-remove",
                "server/cert-sync/sync-caddy-hysteria2-cert.sh",
                "server/monitoring/alert.env.example",
                "server/monitoring/edgeguard-monitor.service",
                "server/monitoring/edgeguard-monitor.timer",
                "server/monitoring/healthcheck-server.sh",
                "server/monitoring/alert-monitor.py",
                "client/windows-clash-verge/profile.yaml",
                "client/windows-clash-verge/dns_config.yaml",
                "client/windows-clash-verge/config.yaml.example",
                "client/macos-clash-verge/profile.yaml",
                "client/macos-clash-verge/dns_config.yaml",
                "client/macos-clash-verge/config.yaml.example",
                "client/linux-clash-verge/profile.yaml",
                "client/linux-clash-verge/dns_config.yaml",
                "client/linux-clash-verge/config.yaml.example",
                "client/android-flclash/flclash-android.yaml",
                "client/ios-clash-mi/clashmi-ios.yaml",
            ]
            for rel in expected:
                p = game_dir / rel
                self.assertTrue(p.exists(), f"Missing rendered artifact: {rel}")
                raw = p.read_bytes()
                self.assertNotIn(b"\r\n", raw, f"CRLF found in {rel}")
                self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), f"BOM found in {rel}")

            std_prof = (std_dir / "client/windows-clash-verge/profile.yaml").read_text(encoding="utf-8")
            game_prof = (game_dir / "client/windows-clash-verge/profile.yaml").read_text(encoding="utf-8")
            self.assertNotIn("DeltaForceClient-Win64-Shipping.exe", std_prof)
            self.assertIn("DeltaForceClient-Win64-Shipping.exe", game_prof)
            self.assertIn("SGuard64.exe", game_prof)
            self.assertIn("GameViewer.exe", game_prof)

            std_dns = (std_dir / "client/windows-clash-verge/dns_config.yaml").read_text(encoding="utf-8")
            game_dns = (game_dir / "client/windows-clash-verge/dns_config.yaml").read_text(encoding="utf-8")
            self.assertNotIn("+.anticheatexpert.com", std_dns)
            self.assertIn("+.anticheatexpert.com", game_dns)

    def test_xhttp_fallback_transport_rendering_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            for mode, expected_caddy_method in [("stream-one", "method POST"), ("packet-up", "method GET POST"), ("auto", "method GET POST")]:
                out = Path(tmp) / f"xhttp-{mode}"
                render_mod.render_all(
                    render_mod.example_values(fallback_transport="xhttp", xhttp_mode=mode),
                    out,
                    with_cn_games=False,
                    is_example=True,
                )

                xray_doc = json.loads((out / "server/xray/config.json").read_text(encoding="utf-8"))
                ss = xray_doc["inbounds"][0]["streamSettings"]
                self.assertEqual(ss["network"], "xhttp")
                self.assertEqual(ss["xhttpSettings"]["path"], "/edge-sync-example-path")
                self.assertEqual(ss["xhttpSettings"]["mode"], mode)

                for caddy_rel in ("server/caddy/Caddyfile", "server/caddy/edgeguard-site-snippet.caddy"):
                    txt = (out / caddy_rel).read_text(encoding="utf-8")
                    self.assertIn("reverse_proxy h2c://127.0.0.1:28443", txt)
                    self.assertIn(expected_caddy_method, txt)
                    self.assertIn("header_up -X-Forwarded-For", txt)
                    self.assertNotIn("header Upgrade websocket", txt)

                for client_rel in (
                    "client/windows-clash-verge/profile.yaml",
                    "client/macos-clash-verge/profile.yaml",
                    "client/linux-clash-verge/profile.yaml",
                    "client/android-flclash/flclash-android.yaml",
                    "client/ios-clash-mi/clashmi-ios.yaml",
                ):
                    doc = yaml.safe_load((out / client_rel).read_text(encoding="utf-8"))
                    fb = [p for p in doc["proxies"] if p["name"] == "Fallback-VLESS-TCP443"][0]
                    self.assertEqual(fb["network"], "xhttp", f"{client_rel} should render xhttp")
                    self.assertEqual(fb["alpn"], ["h2"])
                    self.assertEqual(fb["xhttp-opts"]["mode"], mode)
                    self.assertEqual(fb["xhttp-opts"]["path"], "/edge-sync-example-path")
                    self.assertEqual(fb["xhttp-opts"]["host"], "proxy.example.com")
                    self.assertNotIn("ws-opts", fb)

    def test_auto_generate_and_save_secrets_idempotency(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "# comment preserved\n"
                "VPS_IP=203.0.113.20\n"
                "PROXY_DOMAIN=edge.example.com\n"
                "EXTRA_DIRECT_DOMAINS=api.example.com,dash.example.com\n"
                "HY2_PASSWORD=\n"
                "XRAY_UUID=\n"
                "WS_PATH=\n",
                encoding="utf-8",
            )
            out1 = Path(tmp) / "dist1"
            cfg1 = render_mod.render_all(
                render_mod.parse_env_file(env_file),
                out1,
                with_cn_games=False,
                is_example=False,
                save_secrets_env=env_file,
            )

            self.assertEqual(len(cfg1["HY2_PASSWORD"]), 64)
            uuid.UUID(cfg1["XRAY_UUID"])
            self.assertTrue(cfg1["WS_PATH"].startswith("/edge-sync-"))
            self.assertEqual(cfg1["FALLBACK_TRANSPORT"], "ws")
            saved_txt = env_file.read_text(encoding="utf-8")
            self.assertIn("# comment preserved", saved_txt)
            self.assertIn(f"HY2_PASSWORD={cfg1['HY2_PASSWORD']}", saved_txt)

            # Re-render from updated .env must keep identical credentials
            out2 = Path(tmp) / "dist2"
            cfg2 = render_mod.render_all(
                render_mod.parse_env_file(env_file),
                out2,
                with_cn_games=True,
                is_example=False,
                save_secrets_env=env_file,
            )
            self.assertEqual(cfg1["HY2_PASSWORD"], cfg2["HY2_PASSWORD"])
            self.assertEqual(cfg1["XRAY_UUID"], cfg2["XRAY_UUID"])
            self.assertEqual(cfg1["WS_PATH"], cfg2["WS_PATH"])

            # Verify EXTRA_DIRECT_DOMAINS propagated into all desktop/mobile hosts
            for dns_rel in (
                "client/windows-clash-verge/dns_config.yaml",
                "client/macos-clash-verge/dns_config.yaml",
                "client/linux-clash-verge/dns_config.yaml",
                "client/android-flclash/flclash-android.yaml",
                "client/ios-clash-mi/clashmi-ios.yaml",
            ):
                doc = yaml.safe_load((out2 / dns_rel).read_text(encoding="utf-8"))
                self.assertEqual(doc["hosts"]["api.example.com"], "203.0.113.20", dns_rel)
                self.assertEqual(doc["hosts"]["dash.example.com"], "203.0.113.20", dns_rel)

            xray_doc = json.loads((out2 / "server/xray/config.json").read_text(encoding="utf-8"))
            self.assertEqual(xray_doc["inbounds"][0]["settings"]["clients"][0]["id"], cfg1["XRAY_UUID"])

    def test_validation_rejects_bad_inputs(self):
        base = render_mod.example_values()

        bad_v6 = dict(base, VPS_IP="2001:db8::1")
        with self.assertRaises(ValueError):
            render_mod.validate_and_fill(bad_v6, is_example=True)

        bad_hop = dict(base, HY2_HOP_START="25443", HY2_HOP_END="24444")
        with self.assertRaises(ValueError):
            render_mod.validate_and_fill(bad_hop, is_example=True)

        bad_port = dict(base, HY2_PORT="70000")
        with self.assertRaises(ValueError):
            render_mod.validate_and_fill(bad_port, is_example=True)

        missing_domain = dict(base, PROXY_DOMAIN="")
        with self.assertRaises(ValueError):
            render_mod.validate_and_fill(missing_domain, is_example=True)

        bad_transport = dict(base, FALLBACK_TRANSPORT="grpc")
        with self.assertRaises(ValueError):
            render_mod.validate_and_fill(bad_transport, is_example=True)

        bad_xhttp_mode = dict(base, FALLBACK_TRANSPORT="xhttp", XHTTP_MODE="invalid-mode")
        with self.assertRaises(ValueError):
            render_mod.validate_and_fill(bad_xhttp_mode, is_example=True)

        for bad_overrides in [
            {"PROXY_DOMAIN": "https://proxy.example.com"},
            {"PROXY_DOMAIN": "bad domain.example.com"},
            {"EXTRA_DIRECT_DOMAINS": "ok.example.com, https://bad.example.com"},
            {"XRAY_UUID": "not-a-valid-uuid"},
            {"WS_PATH": "/"},
            {"WS_PATH": "///"},
            {"WS_PATH": "/edge sync"},
            {"WS_PATH": "/edge/../admin"},
            {"HY2_PASSWORD": 'bad"quote'},
            {"HY2_PASSWORD": "bad\nline"},
        ]:
            with self.assertRaises(ValueError, msg=f"Should reject {bad_overrides}"):
                render_mod.validate_and_fill(dict(base, **bad_overrides), is_example=True)

    def test_bom_env_save_secrets_and_yaml_special_password_and_trailing_slash_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1. BOM-prefixed .env with HY2_PASSWORD on line 1 must be cleaned without duplicating keys
            env_file = Path(tmp) / ".env"
            env_file.write_bytes(
                b"\xef\xbb\xbfHY2_PASSWORD=\n"
                b"VPS_IP=203.0.113.20\n"
                b"PROXY_DOMAIN=edge.example.com\n"
                b"XRAY_UUID=\n"
                b"WS_PATH=\n"
            )
            render_mod.render_all(
                render_mod.parse_env_file(env_file),
                Path(tmp) / "out-bom",
                is_example=False,
                save_secrets_env=env_file,
            )
            saved_raw = env_file.read_bytes()
            self.assertFalse(saved_raw.startswith(b"\xef\xbb\xbf"))
            self.assertEqual(saved_raw.decode("utf-8").count("HY2_PASSWORD="), 1)

            # 2. Trailing slash in WS_PATH normalized cleanly; YAML-special passwords remain strings
            special_cfg = dict(
                render_mod.example_values("xhttp", "stream-one"),
                WS_PATH="/edge-sync-example/",
                HY2_PASSWORD="true: 12345",
            )
            out_sp = Path(tmp) / "out-special"
            render_mod.render_all(special_cfg, out_sp, is_example=True)
            caddy = (out_sp / "server/caddy/Caddyfile").read_text(encoding="utf-8")
            self.assertIn("path /edge-sync-example /edge-sync-example/*", caddy)
            self.assertNotIn("//*", caddy)

            hy2_srv = yaml.safe_load((out_sp / "server/hysteria2/server.yaml").read_text(encoding="utf-8"))
            self.assertEqual(hy2_srv["auth"]["password"], "true: 12345")
            self.assertIsInstance(hy2_srv["auth"]["password"], str)

            for rel in (
                "client/windows-clash-verge/profile.yaml",
                "client/macos-clash-verge/profile.yaml",
                "client/linux-clash-verge/profile.yaml",
                "client/android-flclash/flclash-android.yaml",
                "client/ios-clash-mi/clashmi-ios.yaml",
            ):
                doc = yaml.safe_load((out_sp / rel).read_text(encoding="utf-8"))
                self.assertEqual(doc["proxies"][0]["password"], "true: 12345", rel)
                self.assertIsInstance(doc["proxies"][0]["password"], str, rel)


if __name__ == "__main__":
    unittest.main()
