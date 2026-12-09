#!/usr/bin/env python3
"""在临时 Mihomo 上演练 UDP 中断、TCP 接管和 UDP 回切，并核对每次请求的真实路径。"""
import argparse
from base64 import b64encode
import http.client
import json
from pathlib import Path
import re
import secrets
import selectors
import shutil
import socket
import ssl
import sys
from threading import Event, Lock, Thread
import time

import yaml

from edgeguard_line import LOOPBACK, NODE_PAIRS, isolated_mihomo, read_profile, select_tunnels, target_url, utc_now


GROUP_NAMES = {"primary": "Auto-Failover", "backup": "Backup-Auto-Failover"}
LIMIT = 128 * 1024


class UdpGate:
    """只转发临时回环入口的 UDP，目的地固定为所选 Hysteria 2 地址。"""
    def __init__(self, host, port):
        self.target = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_DGRAM)[0][4]
        self.stop = Event()
        self.failed = Event()
        self.lock = Lock()
        self.blocked = False
        self.dropped = 0

    def __enter__(self):
        self.inlet = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            self.inlet.bind((LOOPBACK, 0))
            self.inlet.setblocking(False)
            self.port = self.inlet.getsockname()[1]
            self.thread = Thread(target=self.forward, name="edgeguard-udp-gate", daemon=True)
            self.thread.start()
            return self
        except BaseException:
            self.inlet.close()
            raise

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join(1)
        self.inlet.close()

    def cut(self, enabled):
        with self.lock:
            self.blocked = enabled
            return self.dropped

    def forward(self):
        peers = {}
        try:
            with selectors.DefaultSelector() as mux:
                mux.register(self.inlet, selectors.EVENT_READ)
                while not self.stop.is_set():
                    for entry, _ in mux.select(0.05):
                        try:
                            packet, addr = entry.fileobj.recvfrom(65535)
                            with self.lock:
                                if self.blocked:
                                    self.dropped += 1
                                elif entry.data:
                                    self.inlet.sendto(packet, entry.data)
                                elif addr[0] == LOOPBACK:
                                    if addr not in peers:
                                        if len(peers) >= 32:
                                            old = peers.pop(next(iter(peers)))
                                            mux.unregister(old)
                                            old.close()
                                        link = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                                        peers[addr] = link
                                        link.setblocking(False)
                                        link.connect(self.target)
                                        mux.register(link, selectors.EVENT_READ, addr)
                                    peers[addr].send(packet)
                        except (BlockingIOError, ConnectionResetError, ConnectionRefusedError):
                            continue
        except OSError:
            self.failed.set()
        finally:
            for link in peers.values():
                link.close()


def build_config(profile, node, ports, relay, target, status, token):
    pair, transport = select_tunnels(profile, node)
    udp, _ = pair
    if not isinstance(udp.get("sni"), str) or not udp["sni"]:
        raise ValueError("Hysteria 2 必须显式配置 TLS SNI，才能安全使用回环演练。")
    names = tuple(p["name"] for p in pair)
    group_name = GROUP_NAMES[node]
    groups = profile.get("proxy-groups")
    groups = [g for g in groups if isinstance(g, dict) and g.get("name") == group_name] if isinstance(groups, list) else []
    group = groups[0] if len(groups) == 1 else {}
    members = group.get("proxies")
    kind = group.get("type")
    interval, timeout = group.get("interval"), group.get("timeout", 5000)
    tolerance = group.get("tolerance", 0)
    lazy = group.get("lazy", True)
    if (kind not in ("fallback", "url-test") or not isinstance(members, list) or len(members) != 2 or
            any(not isinstance(m, str) for m in members) or set(members) != set(names) or
            type(interval) is not int or not 1 <= interval <= 600 or
            type(timeout) is not int or not 100 <= timeout <= 20000 or
            type(tolerance) is not int or not 0 <= tolerance <= 10000 or type(lazy) is not bool):
        raise ValueError("需要使用原生成配置中的双通道 fallback 或 url-test 策略组。")

    host = target.hostname or ""
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?", host, re.ASCII):
        raise ValueError("演练目标须使用 HTTPS 和 ASCII 域名。")
    try:
        socket.inet_pton(socket.AF_INET, host)
    except OSError:
        destination = f"DOMAIN,{host}"
    else:
        destination = f"IP-CIDR,{host}/32,no-resolve"
    udp.update(server=LOOPBACK, port=relay)
    udp.pop("ports", None)
    udp.pop("hop-interval", None)
    health = {"name": group_name, "type": kind, "proxies": members, "url": target.geturl(),
              "interval": interval, "timeout": timeout, "lazy": lazy, "expected-status": str(status)}
    if kind == "url-test":
        health["tolerance"] = tolerance
    return {
        "allow-lan": False, "bind-address": LOOPBACK, "mode": "rule", "log-level": "error",
        "mixed-port": ports["proxy"], "authentication": [f"rehearsal:{token}"],
        "external-controller": f"{LOOPBACK}:{ports['api']}", "secret": token,
        "unified-delay": profile.get("unified-delay") is True,
        "proxies": pair, "proxy-groups": [health],
        "rules": [f"AND,(({destination}),(DST-PORT,{target.port or 443})),{group_name}", "MATCH,REJECT"],
    }, {"mode": kind, "interval_s": interval, "health_timeout_ms": timeout, "lazy": lazy,
        "tolerance_ms": tolerance if kind == "url-test" else None, "tcp_transport": transport,
        "group": group_name, "names": names}


