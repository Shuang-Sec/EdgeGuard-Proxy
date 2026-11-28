#!/usr/bin/env python3
"""End-to-end client verification suite for EdgeGuard-Proxy.

Verifies:
  1. AI & anti-fraud domain FakeIP enforcement (zero local DNS leak)
  2. Optional live CSP domain audit on AI web apps (`--check-csp`)
  3. Interleaved random-subdomain DNS leak test (`edns.ip-api.com`)
  4. IPv6 AAAA and literal IPv6 leak blocking (`curl -6`)
  5. Multi-server RFC 5389 UDP STUN / WebRTC leak reflection
  6. Expected VPS exit IPv4 parity & domestic direct connectivity
"""

import argparse
import json
import os
import re
import socket
import struct
import subprocess
import sys

AI_AND_ANTIFRAUD_DOMAINS = [
    "claude.ai", "claude.com", "anthropic.com", "api.anthropic.com", "console.anthropic.com",
    "claudeusercontent.com", "claudemcpclient.com",
    "chatgpt.com", "openai.com", "api.openai.com", "oaistatic.com", "oaiusercontent.com", "sora.com",
    "gemini.google.com", "aistudio.google.com", "generativelanguage.googleapis.com",
    "x.ai", "grok.com", "cursor.com", "cursor.sh", "perplexity.ai", "poe.com",
    "challenges.cloudflare.com", "cloudflareinsights.com",
    "www.recaptcha.net", "hcaptcha.com", "client-api.arkoselabs.com", "funcaptcha.com",
    "sift.com", "cdn.siftscience.com", "fingerprint.com", "api.fpjs.io", "openfpcdn.io",
    "browser-intake-datadoghq.com", "datadoghq-browser-agent.com",
    "statsig.com", "statsigapi.net", "featuregates.org", "featureassets.org",
    "api.launchdarkly.com", "sentry.io", "api.segment.io", "api.amplitude.com", "api.mixpanel.com",
    "api-iam.intercom.io", "widget.intercom.io",
    "auth0.com", "api.workos.com", "accounts.google.com", "www.gstatic.com", "www.googleapis.com",
    "api.stripe.com", "js.stripe.com", "m.stripe.network",
    "api.ipify.org", "ipinfo.io", "edns.ip-api.com",
    "brandnew-unknown-canary-2026.org",
]


def curl_bin() -> str:
    return "curl.exe" if os.name == "nt" else "curl"


def curl_get(url: str, timeout: int = 12, extra: list[str] | None = None) -> tuple[int, str, str]:
    cmd = [curl_bin(), "-fsS", "--max-time", str(timeout)]
    if extra:
        cmd.extend(extra)
    cmd.append(url)
    p = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def stun_probe(host: str, port: int, timeout: float = 5.0) -> str | None:
    magic = 0x2112A442
    txid = os.urandom(12)
    req = struct.pack("!HHI12s", 0x0001, 0, magic, txid)
    ip = socket.gethostbyname(host)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(req, (ip, port))
        data, _ = sock.recvfrom(2048)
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


