"""核对裸机安装器对锁文件、预检和现有 Caddy 配置的行为。"""

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def find_bash() -> str | None:
    if os.name == "nt":
        git = shutil.which("git")
        if git:
            git_bash = Path(git).parents[1] / "bin" / "bash.exe"
            if git_bash.is_file():
                return str(git_bash)
    return shutil.which("bash")


class TestServerReleaseBundle(unittest.TestCase):
    def test_repeatable_release_metadata_for_primary_and_backup(self) -> None:
        with tempfile.TemporaryDirectory(prefix=".tmp-check-installer-", dir=ROOT) as tmp:
            dist = Path(tmp)
            for name in ("first", "second"):
                subprocess.run(
                    [sys.executable, "scripts/render-configs.py", "--example-multi-node",
                     "--output-dir", str(dist / name)],
                    cwd=ROOT, check=True, capture_output=True, text=True,
                )
            for node in ("server", "server-backup"):
                first = dist / "first" / node
                second = dist / "second" / node
                lock = (first / "release-lock.tsv").read_bytes()
                self.assertEqual(lock, (second / "release-lock.tsv").read_bytes())
                info = (first / "release-info.txt").read_text(encoding="utf-8")
                self.assertEqual(info, (second / "release-info.txt").read_text(encoding="utf-8"))
                self.assertIn(f"lock_sha256={hashlib.sha256(lock).hexdigest()}\n", info)
                self.assertRegex(info, r"(?m)^source_commit=(?:[a-f0-9]{40}|unavailable)$")
                self.assertNotIn("example.com", info)
                self.assertNotIn("203.0.113.", info)


@unittest.skipUnless(find_bash(), "裸机安装预检需要 Bash")
class TestInstallServer(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix=".tmp-check-installer-", dir=ROOT)
        self.addCleanup(tmp.cleanup)
        self.dist = Path(tmp.name) / "dist"
        self.host = Path(tmp.name) / "fixture"
        self.host.mkdir()
        self.caddy = self.host / "etc/caddy/Caddyfile"
        self.receipt = self.host / "var/lib/edgeguard-proxy/caddy-managed.sha256"
        subprocess.run(
            [sys.executable, "scripts/render-configs.py", "--example-check",
             "--output-dir", str(self.dist)],
            cwd=ROOT, check=True, capture_output=True, text=True,
        )

    def preflight(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [find_bash(), "scripts/install-server.sh", "--dry-run", "--dist-dir",
             (self.dist / "server").as_posix(), "--preflight-root", self.host.as_posix(),
             *args],
            cwd=ROOT, capture_output=True, encoding="utf-8", timeout=20,
        )

    def put_site(self, content: bytes) -> None:
        self.caddy.parent.mkdir(parents=True, exist_ok=True)
        self.caddy.write_bytes(content)

    def test_clean_preflight_lists_locked_artifacts_without_touching_host(self) -> None:
        for arch, expected in (("amd64", "Xray-linux-64.zip"),
                               ("arm64", "Xray-linux-arm64-v8a.zip")):
            with self.subTest(arch=arch):
                result = self.preflight("--arch", arch)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(expected, result.stdout)
                self.assertRegex(result.stdout, r"(?m)^.*caddy=.*v\d+\.\d+\.\d+")
                self.assertIn("Caddyfile action: create", result.stdout)
                self.assertEqual(list(self.host.iterdir()), [])

    def test_unmanaged_site_is_refused_or_explicitly_preserved(self) -> None:
        site = b":80 {\n    respond \"existing site\"\n}\n"
        self.put_site(site)
        refused = self.preflight()
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("unmanaged Caddyfile", refused.stderr)
        preserved = self.preflight("--use-existing-caddy")
        self.assertEqual(preserved.returncode, 0, preserved.stderr)
        self.assertIn("Caddyfile action: preserve", preserved.stdout)
        self.assertEqual(self.caddy.read_bytes(), site)
        self.assertFalse(self.receipt.exists())

    def test_identical_or_previously_managed_site_and_drift(self) -> None:
        selected = (self.dist / "server/caddy/Caddyfile").read_bytes()
        self.put_site(selected)
        same = self.preflight()
        self.assertEqual(same.returncode, 0, same.stderr)
        self.assertIn("Caddyfile action: reuse", same.stdout)
        self.assertFalse(self.receipt.exists())

        previous = selected + b"\n# Prior generated configuration\n"
        self.put_site(previous)
        self.receipt.parent.mkdir(parents=True)
        self.receipt.write_bytes((hashlib.sha256(previous).hexdigest() + "\n").encode("ascii"))
        replaced = self.preflight()
        self.assertEqual(replaced.returncode, 0, replaced.stderr)
        self.assertIn("Caddyfile action: replace-managed", replaced.stdout)
        self.assertEqual(self.caddy.read_bytes(), previous)

        self.put_site(previous + b"# New manual edit\n")
        refused = self.preflight()
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("unmanaged Caddyfile", refused.stderr)

    def test_lock_edit_is_detected_before_host_mutation(self) -> None:
        lock = self.dist / "server/release-lock.tsv"
        with lock.open("ab") as f:
            f.write(b"# Untracked change\n")
        result = self.preflight()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("lock digest", result.stderr)
        self.assertEqual(list(self.host.iterdir()), [])

    def test_preflight_options_are_rejected_on_real_install(self) -> None:
        result = subprocess.run(
            [find_bash(), "scripts/install-server.sh", "--preflight-root", self.host.as_posix()],
            cwd=ROOT, capture_output=True, encoding="utf-8", timeout=20,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("require --dry-run", result.stderr)
