#!/usr/bin/env python3
"""保存/恢复裸机安装器的受管状态。正式 CLI 的主机根和备份位置不可覆盖。"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile


STATE = "var/lib/edgeguard-proxy"
BACKUPS = STATE + "/backups"
CADDYFILE = "etc/caddy/Caddyfile"
CADDY = "caddy.service"
FIREWALL = "hysteria2-firewall.service"
REMOVE = "usr/local/sbin/hysteria2-firewall-remove"
UNITS = (FIREWALL, "xray-fallback.service", "hysteria2.service",
         "sync-caddy-hysteria2-cert.service", "sync-caddy-hysteria2-cert.timer")
MONITOR_UNITS = ("edgeguard-monitor.service", "edgeguard-monitor.timer")
FILES = (
    "usr/local/bin/hysteria", "usr/local/bin/xray",
    "usr/local/share/xray/geoip.dat", "usr/local/share/xray/geosite.dat",
    "etc/sysctl.d/99-hysteria2-udp.conf", "etc/sysctl.d/99-tcp-bbr.conf",
    "var/www/edgeguard-masq/index.html", "var/www/edgeguard-masq/robots.txt",
    "usr/local/etc/xray/config.json", "etc/hysteria2/server.yaml",
    "usr/local/sbin/hysteria2-firewall", REMOVE, "usr/local/sbin/sync-caddy-hysteria2-cert.sh",
    STATE + "/release-info.txt",
)
MONITOR_FILES = ("etc/edgeguard-monitor/alert.env", "usr/local/sbin/edgeguard-healthcheck.sh",
                 "usr/local/sbin/edgeguard-alert-monitor.py", "var/lib/edgeguard-monitor/state.json")
DIRS = ("etc/hysteria2", "etc/hysteria2/certs", "usr/local/etc/xray", "usr/local/share/xray",
        "var/www/edgeguard-masq")
SYSCTLS = ("net.core.rmem_max", "net.core.wmem_max", "net.core.rmem_default", "net.core.wmem_default",
           "net.core.netdev_max_backlog", "net.core.default_qdisc", "net.ipv4.tcp_congestion_control")
ID = re.compile(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}")
DIGEST = re.compile(r"[0-9a-f]{64}")
LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
ENABLED = {"enabled", "enabled-runtime"}
MASKED = {"masked", "masked-runtime"}
PASSIVE = {"disabled", "static", "indirect"}
UNIT_STATES = ENABLED | MASKED | PASSIVE | {"not-found"}
IS_POSIX = os.name == "posix"


class StateError(Exception):
    """可以直接报告的错误；不附带凭据、文件内容或服务输出。"""


def require(ok, message):
    if not ok:
        raise StateError(message)


def domain_ok(value):
    if not isinstance(value, str) or len(value) + len(".key.tmp") > 255:
        return False
    labels = value.split(".")
    return len(labels) >= 2 and not labels[-1].isdigit() and all(LABEL.fullmatch(x) for x in labels)


def scope(domain, shared, monitoring):
    """只管理模板声明且本次选中的路径。绝不枚举证书、站点、日志或 systemd 目录。"""
    cert = "etc/hysteria2/certs/" + domain
    files = list(FILES) + [cert + ext for ext in (".crt", ".key", ".crt.tmp", ".key.tmp")]
    units = list(UNITS)
    dirs = list(DIRS)
    if monitoring:
        files.extend(MONITOR_FILES)
        dirs.extend(("etc/edgeguard-monitor", "var/lib/edgeguard-monitor"))
        units.extend(MONITOR_UNITS)
    files.extend("etc/systemd/system/" + unit for unit in units)
    if not shared:
        files.extend((CADDYFILE, STATE + "/caddy-managed.sha256"))
        units.insert(0, CADDY)
    return sorted(files), sorted(dirs), units


def checked(root, rel, *, directory=False):
    """逐级使用 lstat；即使不存在的子文件也不能经由链接、junction 或特殊文件越界。"""
    parts = rel.split("/")
    require(all(x not in ("", ".", "..") and "\\" not in x and ":" not in x for x in parts),
            "快照含有无效的相对路径")
    dest = root.joinpath(*parts)
    current = root
    for i in range(len(parts) + 1):
        if i:
            current = current / parts[i - 1]
        try:
            s = current.lstat()
        except FileNotFoundError:
            return dest, None
        want_dir = i < len(parts) or directory
        is_reparse = getattr(s, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        require(not is_reparse and (stat.S_ISDIR(s.st_mode) if want_dir else stat.S_ISREG(s.st_mode)),
                f"路径不是预期的普通{'目录' if want_dir else '文件'}，已拒绝：{current}")
    return dest, s


def ensure_dir(root, rel, mode):
    path, existing = checked(root, rel, directory=True)
    if existing is None:
        path.mkdir(mode=mode, parents=True, exist_ok=True)
    return checked(root, rel, directory=True)[0]


def private(path, info, *, base=False):
    require(info is not None, f"缺少快照路径：{path.name}")
    if IS_POSIX:
        forbid = 0o022 if base else 0o077
        require(info.st_uid == os.geteuid() and not info.st_mode & forbid,
                f"快照所有者或权限不安全：{path.name}")
    if stat.S_ISREG(info.st_mode):
        require(info.st_nlink == 1, f"快照文件不能有硬链接：{path.name}")
    return path


def metadata(s):
    return {"mode": stat.S_IMODE(s.st_mode), "uid": s.st_uid, "gid": s.st_gid}


def check_metadata(value, *, blob=False):
    if value is None:
        return
    keys = {"mode", "uid", "gid"} | ({"sha256"} if blob else set())
    require(type(value) is dict and set(value) == keys, "快照文件元数据不完整")
    for key, limit in (("mode", 0o7777), ("uid", 2**32 - 2), ("gid", 2**32 - 2)):
        require(type(value[key]) is int and 0 <= value[key] <= limit, "快照文件元数据值无效")
    if blob:
        require(isinstance(value["sha256"], str) and DIGEST.fullmatch(value["sha256"]),
                "快照文件摘要无效")


def open_regular(path):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    stream = os.fdopen(os.open(path, flags), "rb")
    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
        stream.close()
        raise StateError(f"拒绝读取特殊文件：{path.name}")
    return stream


def copy_digest(path, target=None):
    digest = hashlib.sha256()
    with open_regular(path) as source:
        before = os.fstat(source.fileno())
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
            if target is not None:
                target.write(chunk)
        after = os.fstat(source.fileno())
        require((before.st_size, before.st_mtime_ns, before.st_ctime_ns) ==
                (after.st_size, after.st_mtime_ns, after.st_ctime_ns), f"读取期间文件已变化：{path.name}")
    return digest.hexdigest(), metadata(before)


def read_small(path, limit):
    with open_regular(path) as f:
        buf = f.read(limit + 1)
    require(len(buf) <= limit, f"文件超出预期大小：{path.name}")
    return buf


def new_private(path):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    return os.fdopen(os.open(path, flags, 0o600), "wb")


def durable(f):
    f.flush()
    os.fsync(f.fileno())


def sync_dir(path):
    if IS_POSIX:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def write_private(path, data):
    with new_private(path) as f:
        f.write(data)
        durable(f)


def valid_ports(ports):
    return (type(ports) is list and len(ports) == 3 and all(type(p) is int and 1 <= p <= 65535 for p in ports)
            and ports[1] <= ports[2])


def firewall_rules(ports):
    """仅允许安装模板中的三条带项目标记的规则。备份不保存整台主机的防火墙。"""
    main, start, end = map(str, ports)
    rules = []
    for name, table, chain, pos, port, action in (
        ("main", "filter", "INPUT", 1, main, ["-j", "ACCEPT"]),
        ("hop", "filter", "INPUT", 2, start + ":" + end, ["-j", "ACCEPT"]),
        ("hop-nat", "nat", "PREROUTING", 1, start + ":" + end, ["-j", "REDIRECT", "--to-ports", main]),
    ):
        spec = ["-p", "udp", "--dport", port, "-m", "comment", "--comment", "edgeguard-hy2-" + name, *action]
        rules.append((table, chain, pos, spec))
    return rules


def bundle_inputs(bundle):
    for name, expected in (("99-hysteria2-udp.conf", SYSCTLS[:5]), ("99-tcp-bbr.conf", SYSCTLS[5:])):
        config, _ = checked(bundle, "sysctl/" + name)
        seen = set()
        for line in read_small(config, 128 * 1024).decode("utf-8").splitlines():
            raw = line.strip()
            if not raw or raw.startswith(("#", ";")):
                continue
            key, equals, value = raw.partition("=")
            key = key.strip()
            require(equals and key in expected and key not in seen, "渲染包的 sysctl 设置超出可回滚范围")
            validate_sysctl(key, value.strip())
            seen.add(key)
        require(seen == set(expected), "渲染包缺少应由项目管理的 sysctl 设置")
    script, _ = checked(bundle, "cert-sync/sync-caddy-hysteria2-cert.sh")
    domains = re.findall(rb'^DOMAIN="([^"\r\n]+)"$', read_small(script, 128 * 1024), re.M)
    require(len(domains) == 1, "渲染包必须包含一个明确的证书域名")
    domain = domains[0].decode("ascii")
    require(domain_ok(domain), "渲染包中的证书域名无效")
    remove, _ = checked(bundle, "firewall/hysteria2-firewall-remove")
    text = read_small(remove, 128 * 1024).decode("utf-8")
    main = re.findall(r"^RULE_MAIN=\(-p udp --dport ([0-9]{1,5}) ", text, re.M)
    hop = re.findall(r"^RULE_HOP_IN=\(-p udp --dport ([0-9]{1,5}):([0-9]{1,5}) ", text, re.M)
    require(len(main) == len(hop) == 1, "渲染包缺少明确的防火墙端口")
    ports = list(map(int, [main[0], *hop[0]]))
    require(valid_ports(ports), "渲染包的防火墙端口无效")
    expected = [f"RULE_{k}=({' '.join(rule[3])})" for k, rule in
                zip(("MAIN", "HOP_IN", "HOP_NAT"), firewall_rules(ports))]
    require([line for line in text.splitlines() if line.startswith("RULE_")] == expected,
            "渲染包的防火墙规则与受支持模板不符")
    return domain, ports


def validate_sysctl(key, value):
    pattern = r"[A-Za-z0-9_-]{1,64}" if key in SYSCTLS[-2:] else r"[0-9]{1,20}"
    require(isinstance(value, str) and re.fullmatch(pattern, value), f"无法保存或恢复内核参数：{key}")
    return value


def system_run(argv):
    # 使用固定系统目录和英文输出；绝不把系统输出中的配置值写入终端。
    return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=180,
                          env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"})


class InstallState:
    """主机路径与命令执行器只可由代码注入。Linux CLI 固定传入 / 和 system_run。"""

    def __init__(self, root, runner):
        self.root = Path(root).absolute()
        self.run = runner

    def command(self, *argv):
        result = self.run(list(argv))
        require(result.returncode == 0, f"系统操作失败（状态 {result.returncode}）：{Path(argv[0]).name} {argv[1] if len(argv) > 1 else ''}")
        return result.stdout.strip()

    def unit(self, name, *, original=False):
        r = self.run(["systemctl", "show", "--property=LoadState,UnitFileState,ActiveState", name])
        props = dict(line.split("=", 1) for line in r.stdout.splitlines() if "=" in line)
        load, active = props.get("LoadState"), props.get("ActiveState")
        failed = {"failed": True} if not original and active == "failed" else {}
        if load == "not-found" and active in {"inactive", "failed"} and r.returncode in (0, 4):
            return {"active": False, "enabled": "not-found", **failed}
        require(r.returncode == 0 and load in {"loaded", "masked"}, f"无法读取 systemd 单元：{name}")
        enabled = props.get("UnitFileState")
        require(enabled in UNIT_STATES - {"not-found"}, f"不能可靠还原该单元启用状态：{name}")
        stable = {"active", "inactive", "failed"}
        require(active in (stable if original else stable | {"activating", "deactivating", "reloading", "refreshing"}),
                f"单元正在切换；请在状态稳定后重试：{name}")
        running = active not in {"inactive", "failed"}
        require(not (original and running and enabled in MASKED), f"不能无损停止已屏蔽的活动单元：{name}")
        return {"active": running, "enabled": enabled, **failed}

    def sysctls(self):
        return {k: validate_sysctl(k, self.command("sysctl", "-n", k)) for k in SYSCTLS}

    def firewall(self, ports, *, missing_ok, target=None):
        """以精确的链、端口、注释和动作查询或还原，旧脚本丢失时也无需执行任何包内代码。"""
        seen = []
        for i, (table, chain, pos, spec) in enumerate(firewall_rules(ports)):
            cmd = ["iptables", "-w", "5", "-t", table]
            try:
                probe = self.run([*cmd, "-C", chain, *spec])
            except FileNotFoundError:
                require(missing_ok and not seen, "缺少 iptables，无法可靠还原现有项目规则")
                return [False] * 3
            require(probe.returncode in {0, 1}, "无法读取受管防火墙规则")
            present = probe.returncode == 0
            seen.append(present)
            if target is not None and target[i] != present:
                if target[i]:
                    pos = 1 if i == 1 and not target[0] else pos
                    self.command(*cmd, "-I", chain, str(pos), *spec)
                else:
                    self.command(*cmd, "-D", chain, *spec)
        return seen

    def backup_dir(self, *, create=False):
        for rel in (STATE, BACKUPS):
            if create:
                ensure_dir(self.root, rel, 0o700)
            folder = private(*checked(self.root, rel, directory=True), base=rel == STATE)
        return folder

    def snapshot(self, bundle, *, shared_caddy=False, with_monitoring=False):
        domain, ports = bundle_inputs(Path(bundle).absolute())
        files, dirs, units = scope(domain, shared_caddy, with_monitoring)
        paths = dict((rel, checked(self.root, rel)) for rel in files)
        dirinfo = {}
        for rel in dirs:
            _, info = checked(self.root, rel, directory=True)
            dirinfo[rel] = metadata(info) if info else None
        states = {u: self.unit(u, original=True) for u in units}
        values = self.sysctls()
        before = self.firewall(ports, missing_ok=states[FIREWALL]["enabled"] == "not-found" and not paths[REMOVE][1])
        backups = self.backup_dir(create=True)
        ident = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + secrets.token_hex(6)
        pending = backups / (".pending-" + ident)
        pending.mkdir(mode=0o700)
        try:
            records = {}
            for i, rel in enumerate(files):
                path, info = paths[rel]
                if info is None:
                    records[rel] = None
                    continue
                with new_private(pending / f"{i:03}.blob") as f:
                    digest, attributes = copy_digest(path, f)
                    durable(f)
                records[rel] = {**attributes, "sha256": digest}
            source = Path(__file__).absolute()
            with new_private(pending / "restore.py") as f:
                frozen, _ = copy_digest(checked(source.parent, source.name)[0], f)
                durable(f)
            manifest = {"schema": 1, "id": ident, "domain": domain, "shared_caddy": shared_caddy,
                        "with_monitoring": with_monitoring, "restore_sha256": frozen,
                        "firewall": {"ports": ports, "present": before},
                        "files": records, "directories": dirinfo, "units": states, "sysctl": values}
            data = (json.dumps(manifest, ensure_ascii=True, sort_keys=True, indent=2) + "\n").encode("ascii")
            write_private(pending / "manifest.json", data)
            write_private(pending / "manifest.sha256", hashlib.sha256(data).hexdigest().encode() + b"\n")
            sync_dir(pending)
            pending.rename(backups / ident)
            sync_dir(backups)
        finally:
            if pending.exists():
                # 仅处理本次新建目录中的直接文件；不遍历，不递归删除。
                for file in pending.iterdir():
                    file.unlink()
                pending.rmdir()
        return ident

    def validated(self, ident, keep_caddyfile):
        require(isinstance(ident, str) and ID.fullmatch(ident), "无效的快照 ID")
        backups = self.backup_dir()
        folder = private(*checked(backups, ident, directory=True))

        def saved(name):
            return private(*checked(folder, name))

        data = read_small(saved("manifest.json"), 256 * 1024)
        require(read_small(saved("manifest.sha256"), 65) == hashlib.sha256(data).hexdigest().encode() + b"\n",
                "快照清单摘要不匹配")
        try:
            m = json.loads(data)
        except (ValueError, UnicodeError):
            raise StateError("快照清单无法解析") from None
        require(type(m) is dict and set(m) == {"schema", "id", "domain", "shared_caddy", "with_monitoring",
                                               "restore_sha256", "firewall", "files", "directories", "units", "sysctl"},
                "快照清单字段不匹配")
        require(type(m["schema"]) is int and m["schema"] == 1 and m["id"] == ident and domain_ok(m["domain"])
                and all(type(m[k]) is bool for k in ("shared_caddy", "with_monitoring"))
                and isinstance(m["restore_sha256"], str) and DIGEST.fullmatch(m["restore_sha256"]),
                "快照格式、域名或部署标识无效")
        require(copy_digest(saved("restore.py"))[0] == m["restore_sha256"], "随快照保存的恢复助手校验失败")
        fw = m["firewall"]
        require(type(fw) is dict and set(fw) == {"ports", "present"} and valid_ports(fw["ports"]) and
                type(fw["present"]) is list and len(fw["present"]) == 3 and all(type(v) is bool for v in fw["present"]),
                "快照防火墙规则不在受管范围内")
        files, dirs, units = scope(m["domain"], m["shared_caddy"], m["with_monitoring"])
        for key, expected in (("files", files), ("directories", dirs), ("units", units), ("sysctl", SYSCTLS)):
            require(type(m[key]) is dict and set(m[key]) == set(expected), f"快照清单超出固定范围或缺少条目：{key}")
        for key, val in m["sysctl"].items():
            validate_sysctl(key, val)
        for entry in m["units"].values():
            require(type(entry) is dict and set(entry) == {"active", "enabled"} and type(entry["active"]) is bool
                    and isinstance(entry["enabled"], str) and entry["enabled"] in UNIT_STATES
                    and not (entry["active"] and entry["enabled"] in MASKED | {"not-found"}), "快照的单元状态无效")
        names = {"manifest.json", "manifest.sha256", "restore.py"}
        for rel in dirs:
            check_metadata(m["directories"][rel])
            checked(self.root, rel, directory=True)
        for i, rel in enumerate(files):
            entry = m["files"][rel]
            check_metadata(entry, blob=True)
            if rel != CADDYFILE or not keep_caddyfile:
                checked(self.root, rel)
            if entry is not None:
                name = f"{i:03}.blob"
                names.add(name)
                require(copy_digest(saved(name))[0] == entry["sha256"], "快照载荷摘要不匹配")
        require({p.name for p in folder.iterdir()} == names, "快照含有未列入清单的文件")
        return folder, m, files, dirs, [u for u in units if u != CADDY or not keep_caddyfile]

    def restore_file(self, folder, i, rel, old):
        path, current = checked(self.root, rel)
        if old is None:
            if current:
                path.unlink()
            return
        attributes = {k: old[k] for k in ("mode", "uid", "gid")}
        if current and metadata(current) == attributes and copy_digest(path)[0] == old["sha256"]:
            return
        ensure_dir(self.root, rel.rsplit("/", 1)[0], 0o755)
        fd, name = tempfile.mkstemp(prefix=".edgeguard-restore-", dir=path.parent)
        tmp = Path(name)
        try:
            with os.fdopen(fd, "wb") as f:
                require(copy_digest(folder / f"{i:03}.blob", f)[0] == old["sha256"], "恢复期间快照已变化")
                f.flush()
                if IS_POSIX:
                    os.fchown(f.fileno(), old["uid"], old["gid"])
                    os.fchmod(f.fileno(), old["mode"])
                else:
                    tmp.chmod(old["mode"])
                durable(f)
            checked(self.root, rel)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)

    def disarm(self, unit, before, wanted):
        if before != wanted and before in ENABLED | MASKED:
            cmd = "disable" if before in ENABLED else "unmask"
            flags = ["--runtime"] if before.endswith("-runtime") else []
            self.command("systemctl", cmd, *flags, unit)

    def restore(self, ident, *, files_only=False, keep_caddyfile=False):
        folder, m, files, dirs, units = self.validated(ident, keep_caddyfile)
        current_values = self.sysctls()
        if not files_only:
            current = {u: self.unit(u) for u in units}
            fw = m["firewall"]
            missing_ok = (current[FIREWALL]["enabled"] == "not-found" and not checked(self.root, REMOVE)[1]
                          and not any(fw["present"]))
            self.firewall(fw["ports"], missing_ok=missing_ok)
            # 先停定时器和依赖者。失败的 oneshot 不保证执行过 ExecStop。
            for u in reversed(units):
                if current[u]["active"]:
                    self.command("systemctl", "stop", u)
                if current[u].get("failed"):
                    self.command("systemctl", "reset-failed", u)
                self.disarm(u, current[u]["enabled"], m["units"][u]["enabled"])
            self.firewall(fw["ports"], target=fw["present"], missing_ok=missing_ok)
        for rel in dirs:
            if m["directories"][rel] is not None:
                ensure_dir(self.root, rel, 0o700)
        for i, rel in enumerate(files):
            if rel != CADDYFILE or not keep_caddyfile:
                self.restore_file(folder, i, rel, m["files"][rel])
        for rel in sorted(dirs, key=lambda x: x.count("/"), reverse=True):
            path, present = checked(self.root, rel, directory=True)
            old = m["directories"][rel]
            if old is not None:
                if metadata(present) != old:
                    if IS_POSIX:
                        os.chown(path, old["uid"], old["gid"], follow_symlinks=False)
                    os.chmod(path, old["mode"])
            elif present:
                try:
                    path.rmdir()
                except OSError as exc:
                    if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                        raise
        for key, val in m["sysctl"].items():
            if current_values[key] != val:
                self.command("sysctl", "-q", "-w", key + "=" + val)
                require(self.command("sysctl", "-n", key) == val, f"内核参数未还原：{key}")
        if files_only:
            return
        self.command("systemctl", "daemon-reload")
        for u in units:
            before = self.unit(u)["enabled"]
            target = m["units"][u]
            wanted = target["enabled"]
            self.disarm(u, before, wanted)
            if before != wanted and wanted in ENABLED | MASKED:
                cmd = "enable" if wanted in ENABLED else "mask"
                flags = ["--runtime"] if wanted.endswith("-runtime") else []
                self.command("systemctl", cmd, *flags, u)
            if target["active"]:
                self.command("systemctl", "start", u)
        for u in units:
            now, old = self.unit(u), m["units"][u]
            # 新装的发行包可保留；Caddy 必须已停止且没有被 enable。
            vendor_left = u == CADDY and old["enabled"] == "not-found" and now["enabled"] in PASSIVE
            require(now["active"] == old["active"] and (now["enabled"] == old["enabled"] or vendor_left),
                    f"未能还原 systemd 单元原状态：{u}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    snap = commands.add_parser("snapshot", help="保存本次安装涉及的状态", allow_abbrev=False)
    snap.add_argument("--bundle", type=Path, required=True, help="已渲染的服务端包目录")
    snap.add_argument("--shared-caddy", action="store_true", help="不读取或管理 Caddyfile/服务")
    snap.add_argument("--with-monitoring", action="store_true", help="包含可选监控")
    restore = commands.add_parser("restore", help="恢复选定的本机快照", allow_abbrev=False)
    restore.add_argument("id", help="快照 ID；不接受路径")
    restore.add_argument("--files-only", action="store_true", help="仅还原文件和已变化的内核参数")
    restore.add_argument("--keep-caddyfile", action="store_true", help="保留当前 Caddyfile 和 Caddy 服务状态")
    args = parser.parse_args(argv)
    try:
        require(getattr(os, "geteuid", lambda: -1)() == 0, "正式操作必须在 Linux 上以 root 身份运行")
        store = InstallState(Path("/"), system_run)
        if args.action == "snapshot":
            print(store.snapshot(args.bundle, shared_caddy=args.shared_caddy, with_monitoring=args.with_monitoring))
        else:
            store.restore(args.id, files_only=args.files_only, keep_caddyfile=args.keep_caddyfile)
    except (StateError, OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
