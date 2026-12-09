#!/usr/bin/env python3
"""EdgeGuard-Proxy Offline Local Client Diagnostic Dashboard & TUI (Zero Dependencies).

Connects locally to your running Clash Verge Rev (Windows Named Pipe / Unix socket / TCP),
Mihomo, or Sing-box (`experimental.clash_api`) to visualize:
  - Active transport & Auto-Failover / Multi-Node state (Hysteria 2 vs TCP 443 fallback)
  - Live AI & anti-fraud connection audit against all 77 curated domains (instant leak alert)
  - Live RX/TX traffic counters, active connection counts & proxy latency
  - One-click on-demand zero-leak self-check (FakeIP, Egress IPv4, IPv6 AAAA/literal block, UDP STUN)

Security & Privacy Design:
  - Strictly binds ONLY to `127.0.0.1` (refuses 0.0.0.0, LAN IPs, and public IPs).
  - 100% offline, self-contained HTML/CSS/JS (zero external CDNs/fonts/analytics).
  - Random 192-bit CSRF token protects mutating POST `/api/audit` requests.
  - Never echoes Clash API bearer secrets or raw Windows pipe hashes to UI/logs.
"""

import argparse
from functools import partial
import hmac
import html
import ipaddress
import json
import os
import secrets
import socket
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent

AI_CANARY_DOMAINS = [
    "claude.ai",
    "anthropic.com",
    "chatgpt.com",
    "openai.com",
    "challenges.cloudflare.com",
    "sift.com",
    "fingerprint.com",
    "datadoghq.com",
    "api.stripe.com",
    "brandnew-unknown-canary-2026.org",
]


def load_canonical_ai_domains() -> list[str]:
    domains: list[str] = []
    seen: set[str] = set()
    for rel in ("rulesets/ai-core.yaml", "rulesets/ai-antifraud.yaml"):
        p = ROOT / rel
        if not p.is_file():
            continue
        for line in p.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s.startswith("- '") or s.startswith('- "'):
                entry = s[2:].strip().strip("'\"")
                if entry.startswith("+."):
                    entry = entry[2:]
                if entry and entry not in seen:
                    seen.add(entry)
                    domains.append(entry)
    return domains or ["claude.ai", "anthropic.com", "chatgpt.com", "openai.com", "sift.com", "stripe.com"]


def validate_loopback_bind(host: str) -> str:
    try:
        ip = ipaddress.ip_address(host.strip())
    except ValueError as exc:
        raise ValueError(f"Invalid bind IP: {host!r} (only 127.0.0.1 is permitted)") from exc
    if str(ip) != "127.0.0.1":
        raise ValueError(f"Refusing non-loopback bind `{host}`. Dashboard must bind strictly to `127.0.0.1`.")
    return "127.0.0.1"


def _decode_chunked_body(raw: bytes) -> bytes:
    out = bytearray()
    pos = 0
    while pos < len(raw):
        nl = raw.find(b"\r\n", pos)
        if nl == -1:
            break
        size_hex = raw[pos:nl].split(b";", 1)[0].strip()
        if not size_hex:
            break
        size = int(size_hex, 16)
        pos = nl + 2
        if size == 0:
            break
        out.extend(raw[pos : pos + size])
        pos += size + 2
    return bytes(out)


def _parse_http_json_response(raw_bytes: bytes) -> dict[str, Any]:
    sep = raw_bytes.find(b"\r\n\r\n")
    if sep == -1:
        raise RuntimeError("Malformed HTTP response from local IPC socket/pipe")
    hdr_text = raw_bytes[:sep].decode("iso-8859-1", errors="replace")
    body = raw_bytes[sep + 4 :]
    first_line = hdr_text.splitlines()[0] if hdr_text else ""
    parts = first_line.split()
    code = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 500
    if code >= 400:
        raise RuntimeError(f"Controller HTTP {code}")
    if "transfer-encoding: chunked" in hdr_text.lower():
        body = _decode_chunked_body(body)
    return json.loads(body.decode("utf-8", errors="replace"))


