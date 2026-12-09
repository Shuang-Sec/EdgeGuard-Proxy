"""用独立的假主机验证部署回退：不读取本机配置，不调用系统管理命令。"""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/install-state.py"
BASE = "var/lib/edgeguard-proxy"
FIREWALL = "hysteria2-firewall.service"
REMOVE = "usr/local/sbin/hysteria2-firewall-remove"
CERT = "etc/hysteria2/certs/node.example.org"
SYSCTL = {
    "net.core.rmem_max": "212992", "net.core.wmem_max": "212992",
    "net.core.rmem_default": "212992", "net.core.wmem_default": "212992",
    "net.core.netdev_max_backlog": "1000", "net.core.default_qdisc": "fq_codel",
    "net.ipv4.tcp_congestion_control": "cubic",
}
TEMPLATE = ROOT / "server/firewall/hysteria2-firewall-remove.sh.tmpl"
FIREWALL_TEXT = TEMPLATE.read_bytes().replace(b"__HY2_PORT__", b"31234").replace(
    b"__HY2_HOP_START__", b"31240").replace(b"__HY2_HOP_END__", b"31249")
RULES = {("filter", "edgeguard-hy2-main", "31234", ""),
         ("filter", "edgeguard-hy2-hop", "31240:31249", ""),
         ("nat", "edgeguard-hy2-hop-nat", "31240:31249", "31234")}
UNRELATED = ("filter", "another-project", "31234", "")


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class LocalSystem:
    """命令替身按临时树中的 unit 文件响应；记录服务操作时看到的防火墙版本。"""

    def __init__(self, host):
        self.host = host
        self.values = dict(SYSCTL)
        self.active, self.enabled = {}, {}
        self.vendor = set()
        self.calls = []
        self.firewall_events = []
        self.failed, self.rules = set(), set()
        self.iptables_available = True

    def __call__(self, argv):
        binary, *args = argv
        command = Path(binary).name
        self.calls.append((command, *args))
        code, out = 0, ""
        if command == "systemctl":
            action = args[0]
            unit = args[-1]
            exists = unit in self.vendor or (self.host / "etc/systemd/system" / unit).is_file()
            if action == "show":
                default = "static" if unit.startswith("sync-") and unit.endswith(".service") else "disabled"
                out = ("LoadState=" + ("loaded" if exists else "not-found") +
                       "\nActiveState=" + ("failed" if unit in self.failed else
                                          "active" if exists and self.active.get(unit) else "inactive") +
                       "\nUnitFileState=" + (self.enabled.get(unit, default) if exists else "") + "\n")
            elif action == "daemon-reload":
                pass
            elif action == "reset-failed":
                self.failed.discard(unit)
            elif action in ("start", "stop"):
                self.active[unit] = action == "start"
                if unit == FIREWALL:
                    self.firewall_events.append((action, (self.host / REMOVE).read_bytes(), set(self.rules)))
            elif action in ("enable", "disable", "mask", "unmask"):
                states = {"enable": "enabled", "disable": "disabled", "mask": "masked", "unmask": "disabled"}
                value = states[action]
                self.enabled[unit] = value + ("-runtime" if "--runtime" in args and action in ("enable", "mask") else "")
            else:
                self.fail_unexpected(argv)
        elif command == "sysctl":
            if args[0] == "-n":
                out = self.values[args[-1]] + "\n"
            else:
                assert "-w" in args
                key, val = args[-1].split("=", 1)
                self.values[key] = val
        elif command == "hysteria2-firewall-remove":
            self.rules.difference_update(RULES)
        elif command == "iptables":
            if not self.iptables_available:
                raise FileNotFoundError("iptables 尚未安装")
            table = args[args.index("-t") + 1] if "-t" in args else "filter"
            key = (table, args[args.index("--comment") + 1], args[args.index("--dport") + 1],
                   args[args.index("--to-ports") + 1] if "--to-ports" in args else "")
            self.assert_rule(key)
            if "-C" in args:
                code = 0 if key in self.rules else 1
            elif "-D" in args:
                self.rules.remove(key)
            elif "-I" in args:
                self.rules.add(key)
            else:
                self.fail_unexpected(argv)
        else:
            self.fail_unexpected(argv)
        return subprocess.CompletedProcess(argv, code, out, "")

    def fail_unexpected(self, argv):
        raise AssertionError(f"未预期的模拟命令：{argv!r}")

    def assert_rule(self, key):
        assert key in RULES, f"操作了项目候选之外的规则：{key!r}"