def api(port, token, path, timeout):
    conn = http.client.HTTPConnection(LOOPBACK, port, timeout=timeout)
    try:
        conn.request("GET", path, headers={"Authorization": "Bearer " + token})
        with conn.getresponse() as reply:
            raw = reply.read(LIMIT + 1)
            if reply.status == 200 and len(raw) <= LIMIT:
                payload = json.loads(raw)
                if isinstance(payload, dict):
                    return payload
    except (OSError, http.client.HTTPException, ValueError):
        pass
    finally:
        conn.close()
    return {}


def observed_route(records, source_port, group, names):
    if not isinstance(records, list):
        return None
    matches = []
    for item in records:
        meta = item.get("metadata") if isinstance(item, dict) else None
        if (isinstance(meta, dict) and meta.get("sourceIP") == LOOPBACK and
                str(meta.get("sourcePort")) == str(source_port)):
            matches.append(item.get("chains"))
    if len(matches) != 1 or not isinstance(matches[0], list) or len(matches[0]) != 2:
        return None
    for route, leaf in zip(("udp", "tcp"), names):
        if matches[0] in ([leaf, group], [group, leaf]):
            return route
    return None


def probe(ports, token, target, expected, context, meta, budget):
    end = time.monotonic() + budget
    path = target.path or "/"
    if target.query:
        path += "?" + target.query
    conn = http.client.HTTPSConnection(LOOPBACK, ports["proxy"], timeout=budget, context=context)
    secret = b64encode(f"rehearsal:{token}".encode("ascii")).decode("ascii")
    conn.set_tunnel(target.hostname, target.port or 443, {"Proxy-Authorization": "Basic " + secret})
    route = None
    try:
        conn.connect()
        source = conn.sock.getsockname()[1]
        # TLS 已成功，连接仍打开；用源端口把证据绑定到接下来实际读取的 HTTP 响应。
        remaining = end - time.monotonic()
        if remaining <= 0:
            return "timeout", None
        data = api(ports["api"], token, "/connections", min(remaining, 1))
        route = observed_route(data.get("connections"), source, meta["group"], meta["names"])
        remaining = end - time.monotonic()
        if remaining <= 0:
            return "timeout", route
        conn.sock.settimeout(remaining)
        conn.request("GET", path, headers={"Host": target.netloc, "Connection": "close",
                                         "Accept-Encoding": "identity"})
        with conn.getresponse() as reply:
            if reply.status != expected:
                return "unexpected_http", route
            if len(reply.read(LIMIT + 1)) > LIMIT:
                return "body_too_large", route
        if time.monotonic() > end:
            return "timeout", route
        return ("ok" if route else "route_unverified"), route
    except TimeoutError:
        return "timeout", route
    except ssl.SSLError:
        return "tls_error", route
    except (OSError, http.client.HTTPException):
        return "request_failed", route
    finally:
        conn.close()


def run_phase(expected, window, interval, sample, *, clock=time.monotonic, sleep=time.sleep):
    start = clock()
    first = None
    attempts = []
    while (remaining := window - (clock() - start)) > 0:
        status, route = sample(remaining)
        elapsed = round((clock() - start) * 1000)
        attempts.append({"elapsed_ms": elapsed, "route": route, "status": status})
        if status == "ok" and route == expected and elapsed <= window * 1000:
            if first is not None:
                return {"expected": expected, "confirmed": True, "first_ms": first,
                        "confirmed_ms": elapsed, "attempts": attempts}
            first = elapsed
        else:
            first = None
        if status == "local_unavailable":
            break
        sleep(min(interval, max(0, window - (clock() - start))))
    return {"expected": expected, "confirmed": False, "first_ms": None,
            "confirmed_ms": None, "attempts": attempts}


