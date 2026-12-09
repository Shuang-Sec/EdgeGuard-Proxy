#!/usr/bin/env python3
"""EdgeGuard-Proxy Multi-Node Health Aggregator (Zero-PII, Stdlib-Only).

Concurrently collects `healthcheck-server.sh --json` reports from multiple VPS nodes
(either via SSH aliases `--ssh-nodes label=host,...` or pre-collected local JSON files
`--json-files label=path,...` for offline/CI verification) and outputs a strictly
sanitized fleet summary table or JSON report.
"""

import argparse
import concurrent.futures
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")


def sanitize_label(label: str) -> str:
    clean = IPV4_RE.sub("[redacted-ip]", label.strip())
    clean = EMAIL_RE.sub("[redacted-email]", clean)
    return clean or "node"


def parse_kv_pairs(raw: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        if "=" not in item:
            raise ValueError(f"Expected `label=target` pair, got: {item!r}")
        label, target = item.split("=", 1)
        label, target = label.strip(), target.strip()
        if not label or not target:
            raise ValueError(f"Empty label or target in pair: {item!r}")
        pairs.append((label, target))
    return pairs


def summarize_node_report(label: str, report: dict[str, Any] | None, error: str = "") -> dict[str, Any]:
    safe_label = sanitize_label(label)
    if report is not None:
        svcs = report.get("services") if isinstance(report, dict) else None
        if (not isinstance(svcs, dict) or not svcs or type(report.get("healthy")) is not bool
                or any(not isinstance(s, dict) or not isinstance(s.get("status"), str)
                       or not s["status"].strip() for s in svcs.values())):
            report, error = None, "incomplete_report"
    if report is None:
        return {
            "node": safe_label,
            "healthy": False,
            "error": sanitize_label(error or "unreachable"),
            "services_active": "0/0",
            "fallback": "unknown",
            "cert_days": -1,
            "fallbacks_24h": 0,
            "xray_errors": 0,
            "ram_mb": 0.0,
        }

    svcs = report.get("services") or {}
    total_svcs = len(svcs)
    active_svcs = sum(1 for v in svcs.values() if isinstance(v, dict) and v.get("status") == "active")
    total_ram = round(
        sum(float(v.get("ram_mb", 0.0)) for v in svcs.values() if isinstance(v, dict) and "ram_mb" in v),
        1,
    )
    fb_tr = str(report.get("fallback_transport", "unknown"))
    fb_mode = str(report.get("fallback_mode", fb_tr))
    fb_desc = f"{fb_tr}/{fb_mode}" if fb_mode and fb_mode != fb_tr else fb_tr

    return {
        "node": safe_label,
        "healthy": bool(report.get("healthy", False)) and active_svcs == total_svcs,
        "error": "",
        "services_active": f"{active_svcs}/{total_svcs}",
        "fallback": fb_desc,
        "cert_days": int(report.get("tls_cert_days_remaining", -1)),
        "fallbacks_24h": int(report.get("real_fallback_sessions_in_window", 0)),
        "xray_errors": int(report.get("xray_errors_in_window", 0)),
        "ram_mb": total_ram,
    }


def fetch_via_ssh(
    label: str,
    ssh_host: str,
    remote_cmd: str,
    timeout: int,
    local_script_text: str | None = None,
) -> dict[str, Any]:
    try:
        if local_script_text is not None:
            # Send raw LF bytes (binary mode) so Windows text-mode stdin never injects CR (\r).
            proc = subprocess.run(
                [
                    "ssh",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    f"ConnectTimeout={min(timeout, 15)}",
                    ssh_host,
                    "sudo bash -s -- --json",
                ],
                input=local_script_text.encode("utf-8"),
                capture_output=True,
                timeout=timeout,
            )
            out = proc.stdout.decode("utf-8", errors="replace").strip()
        else:
            proc = subprocess.run(
                ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={min(timeout, 15)}", ssh_host, remote_cmd],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            out = proc.stdout.strip()
        if proc.returncode not in (0, 1):
            return summarize_node_report(label, None, error=f"ssh_rc_{proc.returncode}")
        if not out:
            return summarize_node_report(label, None, error=f"ssh_empty_output_rc_{proc.returncode}")
        data = json.loads(out)
        if not isinstance(data, dict) or data.get("healthy") is not (proc.returncode == 0):
            return summarize_node_report(label, None, error="collector_status_mismatch")
        return summarize_node_report(label, data)
    except Exception as exc:
        return summarize_node_report(label, None, error=type(exc).__name__)


def fetch_via_file(label: str, json_path: str) -> dict[str, Any]:
    try:
        data = json.loads(Path(json_path).read_text(encoding="utf-8-sig"))
        return summarize_node_report(label, data)
    except Exception as exc:
        return summarize_node_report(label, None, error=type(exc).__name__)


def format_table(rows: list[dict[str, Any]]) -> str:
    lines = [
        "=== EdgeGuard-Proxy Multi-Node Fleet Health Summary ===",
        f"  {'NODE':<18} {'STATUS':<10} {'SERVICES':<9} {'FALLBACK':<16} {'CERT':<7} {'FB_24H':<7} {'X_ERR':<6} {'RAM_MB':<7}",
        "  " + "-" * 86,
    ]
    for r in rows:
        status = "HEALTHY" if r["healthy"] else "DEGRADED"
        cert_s = f"{r['cert_days']}d" if r["cert_days"] >= 0 else "n/a"
        line = (
            f"  {r['node']:<18} {status:<10} {r['services_active']:<9} {r['fallback']:<16} "
            f"{cert_s:<7} {r['fallbacks_24h']:<7} {r['xray_errors']:<6} {r['ram_mb']:<7.1f}"
        )
        if r["error"]:
            line += f"  [{r['error']}]"
        lines.append(line)
    healthy_cnt = sum(1 for r in rows if r["healthy"])
    overall = "ALL HEALTHY" if healthy_cnt == len(rows) else f"DEGRADED ({healthy_cnt}/{len(rows)} healthy)"
    lines.append(f"FLEET STATUS: {overall}")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Aggregate sanitized healthcheck JSON across multiple EdgeGuard-Proxy VPS nodes")
    parser.add_argument("--ssh-nodes", default="", help="Comma-separated `label=ssh_alias` pairs")
    parser.add_argument("--json-files", default="", help="Comma-separated `label=path/to/report.json` pairs (offline/CI)")
    parser.add_argument(
        "--remote-cmd",
        default="sudo /usr/local/sbin/edgeguard-healthcheck.sh --json",
        help="Remote read-only command executed over SSH",
    )
    parser.add_argument(
        "--local-script",
        default="",
        help="Stream a local healthcheck-server.sh over SSH stdin (`sudo bash -s -- --json`) without pre-installing on VPS",
    )
    parser.add_argument("--timeout", type=int, default=25, help="Per-node SSH timeout in seconds")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable sanitized JSON summary")
    args = parser.parse_args()

    try:
        ssh_pairs = parse_kv_pairs(args.ssh_nodes)
        file_pairs = parse_kv_pairs(args.json_files)
    except ValueError:
        parser.error("Use comma-separated label=target pairs with a non-empty label and target.")
    if not ssh_pairs and not file_pairs:
        print("ERROR: Provide `--ssh-nodes label=alias,...` or `--json-files label=file.json,...`.", file=sys.stderr)
        return 2

    local_script_text: str | None = None
    if args.local_script:
        local_script_text = Path(args.local_script).read_text(encoding="utf-8").replace("\r\n", "\n")

    rows: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(ssh_pairs) + len(file_pairs))) as ex:
        futs = [
            ex.submit(fetch_via_ssh, lbl, host, args.remote_cmd, args.timeout, local_script_text)
            for lbl, host in ssh_pairs
        ]
        futs.extend(ex.submit(fetch_via_file, lbl, fp) for lbl, fp in file_pairs)
        for f in futs:
            rows.append(f.result())

    all_healthy = all(r["healthy"] for r in rows)
    if args.json:
        print(
            json.dumps(
                {
                    "schema": "edgeguard-proxy.fleet.v1",
                    "all_healthy": all_healthy,
                    "nodes_total": len(rows),
                    "nodes_healthy": sum(1 for r in rows if r["healthy"]),
                    "nodes": rows,
                },
                indent=2,
            )
        )
    else:
        print(format_table(rows))

    return 0 if all_healthy else 1


if __name__ == "__main__":
    raise SystemExit(main())
