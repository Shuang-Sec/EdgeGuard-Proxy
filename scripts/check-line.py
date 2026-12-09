#!/usr/bin/env python3
"""从同一客户端对同一 HTTPS 目标采集直连、固定 UDP 与固定 TCP 的配对证据。"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

import yaml


ROUTES = ("direct", "udp", "tcp")
NODE_PAIRS = {
    # 移动端模板的主 UDP 节点使用端口跳跃，固定端口条目不代表备用 VPS。
    "primary": (("Primary-Hysteria2", "Primary-Hy2-PortHop"), ("Fallback-VLESS-TCP443",)),
    "backup": (("Backup-Node-Hysteria2",), ("Backup-Node-VLESS-TCP443",)),
}
ROUTE_LABELS = {"direct": "直连", "udp": "Hysteria 2 / UDP", "tcp": "VLESS / TCP"}
SIGNALS = {
    "udp_slower": "固定 UDP 多轮慢于固定 TCP",
    "tcp_slower": "固定 TCP 多轮慢于固定 UDP",
    "udp_failed_tcp_ok": "至少一轮 UDP 失败而 TCP 成功",
    "tcp_failed_udp_ok": "至少一轮 TCP 失败而 UDP 成功",
    "tunnels_failed_direct_ok": "至少一轮两条隧道均失败而直连成功",
    "direct_failed_tunnels_ok": "至少一轮直连失败而两条隧道均成功",
    "all_failed": "至少一轮三路均失败",
    "route_failures": "存在同轮路径组合未归类的失败",
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def valid_target(raw: str) -> str:
    try:
        u = urlsplit(raw)
        if (u.scheme != "https" or not u.hostname or u.username is not None or
                u.password is not None or u.fragment or u.port == 0 or
                any(c.isspace() or ord(c) < 32 for c in raw)):
            raise ValueError
    except ValueError:
        raise argparse.ArgumentTypeError("目标必须是无用户信息或片段的 HTTPS URL") from None
    return raw


def prepare_profile(profile: dict, node: str, ports: dict) -> tuple[dict, str]:
    """从已生成配置中提取一对节点；只创建回环入口，不继承日常运行设置。"""
    proxies = profile.get("proxies") if isinstance(profile, dict) else None
    if not isinstance(proxies, list) or not all(isinstance(p, dict) for p in proxies):
        raise ValueError("需要 EdgeGuard 直接生成、内含 proxies 的 Mihomo YAML。")
    selected = []
    for aliases, kind in zip(NODE_PAIRS[node], ("hysteria2", "vless")):
        matches = [p for p in proxies if p.get("name") in aliases]
        if len(matches) != 1 or matches[0].get("type") != kind:
            raise ValueError("选中的节点缺少唯一的 Hysteria 2 / VLESS 后备通道。")
        spec = matches[0]
        if spec.get("skip-cert-verify", False) is not False or spec.get("dialer-proxy"):
            raise ValueError("线路采样要求验证 TLS 且不经额外的中转节点。")
        selected.append(deepcopy(spec))
    udp, tcp = selected
    if (not isinstance(udp.get("server"), str) or not udp["server"] or
            udp["server"] != tcp.get("server")):
        raise ValueError("配置中的两条通道没有指向同一服务器。")
    transport = tcp.get("network")
    if tcp.get("tls") is not True or transport not in ("ws", "xhttp"):
        raise ValueError("需要启用 TLS 的 WebSocket 或 XHTTP 后备通道。")
    return {
        "mode": "rule", "allow-lan": False, "log-level": "error",
        "proxies": selected,
        "listeners": [
            {"name": "edgeguard-line-" + route, "type": "mixed", "listen": "127.0.0.1",
             "port": ports[route], "proxy": proxy["name"], "udp": False}
            for route, proxy in zip(("udp", "tcp"), selected)
        ],
        # 如果核心没有应用入口选路，拒绝转发，防止成功请求被误当成固定通道。
        "rules": ["MATCH,REJECT"],
    }, transport


def probe(curl: str, url: str, proxy_port: int | None, expected: int, timeout: float) -> dict:
    # 不读用户的 curlrc、默认环境 HTTP 代理或响应正文；不跟随重定向。
    cmd = [curl, "-q", "--silent", "--proto", "=https", "--output", os.devnull,
           "--max-filesize", "131072", "--connect-timeout", str(timeout), "--max-time", str(timeout),
           "--write-out", "%{http_connect};%{http_code};%{ssl_verify_result};%{time_starttransfer};%{time_total}"]
    cmd += (["--proxy", "", "--noproxy", "*"] if proxy_port is None else
            ["--proxy", f"http://127.0.0.1:{proxy_port}", "--noproxy", ""])
    result = {"status": "unavailable", "http": None, "ttfb_ms": None, "total_ms": None}
    try:
        reply = subprocess.run([*cmd, "--url", url], stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, timeout=timeout + 2, check=False)
    except (subprocess.TimeoutExpired, OSError):
        return result

    connect, http, verify, ttfb, total = None, None, None, None, None
    try:
        *codes, first, duration = reply.stdout.decode("ascii").strip().split(";")
        connect, http, verify = map(int, codes)
        ttfb, total = map(float, (first, duration))
        if not (0 <= ttfb <= total and math.isfinite(total)):
            ttfb = total = None
    except (ValueError, UnicodeError):
        pass
    result["http"] = http if isinstance(http, int) and 100 <= http <= 599 else None
    rc = reply.returncode
    if rc == 28:
        status = "timeout"
    elif rc in (35, 51, 58, 59, 60, 66, 77, 80, 82, 83, 90, 91, 98) or verify not in (None, 0):
        status = "tls_error"
    elif proxy_port is not None and connect not in (None, 0, 200):
        status = "proxy_error"
    elif proxy_port is not None and rc in (5, 7):
        # curl 尚未到达固定通道，不能把本地入口异常归咎于上游。
        status = "unavailable"
    elif rc in (5, 6):
        status = "dns_error"
    elif rc == 7:
        status = "connect_failed"
    elif rc == 63:
        status = "body_too_large"
    elif rc in (8, 16, 18, 52, 55, 56, 92, 97):
        status = "transfer_error"
    elif rc != 0 or ttfb is None or total is None or verify != 0:
        status = "unavailable"
    elif connect != (0 if proxy_port is None else 200):
        status = "proxy_error" if proxy_port is not None else "unavailable"
    elif http != expected:
        status = "unexpected_http"
    else:
        return {"status": "ok", "http": http, "ttfb_ms": round(ttfb * 1000, 1),
                "total_ms": round(total * 1000, 1)}
    return result | {"status": status}


def summarize(rounds: list[dict], threshold: int, requested: int) -> tuple[dict, int]:
    """所有速度差来自同轮成功请求；失败不填入时延统计。"""
    routes = {}
    for name in ROUTES:
        usable = [r[name] for r in rounds if r[name]["status"] == "ok"]
        times = sorted(r["total_ms"] for r in usable)
        errors = Counter(r[name]["status"] for r in rounds if r[name]["status"] != "ok")
        routes[name] = {
            "attempted": len(rounds), "success": len(usable), "failures": dict(errors),
            "median_ms": round(statistics.median(times), 1) if times else None,
            # 少于 20 个成功请求不报告 p95，避免把单个最大值包装成尾延迟。
            "p95_ms": times[math.ceil(len(times) * 0.95) - 1] if len(times) >= 20 else None,
        }
    aligned = {k: 0 for k in ("udp_failed_tcp_ok", "tcp_failed_udp_ok", "tunnels_failed_direct_ok",
                               "direct_failed_tunnels_ok", "all_failed")}
    delta = []
    for r in rounds:
        direct, udp, tcp = (r[name]["status"] for name in ROUTES)
        if udp == tcp == "ok":
            delta.append(r["udp"]["total_ms"] - r["tcp"]["total_ms"])
            if direct not in ("ok", "unavailable"):
                aligned["direct_failed_tunnels_ok"] += 1
        elif udp != "unavailable" and tcp != "unavailable":
            if tcp == "ok":
                aligned["udp_failed_tcp_ok"] += 1
            elif udp == "ok":
                aligned["tcp_failed_udp_ok"] += 1
            elif direct == "ok":
                aligned["tunnels_failed_direct_ok"] += 1
            elif direct != "unavailable":
                aligned["all_failed"] += 1
    slower_udp = sum(x >= threshold for x in delta)
    slower_tcp = sum(x <= -threshold for x in delta)
    min_pairs = max(3, math.ceil(requested / 2))
    signals = [k for k, count in aligned.items() if count]
    if len(delta) >= min_pairs:
        needed = math.ceil(2 * len(delta) / 3)
        if slower_udp >= needed:
            signals.append("udp_slower")
        if slower_tcp >= needed:
            signals.append("tcp_slower")
    complete = len(rounds) == requested and all("unavailable" not in route["failures"] for route in routes.values())
    failures = any(any(k != "unavailable" for k in item["failures"]) for item in routes.values())
    if failures and not any(aligned.values()):
        signals.append("route_failures")
    verdict = "incomplete" if not complete else "difference_observed" if signals else "no_signal"
    return {
        "verdict": verdict, "signals": signals, "routes": routes,
        "paired": {"both_success": len(delta), "min_pairs_for_latency": min_pairs,
                   "udp_minus_tcp_median_ms": round(statistics.median(delta), 1) if delta else None,
                   "udp_slower_rounds": slower_udp, "tcp_slower_rounds": slower_tcp, **aligned},
    }, {"incomplete": 2, "difference_observed": 1, "no_signal": 0}[verdict]


def capture(profile: dict, node: str, mihomo: str, curl: str, url: str,
            count: int, interval: float, timeout: float, expected: int) -> tuple[list[dict], str]:
    rows = []
    with tempfile.TemporaryDirectory(prefix="edgeguard-line-") as tmp:
        config = Path(tmp) / "line.yaml"
        with ExitStack() as sockets:
            ports = {}
            for key in ("udp", "tcp"):
                sock = sockets.enter_context(socket.socket())
                sock.bind(("127.0.0.1", 0))
                ports[key] = sock.getsockname()[1]
            isolated, transport = prepare_profile(profile, node, ports)
            fd = os.open(config, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as writer:
                yaml.safe_dump(isolated, writer, sort_keys=False)
        core = subprocess.Popen([mihomo, "-d", tmp, "-f", str(config)],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            start_by = time.monotonic() + 8
            pending = set(ports.values())
            while pending and core.poll() is None and time.monotonic() < start_by:
                for port in tuple(pending):
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=0.15):
                            pending.remove(port)
                    except OSError:
                        pass
                if pending:
                    time.sleep(0.05)
            if pending or core.poll() is not None:
                raise RuntimeError("临时 Mihomo 未能启动两条回环入口；检查核心版本及节点配置。")
            try:
                with ThreadPoolExecutor(max_workers=3) as executor:
                    for i in range(count):
                        if core.poll() is not None:
                            break
                        began = utc_now()
                        jobs = {key: executor.submit(probe, curl, url, ports.get(key), expected, timeout)
                                for key in ROUTES}
                        rows.append({"round": i + 1, "utc": began,
                                     **{key: result.result() for key, result in jobs.items()}})
                        if i + 1 < count:
                            time.sleep(interval)
            except KeyboardInterrupt:
                pass  # 已完成轮次仍然可以输出，汇总会标记未完成。
        finally:
            if core.poll() is None:
                core.terminate()
                try:
                    core.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    core.kill()
                    core.wait()
    return rows, transport


def main() -> int:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--profile", type=Path, required=True, help="现有 EdgeGuard Mihomo YAML（只读）")
    cli.add_argument("--mihomo", default="mihomo", help="已有的 Mihomo 核心名称或可执行文件路径")
    cli.add_argument("--node", choices=NODE_PAIRS, default="primary", help="主 VPS 或同机配对的备用 VPS")
    cli.add_argument("--url", type=valid_target, required=True, help="自己管理的 HTTPS 小响应端点")
    cli.add_argument("--status", type=int, default=200, help="预期的 HTTP 成功状态码；默认 200")
    cli.add_argument("--rounds", type=int, default=12, help="每轮并行三路；3–120 轮")
    cli.add_argument("--interval", type=float, default=10, help="前轮结束到下轮开始的间隔；1–120 秒")
    cli.add_argument("--timeout", type=float, default=8, help="单次 HTTPS 请求超时；1–20 秒")
    cli.add_argument("--threshold-ms", type=int, default=150, help="判定同轮速度差的门槛；10–10000 毫秒")
    cli.add_argument("--json", action="store_true", help="输出脱敏 JSON，包括逐轮结果")
    args = cli.parse_args()
    if not (3 <= args.rounds <= 120 and 1 <= args.interval <= 120 and 1 <= args.timeout <= 20
            and 200 <= args.status <= 299 and 10 <= args.threshold_ms <= 10000):
        cli.error("轮次、间隔、超时、HTTP 成功状态或时延门槛超出支持范围。")
    mihomo = shutil.which(args.mihomo)
    curl = shutil.which("curl.exe" if os.name == "nt" else "curl")
    started = utc_now()
    try:
        if not mihomo or not curl:
            raise RuntimeError("请安装 curl 并提供可执行的 Mihomo 核心。")
        with args.profile.open("rb") as stream:
            payload = stream.read(2 * 1024 * 1024 + 1)
        if len(payload) > 2 * 1024 * 1024:
            raise RuntimeError("客户端配置超过 2 MiB；请提供生成器的单份配置。")
        profile = yaml.safe_load(payload)
        rows, transport = capture(profile, args.node, mihomo, curl, args.url, args.rounds,
                                  args.interval, args.timeout, args.status)
    except (OSError, yaml.YAMLError, UnicodeError, KeyboardInterrupt):
        print("无法读取配置或启动采样；请检查本地文件和核心。", file=sys.stderr)
        return 2
    except (RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    result, code = summarize(rows, args.threshold_ms, args.rounds)
    report = {"schema": 1, "started_utc": started, "ended_utc": utc_now(), "node": args.node,
              "tcp_transport": transport, "expected_http": args.status, "requested_rounds": args.rounds,
              "interval_s": args.interval, "timeout_s": args.timeout, "threshold_ms": args.threshold_ms,
              **result, "rounds": rows}
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"采样 {len(rows)}/{args.rounds} 轮 · {transport.upper()} · UTC {started}")
        for name, entry in result["routes"].items():
            times = entry["median_ms"]
            median = f"{times:g} ms" if times is not None else "无"
            print(f"{ROUTE_LABELS[name]}：{entry['success']}/{entry['attempted']} 成功，中位总耗时 {median}。")
        if code == 2:
            print("采样不完整，不能判定本窗口正常。")
        for signal in result["signals"]:
            print(f"- {SIGNALS[signal]}")
        if code == 0:
            print("本窗口未观察到请求失败或持续配对时延差。")
        print("直连表示不经显式 HTTP 代理；系统 VPN、TUN 和路由仍可能影响比较。")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