class ControllerClient:
    """Zero-dependency HTTP client talking to Clash/Mihomo/Sing-box via TCP, Windows Named Pipe, or Unix socket."""

    def __init__(self, mode: str, target: str, secret: str = "", timeout: float = 4.0) -> None:
        self.mode = mode  # "http", "winpipe", "unix"
        self.target = target
        self.secret = secret
        self.timeout = timeout

    @property
    def display_endpoint(self) -> str:
        if self.mode == "winpipe":
            return "windows-named-pipe://verge-mihomo"
        if self.mode == "unix":
            return f"unix://{Path(self.target).name}"
        return self.target

    def get_json(self, path: str) -> dict[str, Any]:
        if self.mode == "http":
            url = self.target.rstrip("/") + path
            headers = {"Accept": "application/json"}
            if self.secret:
                headers["Authorization"] = f"Bearer {self.secret}"
            req = urllib.request.Request(url, headers=headers, method="GET")
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8", errors="replace"))

        auth_hdr = f"Authorization: Bearer {self.secret}\r\n" if self.secret else ""
        raw_req = f"GET {path} HTTP/1.1\r\nHost: localhost\r\n{auth_hdr}Connection: close\r\n\r\n".encode("ascii")

        if self.mode == "winpipe":
            with open(self.target, "r+b", buffering=0) as pipe:
                pipe.write(raw_req)
                chunks: list[bytes] = []
                while True:
                    try:
                        chunk = pipe.read(65536)
                    except OSError:
                        break
                    if not chunk:
                        break
                    chunks.append(chunk)
                    if len(b"".join(chunks)) > 4 * 1024 * 1024:
                        break
                return _parse_http_json_response(b"".join(chunks))

        if self.mode == "unix" and hasattr(socket, "AF_UNIX"):
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(self.timeout)
            try:
                sock.connect(self.target)
                sock.sendall(raw_req)
                chunks = []
                while True:
                    chunk = sock.recv(65536)
                    if not chunk:
                        break
                    chunks.append(chunk)
                return _parse_http_json_response(b"".join(chunks))
            finally:
                sock.close()

        raise RuntimeError(f"Unsupported controller mode: {self.mode}")


def discover_controller(api_url: str = "", secret: str = "") -> ControllerClient | None:
    """Auto-discover local Clash Verge Rev (Named Pipe / Unix socket), Mihomo, or Sing-box Clash API."""
    if api_url:
        c = ControllerClient("http", api_url, secret=secret)
        try:
            c.get_json("/version")
            return c
        except Exception:
            return c

    # 1. Windows Clash Verge Rev Named Pipe
    if os.name == "nt":
        try:
            for name in sorted(os.listdir(r"\\.\pipe\\")):
                if name.lower().startswith("verge-mihomo"):
                    c = ControllerClient("winpipe", r"\\.\pipe\\" + name, secret=secret)
                    try:
                        c.get_json("/version")
                        return c
                    except Exception:
                        pass
        except OSError:
            pass
    else:
        # 2. Unix domain sockets (macOS / Linux Clash Verge Rev)
        for sock_path in ("/tmp/verge/verge-mihomo.sock", "/tmp/clash-verge-mihomo.sock", "/var/tmp/verge-mihomo.sock"):
            if Path(sock_path).exists():
                c = ControllerClient("unix", sock_path, secret=secret)
                try:
                    c.get_json("/version")
                    return c
                except Exception:
                    pass

    # 3. Standard local TCP ports (Clash Verge 9097, Mihomo/Sing-box 9090)
    for port in (9097, 9090):
        c = ControllerClient("http", f"http://127.0.0.1:{port}", secret=secret, timeout=1.5)
        try:
            c.get_json("/version")
            return c
        except Exception:
            pass

    return None


def domain_matches_suffix(host: str, suffixes: list[str]) -> bool:
    h = host.strip().lower().rstrip(".")
    if not h:
        return False
    for suf in suffixes:
        if h == suf or h.endswith("." + suf):
            return True
    return False


