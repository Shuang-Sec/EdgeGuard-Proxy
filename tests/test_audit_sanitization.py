import importlib.util
from contextlib import redirect_stdout
from io import StringIO
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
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
    def test_diff_marker_is_not_an_email_local_part(self):
        address = "maintainer" + "@private-domain.test"
        lines = "\n".join(["+" + "@unittest.skipUnless(flag)", "-" + "@decorator.method", "+" + address])
        findings = []
        audit_mod.scan_text("git-history", lines, findings, allow_git_hashes=True)
        self.assertEqual(len(findings), 1)
        self.assertIn(address, findings[0])

    def test_direct_history_audit_rejects_an_export_without_git(self):
        # 源码压缩包仍可扫描当前文件，但不能声称已验证完整历史。
        with tempfile.TemporaryDirectory(dir=ROOT, prefix=".tmp-audit-export-") as tmp:
            with patch.object(audit_mod, "ROOT", Path(tmp)), redirect_stdout(StringIO()):
                with patch.object(sys, "argv", ["audit", "--check-git-history"]):
                    self.assertNotEqual(audit_mod.main(), 0)
                with patch.object(sys, "argv", ["audit"]):
                    self.assertEqual(audit_mod.main(), 0)

    @unittest.skipUnless(shutil.which("git"), "需要 Git")
    def test_direct_history_audit_fails_if_git_cannot_read_a_ref(self):
        with tempfile.TemporaryDirectory(dir=ROOT, prefix=".tmp-audit-git-") as tmp:
            repo = Path(tmp)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            (repo / ".git/refs/heads/example").write_text("a" * 40 + "\n", encoding="ascii")
            with patch.object(audit_mod, "ROOT", repo), redirect_stdout(StringIO()):
                with patch.object(sys, "argv", ["audit", "--check-git-history"]):
                    self.assertNotEqual(audit_mod.main(), 0)

    @unittest.skipUnless(shutil.which("git"), "需要 Git")
    def test_history_audits_content_introduced_only_by_a_merge(self):
        with tempfile.TemporaryDirectory(dir=ROOT, prefix=".tmp-audit-merge-") as tmp:
            repo = Path(tmp)

            def git(*args):
                return subprocess.run(
                    ["git", "-C", tmp, "-c", "user.name=Fixture", "-c",
                     "user.email=fixture@users.noreply.github.com", "-c", "commit.gpgsign=false", *args],
                    check=True, capture_output=True,
                ).stdout

            git("init", "-q", "-b", "main", "--template=")
            git("commit", "--allow-empty", "-m", "初始化夹具")
            git("switch", "-c", "side")
            git("commit", "--allow-empty", "-m", "侧分支")
            git("switch", "main")
            git("commit", "--allow-empty", "-m", "主分支")
            git("merge", "--no-commit", "--no-ff", "side")
            # 敏感样例只出现在合并结果，随后提交将它替换成普通值。
            address = "fixture" + "@private-domain.test"
            (repo / "sample.txt").write_bytes((address + "\n").encode("ascii"))
            git("add", "sample.txt")
            git("commit", "-m", "提交合并结果")
            (repo / "sample.txt").write_bytes(b"ok\n")
            git("add", "sample.txt")
            git("commit", "-m", "清理夹具")
            # 新增和删除应各找到一处；只有删除命中表示漏扫合并结果。
            self.assertEqual(git("log", "-1", "--format=%P", "HEAD~1").count(b" "), 1)
            findings = []
            with patch.object(audit_mod, "ROOT", repo):
                audit_mod.audit_history(findings)
            self.assertEqual(sum(address in item for item in findings), 2)

    def test_only_release_lock_digest_column_allows_checksum(self):
        digest = "ab" * 32
        valid = f"caddy\tarm64\tv2.11.9\t{digest}\n"
        lock_label = "deploy/bare-metal.lock.tsv"
        findings: list[str] = []
        audit_mod.scan_text(lock_label, valid, findings)
        self.assertEqual(findings, [])
        audit_mod.scan_text(lock_label, f"token={digest}\n", findings)
        audit_mod.scan_text("sample.txt", valid, findings)
        self.assertEqual(sum("Potential 32+ hex secret" in item for item in findings), 2)
        history: list[str] = []
        audit_mod.scan_text(
            "git-history",
            f"diff --git a/{lock_label} b/{lock_label}\n+{valid}"
            f"diff --git a/sample.txt b/sample.txt\n+{valid}",
            history, allow_git_hashes=True,
        )
        self.assertEqual(len(history), 1)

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
