#!/usr/bin/env python3
"""EdgeGuard-Proxy Lightweight Server Monitoring & Alert Extension.

Consumes the JSON output of `scripts/healthcheck-server.sh --json`, evaluates
operational thresholds (degraded services, TLS cert < 15 days remaining,
high-frequency 24h TCP 443 fallback takeovers, Xray errors, masquerade failures),
and dispatches strictly sanitized notifications to:
  - Generic HTTPS JSON Webhook
  - Telegram Bot API
  - Feishu / Lark Custom Bot Webhook (with optional HMAC-SHA256 signing)

Privacy guarantee:
  - Outbound payloads NEVER include VPS IP addresses, domains, hidden paths,
    UUIDs, passwords, or raw logs.
  - Built-in cooldown/deduplication prevents alert storms from systemd timers.
  - Zero third-party dependencies (Python 3 stdlib only).
"""

import argparse
import base64
import datetime
import hashlib
import hmac
import json
import math
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

IPV4_REDACT_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
IPV6_REDACT_RE = re.compile(
    r"(?<![A-Za-z0-9:])(?:"
    r"(?:[0-9a-fA-F]{1,4}:){7}[0-9a-fA-F]{1,4}"
    r"|(?:[0-9a-fA-F]{1,4}:){1,7}:"
    r"|:(?::[0-9a-fA-F]{1,4}){1,7}"
    r"|(?:[0-9a-fA-F]{1,4}:){1,6}:[0-9a-fA-F]{1,4}"
    r"|(?:[0-9a-fA-F]{1,4}:){1,5}(?::[0-9a-fA-F]{1,4}){1,2}"
    r"|(?:[0-9a-fA-F]{1,4}:){1,4}(?::[0-9a-fA-F]{1,4}){1,3}"
    r"|(?:[0-9a-fA-F]{1,4}:){1,3}(?::[0-9a-fA-F]{1,4}){1,4}"
    r"|(?:[0-9a-fA-F]{1,4}:){1,2}(?::[0-9a-fA-F]{1,4}){1,5}"
    r"|[0-9a-fA-F]{1,4}:(?::[0-9a-fA-F]{1,4}){1,6}"
    r")(?![A-Za-z0-9:])"
)
EMAIL_REDACT_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
UUID_REDACT_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
HEX_REDACT_RE = re.compile(r"\b[0-9a-fA-F]{32,}\b")


def parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        values[key.strip()] = val.strip().strip("'\"")
    return values


def sanitize_text(text: str) -> str:
    """Strip any accidental IPv4, IPv6, email, UUID, or 32+ hex secret from outbound alert text."""
    out = IPV4_REDACT_RE.sub("[redacted-ip]", text)
    out = IPV6_REDACT_RE.sub("[redacted-ip]", out)
    out = EMAIL_REDACT_RE.sub("[redacted-email]", out)
    out = UUID_REDACT_RE.sub("[redacted-uuid]", out)
    out = HEX_REDACT_RE.sub("[redacted-secret]", out)
    return out


def validate_webhook_url(url: str, allow_http: bool = False) -> str:
    parsed = urllib.parse.urlparse(url)
    allowed_schemes = ("https", "http") if allow_http else ("https",)
    if parsed.scheme not in allowed_schemes or not parsed.netloc:
        raise ValueError(f"Invalid or insecure webhook URL scheme (must be {'/'.join(allowed_schemes)}).")
    return url


def validate_health_report(report: object) -> None:
    """只接受足以判定恢复的巡检读数，缺数据不能当作零故障。"""
    if not isinstance(report, dict) or type(report.get("healthy")) is not bool:
        raise ValueError("missing or invalid healthy flag")
    services = report.get("services")
    required = {"caddy", "hysteria2", "xray-fallback", "hysteria2-firewall", "sync-caddy-hysteria2-cert.timer"}
    if not isinstance(services, dict) or not required.issubset(services):
        raise ValueError("incomplete service readings")
    for entry in services.values():
        if not isinstance(entry, dict) or not isinstance(entry.get("status"), str) or not entry["status"].strip():
            raise ValueError("invalid service status")
        ram = entry.get("ram_mb", 0)
        if type(ram) not in (int, float) or not math.isfinite(ram) or ram < 0:
            raise ValueError("invalid memory reading")
    if type(report.get("tls_cert_days_remaining")) is not int:
        raise ValueError("invalid certificate reading")
    for key in ("real_fallback_sessions_in_window", "xray_errors_in_window", "kernel_udp_rcvbuf_errors"):
        if type(report.get(key)) is not int or report[key] < 0:
            raise ValueError("invalid counter")
    http = report.get("masquerade_root_http")
    if not isinstance(http, str) or (http != "skipped" and not re.fullmatch(r"[0-9]{3}", http)):
        raise ValueError("invalid HTTP reading")


