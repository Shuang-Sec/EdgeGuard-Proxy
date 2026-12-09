#!/usr/bin/env python3
"""EdgeGuard-Proxy Automated Brutal Bandwidth & Peak-Hour Jitter Auto-Tuner (Stdlib-Only).

Why this tool exists:
  Setting aggressive Hysteria 2 Brutal `down` rates (e.g. 500-1000 Mbps) on residential
  broadband frequently causes provincial ISP UDP QoS policing/blackholing during evening
  peaks and spikes server-side `UdpRcvbufErrors`. This tool probes live cross-border RTT,
  jitter, packet loss, throughput, and optional VPS kernel UDP buffer error counters to
  compute scientifically bounded anti-blackhole Brutal caps — and can optionally write
  the tuned values straight into `.env` and re-render `dist/`.
"""

import argparse
import datetime
import importlib.util
import json
import math
import os
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent


def curl_bin() -> str:
    return "curl.exe" if os.name == "nt" else "curl"


def probe_tcp_baseline(host: str, port: int = 443, samples: int = 8, timeout: float = 3.5) -> dict[str, Any]:
    """Measure direct TCP connect RTT, jitter (stdev), and timeout/loss rate to VPS."""
    rtts_ms: list[float] = []
    failures = 0
    for _ in range(samples):
        t0 = time.perf_counter()
        try:
            with socket.create_connection((host, port), timeout=timeout):
                rtts_ms.append((time.perf_counter() - t0) * 1000.0)
        except OSError:
            failures += 1
        time.sleep(0.15)

    loss_pct = round((failures / samples) * 100.0, 1) if samples > 0 else 100.0
    if not rtts_ms:
        return {
            "samples": samples,
            "ok": 0,
            "loss_pct": loss_pct,
            "median_rtt_ms": 0.0,
            "p95_rtt_ms": 0.0,
            "jitter_ms": 0.0,
        }
    s_rtts = sorted(rtts_ms)
    p95_idx = min(len(s_rtts) - 1, int(round(0.95 * (len(s_rtts) - 1))))
    jitter = statistics.stdev(rtts_ms) if len(rtts_ms) >= 2 else 0.0
    return {
        "samples": samples,
        "ok": len(rtts_ms),
        "loss_pct": loss_pct,
        "median_rtt_ms": round(statistics.median(rtts_ms), 1),
        "p95_rtt_ms": round(s_rtts[p95_idx], 1),
        "jitter_ms": round(jitter, 1),
    }


def measure_download_mbps(
    url: str = "https://speed.cloudflare.com/__down?bytes=4000000",
    proxy: str = "",
    timeout: int = 25,
) -> dict[str, Any]:
    """Measure attained download throughput (Mbps) and TTFB via curl."""
    cmd = [
        curl_bin(),
        "-fsS",
        "--max-time",
        str(timeout),
        "-o",
        os.devnull,
        "-w",
        "%{http_code} %{size_download} %{speed_download} %{time_starttransfer} %{time_total}",
    ]
    if proxy:
        cmd.extend(["--proxy", proxy])
    cmd.append(url)
    unavailable = {"ok": False, "mbps": 0.0, "bytes": 0, "ttfb_ms": 0.0, "total_s": 0.0}
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 5)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return unavailable | {"error": type(exc).__name__}
    if proc.returncode != 0:
        return unavailable | {"error": f"curl_exit_{proc.returncode}"}
    try:
        code, sz, spd, ttfb, total = proc.stdout.split()
        size = int(sz)
        speed, first, elapsed = map(float, (spd, ttfb, total))
        if size < 0 or not all(math.isfinite(x) and x >= 0 for x in (speed, first, elapsed)):
            raise ValueError("invalid metrics")
    except ValueError:
        return unavailable | {"error": "invalid_download_readings"}
    if code != "200" or size == 0:
        return unavailable | {"http_code": code, "error": "no_download"}
    return {
        "ok": True,
        "http_code": code,
        "bytes": size,
        "mbps": round(speed * 8.0 / 1_000_000.0, 2),
        "ttfb_ms": round(first * 1000.0, 1),
        "total_s": round(elapsed, 2),
    }


