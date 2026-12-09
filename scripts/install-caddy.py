#!/usr/bin/env python3
"""裸机安装器专用：核对 Caddy 路由、在正式路径之外校验、按所有权安装配置。"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

CADDYFILE = Path("/etc/caddy/Caddyfile")
RECEIPT = Path("/var/lib/edgeguard-proxy/caddy-managed.sha256")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def present_digest(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("Caddyfile is missing or is not a regular file")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise ValueError("Unexpected Caddyfile type")
        return digest(f.read())


def staged_file(parent, data, mode):
    with tempfile.NamedTemporaryFile(dir=parent, prefix=".edgeguard-", delete=False) as f:
        path = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.chmod(path, mode)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
    return path


def publish(source, target, mode, candidate, old="", package_default=""):
    data = source.read_bytes()
    if digest(data) != candidate:
        raise ValueError("Candidate Caddyfile digest mismatch")
    if mode == "reuse":
        if present_digest(target) != candidate:
            raise ValueError("Caddyfile changed since preflight")
        return
    tmp = staged_file(target.parent, data, 0o644)
    try:
        if mode == "create":
            try:
                os.link(tmp, target)  # 文件在预检后出现时不得覆盖。
                return
            except FileExistsError:
                if not package_default:
                    raise ValueError("A Caddyfile appeared after preflight; kept it in place") from None
                old = package_default
        elif mode != "replace-managed":
            raise ValueError("Unsupported Caddyfile action")
        if not old or present_digest(target) != old:
            raise ValueError("Caddyfile changed since preflight; kept it in place")
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def register(target, receipt, candidate):
    if present_digest(target) != candidate:
        raise ValueError("Caddyfile changed after installation; refusing to claim it")
    tmp = staged_file(receipt.parent, (candidate + "\n").encode("ascii"), 0o600)
    try:
        os.replace(tmp, receipt)
    finally:
        tmp.unlink(missing_ok=True)


def routes(adapted):
    keys = set()
    def visit(items, parents):
        for route in items:
            for match in route.get("match", [{}]):
                criteria = parents | frozenset((k, json.dumps(v, sort_keys=True)) for k, v in match.items())
                for handler in route.get("handle", []):
                    if handler.get("handler") == "reverse_proxy" and {"host", "path"} <= {k for k, _ in criteria}:
                        proxy = {k: v for k, v in handler.items() if k != "@id"}
                        keys.add((criteria, json.dumps(proxy, sort_keys=True)))
                    visit(handler.get("routes", []), criteria)
    for server in adapted.get("apps", {}).get("http", {}).get("servers", {}).values():
        visit(server.get("routes", []), frozenset())
    return keys


def has_routes(expected, existing):
    wanted = routes(expected)
    return bool(wanted) and wanted <= routes(existing)


def adapt(binary, config):
    proc = subprocess.run([binary, "adapt", "--adapter", "caddyfile", "--config", str(config)],
                          capture_output=True, check=True, timeout=25)
    return json.loads(proc.stdout)


def validate_staged(binary, config, private_dir):
    """保留生成的路由和 TLS 配置；校验写出的日志及 Caddy 状态仅落到暂存目录。"""
    result = adapt(binary, config)
    for item in result.get("logging", {}).get("logs", {}).values():
        writer = item.get("writer", {})
        if writer.get("output") == "file":
            writer["filename"] = str(private_dir / "candidate-access.log")
    env = dict(os.environ, XDG_DATA_HOME=str(private_dir / "data"), XDG_CONFIG_HOME=str(private_dir / "config"))
    subprocess.run([binary, "validate", "--config", "-"], input=json.dumps(result).encode(),
                   env=env, capture_output=True, check=True, timeout=30)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="action", required=True)
    match = sub.add_parser("check-shared")
    match.add_argument("binary")
    match.add_argument("snippet", type=Path)
    validate = sub.add_parser("validate")
    validate.add_argument("binary")
    validate.add_argument("candidate", type=Path)
    validate.add_argument("private_dir", type=Path)
    apply = sub.add_parser("publish")
    apply.add_argument("candidate", type=Path)
    apply.add_argument("mode", choices=("create", "reuse", "replace-managed"))
    apply.add_argument("sha")
    apply.add_argument("--old", default="")
    apply.add_argument("--package-default", default="")
    claim = sub.add_parser("register")
    claim.add_argument("sha")
    args = cli.parse_args()
    if args.action == "check-shared":
        if not has_routes(adapt(args.binary, args.snippet), adapt(args.binary, CADDYFILE)):
            raise ValueError("Shared Caddyfile does not contain the generated site route; merge and apply the snippet first")
    elif args.action == "validate":
        validate_staged(args.binary, args.candidate, args.private_dir)
    elif args.action == "publish":
        publish(args.candidate, CADDYFILE, args.mode, args.sha, args.old, args.package_default)
    else:
        register(CADDYFILE, RECEIPT, args.sha)


if __name__ == "__main__":
    try:
        main()
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
    except (OSError, subprocess.SubprocessError):
        sys.exit("Caddy preflight or file operation failed; inspect the configuration locally.")