def audit_connections(connections_payload: dict[str, Any], ai_domains: list[str]) -> dict[str, Any]:
    """Audit live Mihomo/Sing-box `/connections` for any AI/anti-fraud domain leaking to DIRECT."""
    conns = connections_payload.get("connections") or []
    ai_protected: list[dict[str, str]] = []
    ai_leaks: list[dict[str, str]] = []
    ai_unknown: list[dict[str, str]] = []
    total_tcp = 0
    total_udp = 0

    for c in conns:
        if not isinstance(c, dict):
            continue
        meta = c.get("metadata") or {}
        net = str(meta.get("network", "")).lower()
        if net == "tcp":
            total_tcp += 1
        elif net == "udp":
            total_udp += 1

        host = str(meta.get("host") or meta.get("sniffHost") or "").strip().lower()
        route = c.get("chains")
        chains = [ch.strip() for ch in route if isinstance(ch, str) and ch.strip()] if isinstance(route, list) else []
        rule = str(c.get("rule", ""))
        proc = str(meta.get("process") or "")

        if domain_matches_suffix(host, ai_domains):
            is_direct = any(ch.upper() == "DIRECT" for ch in chains)
            item = {
                "host": host,
                "network": net or "tcp",
                "chains": " -> ".join(reversed(chains)) if chains else "unknown",
                "rule": rule,
                "process": proc,
            }
            if is_direct:
                ai_leaks.append(item)
            elif not chains:
                ai_unknown.append(item)
            else:
                ai_protected.append(item)

    return {
        "connections_total": len(conns),
        "tcp_count": total_tcp,
        "udp_count": total_udp,
        "upload_total_mb": round(float(connections_payload.get("uploadTotal", 0)) / 1_048_576.0, 2),
        "download_total_mb": round(float(connections_payload.get("downloadTotal", 0)) / 1_048_576.0, 2),
        "ai_protected_count": len(ai_protected),
        "ai_leak_count": len(ai_leaks),
        "ai_unknown_count": len(ai_unknown),
        "ai_protected": ai_protected[:25],
        "ai_leaks": ai_leaks[:25],
        "ai_unknown": ai_unknown[:25],
    }


def collect_snapshot(client: ControllerClient | None, ai_domains: list[str]) -> dict[str, Any]:
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    if client is None:
        return {
            "connected": False,
            "timestamp": ts,
            "endpoint": "not-found",
            "error": "No running Clash Verge / Mihomo / Sing-box controller detected. Pass --api-url http://127.0.0.1:9090 or start your client.",
            "groups": {},
            "nodes": {},
            "traffic": audit_connections({}, ai_domains),
        }

    try:
        ver = client.get_json("/version")
        proxies_raw = client.get_json("/proxies").get("proxies", {})
        conns_raw = client.get_json("/connections")
        cfg_raw = {}
        try:
            cfg_raw = client.get_json("/configs")
        except Exception:
            pass

        groups: dict[str, dict[str, Any]] = {}
        preferred_groups = ("Auto-Failover", "Multi-Node-Failover", "Backup-Auto-Failover", "Multi-Node-Auto", "AI", "PROXY")
        for gname in preferred_groups:
            if gname in proxies_raw:
                g = proxies_raw[gname]
                groups[gname] = {
                    "type": g.get("type", ""),
                    "now": g.get("now", ""),
                    "all": g.get("all", []),
                }
        # Also include any custom-named Fallback / URLTest groups (e.g. localized failover groups)
        for gname, g in sorted(proxies_raw.items()):
            if gname in groups or gname == "GLOBAL":
                continue
            gtype = str(g.get("type", ""))
            if gtype.lower() in ("fallback", "urltest"):
                groups[gname] = {
                    "type": gtype,
                    "now": g.get("now", ""),
                    "all": g.get("all", []),
                }

        node_stats: dict[str, dict[str, Any]] = {}
        for pname, pinfo in sorted(proxies_raw.items()):
            ptype = str(pinfo.get("type", ""))
            if ptype.lower() in ("hysteria2", "vless", "vmess", "trojan", "shadowsocks"):
                hist = pinfo.get("history") or []
                last_delay = hist[-1].get("delay", 0) if hist and isinstance(hist[-1], dict) else 0
                node_stats[pname] = {
                    "type": ptype,
                    "alive": bool(pinfo.get("alive", True)),
                    "delay_ms": int(last_delay or 0),
                }

        traffic = audit_connections(conns_raw, ai_domains)
        return {
            "connected": True,
            "timestamp": ts,
            "endpoint": client.display_endpoint,
            "core_version": str(ver.get("version", "unknown")),
            "mode": str(cfg_raw.get("mode", "unknown")),
            "groups": groups,
            "nodes": node_stats,
            "traffic": traffic,
        }
    except Exception as exc:
        return {
            "connected": False,
            "timestamp": ts,
            "endpoint": client.display_endpoint,
            "error": f"Failed to query controller: {type(exc).__name__}",
            "groups": {},
            "nodes": {},
            "traffic": audit_connections({}, ai_domains),
        }


