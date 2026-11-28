import importlib.util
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


audit_mod = load_module("audit_sanitization", "scripts/audit-sanitization.py")


class TestAuditSanitization(unittest.TestCase):
    def test_allows_rfc5737_public_dns_fakeip_and_browser_ua(self):
        clean_sample = (
            "VPS_IP=203.0.113.10\n"
            "ALT_IP=198.51.100.25\n"
            "FAKE_IP=198.18.0.5\n"
            "DNS=1.1.1.1 8.8.8.8 223.5.5.5 1.12.12.12\n"
            "UA=Chrome/131.0.0.0 Safari/537.36\n"
            "EXAMPLE_UUID=11111111-2222-3333-4444-555555555555\n"
            "AUTHOR=101318636+Shuang-Sec@users.noreply.github.com\n"
            "SAMPLE_MAIL=admin@example.com\n"
        )
        findings: list[str] = []
        audit_mod.scan_text("clean.txt", clean_sample, findings)
        self.assertEqual(findings, [])

    def test_catches_non_rfc_public_ipv4(self):
        # Construct dynamically so this test file itself stays 100% clean
        bad_ip = ".".join(["198", "51", "101", "42"])
        findings: list[str] = []
        audit_mod.scan_text("bad.txt", f"server: {bad_ip}\n", findings)
        self.assertTrue(any("Disallowed non-RFC5737 public IPv4" in f for f in findings))

    def test_catches_real_uuid_and_hex_secret(self):
        real_uuid = str(uuid.uuid4())
        hex_secret = "ab" * 20
        findings: list[str] = []
        audit_mod.scan_text("secret.txt", f"uuid: {real_uuid}\npass: {hex_secret}\n", findings)
        self.assertTrue(any("Potential real UUID" in f for f in findings))
        self.assertTrue(any("Potential 32+ hex secret" in f for f in findings))

    def test_catches_personal_email_user_path_and_private_key(self):
        bad_email = "alice" + "@" + "personal-domain.test"
        bad_win_path = "C:\\" + "Users\\alice\\config.yaml"
        bad_pem = "-----BEGIN " + "PRIVATE KEY-----"
        findings: list[str] = []
        audit_mod.scan_text("leak.txt", f"{bad_email}\n{bad_win_path}\n{bad_pem}\n", findings)
        self.assertTrue(any("Non-placeholder email" in f for f in findings))
        self.assertTrue(any("Local user home path" in f for f in findings))
        self.assertTrue(any("Sensitive token/key pattern" in f for f in findings))


if __name__ == "__main__":
    unittest.main()