def fetch_vps_udp_telemetry(ssh_host: str, timeout: int = 15) -> dict[str, Any]:
    """只读 Linux procfs；读取失败不能贡献一个虚构的零计数。"""
    remote_cmd = ("cat /proc/sys/net/core/rmem_max /proc/sys/net/core/wmem_max "
                  "/proc/sys/net/ipv4/tcp_congestion_control /proc/net/snmp")
    try:
        proc = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "--", ssh_host, remote_cmd],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return {"ok": False, "error": f"ssh_rc_{proc.returncode}"}
        rmem, wmem, cc, *lines = proc.stdout.splitlines()
        cols, values = [line.split()[1:] for line in lines if line.startswith("Udp:")]
        errs = int(dict(zip(cols, values, strict=True))["RcvbufErrors"])
        rmem, wmem = int(rmem), int(wmem)
        if min(rmem, wmem) <= 0 or errs < 0 or not cc.strip():
            raise ValueError("incomplete procfs sample")
        return {"ok": True, "rmem_max": rmem, "wmem_max": wmem, "tcp_cc": cc.strip(),
                "udp_rcvbuf_errors": errs}
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError) as exc:
        return {"ok": False, "error": type(exc).__name__}


def recommend_brutal_profile(
    isp_down_mbps: int,
    isp_up_mbps: int,
    vps_bw_mbps: int,
    measured_down_mbps: float = 0.0,
    loss_pct: float = 0.0,
    jitter_ms: float = 0.0,
    delta_udp_rcvbuf_errors: int = 0,
    fallback_24h_sessions: int = 0,
    rmem_max: int = 16777216,
) -> dict[str, Any]:
    """Compute conservative anti-blackhole Hysteria 2 Brutal caps from live measurements."""
    if isp_down_mbps <= 0 or isp_up_mbps <= 0 or vps_bw_mbps <= 0:
        raise ValueError("isp_down_mbps, isp_up_mbps, and vps_bw_mbps must be positive integers.")

    reasons: list[str] = []
    risk_tier = "LOW"
    pc_down_ceiling = 180
    mobile_down_ceiling = 120

    if rmem_max > 0 and rmem_max < 16_777_216:
        risk_tier = "MODERATE"
        pc_down_ceiling = min(pc_down_ceiling, 120)
        reasons.append(
            f"VPS net.core.rmem_max={rmem_max} (< 16MB); apply `server/sysctl/99-hysteria2-udp.conf` to eliminate kernel UDP drops."
        )

    if delta_udp_rcvbuf_errors > 0:
        risk_tier = "HIGH_BUFFER_DROP"
        pc_down_ceiling = min(pc_down_ceiling, 100)
        mobile_down_ceiling = min(mobile_down_ceiling, 80)
        reasons.append(
            f"Observed +{delta_udp_rcvbuf_errors} VPS UdpRcvbufErrors during sweep; throttling Brutal ceiling to stop receive-buffer drops."
        )

    if fallback_24h_sessions >= 8 or loss_pct >= 10.0:
        risk_tier = "HIGH_ISP_POLICING"
        pc_down_ceiling = min(pc_down_ceiling, 100)
        mobile_down_ceiling = min(mobile_down_ceiling, 80)
        reasons.append(
            f"Heavy cross-border loss/policing detected (loss={loss_pct}%, 24h_fallbacks={fallback_24h_sessions}); "
            "capping Brutal down <= 100 Mbps to avoid evening UDP blackholes (consider XHTTP fallback too)."
        )
    elif fallback_24h_sessions >= 4 or loss_pct >= 3.0 or jitter_ms >= 80.0:
        if risk_tier == "LOW":
            risk_tier = "MODERATE"
        pc_down_ceiling = min(pc_down_ceiling, 130)
        mobile_down_ceiling = min(mobile_down_ceiling, 100)
        reasons.append(
            f"Moderate congestion/jitter detected (loss={loss_pct}%, jitter={jitter_ms}ms, 24h_fallbacks={fallback_24h_sessions}); "
            "capping PC down <= 130 Mbps for smooth evening stability."
        )

    server_cap = max(1, min(vps_bw_mbps, 500))
    raw_pc_down = int(round(isp_down_mbps * 0.5)) if isp_down_mbps >= 100 else int(round(isp_down_mbps * 0.8))
    if measured_down_mbps > 5.0:
        # Avoid under-provisioning off-peak capacity from a short slow-start sweep:
        # keep at least 100 Mbps floor unless severe loss/buffer-drops already lowered pc_down_ceiling.
        measured_headroom = int(round(measured_down_mbps * 2.0))
        raw_pc_down = min(raw_pc_down, max(100, measured_headroom))
        reasons.append(
            f"Measured proxy download {measured_down_mbps:.1f} Mbps -> targeting ~2.0x headroom (floor 100 Mbps) without overshooting ISP UDP limits."
        )

    pc_down = max(1, min(raw_pc_down, isp_down_mbps, pc_down_ceiling, server_cap))
    pc_up = max(1, min(int(round(isp_up_mbps * 0.8)), isp_up_mbps, 60, server_cap))
    mobile_down = max(1, min(int(round(pc_down * 0.8)), pc_down, mobile_down_ceiling, server_cap))
    mobile_up = max(1, min(int(round(pc_up * 0.7)), pc_up, 40, server_cap))

    if not reasons:
        reasons.append("Link is clean with low loss/jitter; applying standard anti-blackhole Brutal profile.")

    return {
        "risk_tier": risk_tier,
        "recommended_env": {
            "SERVER_UP_MBPS": server_cap,
            "SERVER_DOWN_MBPS": server_cap,
            "PC_UP_MBPS": pc_up,
            "PC_DOWN_MBPS": pc_down,
            "MOBILE_UP_MBPS": mobile_up,
            "MOBILE_DOWN_MBPS": mobile_down,
        },
        "reasons": reasons,
    }