def _stun_probe_host(stun_host: str = "stun.cloudflare.com", stun_port: int = 3478, timeout: float = 4.0) -> str | None:
    magic = 0x2112A442
    txid = os.urandom(12)
    req = struct.pack("!HHI12s", 0x0001, 0, magic, txid)
    try:
        stun_ip = socket.gethostbyname(stun_host)
    except OSError:
        return None
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(req, (stun_ip, stun_port))
        data, _ = sock.recvfrom(2048)
    except OSError:
        return None
    finally:
        sock.close()
    if len(data) < 20:
        return None
    pos = 20
    while pos + 4 <= len(data):
        atype, alen = struct.unpack("!HH", data[pos : pos + 4])
        aval = data[pos + 4 : pos + 4 + alen]
        pos += 4 + ((alen + 3) // 4) * 4
        if atype == 0x0020 and len(aval) >= 8 and aval[1] == 0x01:
            xip = struct.unpack("!I", aval[4:8])[0] ^ magic
            return socket.inet_ntoa(struct.pack("!I", xip))
        if atype == 0x0001 and len(aval) >= 8 and aval[1] == 0x01:
            return socket.inet_ntoa(aval[4:8])
    return None


def run_quick_leak_audit(expected_vps_ip: str = "") -> dict[str, Any]:
    """Run a fast, self-contained client zero-leak verification suite locally."""
    curl_exe = "curl.exe" if os.name == "nt" else "curl"

    # 1. AI FakeIP check
    fake_ok = 0
    fake_leaks: list[str] = []
    for dom in AI_CANARY_DOMAINS:
        try:
            ip = socket.gethostbyname(dom)
            if ip.startswith("198.18."):
                fake_ok += 1
            else:
                fake_leaks.append(f"{dom}={ip}")
        except OSError:
            fake_leaks.append(f"{dom}=ERR")

    # 2. Egress IPv4 trace
    egress_ip = ""
    egress_loc = ""
    try:
        p = subprocess.run([curl_exe, "-fsS", "--max-time", "8", "https://claude.ai/cdn-cgi/trace"], capture_output=True, text=True, timeout=10)
        if p.returncode == 0:
            kv = dict(line.split("=", 1) for line in p.stdout.splitlines() if "=" in line)
            egress_ip = kv.get("ip", "")
            egress_loc = kv.get("loc", "")
    except Exception:
        pass

    # 3. IPv6 AAAA & literal block
    aaaa_blocked = True
    resolver_unavailable = False
    for h in ("claude.ai", "api6.ipify.org"):
        try:
            socket.getaddrinfo(h, 443, socket.AF_INET6)
            aaaa_blocked = False
        except socket.gaierror as exc:
            if exc.errno not in (socket.EAI_NONAME, getattr(socket, "EAI_NODATA", socket.EAI_NONAME)):
                resolver_unavailable = True

    lit_v6_status = "unavailable"
    try:
        v6p = subprocess.run(
            [curl_exe, "-6", "-k", "--max-time", "3", "-sS", "https://[2606:4700:4700::1111]/cdn-cgi/trace"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        lit_v6_status = {0: "IPV6_LITERAL_LEAK", 7: "could not connect"}.get(v6p.returncode, "unavailable")
    except (OSError, subprocess.TimeoutExpired):
        pass

    # 4. UDP STUN reflection (retry across two well-known STUN servers for resilience under UDP jitter)
    stun_ip = ""
    for stun_host, stun_port in (("stun.cloudflare.com", 3478), ("stun.l.google.com", 19302)):
        for _ in range(2):
            res = _stun_probe_host(stun_host, stun_port, timeout=3.0)
            if res:
                stun_ip = res
                break
        if stun_ip:
            break
    stun_matches_egress = bool(stun_ip and egress_ip and stun_ip == egress_ip)
    if expected_vps_ip:
        egress_ok = egress_ip == expected_vps_ip
        stun_ok = stun_ip == expected_vps_ip
    else:
        egress_ok = bool(egress_ip)
        stun_ok = stun_matches_egress

    checks = [
        {
            "name": "AI Canary FakeIP Enforcement",
            "pass": len(fake_leaks) == 0,
            "detail": f"{fake_ok}/{len(AI_CANARY_DOMAINS)} FakeIP (leaks={fake_leaks or 'none'})",
        },
        {
            "name": "Claude HTTPS Egress IPv4",
            "pass": egress_ok,
            "detail": f"ip={egress_ip or 'timeout'} loc={egress_loc or 'n/a'}",
        },
        {
            "name": "IPv6 AAAA DNS Block",
            "pass": aaaa_blocked and not resolver_unavailable,
            "detail": ("AAAA_LEAK_DETECTED" if not aaaa_blocked else
                       "resolver unavailable" if resolver_unavailable else "no address returned"),
        },
        {
            "name": "Literal IPv6 Packet Block",
            "pass": lit_v6_status == "could not connect",
            "detail": lit_v6_status,
        },
        {
            "name": "UDP STUN / WebRTC Parity",
            "pass": stun_ok,
            "detail": f"stun_ip={stun_ip or 'timeout'} (matches_egress={stun_matches_egress})",
        },
    ]
    return {
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "all_pass": all(c["pass"] for c in checks),
        "checks": checks,
    }


def render_tui(snap: dict[str, Any], audit: dict[str, Any] | None = None) -> str:
    lines = [
        "======================================================================",
        f"  EdgeGuard-Proxy Local Diagnostic TUI   [{snap.get('timestamp', '')}]",
        "======================================================================",
    ]
    if not snap.get("connected"):
        lines.append(f"  Controller : DISCONNECTED ({snap.get('endpoint')})")
        lines.append(f"  Detail     : {snap.get('error', '')}")
    else:
        lines.append(
            f"  Controller : CONNECTED ({snap.get('endpoint')}) | Core={snap.get('core_version')} | Mode={snap.get('mode')}"
        )
        lines.append("  Routing Groups:")
        for gname, ginfo in snap.get("groups", {}).items():
            lines.append(f"    - {gname:<20} -> {ginfo.get('now', 'n/a')} ({ginfo.get('type', '')})")
        if snap.get("nodes"):
            lines.append("  Outbound Nodes:")
            for nname, ninfo in snap["nodes"].items():
                lines.append(
                    f"    - {nname:<24} [{ninfo['type']:<10}] alive={ninfo['alive']} delay={ninfo['delay_ms']}ms"
                )
        tr = snap.get("traffic", {})
        unknown = tr.get("ai_unknown_count", 0)
        leak_banner = f"{tr.get('ai_leak_count', 0)} direct connection(s) observed; {unknown} routes unknown"
        lines.append(
            f"  Live Traffic : {tr.get('connections_total', 0)} conns "
            f"(TCP={tr.get('tcp_count', 0)}, UDP={tr.get('udp_count', 0)}) | "
            f"DL={tr.get('download_total_mb', 0):.2f} MB | UL={tr.get('upload_total_mb', 0):.2f} MB"
        )
        lines.append(
            f"  AI Leak Audit: {tr.get('ai_protected_count', 0)} protected active AI conn(s) | Status: {leak_banner}"
        )
        for lk in tr.get("ai_leaks", []):
            lines.append(f"    [LEAK!] {lk['host']} via {lk['chains']} (rule={lk['rule']}, proc={lk['process']})")

    if audit is not None:
        lines.append("----------------------------------------------------------------------")
        lines.append(f"  On-Demand Zero-Leak Self-Check: {'ALL PASSED' if audit['all_pass'] else 'ISSUES FOUND'}")
        for chk in audit["checks"]:
            tag = "PASS" if chk["pass"] else "FAIL"
            lines.append(f"    [{tag}] {chk['name']:<30} : {chk['detail']}")

    lines.append("======================================================================")
    return "\n".join(lines)


def build_dashboard_html(csrf_token: str) -> str:
    safe_token = html.escape(csrf_token)
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>EdgeGuard-Proxy Local Diagnostic Dashboard</title>
<style>
  :root {{
    --bg: #0b1020; --card: #121a2f; --border: #23304f;
    --text: #e6edf7; --muted: #93a4c3; --ok: #22c55e; --warn: #f59e0b; --bad: #ef4444; --accent: #38bdf8;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: system-ui, -apple-system, Segoe UI, sans-serif; background: var(--bg); color: var(--text); padding: 24px; }}
  .wrap {{ max-width: 1080px; margin: 0 auto; }}
  header {{ display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; margin-bottom: 20px; }}
  h1 {{ margin: 0; font-size: 1.45rem; letter-spacing: .3px; }}
  .sub {{ color: var(--muted); font-size: .88rem; margin-top: 4px; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 16px; margin-bottom: 18px; }}
  .card {{ background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 16px; }}
  .card h2 {{ margin: 0 0 12px; font-size: .95rem; color: var(--muted); text-transform: uppercase; letter-spacing: .6px; }}
  .pill {{ display: inline-block; padding: 3px 10px; border-radius: 999px; font-size: .78rem; font-weight: 600; }}
  .ok {{ background: rgba(34,197,94,.16); color: var(--ok); }}
  .bad {{ background: rgba(239,68,68,.18); color: var(--bad); }}
  .warn {{ background: rgba(245,158,11,.18); color: var(--warn); }}
  .kv {{ display: flex; justify-content: space-between; padding: 6px 0; border-bottom: 1px solid rgba(255,255,255,.05); font-size: .9rem; }}
  .kv:last-child {{ border-bottom: none; }}
  .mono {{ font-family: ui-monospace, SFMono-Regular, Consolas, monospace; }}
  button {{ background: var(--accent); color: #041320; border: none; border-radius: 8px; padding: 9px 16px; font-weight: 700; cursor: pointer; }}
  button:disabled {{ opacity: .55; cursor: wait; }}
  table {{ width: 100%; border-collapse: collapse; font-size: .86rem; }}
  th, td {{ text-align: left; padding: 8px 6px; border-bottom: 1px solid rgba(255,255,255,.06); }}
  th {{ color: var(--muted); font-weight: 600; }}
  footer {{ color: var(--muted); font-size: .8rem; margin-top: 18px; text-align: center; }}
  @media (max-width: 560px) {{
    body {{ padding: 16px; }}
    #aiTable th:nth-child(n+4), #aiTable td:nth-child(n+4) {{ display: none; }}
    #aiTable td:nth-child(2) {{ overflow-wrap: anywhere; }}
    #aiTable .pill {{ white-space: nowrap; }}
  }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
    <h1>EdgeGuard-Proxy 本地诊断看板</h1>
      <div class="sub mono" id="meta">正在连接本地代理内核...</div>
    </div>
    <div>
      <button id="auditBtn" onclick="runAudit()">运行网络自检</button>
    </div>
  </header>

  <div class="grid">
    <div class="card">
      <h2>策略组与故障切换状态</h2>
      <div id="groups">加载中...</div>
    </div>
    <div class="card">
      <h2>出站节点延迟</h2>
      <div id="nodes">加载中...</div>
    </div>
    <div class="card">
      <h2>实时流量与连接状态</h2>
      <div id="traffic">加载中...</div>
    </div>
  </div>

  <div class="card" style="margin-bottom:18px">
    <h2>自检报告（FakeIP / 出口 / IPv6 / STUN）</h2>
    <div id="auditBox" class="sub">状态页只读取本机控制器。运行网络自检会向 DNS、HTTPS 和 STUN 测试端点发起请求。</div>
  </div>

  <div class="card">
    <h2>项目规则命中的活跃连接</h2>
    <div id="aiTable" class="sub">加载中...</div>
  </div>

  <footer>网页由本机回环地址提供 · 每 5 秒刷新控制器状态</footer>
</div>
<script>
const CSRF_TOKEN = "{safe_token}";
function esc(s) {{ return String(s).replace(/[&<>"']/g, m => ({{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}})[m]); }}

function clearReadings() {{
  document.getElementById("groups").textContent = "未取得本地内核状态";
  document.getElementById("nodes").textContent = "-";
  document.getElementById("traffic").textContent = "-";
  document.getElementById("aiTable").textContent = "连接数据暂不可用";
}}

async function refresh() {{
  try {{
    const r = await fetch("/api/status", {{ cache: "no-store" }});
    const d = await r.json();
    const meta = document.getElementById("meta");
    if (!d.connected) {{
      meta.innerHTML = `<span class="pill bad">DISCONNECTED</span> ${{esc(d.error || d.endpoint)}}`;
      clearReadings();
      return;
    }}
    meta.innerHTML = `<span class="pill ok">CONNECTED</span> ${{esc(d.endpoint)}} · Core ${{esc(d.core_version)}} · Mode=${{esc(d.mode)}} · ${{esc(d.timestamp)}}`;

    const gEntries = Object.entries(d.groups || {{}});
    document.getElementById("groups").innerHTML = gEntries.length
      ? gEntries.map(([k, v]) => `<div class="kv"><span>${{esc(k)}}</span><span class="mono">${{esc(v.now || "-")}}</span></div>`).join("")
      : `<div class="sub">未发现 EdgeGuard 策略组</div>`;

    const nEntries = Object.entries(d.nodes || {{}});
    document.getElementById("nodes").innerHTML = nEntries.length
      ? nEntries.map(([k, v]) => `<div class="kv"><span>${{esc(k)}}</span><span class="mono">${{v.delay_ms}} ms</span></div>`).join("")
      : `<div class="sub">暂无出站节点数据</div>`;

    const tr = d.traffic || {{}};
    const leakBadge = tr.ai_leak_count > 0
      ? `<span class="pill bad">${{tr.ai_leak_count}} 条观察到直连</span>`
      : `<span class="pill ${{tr.ai_unknown_count > 0 ? 'warn' : 'ok'}}">未观察到直连</span>`;
    document.getElementById("traffic").innerHTML = `
      <div class="kv"><span>AI 泄露审计</span><span>${{leakBadge}}</span></div>
      <div class="kv"><span>已识别非直连 / 路由未知</span><span class="mono">${{tr.ai_protected_count || 0}} / ${{tr.ai_unknown_count || 0}}</span></div>
      <div class="kv"><span>活跃总连接</span><span class="mono">${{tr.connections_total || 0}} (TCP ${{tr.tcp_count || 0}} / UDP ${{tr.udp_count || 0}})</span></div>
      <div class="kv"><span>累计下行 / 上行</span><span class="mono">${{tr.download_total_mb || 0}} MB / ${{tr.upload_total_mb || 0}} MB</span></div>`;

    const rows = [...(tr.ai_leaks || []).map(x => ({{...x, state: "直连", tone: "bad"}})),
      ...(tr.ai_protected || []).map(x => ({{...x, state: "非直连", tone: "ok"}})),
      ...(tr.ai_unknown || []).map(x => ({{...x, state: "未知", tone: "warn"}}))];
    if (!rows.length) {{
      document.getElementById("aiTable").innerHTML = `<div class="sub">当前暂无活跃的 AI / 风控域连接（打开 Claude / ChatGPT 页面后将实时展示）。</div>`;
    }} else {{
      document.getElementById("aiTable").innerHTML = `<table><thead><tr><th>状态</th><th>域名</th><th>链路</th><th>命中规则</th><th>进程</th></tr></thead><tbody>` +
        rows.map(x => `<tr><td><span class="pill ${{x.tone}}">${{x.state}}</span></td><td class="mono">${{esc(x.host)}}</td><td class="mono">${{esc(x.chains)}}</td><td class="mono">${{esc(x.rule)}}</td><td class="mono">${{esc(x.process || '-')}}</td></tr>`).join("") +
        `</tbody></table>`;
    }}
  }} catch (e) {{
    clearReadings();
    document.getElementById("meta").textContent = "刷新失败: " + e;
  }}
}}

async function runAudit() {{
  const btn = document.getElementById("auditBtn");
  const box = document.getElementById("auditBox");
  btn.disabled = true;
  box.textContent = "正在执行 FakeIP / 出口 IPv4 / IPv6 阻断 / UDP STUN 自检（约 3-6 秒）...";
  try {{
    const r = await fetch("/api/audit", {{
      method: "POST",
      headers: {{ "X-EdgeGuard-Token": CSRF_TOKEN }},
    }});
    const d = await r.json();
    const overall = d.all_pass ? `<span class="pill ok">ALL CHECKS PASSED</span>` : `<span class="pill bad">ISSUES FOUND</span>`;
    box.innerHTML = `<div style="margin-bottom:10px">${{overall}} <span class="sub mono">${{esc(d.timestamp)}}</span></div>` +
      d.checks.map(c => `<div class="kv"><span><span class="pill ${{c.pass ? 'ok' : 'bad'}}">${{c.pass ? 'PASS' : 'FAIL'}}</span> ${{esc(c.name)}}</span><span class="mono">${{esc(c.detail)}}</span></div>`).join("");
  }} catch (e) {{
    box.textContent = "自检失败: " + e;
  }} finally {{
    btn.disabled = false;
  }}
}}

refresh();
setInterval(refresh, 5000);
</script>
</body>
</html>
"""


def create_dashboard_server(
    bind_host: str,
    port: int,
    client: ControllerClient | None,
    ai_domains: list[str],
    expected_vps_ip: str = "",
    rediscover=None,
) -> tuple[ThreadingHTTPServer, str]:
    safe_host = validate_loopback_bind(bind_host)
    csrf_token = secrets.token_urlsafe(24)
    index_html = build_dashboard_html(csrf_token).encode("utf-8")

    class DashHandler(BaseHTTPRequestHandler):
        server_version = "EdgeGuard-Dash"
        sys_version = ""

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _send_bytes(self, code: int, body: bytes, content_type: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Security-Policy", "default-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store, no-cache, max-age=0")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            nonlocal client
            path = urllib.parse.urlsplit(self.path).path
            if path == "/" or path == "/index.html":
                self._send_bytes(200, index_html, "text/html; charset=utf-8")
                return
            if path == "/api/status":
                if client is None:
                    client = (rediscover or discover_controller)()
                snap = collect_snapshot(client, ai_domains)
                if not snap["connected"]:
                    client = None  # 下次刷新时重试控制器发现。
                self._send_bytes(200, json.dumps(snap, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
                return
            self._send_bytes(404, b'{"error":"not_found"}', "application/json; charset=utf-8")

        def do_POST(self) -> None:  # noqa: N802
            path = urllib.parse.urlsplit(self.path).path
            if path != "/api/audit":
                self._send_bytes(404, b'{"error":"not_found"}', "application/json; charset=utf-8")
                return
            got_tok = self.headers.get("X-EdgeGuard-Token", "")
            if not hmac.compare_digest(got_tok, csrf_token):
                self._send_bytes(403, b'{"error":"invalid_csrf_token"}', "application/json; charset=utf-8")
                return
            result = run_quick_leak_audit(expected_vps_ip=expected_vps_ip)
            self._send_bytes(200, json.dumps(result, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    class QuietHTTPServer(ThreadingHTTPServer):
        daemon_threads = True

    srv = QuietHTTPServer((safe_host, port), DashHandler)
    return srv, csrf_token


def main() -> int:
    parser = argparse.ArgumentParser(description="EdgeGuard-Proxy Offline Local Client Diagnostic Dashboard & TUI")
    parser.add_argument("--bind", default="127.0.0.1", help="Loopback bind IP (strictly 127.0.0.1 only)")
    parser.add_argument("--port", type=int, default=18088, help="Local web dashboard port (default: 18088; 0 = ephemeral)")
    parser.add_argument("--api-url", default="", help="Optional Clash/Mihomo/Sing-box HTTP controller URL (e.g. http://127.0.0.1:9090)")
    parser.add_argument("--secret", default=os.environ.get("EDGEGUARD_API_SECRET", ""), help="Optional Clash API Bearer secret")
    parser.add_argument("--expected-vps-ip", default="", help="Optional expected VPS IPv4 for on-demand audit parity check")
    parser.add_argument("--tui", action="store_true", help="Run in terminal TUI mode instead of starting local Web server")
    parser.add_argument("--watch", type=int, default=0, help="Refresh interval in seconds for --tui mode (0 = single snapshot)")
    parser.add_argument("--run-audit", action="store_true", help="Include on-demand zero-leak self-check in --tui mode")
    parser.add_argument("--json", action="store_true", help="Emit JSON snapshot in --tui mode")
    parser.add_argument("--open", action="store_true", help="Automatically open the local Web dashboard in default browser")
    args = parser.parse_args()

    ai_domains = load_canonical_ai_domains()
    discover = partial(discover_controller, api_url=args.api_url, secret=args.secret)
    client = discover()

    if args.tui:
        while True:
            snap = collect_snapshot(client, ai_domains)
            audit = run_quick_leak_audit(args.expected_vps_ip) if args.run_audit else None
            if args.json:
                print(json.dumps({"snapshot": snap, "audit": audit}, indent=2, ensure_ascii=False), flush=True)
            else:
                print(render_tui(snap, audit), flush=True)
            if args.watch <= 0:
                return int(not snap["connected"] or (audit is not None and not audit["all_pass"]))
            time.sleep(args.watch)
            if not snap["connected"]:
                client = discover()

    try:
        srv, _ = create_dashboard_server(
            bind_host=args.bind,
            port=args.port,
            client=client,
            ai_domains=ai_domains,
            expected_vps_ip=args.expected_vps_ip,
            rediscover=discover,
        )
    except (ValueError, OSError) as exc:
        print(f"ERROR: Cannot start local diagnostic dashboard: {exc}", file=sys.stderr)
        return 1

    actual_port = srv.server_address[1]
    url = f"http://127.0.0.1:{actual_port}/"
    print("=== EdgeGuard-Proxy Offline Local Diagnostic Dashboard ===")
    print(f"  Local URL  : {url} (strictly 127.0.0.1 loopback only)")
    print(f"  Controller : {client.display_endpoint if client else 'not detected yet (will retry on refresh)'}")
    print("  Press Ctrl+C to stop.", flush=True)
    if args.open:
        webbrowser.open(url)
    try:
        srv.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
