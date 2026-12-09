"""安装器在写入前应识别混包、共享路由和 Caddyfile 的现场变化。"""

import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tests.cli_fixture import invoke
from tests.test_install_server import find_bash

ROOT = Path(__file__).resolve().parents[1]


class TestInstallSafety(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".tmp-install-safety-", dir=ROOT)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def helper(self):
        path = ROOT / "scripts/install-caddy.py"
        self.assertTrue(path.is_file(), "缺少有条件写入 Caddyfile 的助手")
        spec = importlib.util.spec_from_file_location("install_caddy", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_create_fails_if_site_appears_and_only_receipts_candidate(self):
        h = self.helper()
        src, dest, receipt = (self.root / name for name in ("candidate", "Caddyfile", "receipt"))
        src.write_bytes(b"candidate\n")
        digest = hashlib.sha256(src.read_bytes()).hexdigest()
        dest.write_bytes(b"another site\n")
        with self.assertRaises(ValueError):
            h.publish(src, dest, "create", digest)
        self.assertEqual(dest.read_bytes(), b"another site\n")
        dest.unlink()
        h.publish(src, dest, "create", digest)
        self.assertEqual(dest.read_bytes(), src.read_bytes())
        dest.write_bytes(b"admin edit\n")
        with self.assertRaises(ValueError):
            h.register(dest, receipt, digest)
        self.assertFalse(receipt.exists())
        self.assertEqual(dest.read_bytes(), b"admin edit\n")

    def test_package_default_can_be_replaced_only_when_known(self):
        h = self.helper()
        src, dest = self.root / "candidate", self.root / "Caddyfile"
        src.write_bytes(b"candidate\n")
        dest.write_bytes(b"package default\n")
        original = hashlib.sha256(dest.read_bytes()).hexdigest()
        candidate = hashlib.sha256(src.read_bytes()).hexdigest()
        with self.assertRaises(ValueError):
            h.publish(src, dest, "create", candidate, package_default="0" * 64)
        h.publish(src, dest, "create", candidate, package_default=original)
        self.assertEqual(dest.read_bytes(), src.read_bytes())
        dest.write_bytes(b"manually changed\n")
        with self.assertRaises(ValueError):
            h.publish(src, dest, "replace-managed", candidate, old=original)

    def test_shared_route_requires_same_site_path_and_upstream(self):
        h = self.helper()
        def adapted(host, path, port, handler="reverse_proxy"):
            return {"apps": {"http": {"servers": {"srv0": {"routes": [{
                "match": [{"host": [host]}], "handle": [{"handler": "subroute", "routes": [{
                    "match": [{"path": [path], "header": {"Upgrade": ["websocket"]}}],
                    "handle": [{"handler": handler, "upstreams": [{"dial": f"127.0.0.1:{port}"}]}],
                }]}],
            }]}}}}}
        wanted = adapted("proxy.example.com", "/stream", 10081)
        same = json.loads(json.dumps(wanted))
        same["apps"]["http"]["servers"]["srv0"]["routes"].insert(0, {"handle": [{"handler": "static_response"}]})
        self.assertTrue(h.has_routes(wanted, same))
        for wrong in (adapted("site.example.com", "/stream", 10081),
                      adapted("proxy.example.com", "/other", 10081),
                      adapted("proxy.example.com", "/stream", 10082),
                      adapted("proxy.example.com", "/stream", 10081, "file_server")):
            self.assertFalse(h.has_routes(wanted, wrong))

    def test_managed_replacement_and_reuse_keep_the_correct_receipt(self):
        h = self.helper()
        src, live, receipt = (self.root / name for name in ("candidate", "Caddyfile", "receipt"))
        live.write_bytes(b"old deployment\n")
        src.write_bytes(b"candidate\n")
        old, digest = (hashlib.sha256(f.read_bytes()).hexdigest() for f in (live, src))
        with patch.object(h, "CADDYFILE", live), patch.object(h, "RECEIPT", receipt):
            code, _, _ = invoke(h, "publish", src, "replace-managed", digest, "--old", old)
            self.assertIsNone(code)
            self.assertEqual(live.read_bytes(), b"candidate\n")
            code, _, _ = invoke(h, "register", digest)
            self.assertIsNone(code)
            self.assertEqual(receipt.read_text("ascii").strip(), digest)
            before = live.stat().st_mtime_ns
            invoke(h, "publish", src, "reuse", digest)
            self.assertEqual(live.stat().st_mtime_ns, before)
            src.write_bytes(b"mixed package\n")
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                invoke(h, "publish", src, "replace-managed", digest, "--old", digest)
            self.assertEqual(live.read_bytes(), b"candidate\n")
            self.assertEqual(receipt.read_text("ascii").strip(), digest)

    def test_native_preflight_keeps_live_log_paths_out_of_validation(self):
        h = self.helper()
        src, scratch, live_log = (self.root / name for name in ("Caddyfile", "private", "site.log"))
        src.write_text("fixture", encoding="utf-8")
        scratch.mkdir()
        live_log.write_text("original log", encoding="utf-8")
        config = {"logging": {"logs": {"site": {"writer": {"output": "file", "filename": str(live_log)}}}},
                  "apps": {"http": {"servers": {}}}}
        adapted = subprocess.CompletedProcess([], 0, json.dumps(config).encode(), b"")
        validated = subprocess.CompletedProcess([], 0, b"", b"")
        with patch.object(h.subprocess, "run", side_effect=[adapted, validated]) as command:
            code, _, _ = invoke(h, "validate", "caddy-fixture", src, scratch)
        self.assertIsNone(code)
        adapt_call, validate_call = command.call_args_list
        self.assertIn(str(src), adapt_call.args[0])
        run = validate_call.kwargs
        staged = json.loads(run["input"])
        self.assertEqual(staged["apps"], config["apps"])
        log_target = Path(staged["logging"]["logs"]["site"]["writer"]["filename"])
        self.assertTrue(log_target.is_relative_to(scratch))
        self.assertEqual(Path(run["env"]["XDG_DATA_HOME"]).parent, scratch)
        self.assertEqual(live_log.read_text("utf-8"), "original log")

    @unittest.skipUnless(find_bash(), "需要 Bash")
    def test_config_from_different_build_fails_before_any_host_write(self):
        bundle = self.root / "dist"
        subprocess.run([sys.executable, "scripts/render-configs.py", "--example-check",
                        "--output-dir", str(bundle)], cwd=ROOT, capture_output=True, check=True)
        (bundle / "server/xray/config.json").write_text('{"inbounds":[]}\n', encoding="ascii")
        host = self.root / "host"
        host.mkdir()
        result = subprocess.run([find_bash(), "scripts/install-server.sh", "--dry-run",
                                 "--dist-dir", (bundle / "server").as_posix(), "--preflight-root", host.as_posix()],
                                cwd=ROOT, capture_output=True, encoding="utf-8")
        self.assertNotEqual(result.returncode, 0, "混用旧 Xray 配置仍通过了预检")
        self.assertIn("xray/config.json", result.stderr)
        self.assertEqual(list(host.iterdir()), [])
