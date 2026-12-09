#!/usr/bin/env python3
"""在临时目录中使用示例数据与已安装的工具验收；不下载或启动服务。"""

import argparse
from contextlib import ExitStack
from functools import cached_property
from itertools import product
import os
from pathlib import Path
import py_compile
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
CHECKS = ("python", "tests", "audit", "examples", "bash", "shellcheck", "compose",
          "xray", "caddy", "sing-box", "mihomo", "hysteria")
MIHOMO_PROFILES = (
    "windows-clash-verge/profile.yaml", "macos-clash-verge/profile.yaml",
    "linux-clash-verge/profile.yaml", "android-flclash/flclash-android.yaml",
    "ios-clash-mi/clashmi-ios.yaml",
)


class MissingTool(Exception):
    """可选工具或离线资源缺失，不能记为通过。"""


def tool(name):
    if name == "bash" and os.name == "nt" and (git := shutil.which("git")):
        # Windows 系统 bash 可能是 WSL 启动器；Git Bash 可直接读本机工作树。
        git_bash = Path(git).parents[1] / "bin/bash.exe"
        if git_bash.is_file():
            return str(git_bash)
    if path := shutil.which(name):
        return path
    raise MissingTool(f"未找到 {name}；请将已安装的程序加入 PATH")


def yaml_module():
    try:
        import yaml
    except ImportError as exc:
        raise ValueError("该校验需要当前 Python 环境已安装 PyYAML") from exc
    return yaml


