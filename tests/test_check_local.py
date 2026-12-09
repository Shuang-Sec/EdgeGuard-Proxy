"""本地验收入口的退出状态由真实子进程验证，不调用外部服务。"""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "scripts/check-local.py"


class TestLocalChecks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".tmp-test-local-", dir=ROOT)
        self.addCleanup(tmp.cleanup)
        self.bin_dir = Path(tmp.name)
        self.env = dict(os.environ, PATH=str(self.bin_dir), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")

    def run_check(self, *args, runner=RUNNER):
        return subprocess.run(
            [sys.executable, str(runner), *args], cwd=runner.parent.parent, env=self.env,
            capture_output=True, encoding="utf-8", timeout=45,
        )

    def install_stub(self, tool, code):
        if os.name == "nt":
            path = self.bin_dir / (tool + ".cmd")
            path.write_text(f"@echo sample-validator\n@exit /b {code}\n", encoding="ascii")
        else:
            path = self.bin_dir / tool
            path.write_text(f"#!/bin/sh\necho sample-validator\nexit {code}\n", encoding="ascii")
            path.chmod(0o755)

    def test_missing_optional_tool_is_reported_and_strict_mode_rejects_it(self):
        result = self.run_check("--only", "shellcheck")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("[SKIP] shellcheck", result.stdout)
        self.assertNotIn("[PASS] shellcheck", result.stdout)
        strict = self.run_check("--only", "shellcheck", "--require-tools")
        self.assertEqual(strict.returncode, 1, strict.stderr)
        self.assertIn("[SKIP] shellcheck", strict.stdout)

    def test_installed_validator_error_is_not_a_skip_or_a_success(self):
        self.install_stub("hysteria", 17)
        result = self.run_check("--only", "hysteria")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("[FAIL] hysteria", result.stdout)
        self.assertIn("17", result.stdout)
        self.assertNotIn("[SKIP] hysteria", result.stdout)

    def test_mihomo_without_offline_data_never_attempts_to_fetch_it(self):
        self.install_stub("mihomo", 17)
        result = self.run_check("--only", "mihomo")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("[SKIP] mihomo", result.stdout)
        self.assertIn("--mihomo-data", result.stdout)
        self.assertNotIn("sample-validator", result.stdout + result.stderr)

    def test_incomplete_mrs_cache_is_reported_before_starting_mihomo(self):
        self.install_stub("mihomo", 17)
        for name in ("geosite.dat", "geoip.dat"):
            (self.bin_dir / name).write_bytes(b"sample")
        result = self.run_check("--only", "mihomo", "--mihomo-data", str(self.bin_dir))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[SKIP] mihomo", result.stdout)
        self.assertIn(".mrs", result.stdout)
        self.assertNotIn("sample-validator", result.stdout + result.stderr)

    def test_unittest_skips_are_visible_and_block_strict_mode(self):
        # 使用一个仅含跳过用例的示例检出，不会递归运行真实项目的测试。
        runner = self.bin_dir / "scripts/check-local.py"
        runner.parent.mkdir()
        runner.write_bytes(RUNNER.read_bytes())
        tests = self.bin_dir / "tests"
        tests.mkdir()
        (tests / "test_sample.py").write_text(
            "import unittest\nclass Example(unittest.TestCase):\n"
            "    @unittest.skip('example dependency unavailable')\n"
            "    def test_platform(self): self.fail('unexpected dispatch')\n", encoding="utf-8",
        )
        result = self.run_check("--only", "tests", "--require-tools", runner=runner)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[SKIP] tests", result.stdout)
        self.assertIn("example dependency unavailable", result.stdout)

    @unittest.skipUnless(shutil.which("git"), "此用例需要本地 Git")
    def test_history_audit_rejects_unavailable_local_objects(self):
        # 在临时空仓库中写入指向缺失对象的测试引用；不创建提交或配置远端。
        self.env["PATH"] = os.environ["PATH"]
        subprocess.run(["git", "init", "-q", self.bin_dir], check=True, env=self.env)
        ref = self.bin_dir / ".git/refs/heads/sample"
        ref.parent.mkdir(parents=True, exist_ok=True)
        ref.write_text("a" * 40 + "\n", encoding="ascii")
        scripts = self.bin_dir / "scripts"
        scripts.mkdir()
        runner = scripts / RUNNER.name
        for name in (RUNNER.name, "audit-sanitization.py"):
            shutil.copyfile(ROOT / "scripts" / name, scripts / name)
        result = self.run_check("--only", "audit", runner=runner)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("[FAIL] audit", result.stdout)