def apply_caps_to_env(env_path: Path, caps: dict[str, int]) -> Path:
    """Safely back up `.env` and update only the 6 Brutal bandwidth keys."""
    if not env_path.is_file():
        raise FileNotFoundError(f".env file not found: {env_path}")
    prefix = f"{env_path.name}.bak-{datetime.datetime.now():%Y%m%d-%H%M%S}-"
    with tempfile.NamedTemporaryFile(dir=env_path.parent, prefix=prefix, delete=False) as backup:
        backup_path = Path(backup.name)
        with env_path.open("rb") as original:
            shutil.copyfileobj(original, backup)

    remaining = {k: str(v) for k, v in caps.items()}
    new_lines: list[str] = []
    for line in env_path.read_text(encoding="utf-8-sig").splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in caps:
                if key in remaining:
                    new_lines.append(f"{key}={remaining.pop(key)}")
                continue
        new_lines.append(line)
    for k, v in remaining.items():
        new_lines.append(f"{k}={v}")

    with tempfile.NamedTemporaryFile(dir=env_path.parent, delete=False, mode="w",
                                     encoding="utf-8", newline="\n") as f:
        staged = Path(f.name)
        try:
            f.write("\n".join(new_lines) + "\n")
            f.close()
            shutil.copymode(env_path, staged)
            os.replace(staged, env_path)
        finally:
            f.close()
            staged.unlink(missing_ok=True)
    return backup_path