class Checks:
    def __init__(self, work, mihomo_data):
        self.work = work
        self.mihomo_data = mihomo_data
        tmp = work / "tmp"
        tmp.mkdir()
        self.env = dict(os.environ, TMPDIR=str(tmp), TEMP=str(tmp), TMP=str(tmp),
                        PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
                        GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_TERMINAL_PROMPT="0")

    def run(self, *args, cwd=ROOT, env=None, timeout=180, stdout_only=False):
        p = subprocess.run(args, cwd=cwd, env=self.env | (env or {}), timeout=timeout,
                           capture_output=True, encoding="utf-8", errors="replace")
        output = p.stdout + p.stderr
        if p.returncode:
            if args[1:3] == ("-m", "unittest") and "\n======" in output:
                output = output[output.index("\n======"):]
            raise ValueError(f"{Path(args[0]).name} 返回 {p.returncode}\n{output.strip()}")
        return p.stdout if stdout_only else output

    def python(self):
        files = sorted((*ROOT.glob("scripts/*.py"), *ROOT.glob("tests/*.py")))
        for src in files:
            py_compile.compile(str(src), cfile=str(self.work / (src.name + ".pyc")), doraise=True)
        return f"Python {sys.version.split()[0]}：{len(files)} 个文件编译通过"

    def tests(self):
        yaml_module()
        output = self.run(sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v")
        summary = "；".join(line for line in output.splitlines() if line.startswith(("Ran ", "OK")))
        if "skipped=" in summary:
            reasons = sorted({line.split("... skipped ", 1)[1] for line in output.splitlines()
                              if "... skipped " in line})
            raise MissingTool(summary + "；未运行原因：" + "、".join(reasons))
        return summary

    def audit(self):
        # 由同一审计入口核对完整性，避免直接运行和综合验收的结论不一致。
        return self.run(sys.executable, "scripts/audit-sanitization.py",
                        "--check-git-history").strip()

    @cached_property
    def matrix(self):
        yaml_module()  # 渲染器中 YAML 解析可选，这里的验收必须实际解析。
        cases = {}
        for multi, mode, games in product((False, True), ("ws", "stream-one", "packet-up", "auto"),
                                          (False, True)):
            label = f"{'multi' if multi else 'single'}-{mode}" + ("-games" if games else "")
            dest = self.work / label
            args = ["--example-multi-node" if multi else "--example-check", "--output-dir", str(dest)]
            if mode != "ws":
                args.extend(("--fallback-transport", "xhttp", "--xhttp-mode", mode))
            if games:
                args.append("--with-cn-games")
            self.run(sys.executable, "scripts/render-configs.py", *args)
            cases[label] = dest
        return cases

    def examples(self):
        yaml = yaml_module()
        playbook = yaml.safe_load((ROOT / "deploy/ansible/playbook.yml").read_text("utf-8"))
        if not isinstance(playbook, list) or not playbook or playbook[0].get("hosts") != "edgeguard_nodes":
            raise ValueError("Ansible playbook 缺少 edgeguard_nodes 目标")
        return f"{len(self.matrix)} 组 RFC 示例已渲染，PyYAML {yaml.__version__}，Ansible playbook 结构通过"

    def shell_files(self):
        server = self.matrix["single-ws-games"] / "server"
        return [*sorted((ROOT / "scripts").glob("*.sh")),
                server / "cert-sync/sync-caddy-hysteria2-cert.sh", server / "firewall/hysteria2-firewall",
                server / "firewall/hysteria2-firewall-remove"]

    def bash(self):
        bash = tool("bash")
        files = self.shell_files()
        for script in files:
            self.run(bash, "-n", script.as_posix())
        host = self.work / "empty-host"
        host.mkdir()
        for case, arch, extra in (("single-ws-games", "amd64", ()),
                                  ("single-ws-games", "arm64", ("--with-monitoring",)),
                                  ("single-stream-one", "amd64", ("--with-monitoring",))):
            self.run(bash, "scripts/install-server.sh", "--dry-run", "--arch", arch, "--preflight-root",
                     host.as_posix(), "--dist-dir", (self.matrix[case] / "server").as_posix(), *extra)
        self.run(bash, "scripts/uninstall-server.sh", "--dry-run")
        return f"{len(files)} 个脚本通过 bash -n；3 次示例安装预检、1 次卸载预演通过"

    def shellcheck(self):
        binary = tool("shellcheck")
        self.run(binary, "-S", "warning", *self.shell_files())
        return "源脚本和生成脚本通过 ShellCheck warning 级检查"

    def servers(self):
        for dest in self.matrix.values():
            yield dest / "server"
            if (dest / "server-backup").exists():
                yield dest / "server-backup"

    def compose(self):
        docker = tool("docker")
        try:
            version = self.run(docker, "compose", "version", "--short").strip()
        except ValueError as exc:
            if "not a docker command" in str(exc).lower() or "unknown command" in str(exc).lower():
                raise MissingTool("Docker 已安装，未找到 Compose v2 插件") from exc
            raise
        empty_env = self.work / "compose.env"
        empty_env.touch()
        for server in self.servers():
            self.run(docker, "compose", "--env-file", str(empty_env), "-p", "edgeguard-example",
                     "-f", server / "docker/docker-compose.yml", "config", "-q", cwd=self.work)
        return f"Docker Compose {version}：已解析主备服务；未启动容器"

    def xray(self):
        binary = tool("xray")
        version = self.run(binary, "version").splitlines()[0]
        for server in self.servers():
            self.run(binary, "run", "-test", "-config", server / "xray/config.json", cwd=self.work)
        return version + "；主备节点配置通过 -test"

    def caddy(self):
        binary = tool("caddy")
        version = self.run(binary, "version").strip()
        (self.work / "www").mkdir()
        local_env = {k: str(self.work / "caddy-state") for k in
                     ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "APPDATA", "LOCALAPPDATA")}
        staged = self.work / "validate.Caddyfile"
        for server in self.servers():
            for name in ("Caddyfile", "edgeguard-site-snippet.caddy"):
                config = server / "caddy" / name
                body = config.read_text("utf-8")
                if name == "Caddyfile" and self.run(binary, "fmt", config, cwd=self.work,
                                                    stdout_only=True) != body:
                    raise ValueError(f"{config.relative_to(self.work)} 与 caddy fmt 的输出不一致")
                # validate 会打开访问日志，仅在本次临时目录验证它与静态站点根目录。
                staged.write_text(body.replace("/var/log/caddy/access.log", "./access.log")
                                  .replace("/var/www/edgeguard-masq", "./www"), encoding="utf-8")
                self.run(binary, "validate", "--config", staged, "--adapter", "caddyfile",
                         cwd=self.work, env=local_env)
        return version + "；主备 Caddyfile 格式、配置和站点片段通过"

    def sing_box(self):
        binary = tool("sing-box")
        version = self.run(binary, "version").splitlines()[0]
        for dest in self.matrix.values():
            for name in ("desktop-tun.json", "mobile-tun.json"):
                self.run(binary, "check", "-c", dest / "client/sing-box" / name, cwd=self.work)
        return version + "；桌面与移动配置通过 check"

    def mihomo(self):
        binary = tool("mihomo")
        if not self.mihomo_data or not self.mihomo_data.is_dir():
            raise MissingTool("Mihomo 离线规则库缺失；用 --mihomo-data 指定已有数据目录")
        yaml = yaml_module()
        staged = self.work / "mihomo"
        staged.mkdir()
        available = {p.name.lower(): p for p in self.mihomo_data.iterdir() if p.is_file()}
        for name in ("GeoSite.dat", "GeoIP.dat"):
            source = available.get(name.lower())
            if not source:
                raise MissingTool(f"--mihomo-data 中缺少 {name}")
            shutil.copyfile(source, staged / name)
        config = staged / "profile.yaml"

        def validate(doc):
            # 缓存无效时，核心也不能回退为在线更新。
            doc["geo-auto-update"] = False
            doc["geox-url"] = {key: (staged / name).as_uri() for key, name in
                               (("geoip", "GeoIP.dat"), ("geosite", "GeoSite.dat"),
                                ("mmdb", "unused.mmdb"), ("asn", "unused-asn.mmdb"))}
            config.write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False), encoding="utf-8")
            self.run(binary, "-d", staged, "-t", "-f", config, cwd=staged)

        profiles = []
        for dest in self.matrix.values():
            for name in MIHOMO_PROFILES:
                doc = yaml.safe_load((dest / "client" / name).read_text("utf-8"))
                for provider in (doc.get("rule-providers") or {}).values():
                    if provider["type"] == "http":
                        # 生产文件保留 URL，校验副本只允许引用本地 .mrs。
                        rel = Path(provider["path"])
                        if rel.is_absolute() or ".." in rel.parts or rel.suffix != ".mrs":
                            raise ValueError(f"意外的示例规则库路径：{rel}")
                        source = self.mihomo_data / rel
                        if not source.is_file():
                            raise MissingTool(f"--mihomo-data 中缺少 {rel.as_posix()}")
                        local = staged / rel
                        if not local.exists():
                            local.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copyfile(source, local)
                        provider["type"] = "file"
                        provider.pop("url")
                        provider.pop("interval", None)
                profiles.append(doc)
        # 先确认所有平台的依赖齐全，避免在残缺缓存上启动核心。
        version = self.run(binary, "-v").splitlines()[0]
        for doc in profiles:
            validate(doc)
        rulesets = staged / "rulesets"
        shutil.copytree(ROOT / "rulesets", rulesets)
        providers = {p.stem: {"type": "file", "format": "yaml", "path": f"./rulesets/{p.name}",
                              "behavior": "domain" if p.stem in ("ai-core", "ai-antifraud") else "classical"}
                     for p in sorted(rulesets.glob("*.yaml"))}
        validate({"mode": "rule", "rule-providers": providers,
                  "rules": [f"RULE-SET,{name},DIRECT" for name in providers] + ["MATCH,DIRECT"]})
        return version + "；五平台示例和仓库独立规则集通过离线 -t"

    def hysteria(self):
        version = self.run(tool("hysteria"), "version").strip()
        return version + "；仅检查程序版本；服务端 YAML 在 examples 项解析"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", choices=CHECKS, action="append", help="只执行指定检查，可重复")
    parser.add_argument("--require-tools", action="store_true", help="任一所选检查缺少工具或资源即返回非零")
    parser.add_argument("--mihomo-data", type=Path, help="含 GeoSite.dat、GeoIP.dat、ruleset/*.mrs 的本地缓存")
    parser.add_argument("--keep", action="store_true", help="保留本次新建的 .tmp-local-check-* 供检查")
    args = parser.parse_args()
    selected = [name for name in CHECKS if not args.only or name in args.only]
    with ExitStack() as stack:
        kwargs = dict(prefix=".tmp-local-check-", dir=ROOT)
        work = Path(tempfile.mkdtemp(**kwargs) if args.keep else
                    stack.enter_context(tempfile.TemporaryDirectory(**kwargs)))
        if args.keep:
            print(f"保留本次输出：{work.name}", flush=True)
        checks = Checks(work, args.mihomo_data)
        skipped = 0
        for name in selected:
            try:
                result = getattr(checks, name.replace("-", "_"))()
            except MissingTool as exc:
                skipped += 1
                print(f"[SKIP] {name}: {exc}", flush=True)
            except Exception as exc:  # CLI 边界统一报告子进程、文件和解析器的错误。
                print(f"[FAIL] {name}: {exc}", flush=True)
                return 1
            else:
                print(f"[PASS] {name}: {result}", flush=True)
        print(f"本地验收：通过 {len(selected) - skipped} 项，跳过 {skipped} 项。")
        return int(bool(skipped and args.require_tools))


if __name__ == "__main__":
    raise SystemExit(main())
