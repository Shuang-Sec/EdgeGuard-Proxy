"""渲染失败或遇到未由程序生成的内容时，保留原始输出。"""

import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("bundle_render", ROOT / "scripts/render-configs.py")
render = importlib.util.module_from_spec(spec)
spec.loader.exec_module(render)


class BundleIntegrity(unittest.TestCase):
    def setUp(self):
        base = tempfile.TemporaryDirectory(prefix=".tmp-bundle-integrity-", dir=ROOT)
        self.addCleanup(base.cleanup)
        self.out = Path(base.name) / "dist"

    def generate(self):
        render.render_all(render.example_values(with_backup_node=True), self.out, is_example=True)

    def test_full_install_manifest_matches_both_nodes(self):
        self.generate()
        for node in ("server", "server-backup"):
            folder = self.out / node
            path = folder / "bundle-files.sha256"
            self.assertTrue(path.is_file(), "缺少安装输入清单")
            records = dict(x.split("  ", 1)[::-1] for x in path.read_text().splitlines())
            files = {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                     for p in folder.rglob("*") if p.is_file() and p.name not in ("release-info.txt", path.name)}
            self.assertEqual(records, files)
            self.assertIn("ops/install-state.py", records)
            self.assertIn("ops/install-caddy.py", records)
            self.assertIn("bundle_sha256=" + hashlib.sha256(path.read_bytes()).hexdigest(),
                          (folder / "release-info.txt").read_text())

    def test_unowned_directory_and_local_additions_are_preserved(self):
        self.out.mkdir()
        note = self.out / "notes.txt"
        note.write_text("my work")
        with self.assertRaisesRegex(ValueError, "output|Output"):
            self.generate()
        self.assertEqual(note.read_text(), "my work")
        note.unlink()
        self.generate()
        note.write_text("keep")
        with self.assertRaisesRegex(ValueError, "output|Output"):
            self.generate()
        self.assertEqual(note.read_text(), "keep")

    def test_failed_render_keeps_working_bundle(self):
        self.generate()
        server = self.out / "server/caddy/Caddyfile"
        old = server.read_bytes()
        with patch.object(render, "build_singbox_config", side_effect=ValueError("invalid candidate")):
            with self.assertRaisesRegex(ValueError, "invalid candidate"):
                self.generate()
        self.assertEqual(server.read_bytes(), old)
        self.assertTrue((self.out / "client/sing-box/desktop-tun.json").is_file())
