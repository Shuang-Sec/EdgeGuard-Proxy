#!/usr/bin/env python3
"""Self-cleaning UDP blackhole chaos test for EdgeGuard-Proxy auto-failover.

Injects a temporary `iptables -I INPUT 1 ... -j DROP` rule on the VPS scoped strictly to:
  - ONLY the test client's current public IPv4
  - ONLY the Hysteria 2 UDP port range (SSH TCP 22 & Caddy TCP 443 stay untouched)
And wraps cleanup in `trap cleanup EXIT` so the rule is always removed automatically.
"""

import argparse
import os
import re
import subprocess
import time


def curl_bin() -> str:
    return "curl.exe" if os.name == "nt" else "curl"


def curl_get(url: str, timeout: int = 6) -> tuple[int, str]:
    p = subprocess.run([curl_bin(), "-fsS", "--max-time", str(timeout), url], capture_output=True, text=True)
    return p.returncode, p.stdout.strip()


def trace_ip(url: str) -> str:
    rc, out = curl_get(url, timeout=6)
    if rc != 0:
        return "TIMEOUT"
    m = dict(l.split("=", 1) for l in out.splitlines() if "=" in l)
    return m.get("ip", "UNKNOWN")


def main() -> int:
    parser = argparse.ArgumentParser(description="Simulate ISP UDP blackhole and verify TCP 443 failover")
    parser.add_argument("--ssh-target", required=True, help="SSH host or alias (e.g. root@203.0.113.10)")
    parser.add_argument("--expected-vps-ip", required=True, help="Expected invariant exit IPv4 during failover")
    parser.add_argument("--udp-start", type=int, default=24443, help="Start of Hysteria 2 UDP port range")
    parser.add_argument("--udp-end", type=int, default=25443, help="End of Hysteria 2 UDP port range")
    parser.add_argument("--duration", type=int, default=28, help="Blackhole duration in seconds")
    parser.add_argument("--trace-url", default="https://claude.ai/cdn-cgi/trace", help="Trace endpoint to verify exit IP")
    args = parser.parse_args()

    # Detect local direct IP via domestic/direct endpoint so blackhole only affects this client
    rc_dir, direct_txt = curl_get("https://myip.ipip.net", timeout=10)
    m = re.search(r"(\d+\.\d+\.\d+\.\d+)", direct_txt)
    if rc_dir != 0 or not m:
        raise RuntimeError(f"Unable to detect client direct public IPv4 (got rc={rc_dir}).")
    client_ip = m.group(1)

    print(f"[PRE] Baseline trace IP: {trace_ip(args.trace_url)} (expected {args.expected_vps_ip})")
    print(f"[TEST] Injecting {args.duration}s self-cleaning UDP {args.udp_start}:{args.udp_end} DROP on {args.ssh_target}...")

    remote_script = f"""set -e
cleanup() {{
    sudo iptables -D INPUT -s {client_ip}/32 -p udp --dport {args.udp_start}:{args.udp_end} -j DROP 2>/dev/null || true
}}
trap cleanup EXIT
sudo iptables -I INPUT 1 -s {client_ip}/32 -p udp --dport {args.udp_start}:{args.udp_end} -j DROP
echo "BLACKHOLE_ACTIVE"
sleep {args.duration}
cleanup
echo "BLACKHOLE_CLEARED"
"""

    ssh_proc = subprocess.Popen(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", args.ssh_target, "tr -d '\\r' | bash"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert ssh_proc.stdin and ssh_proc.stdout
    ssh_proc.stdin.write(remote_script)
    ssh_proc.stdin.close()

    first_line = ssh_proc.stdout.readline().strip()
    print(f"[VPS] {first_line}")

    recovered_during_blackhole = False
    t0 = time.time()
    while time.time() - t0 < args.duration - 1:
        got = trace_ip(args.trace_url)
        print(f"  [t+{time.time() - t0:4.1f}s] trace ip = {got}")
        if got == args.expected_vps_ip and (time.time() - t0) >= 6:
            recovered_during_blackhole = True
            break
        time.sleep(3)

    rest = ssh_proc.stdout.read().strip()
    ssh_proc.wait(timeout=args.duration + 15)
    print(f"[VPS] {rest}")

    time.sleep(2)
    post_ip = trace_ip(args.trace_url)
    print(f"[POST] Post-recovery trace IP: {post_ip}")

    chk = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", args.ssh_target, f"sudo iptables -S INPUT | grep -c '{args.udp_start}:{args.udp_end}' || true"],
        capture_output=True,
        text=True,
    )
    residual = chk.stdout.strip()
    print(f"[CLEANUP] Residual temporary DROP rules on VPS: {residual}")

    ok = recovered_during_blackhole and post_ip == args.expected_vps_ip and residual == "0"
    print(f"[RESULT] {'PASS — automatic TCP 443 failover verified with invariant exit IP' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