def check_live_csp() -> tuple[int, list[tuple[str, str]]]:
    urls = [
        "https://claude.ai/login",
        "https://claude.com/",
        "https://platform.claude.com/",
        "https://chatgpt.com/",
    ]
    doms: set[str] = set()
    for url in urls:
        p = subprocess.run(
            [
                curl_bin(), "-sS", "-L", "-D", "-", "-o", os.devnull, "--max-time", "12",
                "-A", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
                url,
            ],
            capture_output=True,
            text=True,
            errors="replace",
        )
        for line in p.stdout.splitlines():
            if line.lower().startswith("content-security-policy"):
                for m in re.findall(r"(?:https?://|wss?://)?(?:\*\.)?([a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+)", line):
                    d = m.lower().strip(".")
                    if not re.match(r"^\d+\.\d+", d) and not d.endswith((".js", ".css", ".png", ".svg", ".ico", ".wasm")):
                        doms.add(d)
    ok = 0
    leaks: list[tuple[str, str]] = []
    for d in sorted(doms):
        if d in ("localhost", "127.0.0.1") or d.startswith("127."):
            continue
        try:
            ip = socket.gethostbyname(d)
            if ip.startswith("198.18."):
                ok += 1
            else:
                leaks.append((d, ip))
        except OSError:
            pass
    return ok, leaks


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify EdgeGuard-Proxy zero-leak and routing behavior")
    parser.add_argument("--expected-vps-ip", required=True, help="Expected VPS exit IPv4 address")
    parser.add_argument("--proxy-domain", default="", help="Optional own VPS domain to verify direct HTTPS 200")
    parser.add_argument("--dns-rounds", type=int, default=10, help="Number of random-subdomain DNS leak checks")
    parser.add_argument("--check-csp", action="store_true", help="Also extract & audit live CSP domains from Claude/ChatGPT")
    args = parser.parse_args()

    failures = 0

    print("=== 1. AI & ANTI-FRAUD FAKE-IP AUDIT ===")
    fake_ok = 0
    fake_leaks = []
    for dom in AI_AND_ANTIFRAUD_DOMAINS:
        try:
            ip = socket.gethostbyname(dom)
            if ip.startswith("198.18."):
                fake_ok += 1
            else:
                fake_leaks.append((dom, ip))
        except OSError as exc:
            fake_leaks.append((dom, str(exc)))
    print(f"  FakeIP: {fake_ok}/{len(AI_AND_ANTIFRAUD_DOMAINS)} | leaks={fake_leaks}")
    if fake_leaks:
        failures += 1

    if args.check_csp:
        print("\n=== 1b. LIVE CSP THIRD-PARTY DOMAIN AUDIT ===")
        csp_ok, csp_leaks = check_live_csp()
        print(f"  Live CSP FakeIP: {csp_ok} OK | leaks={csp_leaks}")
        if csp_leaks:
            failures += 1

    print("\n=== 2. EGRESS IP PARITY CHECK ===")
    for u in [
        "https://claude.ai/cdn-cgi/trace",
        "https://chatgpt.com/cdn-cgi/trace",
        "https://challenges.cloudflare.com/cdn-cgi/trace",
    ]:
        rc, out, err = curl_get(u)
        m = dict(l.split("=", 1) for l in out.splitlines() if "=" in l)
        got_ip = m.get("ip")
        status = "OK" if got_ip == args.expected_vps_ip else "MISMATCH"
        print(f"  {u:44s} -> ip={got_ip} loc={m.get('loc')} [{status}]")
        if status != "OK":
            failures += 1

    print(f"\n=== 3. {args.dns_rounds}x INTERLEAVED RANDOM-SUBDOMAIN DNS LEAK TEST ===")
    cn_leaks = 0
    ok_rounds = 0
    geos: set[str] = set()
    cn_probes = ["www.baidu.com", "www.qq.com", "www.bilibili.com"]
    for i in range(args.dns_rounds):
        cn_ip = socket.gethostbyname(cn_probes[i % len(cn_probes)])
        if cn_ip.startswith("198.18."):
            print(f"  WARN: Domestic domain {cn_probes[i % len(cn_probes)]} unexpectedly got FakeIP {cn_ip}")
        rc, raw, _ = curl_get(f"https://{os.urandom(16).hex()}.edns.ip-api.com/json")
        if rc == 0 and raw:
            geo = json.loads(raw).get("dns", {}).get("geo", "unknown")
            geos.add(geo)
            ok_rounds += 1
            if any(k in geo for k in ("China", "Beijing", "Shanghai", "Guangdong", "Shandong")):
                cn_leaks += 1
    print(f"  Succeeded: {ok_rounds}/{args.dns_rounds} | China DNS leaks: {cn_leaks} | Geos: {sorted(geos)}")
    if ok_rounds == 0 or cn_leaks > 0:
        failures += 1

    print("\n=== 4. IPv6 AAAA & LITERAL IPv6 BLOCK CHECK ===")
    for h in ["claude.ai", "api6.ipify.org", "ipv6.google.com"]:
        try:
            socket.getaddrinfo(h, 443, socket.AF_INET6)
            print(f"  LEAK: AAAA resolved for {h}")
            failures += 1
        except socket.gaierror:
            print(f"  AAAA {h:18s} -> blocked (OK)")
    lit_v6 = subprocess.run(
        [curl_bin(), "-6", "-k", "--max-time", "4", "-sS", "https://[2606:4700:4700::1111]/cdn-cgi/trace"],
        capture_output=True,
        text=True,
    )
    if lit_v6.returncode == 0:
        print("  LEAK: Literal IPv6 connection succeeded!")
        failures += 1
    else:
        print(f"  Literal IPv6 direct connect -> blocked (rc={lit_v6.returncode}, OK)")

    print("\n=== 5. UDP STUN / WebRTC REFLECTION CHECK ===")
    for sh, sp in [("stun.cloudflare.com", 3478), ("stun.l.google.com", 19302)]:
        reflected = None
        for _ in range(3):
            try:
                reflected = stun_probe(sh, sp)
                if reflected:
                    break
            except OSError:
                continue
        ok_stun = reflected == args.expected_vps_ip
        print(f"  STUN {sh}:{sp} -> {reflected} [{'OK' if ok_stun else 'FAIL'}]")
        if not ok_stun:
            failures += 1

    if args.proxy_domain:
        print("\n=== 6. OWN VPS DIRECT CHECK ===")
        resolved = socket.gethostbyname(args.proxy_domain)
        rc, code, _ = curl_get(f"https://{args.proxy_domain}/", extra=["-o", os.devnull, "-w", "%{http_code}"])
        print(f"  {args.proxy_domain} -> DNS={resolved} | HTTP={code}")
        if resolved != args.expected_vps_ip or code != "200":
            failures += 1

    print(f"\nSUMMARY: {'ALL CHECKS PASSED' if failures == 0 else f'{failures} CHECK(S) FAILED'}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