def evaluate_alerts(
    report: dict[str, Any],
    cert_days_threshold: int = 15,
    fallback_24h_threshold: int = 10,
    xray_errors_threshold: int = 5,
) -> list[dict[str, str]]:
    """Evaluate healthcheck JSON report against alert thresholds."""
    validate_health_report(report)
    alerts: list[dict[str, str]] = []

    services = report.get("services", {})
    if isinstance(services, dict):
        for svc_name, svc_info in sorted(services.items()):
            status = str(svc_info.get("status", "unknown")) if isinstance(svc_info, dict) else "unknown"
            if status != "active":
                alerts.append(
                    {
                        "code": f"SERVICE_DEGRADED:{svc_name}",
                        "severity": "critical",
                        "message": f"Service `{svc_name}` is `{status}` (expected `active`).",
                    }
                )

    cert_days = int(report.get("tls_cert_days_remaining", -1))
    if cert_days < 0:
        alerts.append(
            {
                "code": "TLS_CERT_UNREADABLE",
                "severity": "warning",
                "message": "TLS certificate expiry could not be read (`tls_cert_days_remaining=-1`).",
            }
        )
    elif cert_days < 7:
        alerts.append(
            {
                "code": "TLS_CERT_EXPIRING_CRITICAL",
                "severity": "critical",
                "message": f"TLS certificate expires in {cert_days} day(s) (< 7 days critical threshold).",
            }
        )
    elif cert_days < cert_days_threshold:
        alerts.append(
            {
                "code": "TLS_CERT_EXPIRING_SOON",
                "severity": "warning",
                "message": f"TLS certificate expires in {cert_days} day(s) (< {cert_days_threshold} days threshold).",
            }
        )

    fallback_sessions = int(report.get("real_fallback_sessions_in_window", 0))
    if fallback_sessions >= fallback_24h_threshold:
        alerts.append(
            {
                "code": "HIGH_FALLBACK_TAKEOVERS",
                "severity": "warning",
                "message": (
                    f"High-frequency TCP 443 fallback takeovers detected: "
                    f"{fallback_sessions} session(s) in window (threshold >= {fallback_24h_threshold})."
                ),
            }
        )

    xray_errors = int(report.get("xray_errors_in_window", 0))
    if xray_errors >= xray_errors_threshold:
        alerts.append(
            {
                "code": "XRAY_FALLBACK_ERRORS",
                "severity": "warning",
                "message": f"Xray fallback logged {xray_errors} error(s) in window (threshold >= {xray_errors_threshold}).",
            }
        )

    root_http = str(report.get("masquerade_root_http", "skipped"))
    if root_http not in ("200", "skipped"):
        alerts.append(
            {
                "code": "MASQUERADE_HTTP_DEGRADED",
                "severity": "critical",
                "message": f"Masquerade root HTTPS probe returned HTTP `{root_http}` (expected `200`).",
            }
        )

    if report.get("healthy") is False and not any(a["severity"] == "critical" for a in alerts):
        alerts.append(
            {
                "code": "HEALTHCHECK_UNHEALTHY",
                "severity": "critical",
                "message": "Overall server healthcheck reported `healthy=false`.",
            }
        )

    return alerts