def _load_render_mod():
    spec = importlib.util.spec_from_file_location("eg_render_tuner", ROOT / "scripts/render-configs.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    parser = argparse.ArgumentParser(description="Auto-calibrate EdgeGuard-Proxy Hysteria 2 Brutal bandwidth caps")
    parser.add_argument("--isp-down", type=int, default=300, help="Home broadband download speed in Mbps (default: 300)")
    parser.add_argument("--isp-up", type=int, default=50, help="Home broadband upload speed in Mbps (default: 50)")
    parser.add_argument("--vps-bw", type=int, default=500, help="VPS port bandwidth in Mbps (default: 500)")
    parser.add_argument("--probe-host", default="", help="VPS IPv4 or domain for direct TCP RTT/jitter baseline probe")
    parser.add_argument("--probe-port", type=int, default=443, help="TCP port for baseline probe (default: 443)")
    parser.add_argument("--samples", type=int, default=6, help="Number of RTT/loss probe samples (default: 6)")
    parser.add_argument("--bytes", type=int, default=4000000, help="Download sweep size in bytes (default: 4000000)")
    parser.add_argument("--proxy", default="", help="Optional local proxy URL for download sweep (default: system/TUN)")
    parser.add_argument("--skip-download", action="store_true", help="Skip Cloudflare download throughput sweep")
    parser.add_argument("--vps-ssh", default="", help="Optional SSH alias to read VPS UdpRcvbufErrors delta before/after sweep")
    parser.add_argument("--fallback-24h", type=int, default=0, help="Known 24h fallback takeover count from healthcheck")
    parser.add_argument("--simulate-json", default="", help="Load synthetic probe JSON instead of running live network probes")
    parser.add_argument("--apply", action="store_true", help="Write recommended caps back into `--env` (creates timestamped backup)")
    parser.add_argument("--env", default=str(ROOT / ".env"), help="Path to local `.env` when using `--apply`")
    parser.add_argument("--render", action="store_true", help="Also re-render `dist/` after `--apply`")
    parser.add_argument("--json", action="store_true", help="Output machine-readable JSON report")
    args = parser.parse_args()

    if args.simulate_json:
        sim = json.loads(Path(args.simulate_json).read_text(encoding="utf-8-sig"))
        baseline = sim.get("baseline", {"loss_pct": 0.0, "jitter_ms": 0.0, "median_rtt_ms": 0.0})
        dl = sim.get("download", {"ok": False, "skipped": True})
        telemetry_status = "simulated"
        delta_err = sim.get("delta_udp_rcvbuf_errors")
        rmem_max = sim.get("rmem_max")
        fb_24h = int(sim.get("fallback_24h_sessions", args.fallback_24h))
    else:
        vps_before = fetch_vps_udp_telemetry(args.vps_ssh) if args.vps_ssh else {}
        baseline = (
            probe_tcp_baseline(args.probe_host, args.probe_port, samples=args.samples)
            if args.probe_host
            else {"samples": 0, "ok": 0, "loss_pct": 0.0, "median_rtt_ms": 0.0, "p95_rtt_ms": 0.0, "jitter_ms": 0.0}
        )
        dl = (
            {"ok": False, "mbps": 0.0, "skipped": True}
            if args.skip_download
            else measure_download_mbps(f"https://speed.cloudflare.com/__down?bytes={args.bytes}", proxy=args.proxy)
        )
        vps_after = fetch_vps_udp_telemetry(args.vps_ssh) if args.vps_ssh else {}
        telemetry_status = "unavailable" if args.vps_ssh else "not_requested"
        delta_err = rmem_max = None
        if vps_before.get("ok") and vps_after.get("ok"):
            change = vps_after["udp_rcvbuf_errors"] - vps_before["udp_rcvbuf_errors"]
            telemetry_status = "measured" if change >= 0 else "counter_reset"
            delta_err = change if change >= 0 else None
            rmem_max = vps_after["rmem_max"]
        fb_24h = args.fallback_24h

    rec = recommend_brutal_profile(
        isp_down_mbps=args.isp_down,
        isp_up_mbps=args.isp_up,
        vps_bw_mbps=args.vps_bw,
        measured_down_mbps=float(dl.get("mbps", 0.0)) if dl.get("ok") else 0.0,
        loss_pct=float(baseline.get("loss_pct", 0.0)),
        jitter_ms=float(baseline.get("jitter_ms", 0.0)),
        delta_udp_rcvbuf_errors=int(delta_err or 0),
        fallback_24h_sessions=fb_24h,
        rmem_max=int(rmem_max or 0),
    )

    # 无网络读数时仍可查看带宽预算，但不能把它写成实测结论或覆盖现有配置。
    observed = bool(dl.get("ok") or baseline.get("ok") or delta_err is not None or fb_24h > 0)
    if not observed and not baseline.get("samples"):
        rec["risk_tier"] = "UNMEASURED"
        rec["reasons"] = ["Capacity estimate only; no usable observations were supplied."]
    if args.apply and not observed:
        parser.error("No usable observations; settings were left unchanged.")
    applied_backup = ""
    if args.apply:
        env_p = Path(args.env)
        applied_backup = str(apply_caps_to_env(env_p, rec["recommended_env"]))
        if args.render:
            rmod = _load_render_mod()
            rmod.render_all(rmod.parse_env_file(env_p), ROOT / "dist", is_example=False, save_secrets_env=env_p)

    report = {
        "schema": "edgeguard-proxy.brutal-tuner.v1",
        "inputs": {"isp_down_mbps": args.isp_down, "isp_up_mbps": args.isp_up, "vps_bw_mbps": args.vps_bw},
        "baseline_probe": baseline,
        "download_sweep": dl,
        "vps_telemetry": {"status": telemetry_status, "delta_udp_rcvbuf_errors": delta_err,
                          "rmem_max": rmem_max, "fallback_24h_sessions": fb_24h},
        "recommendation": rec,
        "applied": args.apply,
        "backup_env": applied_backup,
    }

    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        caps = rec["recommended_env"]
        print("=== EdgeGuard-Proxy Brutal Bandwidth Auto-Tuner ===")
        if baseline.get("samples", 0) > 0:
            print(
                f"  Baseline TCP Probe : median={baseline['median_rtt_ms']}ms | "
                f"p95={baseline['p95_rtt_ms']}ms | jitter={baseline['jitter_ms']}ms | loss={baseline['loss_pct']}%"
            )
        if not dl.get("skipped"):
            print(
                f"  Download Sweep     : ok={dl.get('ok')} | speed={dl.get('mbps', 0)} Mbps | "
                f"ttfb={dl.get('ttfb_ms', 0)}ms"
            )
        delta_text = f"+{delta_err}" if delta_err is not None else "n/a"
        print(f"  VPS Telemetry      : {telemetry_status} | rmem_max={rmem_max or 'n/a'} | "
              f"delta_UdpRcvbufErrors={delta_text} | 24h_fallbacks={fb_24h}")
        print(f"  Risk Assessment    : {rec['risk_tier']}")
        print("  Recommended `.env` Caps:")
        print(f"    SERVER_UP_MBPS={caps['SERVER_UP_MBPS']} / SERVER_DOWN_MBPS={caps['SERVER_DOWN_MBPS']}")
        print(f"    PC_UP_MBPS={caps['PC_UP_MBPS']}     / PC_DOWN_MBPS={caps['PC_DOWN_MBPS']}")
        print(f"    MOBILE_UP_MBPS={caps['MOBILE_UP_MBPS']} / MOBILE_DOWN_MBPS={caps['MOBILE_DOWN_MBPS']}")
        print("  Rationale:")
        for r in rec["reasons"]:
            print(f"    - {r}")
        if args.apply:
            print(f"  [APPLIED] Updated {args.env} (backup: {applied_backup})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
