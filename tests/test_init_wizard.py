import importlib.util
import json
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


wiz_mod = load_module("init_wizard", "scripts/init-wizard.py")


class TestInitWizard(unittest.TestCase):
    def test_validators_accept_and_reject_edge_cases(self):
        self.assertEqual(wiz_mod.validate_ipv4("203.0.113.10"), "203.0.113.10")
        for bad_ip in ("", "2001:db8::1", "999.1.1.1", "proxy.example.com"):
            with self.assertRaises(ValueError):
                wiz_mod.validate_ipv4(bad_ip)

        self.assertEqual(wiz_mod.validate_domain("Proxy.Example.COM"), "proxy.example.com")
        for bad_dom in ("", "https://proxy.example.com", "proxy.example.com/path", "localhost", "203.0.113.10", "-bad.example.com"):
            with self.assertRaises(ValueError):
                wiz_mod.validate_domain(bad_dom)

        self.assertEqual(wiz_mod.validate_extra_domains("a.example.com, b.example.com"), "a.example.com,b.example.com")
        self.assertEqual(wiz_mod.validate_extra_domains(""), "")

    def test_brutal_recommendations_stay_within_anti_blackhole_limits(self):
        # High-speed 1000/100 residential broadband + 1000M VPS -> capped at anti-blackhole ceiling
        gig = wiz_mod.compute_brutal_recommendations(1000, 100, 1000)
        self.assertEqual(gig["SERVER_DOWN_MBPS"], 500)
        self.assertLessEqual(gig["PC_DOWN_MBPS"], 180)
        self.assertLessEqual(gig["PC_UP_MBPS"], 60)
        self.assertLessEqual(gig["MOBILE_DOWN_MBPS"], 120)
        self.assertLessEqual(gig["MOBILE_UP_MBPS"], 40)

        # Typical 300/50 broadband + 500M VPS
        mid = wiz_mod.compute_brutal_recommendations(300, 50, 500)
        self.assertEqual(mid["PC_DOWN_MBPS"], 150)
        self.assertEqual(mid["PC_UP_MBPS"], 40)
        self.assertEqual(mid["MOBILE_DOWN_MBPS"], 120)

        # Constrained VPS bandwidth (50M) must clamp client down <= server cap
        small_vps = wiz_mod.compute_brutal_recommendations(1000, 100, 50)
        self.assertEqual(small_vps["SERVER_DOWN_MBPS"], 50)
        self.assertLessEqual(small_vps["PC_DOWN_MBPS"], 50)
        self.assertLessEqual(small_vps["MOBILE_DOWN_MBPS"], 50)

        # Low-bandwidth residential line (10/5 Mbps) must NEVER recommend caps exceeding actual ISP speed
        low_isp = wiz_mod.compute_brutal_recommendations(10, 5, 20)
        self.assertLessEqual(low_isp["PC_DOWN_MBPS"], 10)
        self.assertLessEqual(low_isp["PC_UP_MBPS"], 5)
        self.assertLessEqual(low_isp["MOBILE_DOWN_MBPS"], low_isp["PC_DOWN_MBPS"])
        self.assertLessEqual(low_isp["MOBILE_UP_MBPS"], low_isp["PC_UP_MBPS"])

        with self.assertRaises(ValueError):
            wiz_mod.compute_brutal_recommendations(0, 50, 500)

    def test_interactive_wizard_xhttp_end_to_end_and_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            out_dir = Path(tmp) / "dist"

            answers = iter(
                [
                    "203.0.113.55",          # VPS_IP
                    "edge.example.com",      # PROXY_DOMAIN
                    "panel.example.com",     # EXTRA_DIRECT_DOMAINS
                    "xhttp",                 # FALLBACK_TRANSPORT
                    "stream-one",            # XHTTP_MODE
                    "300",                   # ISP down
                    "50",                    # ISP up
                    "500",                   # VPS bw
                    "y",                     # Accept recommended Brutal caps
                    "",                      # HY2_PORT default
                    "",                      # HY2_HOP_START default
                    "",                      # HY2_HOP_END default
                    "",                      # HY2_HOP_INTERVAL default
                    "",                      # XRAY_LOCAL_PORT default
                    "y",                     # Auto-generate secrets
                    "y",                     # Render dist/ now
                    "n",                     # No CN games addon
                ]
            )
            logs: list[str] = []
            cfg = wiz_mod.run_wizard(
                env_path=env_path,
                output_dir=out_dir,
                input_fn=lambda _: next(answers),
                print_fn=logs.append,
                skip_render=False,
            )

            self.assertTrue(env_path.exists())
            raw = env_path.read_bytes()
            self.assertNotIn(b"\r\n", raw)
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))

            self.assertEqual(cfg["FALLBACK_TRANSPORT"], "xhttp")
            self.assertEqual(cfg["XHTTP_MODE"], "stream-one")
            self.assertEqual(len(cfg["HY2_PASSWORD"]), 64)
            uuid.UUID(cfg["XRAY_UUID"])
            self.assertTrue(cfg["WS_PATH"].startswith("/edge-sync-"))

            # Rendered artifacts must match xhttp config
            xray_doc = json.loads((out_dir / "server/xray/config.json").read_text(encoding="utf-8"))
            self.assertEqual(xray_doc["inbounds"][0]["streamSettings"]["network"], "xhttp")
            self.assertTrue((out_dir / "client/android-flclash/flclash-android.yaml").exists())
            self.assertTrue((out_dir / "client/macos-clash-verge/profile.yaml").exists())
            self.assertTrue((out_dir / "client/linux-clash-verge/profile.yaml").exists())

            # Re-running wizard and declining overwrite leaves .env untouched
            decline = iter(["n"])
            res = wiz_mod.run_wizard(
                env_path=env_path,
                output_dir=out_dir,
                input_fn=lambda _: next(decline),
                print_fn=lambda _: None,
                skip_render=True,
            )
            self.assertEqual(res, {})

    def test_high_hop_start_default_clamped_and_manual_secrets_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            out_dir = Path(tmp) / "dist"
            answers = iter(
                [
                    "203.0.113.55",
                    "edge.example.com",
                    "",
                    "ws",
                    "100",
                    "20",
                    "200",
                    "y",
                    "24443",
                    "65500",  # HY2_HOP_START near upper bound
                    "",       # Accept default HY2_HOP_END -> must clamp to 65535 without error
                    "30",
                    "28443",
                    "n",      # Decline auto-generating secrets -> must stay blank & skip auto-render
                ]
            )
            logs: list[str] = []
            cfg = wiz_mod.run_wizard(
                env_path=env_path,
                output_dir=out_dir,
                input_fn=lambda _: next(answers),
                print_fn=logs.append,
                skip_render=False,
            )
            self.assertEqual([line for line in logs if "[!]" in line], [])
            self.assertEqual(cfg["HY2_HOP_START"], "65500")
            self.assertEqual(cfg["HY2_HOP_END"], "65535")
            self.assertEqual(cfg["HY2_PASSWORD"], "")
            self.assertFalse(out_dir.exists())


if __name__ == "__main__":
    unittest.main()