def build_sanitized_payload(
    node_label: str,
    report: dict[str, Any],
    alerts: list[dict[str, str]],
    event_type: str,
    now_utc: str | None = None,
) -> dict[str, Any]:
    """Build a strictly sanitized, zero-PII notification payload."""
    safe_node = sanitize_text(node_label.strip() or "edgeguard-node")
    ts_utc = now_utc or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    if event_type == "recovery":
        severity = "ok"
    elif event_type == "test":
        severity = "info"
    elif any(a["severity"] == "critical" for a in alerts):
        severity = "critical"
    else:
        severity = "warning"

    services_summary: dict[str, dict[str, Any]] = {}
    for svc_name, svc_info in sorted((report.get("services") or {}).items()):
        if isinstance(svc_info, dict):
            entry: dict[str, Any] = {"status": sanitize_text(str(svc_info.get("status", "unknown")))}
            if "ram_mb" in svc_info:
                entry["ram_mb"] = float(svc_info["ram_mb"])
            services_summary[sanitize_text(str(svc_name))] = entry

    safe_alerts = [
        {
            "code": sanitize_text(a["code"]),
            "severity": sanitize_text(a["severity"]),
            "message": sanitize_text(a["message"]),
        }
        for a in alerts
    ]

    return {
        "schema": "edgeguard-proxy.alert.v1",
        "event": event_type,
        "severity": severity,
        "node": safe_node,
        "timestamp_utc": ts_utc,
        "alerts": safe_alerts,
        "metrics": {
            "healthy": bool(report.get("healthy", False)),
            "fallback_transport": sanitize_text(str(report.get("fallback_transport", "ws"))),
            "tls_cert_days_remaining": int(report.get("tls_cert_days_remaining", -1)),
            "real_fallback_sessions_in_window": int(report.get("real_fallback_sessions_in_window", 0)),
            "xray_errors_in_window": int(report.get("xray_errors_in_window", 0)),
            "kernel_udp_rcvbuf_errors": int(report.get("kernel_udp_rcvbuf_errors", 0)),
            "masquerade_root_http": sanitize_text(str(report.get("masquerade_root_http", "skipped"))),
            "services": services_summary,
        },
    }


def format_human_message(payload: dict[str, Any]) -> str:
    event = payload["event"]
    sev = payload["severity"].upper()
    node = payload["node"]
    ts = payload["timestamp_utc"]
    m = payload["metrics"]

    if event == "recovery":
        header = f"[EdgeGuard-Proxy RECOVERED] node={node}"
        body_lines = ["All monitored services and thresholds have returned to HEALTHY."]
    elif event == "test":
        header = f"[EdgeGuard-Proxy TEST] node={node}"
        body_lines = [f"- [{a['severity'].upper()}] {a['message']}" for a in payload["alerts"]] or [
            "Synthetic connectivity self-test notification (cooldown state unchanged)."
        ]
    else:
        header = f"[EdgeGuard-Proxy {sev}] node={node}"
        body_lines = [f"- [{a['severity'].upper()}] {a['message']}" for a in payload["alerts"]]

    svc_parts = [f"{k}={v['status']}" for k, v in m["services"].items()]
    summary = (
        f"Time (UTC): {ts}\n"
        f"Services: {', '.join(svc_parts)}\n"
        f"TLS Cert: {m['tls_cert_days_remaining']}d | "
        f"Fallback({m['fallback_transport']}) 24h: {m['real_fallback_sessions_in_window']} sessions / "
        f"{m['xray_errors_in_window']} errs | "
        f"UDP RcvbufErrs: {m['kernel_udp_rcvbuf_errors']}"
    )
    return sanitize_text(header + "\n" + "\n".join(body_lines) + "\n" + summary)


def alerts_fingerprint(alerts: list[dict[str, str]]) -> str:
    codes = sorted(f"{a['severity']}:{a['code']}" for a in alerts)
    return hashlib.sha256("|".join(codes).encode("utf-8")).hexdigest()[:16]


def decide_notification(
    alerts: list[dict[str, str]],
    prev_state: dict[str, Any],
    now_ts: float,
    cooldown_seconds: int,
    notify_recovery: bool = True,
) -> tuple[str, dict[str, Any]]:
    """Determine whether to send 'alert', 'recovery', or 'skip' based on cooldown state."""
    was_active = bool(prev_state.get("active", False))
    prev_fp = str(prev_state.get("fingerprint", ""))
    last_sent = float(prev_state.get("last_sent_ts", 0.0))

    if not alerts:
        new_state = {"active": False, "fingerprint": "", "last_sent_ts": now_ts if was_active else last_sent}
        if was_active and notify_recovery:
            return "recovery", new_state
        return "skip", new_state

    fp = alerts_fingerprint(alerts)
    if (not was_active) or (fp != prev_fp) or ((now_ts - last_sent) >= cooldown_seconds):
        return "alert", {"active": True, "fingerprint": fp, "last_sent_ts": now_ts}

    return "skip", {"active": True, "fingerprint": fp, "last_sent_ts": last_sent}