def phase_result(phases, dropped):
    if any(a["status"] == "local_unavailable" for p in phases.values() for a in p["attempts"]):
        return "incomplete", "local_unavailable", 2
    for phase, reason in (("baseline", "baseline_not_udp"), ("cut", "tcp_not_observed"),
                          ("restored", "udp_return_not_observed")):
        result = phases.get(phase)
        if not result:
            return "incomplete", "phase_missing", 2
        if not result["confirmed"]:
            if any(a["status"] == "route_unverified" for a in result["attempts"]):
                return "incomplete", "route_unverified", 2
            return "not_observed", reason, 1
        if phase == "cut" and not dropped:
            return "incomplete", "no_udp_drop_observed", 2
    return "verified", "all_phases_verified", 0


def rehearse(profile, args, mihomo, target):
    pair, _ = select_tunnels(profile, args.node)
    udp = pair[0]
    port = udp.get("port")
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("配置缺少可用于演练的 Hysteria 2 固定 UDP 端口。")
    token = secrets.token_urlsafe(24)
    started = utc_now()
    context = ssl.create_default_context()
    phases = {}
    dropped = 0
    with UdpGate(udp["server"], port) as gate, isolated_mihomo(
        mihomo, ("proxy", "api"),
        lambda ports: build_config(profile, args.node, ports, gate.port, target, args.status, token),
    ) as (ports, meta, core):
        data = api(ports["api"], token, "/version", 2)
        version = data.get("version", "")
        if not isinstance(version, str) or not re.fullmatch(r"v[0-9.]{3,18}(?:-[a-zA-Z0-9-]{1,20})?", version):
            raise RuntimeError("无法核对临时 Mihomo 的只读控制器。")

        def sample(available):
            if gate.failed.is_set() or core.poll() is not None:
                return "local_unavailable", None
            return probe(ports, token, target, args.status, context, meta, min(available, args.probe_timeout))

        phases["baseline"] = run_phase("udp", args.phase_timeout, args.interval, sample)
        if phases["baseline"]["confirmed"]:
            before = gate.cut(True)
            try:
                phases["cut"] = run_phase("tcp", args.phase_timeout, args.interval, sample)
            finally:
                dropped = gate.cut(False) - before
            phases["restored"] = run_phase("udp", args.phase_timeout, args.interval, sample)
    verdict, reason, code = phase_result(phases, dropped)
    return {"schema": 1, "started_utc": started, "ended_utc": utc_now(), "node": args.node,
            "core_version": version, "expected_http": args.status, "phase_timeout_s": args.phase_timeout,
            "probe_timeout_s": args.probe_timeout, "interval_s": args.interval, "blocked_udp_datagrams": dropped,
            "policy": {k: v for k, v in meta.items() if k not in ("group", "names")},
            "verdict": verdict, "reason": reason, "phases": phases}, code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, type=Path, help="EdgeGuard 生成的 Mihomo YAML（只读）")
    parser.add_argument("--mihomo", default="mihomo", help="本机 Mihomo 核心名称或路径")
    parser.add_argument("--node", choices=NODE_PAIRS, default="primary", help="选择同一 VPS 上的两条通道")
    parser.add_argument("--url", required=True, help="自己管理的 HTTPS 小响应端点（不跟随重定向）")
    parser.add_argument("--status", default=200, type=int, help="预期 HTTP 状态，默认 200")
    parser.add_argument("--phase-timeout", default=45, type=float, help="每阶段最多观察多少秒（5–180）")
    parser.add_argument("--probe-timeout", default=4, type=float, help="单次请求预算秒数（1–10）")
    parser.add_argument("--interval", default=2, type=float, help="请求完成后等候秒数（1–10）")
    parser.add_argument("--json", action="store_true", help="输出脱敏 JSON")
    args = parser.parse_args()
    if not (200 <= args.status <= 299 and 5 <= args.phase_timeout <= 180
            and 1 <= args.probe_timeout <= 10 and 1 <= args.interval <= 10):
        parser.error("HTTP 状态、阶段窗口、请求时限或间隔超出范围。")
    try:
        mihomo = shutil.which(args.mihomo)
        if not mihomo:
            raise RuntimeError("请提供可执行的 Mihomo 核心。")
        target = target_url(args.url)
        if not args.url.isascii():
            raise ValueError("请对 HTTPS 目标 URL 使用 ASCII 域名以及百分号编码。")
        report, code = rehearse(read_profile(args.profile), args, mihomo, target)
    except (OSError, yaml.YAMLError, UnicodeError, KeyboardInterrupt):
        print("演练已停止或读取失败，未给出通过结论。", file=sys.stderr)
        return 2
    except (ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"演练结果：{report['verdict']}（{report['reason']}）")
        for phase, item in report["phases"].items():
            detail = f"首次 {item['first_ms']} ms，确认 {item['confirmed_ms']} ms" if item["confirmed"] else "未确认"
            print(f"  {phase} / {item['expected']}：{detail}，请求 {len(item['attempts'])} 次。")
        print(f"本机拦截 UDP 数据报：{report['blocked_udp_datagrams']}；仅验证新建请求。")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
