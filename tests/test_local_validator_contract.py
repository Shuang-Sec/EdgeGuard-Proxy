"""验证本地工具只读入 staging 内的规则与示例，缺工具和校验错误必须可区分。"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from tests.cli_fixture import load_cli

local = load_cli("check-local")


class LocalValidatorContract(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=local.ROOT, prefix=".tmp-validator-input-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.case = self.root / "one-combination"
        self.offline = self.root / "offline"
        self.offline.mkdir()
        self.runner = local.Checks(self.root, self.offline)
        self.runner.matrix = {"fixture": self.case}

    def test_mihomo_receives_complete_local_copies_for_all_profiles(self):
        yaml = local.yaml_module()
        (self.offline / "GEOSITE.DAT").write_bytes(b"site")
        (self.offline / "geoip.dat").write_bytes(b"ip")
        rules = self.offline / "ruleset/sample.mrs"
        rules.parent.mkdir()
        rules.write_bytes(b"local-rule")
        config = {"geo-auto-update": True,
                  "rule-providers": {"fixture": {"type": "http", "path": "./ruleset/sample.mrs",
                                                "url": "https://example.com/rules.mrs", "interval": 3600}}}
        original = json.dumps(config)
        for name in local.MIHOMO_PROFILES:
            path = self.case / "client" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(original, encoding="utf-8")

        evaluated = []
        def core(*args, **options):
            if "-v" in args:
                return "Mihomo fixture"
            staged = Path(args[-1])
            tree = yaml.safe_load(staged.read_text("utf-8"))
            self.assertFalse(tree["geo-auto-update"])
            self.assertTrue(all(uri.startswith(staged.parent.as_uri()) for uri in tree["geox-url"].values()))
            for provider in tree["rule-providers"].values():
                rule = staged.parent / provider["path"]
                self.assertEqual(provider["type"], "file")
                self.assertTrue(rule.is_file())
                self.assertNotIn("url", provider)
                if rule.suffix == ".mrs":
                    self.assertEqual(rule.read_bytes(), rules.read_bytes())
            evaluated.append(tree)

        with patch.object(local, "tool", return_value="mihomo-fixture"), patch.object(self.runner, "run", side_effect=core):
            self.assertIn("fixture", self.runner.mihomo())
        self.assertEqual(len(evaluated), 6)
        self.assertIn("MATCH,DIRECT", evaluated[-1]["rules"])
        self.assertIn("ai-core", evaluated[-1]["rule-providers"])
        for name in local.MIHOMO_PROFILES:
            self.assertEqual((self.case / "client" / name).read_text("utf-8"), original)

    def test_server_and_client_validators_receive_only_the_expected_destinations(self):
        for name in ("server", "server-backup"):
            caddy = self.case / name / "caddy"
            caddy.mkdir(parents=True)
            for filename in ("Caddyfile", "edgeguard-site-snippet.caddy"):
                (caddy / filename).write_text("/var/log/caddy/access.log /var/www/edgeguard-masq\n", encoding="utf-8")
        invocations = {}
        def core(binary, *args, **opts):
            invocations.setdefault(binary, []).append(args)
            if "fmt" in args:
                return Path(args[1]).read_text("utf-8")
            if "validate" in args:
                self.assertEqual(Path(args[2]).read_text("utf-8"), "./access.log ./www\n")
                self.assertTrue(Path(opts["env"]["XDG_CONFIG_HOME"]).is_relative_to(self.root))
            return "fixture-1"
        with patch.object(local, "tool", side_effect=lambda name: name), patch.object(self.runner, "run", side_effect=core):
            self.assertIn("未启动容器", self.runner.compose())
            self.runner.xray()
            self.runner.caddy()
            self.runner.sing_box()
        self.assertEqual([args[-2:] for args in invocations["docker"][1:]], [("config", "-q")] * 2)
        self.assertEqual({Path(args[-3]).parent.parent.name for args in invocations["docker"][1:]}, {"server", "server-backup"})
        self.assertEqual({Path(args[-1]).parent.parent.name for args in invocations["xray"][1:]}, {"server", "server-backup"})
        self.assertEqual(sum(args[0] == "validate" for args in invocations["caddy"]), 4)
        self.assertEqual({Path(args[-1]).name for args in invocations["sing-box"][1:]}, {"desktop-tun.json", "mobile-tun.json"})
        self.assertIsNone((self.root / "compose.env").read_text("utf-8") or None)

    def test_compose_without_plugin_is_distinct_from_a_failed_validator(self):
        for message, error in (("docker: 'compose' is not a docker command", local.MissingTool),
                               ("docker: invalid application configuration", ValueError)):
            with self.subTest(message=message), patch.object(local, "tool", return_value="docker-fixture"), \
                    patch.object(self.runner, "run", side_effect=ValueError(message)), self.assertRaises(error):
                self.runner.compose()

    def test_subprocess_timeout_is_not_marked_as_a_skip_or_success(self):
        # 真实子进程：不存在的验证对象和超时不能被工具探测掩盖。
        result = self.runner.run(sys.executable, "-c", "print('fixture-stdout')", stdout_only=True)
        self.assertEqual(result.strip(), "fixture-stdout")
        with self.assertRaisesRegex(ValueError, "返回 7"):
            self.runner.run(sys.executable, "-c", "raise SystemExit(7)")
        with self.assertRaises(subprocess.TimeoutExpired):
            self.runner.run(sys.executable, "-c", "import time;time.sleep(2)", timeout=0.1)