def compute_feishu_sign(timestamp_str: str, secret: str) -> str:
    """Compute Feishu/Lark custom bot HMAC-SHA256 signature."""
    string_to_sign = f"{timestamp_str}\n{secret}".encode("utf-8")
    digest = hmac.new(string_to_sign, b"", digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def post_json(url: str, body: dict[str, Any], headers: dict[str, str] | None = None, timeout: int = 10) -> tuple[int, str]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req_headers = {
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": "EdgeGuard-Proxy-Monitor/2.0",
    }
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        code = int(resp.getcode() or 200)
        raw_body = resp.read(65536).decode("utf-8", errors="replace")
        return code, raw_body


def _parse_json_object(raw_body: str) -> dict[str, Any] | None:
    stripped = raw_body.strip()
    if not stripped:
        return None
    try:
        obj = json.loads(stripped)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def dispatch_notifications(
    cfg: dict[str, str],
    payload: dict[str, Any],
    human_msg: str,
    allow_http: bool = False,
    dry_run: bool = False,
) -> tuple[list[str], list[str]]:
    """Send notifications to all configured channels. Returns (sent_channels, errors)."""
    sent: list[str] = []
    errors: list[str] = []

    webhook_url = cfg.get("ALERT_WEBHOOK_URL", "").strip()
    if webhook_url:
        try:
            validate_webhook_url(webhook_url, allow_http=allow_http)
            headers: dict[str, str] = {}
            bearer = cfg.get("ALERT_WEBHOOK_BEARER_TOKEN", "").strip()
            if bearer:
                if any(ch in bearer for ch in ("\r", "\n")):
                    raise ValueError("Invalid control character in ALERT_WEBHOOK_BEARER_TOKEN.")
                headers["Authorization"] = f"Bearer {bearer}"
            if dry_run:
                sent.append("webhook(dry-run)")
            else:
                status, _ = post_json(webhook_url, payload, headers=headers)
                if not (200 <= status < 300):
                    raise RuntimeError(f"http_{status}")
                sent.append("webhook")
        except Exception as exc:
            errors.append(f"webhook failed: {type(exc).__name__}")

    tg_token = cfg.get("ALERT_TELEGRAM_BOT_TOKEN", "").strip()
    tg_chat = cfg.get("ALERT_TELEGRAM_CHAT_ID", "").strip()
    if tg_token and tg_chat:
        try:
            api_base = (cfg.get("ALERT_TELEGRAM_API_BASE") or "https://api.telegram.org").rstrip("/")
            validate_webhook_url(api_base, allow_http=allow_http)
            tg_url = f"{api_base}/bot{tg_token}/sendMessage"
            tg_body = {
                "chat_id": tg_chat,
                "text": human_msg,
                "disable_web_page_preview": True,
            }
            if dry_run:
                sent.append("telegram(dry-run)")
            else:
                status, raw_body = post_json(tg_url, tg_body)
                if not (200 <= status < 300):
                    raise RuntimeError(f"http_{status}")
                resp_obj = _parse_json_object(raw_body)
                if resp_obj is None or resp_obj.get("ok") is not True:
                    err_code = resp_obj.get("error_code", "unknown") if isinstance(resp_obj, dict) else "invalid_json"
                    raise RuntimeError(f"telegram_api_error_{err_code}")
                sent.append("telegram")
        except Exception as exc:
            errors.append(f"telegram failed: {type(exc).__name__}")

    feishu_url = cfg.get("ALERT_FEISHU_WEBHOOK_URL", "").strip()
    if feishu_url:
        try:
            validate_webhook_url(feishu_url, allow_http=allow_http)
            feishu_body: dict[str, Any] = {
                "msg_type": "text",
                "content": {"text": human_msg},
            }
            feishu_secret = cfg.get("ALERT_FEISHU_SECRET", "").strip()
            if feishu_secret:
                ts_str = str(int(time.time()))
                feishu_body["timestamp"] = ts_str
                feishu_body["sign"] = compute_feishu_sign(ts_str, feishu_secret)
            if dry_run:
                sent.append("feishu(dry-run)")
            else:
                status, raw_body = post_json(feishu_url, feishu_body)
                if not (200 <= status < 300):
                    raise RuntimeError(f"http_{status}")
                resp_obj = _parse_json_object(raw_body)
                # Feishu returns HTTP 200 even on signature/payload errors with non-zero code/StatusCode.
                if isinstance(resp_obj, dict):
                    code = resp_obj.get("code")
                    status_code = resp_obj.get("StatusCode")
                    if (code is not None and code != 0) or (status_code is not None and status_code != 0):
                        raise RuntimeError(f"feishu_api_error_{code if code is not None else status_code}")
                sent.append("feishu")
        except Exception as exc:
            errors.append(f"feishu failed: {type(exc).__name__}")

    return sent, errors


def load_health_report(input_json: str | None, healthcheck_cmd: str) -> dict[str, Any]:
    if input_json:
        return json.loads(Path(input_json).read_text(encoding="utf-8-sig"))
    cmd_parts = shlex.split(healthcheck_cmd)
    # healthcheck-server.sh returns exit code 1 when degraded, while still emitting valid JSON.
    proc = subprocess.run(cmd_parts, capture_output=True, text=True, timeout=60)
    stdout = proc.stdout.strip()
    if proc.returncode not in (0, 1) or not stdout:
        raise ValueError("collector failed or produced no report")
    report = json.loads(stdout)
    if not isinstance(report, dict) or report.get("healthy") is not (proc.returncode == 0):
        raise ValueError("collector exit status disagrees with report")
    return report


def load_state(state_path: Path | None) -> dict[str, Any]:
    if state_path is None or not state_path.exists():
        return {}
    try:
        return json.loads(state_path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(state_path: Path | None, state: dict[str, Any]) -> None:
    if state_path is None:
        return
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = state_path.with_name(f".{state_path.name}.tmp.{os.getpid()}")
    with open(tmp_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(state, f, indent=2)
        f.write("\n")
    os.replace(tmp_path, state_path)
    if os.name != "nt":
        os.chmod(state_path, 0o600)


def main() -> int:
    parser = argparse.ArgumentParser(description="EdgeGuard-Proxy Lightweight Health & Alert Monitor")
    parser.add_argument("--env-file", default="/etc/edgeguard-monitor/alert.env", help="Path to alert.env config")
    parser.add_argument("--input-json", default="", help="Read healthcheck JSON from file instead of executing command")
    parser.add_argument(
        "--healthcheck-cmd",
        default="bash scripts/healthcheck-server.sh --json",
        help="Command producing healthcheck JSON output",
    )
    parser.add_argument("--state-file", default="", help="Optional state file for cooldown/deduplication")
    parser.add_argument("--test-alert", action="store_true", help="Send a synthetic zero-PII test alert without modifying cooldown state")
    parser.add_argument("--dry-run", action="store_true", help="Evaluate and print sanitized payload without sending")
    parser.add_argument("--allow-http", action="store_true", help="Allow http:// webhook URLs (testing only)")
    args = parser.parse_args()

    cfg = parse_env_file(Path(args.env_file))
    # Environment variables override alert.env if set
    for key in [
        "NODE_LABEL",
        "ALERT_CERT_DAYS_THRESHOLD",
        "ALERT_FALLBACK_24H_THRESHOLD",
        "ALERT_XRAY_ERRORS_THRESHOLD",
        "ALERT_COOLDOWN_MINUTES",
        "ALERT_NOTIFY_RECOVERY",
        "ALERT_WEBHOOK_URL",
        "ALERT_WEBHOOK_BEARER_TOKEN",
        "ALERT_TELEGRAM_BOT_TOKEN",
        "ALERT_TELEGRAM_CHAT_ID",
        "ALERT_TELEGRAM_API_BASE",
        "ALERT_FEISHU_WEBHOOK_URL",
        "ALERT_FEISHU_SECRET",
    ]:
        if key in os.environ and os.environ[key]:
            cfg[key] = os.environ[key]

    node_label = cfg.get("NODE_LABEL") or "edgeguard-node-1"

    if args.test_alert:
        synthetic_report = {
            "services": {
                "caddy": {"status": "active", "ram_mb": 0.0},
                "hysteria2": {"status": "active", "ram_mb": 0.0},
                "xray-fallback": {"status": "active", "ram_mb": 0.0},
                "hysteria2-firewall": {"status": "active"},
                "sync-caddy-hysteria2-cert.timer": {"status": "active"},
            },
            "fallback_transport": "ws",
            "tls_cert_days_remaining": 60,
            "xray_errors_in_window": 0,
            "kernel_udp_rcvbuf_errors": 0,
            "masquerade_root_http": "200",
            "real_fallback_sessions_in_window": 0,
            "healthy": True,
        }
        test_alerts = [
            {
                "code": "SYNTHETIC_SELF_TEST",
                "severity": "info",
                "message": "Synthetic channel connectivity check (zero-PII payload; cooldown state untouched).",
            }
        ]
        payload = build_sanitized_payload(
            node_label=node_label,
            report=synthetic_report,
            alerts=test_alerts,
            event_type="test",
        )
        human_msg = format_human_message(payload)
        if args.dry_run:
            print("=== DRY-RUN SANITIZED PAYLOAD ===")
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            print("=== DRY-RUN HUMAN MESSAGE ===")
            print(human_msg)
        sent, errors = dispatch_notifications(
            cfg=cfg,
            payload=payload,
            human_msg=human_msg,
            allow_http=args.allow_http,
            dry_run=args.dry_run,
        )
        print(f"[edgeguard-monitor] action=test alerts=1 sent={sent or ['none']} errors={errors or ['none']}")
        return 1 if errors else 0

    cert_thresh = int(cfg.get("ALERT_CERT_DAYS_THRESHOLD") or 15)
    fb_thresh = int(cfg.get("ALERT_FALLBACK_24H_THRESHOLD") or 10)
    xray_err_thresh = int(cfg.get("ALERT_XRAY_ERRORS_THRESHOLD") or 5)
    cooldown_sec = int(cfg.get("ALERT_COOLDOWN_MINUTES") or 360) * 60
    notify_recovery = (cfg.get("ALERT_NOTIFY_RECOVERY") or "true").lower() in ("1", "true", "yes")

    try:
        report = load_health_report(args.input_json or None, args.healthcheck_cmd)
        alerts = evaluate_alerts(report, cert_thresh, fb_thresh, xray_err_thresh)
    except (OSError, ValueError, OverflowError, subprocess.TimeoutExpired) as exc:
        # 不发送恢复通知、不重写旧状态；原始错误可能带命令、文件或现场值。
        print(f"[edgeguard-monitor] status=report_unavailable reason={type(exc).__name__}", file=sys.stderr)
        return 2

    state_path = Path(args.state_file) if args.state_file else None
    prev_state = load_state(state_path)
    action, new_state = decide_notification(
        alerts=alerts,
        prev_state=prev_state,
        now_ts=time.time(),
        cooldown_seconds=cooldown_sec,
        notify_recovery=notify_recovery,
    )

    if action == "skip":
        if not args.dry_run:
            save_state(state_path, new_state)
        status_str = "HEALTHY" if not alerts else f"SUPPRESSED_COOLDOWN ({len(alerts)} active alert(s))"
        print(f"[edgeguard-monitor] status={status_str}")
        return 0

    payload = build_sanitized_payload(node_label=node_label, report=report, alerts=alerts, event_type=action)
    human_msg = format_human_message(payload)

    if args.dry_run:
        print("=== DRY-RUN SANITIZED PAYLOAD ===")
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        print("=== DRY-RUN HUMAN MESSAGE ===")
        print(human_msg)

    sent, errors = dispatch_notifications(
        cfg=cfg,
        payload=payload,
        human_msg=human_msg,
        allow_http=args.allow_http,
        dry_run=args.dry_run,
    )

    if not args.dry_run and not errors and sent:
        save_state(state_path, new_state)
    elif not args.dry_run and not errors and not sent:
        print("[edgeguard-monitor] WARNING: no alert channels configured; cooldown state not updated.")

    print(f"[edgeguard-monitor] action={action} alerts={len(alerts)} sent={sent or ['none']} errors={errors or ['none']}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
