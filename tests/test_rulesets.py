import importlib.util
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
RULESETS_DIR = ROOT / "rulesets"


def load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


render_mod = load_module("render_configs_rs", "scripts/render-configs.py")


class TestStandaloneRulesets(unittest.TestCase):
    def test_all_rulesets_syntax_no_policy_suffix_no_duplicates(self):
        domain_files = ["ai-core.yaml", "ai-antifraud.yaml"]
        classical_files = ["ai-zero-leak-classical.yaml", "webrtc-stun-lock.yaml", "cn-games-direct.yaml"]
        forbidden_suffixes = (",AI", ",PROXY", ",DIRECT", ",REJECT")

        for fname in domain_files + classical_files:
            p = RULESETS_DIR / fname
            self.assertTrue(p.exists(), f"Missing ruleset: {fname}")
            raw = p.read_bytes()
            self.assertNotIn(b"\r\n", raw, f"CRLF in {fname}")
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), f"BOM in {fname}")

            doc = yaml.safe_load(p.read_text(encoding="utf-8"))
            self.assertIsInstance(doc, dict, fname)
            payload = doc.get("payload")
            self.assertIsInstance(payload, list, fname)
            self.assertGreater(len(payload), 0, fname)
            self.assertEqual(len(payload), len(set(payload)), f"Duplicate entries in {fname}")

            for entry in payload:
                self.assertIsInstance(entry, str, fname)
                for bad in forbidden_suffixes:
                    self.assertFalse(entry.endswith(bad), f"{fname} must not include policy suffix: {entry}")
                if fname in domain_files:
                    self.assertTrue(entry.startswith("+."), f"{fname} domain entry must start with `+.`: {entry}")
                else:
                    prefix = entry.split(",", 1)[0]
                    self.assertIn(prefix, ("DOMAIN-SUFFIX", "DOMAIN-KEYWORD", "DST-PORT", "PROCESS-NAME", "DOMAIN"), f"{fname}: {entry}")

    def test_ruleset_parity_across_combined_file_and_all_five_client_templates(self):
        core = [e[2:] for e in yaml.safe_load((RULESETS_DIR / "ai-core.yaml").read_text(encoding="utf-8"))["payload"]]
        antifraud = [e[2:] for e in yaml.safe_load((RULESETS_DIR / "ai-antifraud.yaml").read_text(encoding="utf-8"))["payload"]]
        combined = [
            e.split(",", 1)[1]
            for e in yaml.safe_load((RULESETS_DIR / "ai-zero-leak-classical.yaml").read_text(encoding="utf-8"))["payload"]
        ]
        self.assertEqual(core + antifraud, combined, "ai-zero-leak-classical.yaml drifted from ai-core + ai-antifraud")

        webrtc = yaml.safe_load((RULESETS_DIR / "webrtc-stun-lock.yaml").read_text(encoding="utf-8"))["payload"]
        cn_games = yaml.safe_load((RULESETS_DIR / "cn-games-direct.yaml").read_text(encoding="utf-8"))["payload"]

        # Verify cn-games-direct.yaml matches Windows addon 1-to-1
        addon_lines = [
            line[2:].rsplit(",", 1)[0]
            for line in (ROOT / "client/windows-clash-verge/rules-game-cn-addon.yaml").read_text(encoding="utf-8").splitlines()
            if line.strip().startswith("- ")
        ]
        self.assertEqual(cn_games, addon_lines, "cn-games-direct.yaml drifted from rules-game-cn-addon.yaml")

        # Verify all 5 rendered client profiles contain every AI/anti-fraud domain and every WebRTC rule
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "dist"
            render_mod.render_all(render_mod.example_values(), out, with_cn_games=True, is_example=True)
            clients = [
                "client/windows-clash-verge/profile.yaml",
                "client/macos-clash-verge/profile.yaml",
                "client/linux-clash-verge/profile.yaml",
                "client/android-flclash/flclash-android.yaml",
                "client/ios-clash-mi/clashmi-ios.yaml",
            ]
            for rel in clients:
                rules = set(yaml.safe_load((out / rel).read_text(encoding="utf-8"))["rules"])
                for dom in combined:
                    self.assertIn(f"DOMAIN-SUFFIX,{dom},AI", rules, f"{rel} missing AI/anti-fraud domain: {dom}")
                for wr in webrtc:
                    self.assertIn(f"{wr},PROXY", rules, f"{rel} missing WebRTC rule: {wr}")


if __name__ == "__main__":
    unittest.main()