class TestInstallState(unittest.TestCase):
    def setUp(self):
        self.assertTrue(SCRIPT.is_file(), "缺少固定清单的快照/恢复实现")
        spec = importlib.util.spec_from_file_location("edgeguard_install_state", SCRIPT)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        temp = tempfile.TemporaryDirectory(prefix=".tmp-install-state-", dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.host = Path(temp.name) / "host"
        self.host.mkdir()
        self.bundle = Path(temp.name) / "bundle"
        put(self.bundle / "cert-sync/sync-caddy-hysteria2-cert.sh", b'#!/bin/sh\nDOMAIN="node.example.org"\n')
        put(self.bundle / "firewall/hysteria2-firewall-remove", FIREWALL_TEXT)
        for name in ("99-hysteria2-udp.conf", "99-tcp-bbr.conf"):
            put(self.bundle / "sysctl" / name, (ROOT / "server/sysctl" / name).read_bytes())
        self.sys = LocalSystem(self.host)
        self.store = self.mod.InstallState(self.host, self.sys)

    def take(self, **kw):
        return self.store.snapshot(self.bundle, **kw)

    def directory(self, ident):
        return self.host / BASE / "backups" / ident

    def test_round_trip_restores_metadata_and_only_listed_paths(self):
        binary = put(self.host / "usr/local/bin/xray", b"previous\0binary")
        binary.chmod(0o750)
        original = binary.stat()
        site = put(self.host / "var/www/edgeguard-masq/index.html", b"old web")
        key = put(self.host / (CERT + ".key"), b"synthetic old key")
        config = put(self.host / "etc/hysteria2/server.yaml", b"synthetic credential")
        old_info = put(self.host / BASE / "release-info.txt", b"old revision")
        ident = self.take()
        self.assertRegex(ident, r"^[0-9]{8}T[0-9]{6}Z-[a-f0-9]{12}$")
        private = self.directory(ident)
        if os.name == "posix":
            for p in (private.parent, private, *private.iterdir()):
                self.assertEqual(p.stat().st_mode & 0o077, 0)
        for p in (binary, key, config, old_info, site):
            p.write_bytes(b"candidate")
        binary.chmod(0o644)
        candidate_paths = [CERT + ".crt", CERT + ".crt.tmp", CERT + ".key.tmp", "usr/local/share/xray/geosite.dat"]
        for rel in candidate_paths:
            put(self.host / rel, b"candidate")
        for rel in ("var/log/caddy/access.log", "etc/hysteria2/certs/other.example.org.key",
                    "usr/local/share/xray/unrelated.dat", "var/www/edgeguard-masq/customer.txt"):
            put(self.host / rel, b"unrelated")
        self.sys.values["net.ipv4.tcp_congestion_control"] = "bbr"
        self.sys.calls.clear()
        self.store.restore(ident, files_only=True)
        self.assertEqual([p.read_bytes() for p in (binary, key, config, old_info, site)],
                         [b"previous\0binary", b"synthetic old key", b"synthetic credential", b"old revision", b"old web"])
        self.assertEqual(stat.S_IMODE(binary.stat().st_mode), stat.S_IMODE(original.st_mode))
        self.assertEqual((binary.stat().st_uid, binary.stat().st_gid), (original.st_uid, original.st_gid))
        self.assertTrue(all(not (self.host / rel).exists() for rel in candidate_paths))
        self.assertEqual((self.host / "usr/local/share/xray/unrelated.dat").read_bytes(), b"unrelated")
        self.assertEqual((self.host / "var/log/caddy/access.log").read_bytes(), b"unrelated")
        self.assertEqual((self.host / "etc/hysteria2/certs/other.example.org.key").read_bytes(), b"unrelated")
        self.assertEqual(self.sys.values, SYSCTL)
        self.assertEqual([c[0] for c in self.sys.calls if c[0] != "sysctl"], [])
        self.assertEqual(len([c for c in self.sys.calls if "-w" in c]), 1)

    def test_shared_caddy_and_unselected_monitor_are_outside_the_snapshot(self):
        # 目录放在文件的位置：如果助手尝试访问共享站点，会因路径类型错误而拒绝。
        (self.host / "etc/caddy/Caddyfile").mkdir(parents=True)
        receipt = put(self.host / BASE / "caddy-managed.sha256", b"old")
        monitor = put(self.host / "etc/edgeguard-monitor/alert.env", b"synthetic old")
        self.sys.vendor.add("caddy.service")
        self.sys.active["caddy.service"] = True
        ident = self.take(shared_caddy=True)
        receipt.write_bytes(b"third party change")
        monitor.write_bytes(b"new monitor")
        self.store.restore(ident)
        self.assertEqual(receipt.read_bytes(), b"third party change")
        self.assertEqual(monitor.read_bytes(), b"new monitor")
        self.assertTrue(self.sys.active["caddy.service"])
        self.assertFalse(any(c[-1] in ("caddy.service", "edgeguard-monitor.timer") for c in self.sys.calls))

    def test_optional_monitor_restores_credentials_and_unit_activity(self):
        path = put(self.host / "etc/edgeguard-monitor/alert.env", b"synthetic-previous")
        unit = "edgeguard-monitor.timer"
        put(self.host / "etc/systemd/system" / unit, b"old")
        self.sys.active[unit], self.sys.enabled[unit] = False, "disabled"
        ident = self.take(with_monitoring=True)
        self.sys.active[unit], self.sys.enabled[unit] = True, "enabled"
        path.write_bytes(b"synthetic-new")
        self.store.restore(ident)
        self.assertEqual(path.read_bytes(), b"synthetic-previous")
        self.assertFalse(self.sys.active[unit])
        self.assertEqual(self.sys.enabled[unit], "disabled")

    def test_candidate_firewall_is_cleaned_before_old_oneshot_is_started(self):
        unit = put(self.host / "etc/systemd/system" / FIREWALL, b"old unit")
        remove = put(self.host / REMOVE, b"old cleanup")
        self.sys.active[FIREWALL], self.sys.enabled[FIREWALL] = True, "enabled-runtime"
        ident = self.take()
        self.sys.active[FIREWALL], self.sys.enabled[FIREWALL] = False, "enabled"
        unit.write_bytes(b"new unit")
        remove.write_bytes(FIREWALL_TEXT)
        self.sys.rules = RULES | {UNRELATED}
        self.store.restore(ident)
        self.assertEqual(self.sys.firewall_events, [("start", b"old cleanup", {UNRELATED})])
        self.assertTrue(self.sys.active[FIREWALL])
        self.assertEqual(self.sys.enabled[FIREWALL], "enabled-runtime")

    def test_new_units_are_stopped_disabled_and_absent_after_restore(self):
        ident = self.take()
        u = "hysteria2.service"
        local = put(self.host / "etc/systemd/system" / u, b"new unit")
        self.sys.vendor.add("caddy.service")  # 新装 deb 可留，但它的服务必须停用。
        for n in (u, "caddy.service"):
            self.sys.active[n], self.sys.enabled[n] = True, "enabled"
        self.store.restore(ident)
        self.assertFalse(local.exists())
        for n in (u, "caddy.service"):
            self.assertFalse(self.sys.active[n])
            self.assertEqual(self.sys.enabled[n], "disabled")

    def test_failed_candidate_is_forgotten_when_its_unit_is_removed(self):
        ident = self.take()
        u = "xray-fallback.service"
        unit = put(self.host / "etc/systemd/system" / u, b"broken candidate")
        self.sys.failed.add(u)
        self.sys.enabled[u] = "enabled"
        self.store.restore(ident)
        self.assertNotIn(u, self.sys.failed)
        self.assertFalse(unit.exists())

    def test_lost_cleanup_helper_cannot_leave_rules_or_remove_preexisting_matches(self):
        # 同一组端口里已有一条本项目的规则，且无活动 oneshot；回退应保留它。
        former = ("filter", "edgeguard-hy2-main", "31234", "")
        self.sys.rules = {former, UNRELATED}
        ident = self.take()
        self.sys.rules.update(RULES)
        put(self.host / REMOVE, b"changed after the candidate was applied")
        self.store.restore(ident)
        self.assertEqual(self.sys.rules, {former, UNRELATED})

    def test_base_package_may_be_missing_before_first_install(self):
        self.sys.iptables_available = False
        ident = self.take()
        self.sys.iptables_available = True
        self.sys.rules = RULES | {UNRELATED}
        put(self.host / REMOVE, b"interrupted install")
        self.store.restore(ident)
        self.assertEqual(self.sys.rules, {UNRELATED})

    def test_archive_carries_its_own_python_restorer_and_rejects_damage(self):
        ident = self.take()
        script = self.directory(ident) / "restore.py"
        self.assertTrue(script.is_file(), "快照必须携带其匹配版本的恢复助手")
        self.assertEqual(script.read_bytes(), SCRIPT.read_bytes())
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(script.stat().st_mode), 0o600)
        for rel in ("cert-sync/sync-caddy-hysteria2-cert.sh", "firewall/hysteria2-firewall-remove",
                    "sysctl/99-hysteria2-udp.conf", "sysctl/99-tcp-bbr.conf"):
            (self.bundle / rel).unlink()
        spec = importlib.util.spec_from_file_location("frozen_install_state", script)
        frozen = importlib.util.module_from_spec(spec)
        with patch.object(sys, "dont_write_bytecode", True):
            spec.loader.exec_module(frozen)
        installed = put(self.host / "usr/local/bin/hysteria", b"candidate")
        frozen.InstallState(self.host, self.sys).restore(ident, files_only=True)
        self.assertFalse(installed.exists(), "快照自带的助手应能在上传包已删除时独立恢复")
        script.write_bytes(b"# damaged backup helper")
        self.sys.calls.clear()
        with self.assertRaises(self.mod.StateError):
            self.store.restore(ident)
        self.assertEqual(self.sys.calls, [])

    def test_concurrent_caddy_change_can_be_kept_in_both_restore_modes(self):
        site = put(self.host / "etc/caddy/Caddyfile", b"before")
        receipt = put(self.host / BASE / "caddy-managed.sha256", b"previous receipt")
        self.sys.vendor.add("caddy.service")
        ident = self.take()
        for files_only in (True, False):
            with self.subTest(files_only=files_only):
                site.write_bytes(b"operator edit")
                receipt.write_bytes(b"candidate receipt")
                self.sys.active["caddy.service"], self.sys.enabled["caddy.service"] = True, "enabled"
                self.sys.calls.clear()
                self.store.restore(ident, files_only=files_only, keep_caddyfile=True)
                self.assertEqual(site.read_bytes(), b"operator edit")
                self.assertEqual(receipt.read_bytes(), b"previous receipt")
                self.assertFalse(any(c[-1] == "caddy.service" for c in self.sys.calls))
        self.store.restore(ident)
        self.assertEqual(site.read_bytes(), b"before")
        self.assertFalse(self.sys.active["caddy.service"])

    def test_corrupt_payload_blocks_all_host_changes(self):
        first = put(self.host / "etc/hysteria2/server.yaml", b"original file")
        second = put(self.host / "var/www/edgeguard-masq/robots.txt", b"robots original")
        ident = self.take()
        first.write_bytes(b"current config")
        second.write_bytes(b"current robots")
        blob = next(p for p in self.directory(ident).iterdir() if p.read_bytes() == b"robots original")
        blob.write_bytes(b"corrupt")
        self.sys.calls.clear()
        with self.assertRaises(self.mod.StateError):
            self.store.restore(ident)
        self.assertEqual(first.read_bytes(), b"current config")
        self.assertEqual(second.read_bytes(), b"current robots")
        self.assertEqual(self.sys.calls, [])

    def test_manifest_cannot_introduce_an_extra_host_target(self):
        ident = self.take()
        folder = self.directory(ident)
        manifest = folder / "manifest.json"
        data = json.loads(manifest.read_bytes())
        data["files"]["etc/unrelated"] = None
        manifest.write_text(json.dumps(data), encoding="utf-8")
        (folder / "manifest.sha256").write_bytes(hashlib.sha256(manifest.read_bytes()).hexdigest().encode() + b"\n")
        untouched = put(self.host / "etc/unrelated", b"retain")
        self.sys.calls.clear()
        with self.assertRaises(self.mod.StateError):
            self.store.restore(ident)
        self.assertEqual(untouched.read_bytes(), b"retain")
        self.assertEqual(self.sys.calls, [])

    def test_directory_or_symlink_replacing_a_target_is_refused_before_restore(self):
        site = put(self.host / "var/www/edgeguard-masq/index.html", b"old site")
        ident = self.take()
        site.write_bytes(b"current site")
        bad = self.host / (CERT + ".key")
        bad.mkdir(parents=True)
        self.sys.calls.clear()
        with self.assertRaises(self.mod.StateError):
            self.store.restore(ident)
        self.assertEqual(site.read_bytes(), b"current site")
        self.assertEqual(self.sys.calls, [])
        bad.rmdir()
        outside = put(self.host.parent / "outside", b"do not touch")
        try:
            bad.symlink_to(outside)
        except OSError:
            return  # Windows 无建链接特权时仍验证了目录替换。
        with self.assertRaises(self.mod.StateError):
            self.store.restore(ident)
        self.assertEqual(outside.read_bytes(), b"do not touch")
        self.assertEqual(self.sys.calls, [])

    def test_path_components_and_untrusted_domain_cannot_escape_fixed_roots(self):
        for bad_id in ("../backups", "C:\\Windows", "/tmp", ".", "20261208T000000Z-gggggggggggg"):
            with self.subTest(bad_id=bad_id), self.assertRaises(self.mod.StateError):
                self.store.restore(bad_id)
        put(self.bundle / "cert-sync/sync-caddy-hysteria2-cert.sh", b'DOMAIN="../../etc/passwd"\n')
        with self.assertRaises(self.mod.StateError):
            self.take()
        self.assertEqual(self.sys.calls, [])

    def test_extra_or_missing_sysctl_cannot_silently_escape_rollback(self):
        conf = self.bundle / "sysctl/99-tcp-bbr.conf"
        original = conf.read_bytes()
        for bad in (original + b"kernel.synthetic_extra = 1\n", b"net.core.default_qdisc = fq\n",
                    original + b"net.core.default_qdisc = fq_codel\n"):
            with self.subTest(conf=bad):
                conf.write_bytes(bad)
                with self.assertRaises(self.mod.StateError):
                    self.take()
                self.assertEqual(self.sys.calls, [])
                self.assertFalse((self.host / BASE / "backups").exists())

    def test_symlink_or_junction_in_parent_is_rejected_before_host_commands(self):
        other = self.host.parent / "another-service"
        other.mkdir()
        sentinel = put(other / "config.json", b"unrelated")
        link = self.host / "usr/local/etc/xray"
        link.parent.mkdir(parents=True)
        junction = False
        try:
            link.symlink_to(other, target_is_directory=True)
        except OSError:
            if os.name != "nt":
                self.skipTest("此文件系统不支持目录链接")
            created = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(other)],
                                     capture_output=True, check=False)
            if created.returncode:
                self.skipTest("此文件系统既不允许目录 symlink，也不允许 junction")
            junction = True
        try:
            with self.assertRaises(self.mod.StateError):
                self.take()
            self.assertEqual(self.sys.calls, [])
            self.assertEqual(sentinel.read_bytes(), b"unrelated")
        finally:
            if junction:
                link.rmdir()
            else:
                link.unlink()

    def test_cli_requires_root_and_emits_only_id_to_stdout(self):
        with patch.object(self.mod.os, "geteuid", return_value=1000, create=True), \
                patch.object(self.mod, "InstallState") as constructor, \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertNotEqual(self.mod.main(["snapshot", "--bundle", str(self.bundle)]), 0)
            constructor.assert_not_called()
        # 快照以测试进程的真实 uid 创建；只在 CLI 权限分支模拟 root，文件归属仍由真实快照验证。
        ident = self.take()
        out = io.StringIO()
        with patch.object(self.mod.os, "geteuid", return_value=0, create=True), \
                patch.object(self.mod, "InstallState", return_value=self.store), \
                patch.object(self.store, "snapshot", return_value=ident) as snapshot, \
                contextlib.redirect_stdout(out):
            self.assertEqual(self.mod.main(["snapshot", "--bundle", str(self.bundle)]), 0)
        snapshot.assert_called_once_with(self.bundle, shared_caddy=False, with_monitoring=False)
        self.assertEqual(out.getvalue(), ident + "\n")
        self.assertRegex(out.getvalue(), r"\A[0-9]{8}T[0-9]{6}Z-[a-f0-9]{12}\n\Z")


if __name__ == "__main__":
    unittest.main()
