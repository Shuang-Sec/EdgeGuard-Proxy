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
    def test_example_render_standard_and_cn_games(self):
        with tempfile.TemporaryDirectory() as tmp:
            std_dir = Path(tmp) / "std"
            game_dir = Path(tmp) / "games"

            render_mod.render_all(render_mod.example_values(), std_dir, with_cn_games=False, is_example=True)
            render_mod.render_all(render_mod.example_values(), game_dir, with_cn_games=True, is_example=True)

            # Expected files exist and have LF-only endings
            expected = [
                "server/caddy/Caddyfile",
                "server/caddy/edgeguard-site-snippet.caddy",
                "server/hysteria2/server.yaml",
                "server/xray/config.json",
                "server/firewall/hysteria2-firewall",
                "server/firewall/hysteria2-firewall-remove",
                "server/cert-sync/sync-caddy-hysteria2-cert.sh",
                "client/windows-clash-verge/profile.yaml",
                "client/windows-clash-verge/dns_config.yaml",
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

            # Verify generated secrets have strong format and were written back to .env
            self.assertEqual(len(cfg1["HY2_PASSWORD"]), 64)
            uuid.UUID(cfg1["XRAY_UUID"])
            self.assertTrue(cfg1["WS_PATH"].startswith("/edge-sync-"))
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

            # Verify EXTRA_DIRECT_DOMAINS propagated into hosts and rules
            dns_doc = yaml.safe_load((out2 / "client/windows-clash-verge/dns_config.yaml").read_text(encoding="utf-8"))
            self.assertEqual(dns_doc["hosts"]["api.example.com"], "203.0.113.20")
            self.assertEqual(dns_doc["hosts"]["dash.example.com"], "203.0.113.20")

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


if __name__ == "__main__":
    unittest.main()
