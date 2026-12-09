#!/usr/bin/env python3
"""Render EdgeGuard-Proxy server and cross-platform client templates from `.env` into `dist/`.

Design goals:
- Keep all real IPs, domains, passwords, UUIDs, and fallback paths out of Git.
- Auto-generate cryptographically random credentials when left blank in `.env`.
- Optionally persist auto-generated secrets back into `.env` (`--save-secrets`) so
  future re-renders preserve deployed credentials.
- Support both default `ws` (WebSocket) and optional next-gen `xhttp` fallback transports
  (`FALLBACK_TRANSPORT=ws|xhttp`, `XHTTP_MODE=stream-one|packet-up|auto`).
- Support optional multi-node / multi-region failover matrix (`BACKUP_VPS_IP` +
  `BACKUP_PROXY_DOMAIN`): keeps `AI` strictly pinned to the primary VPS's invariant exit IP
  (`Auto-Failover`), while granting `PROXY` 4-path cross-node failover (`Multi-Node-Failover`)
  and rendering `dist/server-backup/` for the backup VPS.
- Render cross-platform clients across BOTH mainstream cores:
    * Mihomo: Windows, macOS, Linux desktop (Clash Verge Rev), Android (FlClash `.mrs`),
      and iPadOS/iOS (Clash Mi `.mrs`).
    * Sing-box (>= 1.12 / v1.14+): desktop-tun.json (Win/macOS/Linux) & mobile-tun.json (SFA/SFI).
- Render hardened Docker Compose server stack (`dist/server/docker/docker-compose.yml`).
- Support `--with-cn-games` to inject optional domestic game/anti-cheat direct rules.
- Support `--example-check` & `--example-multi-node` using RFC 5737 / RFC 2606 placeholders.
"""

import argparse
import hashlib
import ipaddress
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent

VALID_FALLBACK_TRANSPORTS = ("ws", "xhttp")
VALID_MIHOMO_FAILOVER_MODES = ("fallback", "latency")
VALID_XHTTP_MODES = ("stream-one", "packet-up", "auto")
DOMAIN_LABEL_RE = re.compile(r"^(?!-)[A-Za-z0-9-]{1,63}(?<!-)$")
WS_PATH_RE = re.compile(r"^/[A-Za-z0-9._~/-]+$")

CN_GAME_DOMAINS = [
    "+.wegame.com.cn",
    "+.anticheatexpert.com",
    "+.tencent-cloud.com",
    "+.tencent-cloud.net",
    "+.qcloud.com",
    "+.gcloudsdk.com",
    "+.iegcom.com",
    "+.tfogc.com",
    "+.uu.163.com",
]

CN_GAME_SUFFIXES_BARE = [d[2:] if d.startswith("+.") else d for d in CN_GAME_DOMAINS]

CN_GAME_PROCESS_NAMES = [
    "DeltaForceClient-Win64-Shipping.exe",
    "DeltaForceClient.exe",
    "DFLauncher.exe",
    "df_launcher.exe",
    "LeagueClient.exe",
    "LeagueClientUx.exe",
    "LeagueClientUxRender.exe",
    "League of Legends.exe",
    "wegame.exe",
    "tgp_daemon.exe",
    "rail.exe",
    "CrossProxy.exe",
    "SGuard64.exe",
    "SGuardSvc64.exe",
    "SGuardUpdate64.exe",
    "ACE-Tray.exe",
    "AntiCheatExpert.exe",
    "GameViewer.exe",
    "GameViewerService.exe",
    "GameViewerServer.exe",
    "GameViewerHealthd.exe",
    "HuyaClient.exe",
]

BASE_CN_APP_POLICY_DOMAINS = [
    "+.qq.com",
    "+.tencent.com",
    "+.wechat.com",
    "+.qpic.cn",
    "+.gtimg.cn",
    "+.qlogo.cn",
    "+.idqqimg.com",
    "+.myqcloud.com",
    "+.tenpay.com",
]

WEBRTC_STUN_UDP_PORTS = [3478, 5349, 19302, 19305, 19306, 19307, 19308, 19309]


def validate_fqdn(raw: str, key: str) -> str:
    val = raw.strip().lower()
    if not val or "://" in val or "/" in val or any(ch.isspace() for ch in val):
        raise ValueError(f"{key} must be a bare FQDN without scheme/path/whitespace, got: {raw!r}")
    labels = val.split(".")
    if len(labels) < 2 or any(not DOMAIN_LABEL_RE.match(lbl) for lbl in labels) or labels[-1].isdigit():
        raise ValueError(f"{key} is not a valid FQDN: {raw!r}")
    return val


def load_canonical_ai_domains() -> list[str]:
    """Read the canonical 77 AI + anti-fraud bare domain suffixes from `rulesets/`."""
    domains: list[str] = []
    seen: set[str] = set()
    for rel in ("rulesets/ai-core.yaml", "rulesets/ai-antifraud.yaml"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        for line in text.splitlines():
            s = line.strip()
            if s.startswith("- '") or s.startswith('- "'):
                entry = s[2:].strip().strip("'\"")
                if entry.startswith("+."):
                    entry = entry[2:]
                if entry and entry not in seen:
                    seen.add(entry)
                    domains.append(entry)
    if len(domains) < 70:
        raise RuntimeError(f"Expected >= 70 canonical AI/anti-fraud domains from rulesets/, got {len(domains)}")
    return domains


def parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        raise FileNotFoundError(
            f"Config file not found: {path}\n"
            f"Copy `.env.example` to `.env` (or run `python3 scripts/init-wizard.py`) first."
        )
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        values[key.strip()] = val.strip().strip("'\"")
    return values


def save_generated_secrets_to_env(env_path: Path, generated: dict[str, str]) -> None:
    """Write newly generated secret values back into `.env` without clobbering comments."""
    if not generated or not env_path.exists():
        return
    lines = env_path.read_text(encoding="utf-8-sig").splitlines()
    remaining = dict(generated)
    updated_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in remaining:
                updated_lines.append(f"{key}={remaining.pop(key)}")
                continue
        updated_lines.append(line)
    for key, val in remaining.items():
        updated_lines.append(f"{key}={val}")
    write_lf(env_path, "\n".join(updated_lines) + "\n")
    if os.name != "nt":
        os.chmod(env_path, stat.S_IRUSR | stat.S_IWUSR)


def example_values(
    fallback_transport: str = "ws",
    xhttp_mode: str = "stream-one",
    with_backup_node: bool = False,
) -> dict[str, str]:
    cfg = {
        "VPS_IP": "203.0.113.10",
        "PROXY_DOMAIN": "proxy.example.com",
        "EXTRA_DIRECT_DOMAINS": "app.example.com",
        "HY2_PORT": "24443",
        "HY2_HOP_START": "24444",
        "HY2_HOP_END": "25443",
        "HY2_HOP_INTERVAL": "30",
        "XRAY_LOCAL_PORT": "28443",
        "FALLBACK_TRANSPORT": fallback_transport,
        "XHTTP_MODE": xhttp_mode,
        "SERVER_UP_MBPS": "300",
        "SERVER_DOWN_MBPS": "300",
        "PC_UP_MBPS": "45",
        "PC_DOWN_MBPS": "150",
        "MOBILE_UP_MBPS": "30",
        "MOBILE_DOWN_MBPS": "120",
        "HY2_PASSWORD": "example-hy2-password-not-for-prod",
        "XRAY_UUID": "11111111-2222-3333-4444-555555555555",
        "WS_PATH": "/edge-sync-example-path",
    }
    if with_backup_node:
        cfg.update(
            {
                "BACKUP_VPS_IP": "198.51.100.20",
                "BACKUP_PROXY_DOMAIN": "backup.example.com",
                "BACKUP_HY2_PORT": "24443",
                "BACKUP_HY2_HOP_START": "24444",
                "BACKUP_HY2_HOP_END": "25443",
                "BACKUP_HY2_HOP_INTERVAL": "30",
                "BACKUP_XRAY_LOCAL_PORT": "28443",
                "BACKUP_FALLBACK_TRANSPORT": fallback_transport,
                "BACKUP_XHTTP_MODE": xhttp_mode,
                "BACKUP_HY2_PASSWORD": "example-backup-hy2-password-not-for-prod",
                "BACKUP_XRAY_UUID": "00000000-0000-0000-0000-000000000000",
                "BACKUP_WS_PATH": "/edge-sync-backup-example",
            }
        )
    return cfg


def _validate_secret_password(pw: str, key: str) -> str:
    if any(ord(ch) < 32 or ch in ('"', "\\", "\x7f") for ch in pw):
        raise ValueError(f"{key} must not contain control characters, quotes, or backslashes.")
    return pw


def _validate_ws_path(raw: str, key: str) -> str:
    raw_path = raw.strip()
    if not raw_path.startswith("/"):
        raw_path = "/" + raw_path
    raw_path = raw_path.rstrip("/")
    if not raw_path or raw_path == "/":
        raise ValueError(f"{key} must be a non-root hidden path (e.g. /edge-sync-...), not '/'.")
    if "//" in raw_path or ".." in raw_path or not WS_PATH_RE.match(raw_path):
        raise ValueError(
            f"{key} contains invalid characters (use URL-safe path characters without spaces/quotes): {raw!r}"
        )
    return raw_path


def _validate_uuid(raw: str, key: str) -> str:
    try:
        return str(uuid.UUID(raw))
    except ValueError as exc:
        raise ValueError(f"{key} must be a valid UUID, got: {raw!r}") from exc


def has_backup_node(cfg: dict[str, str]) -> bool:
    return bool(cfg.get("BACKUP_VPS_IP", "").strip())


def validate_and_fill(cfg: dict[str, str], is_example: bool) -> tuple[dict[str, str], dict[str, str]]:
    cfg = dict(cfg)
    for key in ("VPS_IP", "PROXY_DOMAIN"):
        if not cfg.get(key):
            raise ValueError(f"Missing required key `{key}` in configuration.")

    # Validate Primary IPv4 & FQDNs
    ip = ipaddress.ip_address(cfg["VPS_IP"])
    if ip.version != 4:
        raise ValueError(f"VPS_IP must be an IPv4 address, got: {cfg['VPS_IP']}")
    cfg["PROXY_DOMAIN"] = validate_fqdn(cfg["PROXY_DOMAIN"], "PROXY_DOMAIN")

    defaults = {
        "EXTRA_DIRECT_DOMAINS": "",
        "HY2_PORT": "24443",
        "HY2_HOP_START": "24444",
        "HY2_HOP_END": "25443",
        "HY2_HOP_INTERVAL": "30",
        "XRAY_LOCAL_PORT": "28443",
        "FALLBACK_TRANSPORT": "ws",
        "MIHOMO_FAILOVER_MODE": "fallback",
        "XHTTP_MODE": "stream-one",
        "SERVER_UP_MBPS": "300",
        "SERVER_DOWN_MBPS": "300",
        "PC_UP_MBPS": "45",
        "PC_DOWN_MBPS": "150",
        "MOBILE_UP_MBPS": "30",
        "MOBILE_DOWN_MBPS": "120",
        "BACKUP_VPS_IP": "",
        "BACKUP_PROXY_DOMAIN": "",
        "BACKUP_HY2_PORT": "24443",
        "BACKUP_HY2_HOP_START": "24444",
        "BACKUP_HY2_HOP_END": "25443",
        "BACKUP_HY2_HOP_INTERVAL": "30",
        "BACKUP_XRAY_LOCAL_PORT": "28443",
        "BACKUP_FALLBACK_TRANSPORT": "ws",
        "BACKUP_XHTTP_MODE": "stream-one",
        "BACKUP_HY2_PASSWORD": "",
        "BACKUP_XRAY_UUID": "",
        "BACKUP_WS_PATH": "",
    }
    for k, v in defaults.items():
        if not cfg.get(k):
            cfg[k] = v

    if cfg["EXTRA_DIRECT_DOMAINS"]:
        extras = [validate_fqdn(d, "EXTRA_DIRECT_DOMAINS") for d in cfg["EXTRA_DIRECT_DOMAINS"].split(",") if d.strip()]
        cfg["EXTRA_DIRECT_DOMAINS"] = ",".join(extras)

    cfg["FALLBACK_TRANSPORT"] = cfg["FALLBACK_TRANSPORT"].strip().lower()
    if cfg["FALLBACK_TRANSPORT"] not in VALID_FALLBACK_TRANSPORTS:
        raise ValueError(
            f"FALLBACK_TRANSPORT must be one of {VALID_FALLBACK_TRANSPORTS}, got: {cfg['FALLBACK_TRANSPORT']}"
        )

    cfg["MIHOMO_FAILOVER_MODE"] = cfg["MIHOMO_FAILOVER_MODE"].strip().lower()
    if cfg["MIHOMO_FAILOVER_MODE"] not in VALID_MIHOMO_FAILOVER_MODES:
        raise ValueError("MIHOMO_FAILOVER_MODE must be one of: fallback, latency")

    cfg["XHTTP_MODE"] = cfg["XHTTP_MODE"].strip().lower()
    if cfg["XHTTP_MODE"] not in VALID_XHTTP_MODES:
        raise ValueError(f"XHTTP_MODE must be one of {VALID_XHTTP_MODES}, got: {cfg['XHTTP_MODE']}")

    for k in [
        "HY2_PORT",
        "HY2_HOP_START",
        "HY2_HOP_END",
        "HY2_HOP_INTERVAL",
        "XRAY_LOCAL_PORT",
        "SERVER_UP_MBPS",
        "SERVER_DOWN_MBPS",
        "PC_UP_MBPS",
        "PC_DOWN_MBPS",
        "MOBILE_UP_MBPS",
        "MOBILE_DOWN_MBPS",
    ]:
        val = int(cfg[k])
        if val <= 0:
            raise ValueError(f"{k} must be a positive integer, got: {val}")

    for port_key in ("HY2_PORT", "HY2_HOP_START", "HY2_HOP_END", "XRAY_LOCAL_PORT"):
        pval = int(cfg[port_key])
        if not (1 <= pval <= 65535):
            raise ValueError(f"{port_key} out of valid port range 1..65535: {pval}")

    if int(cfg["HY2_HOP_START"]) >= int(cfg["HY2_HOP_END"]):
        raise ValueError("HY2_HOP_START must be strictly smaller than HY2_HOP_END.")

    generated: dict[str, str] = {}
    if not cfg.get("HY2_PASSWORD"):
        cfg["HY2_PASSWORD"] = secrets.token_hex(32)
        generated["HY2_PASSWORD"] = cfg["HY2_PASSWORD"]
    else:
        cfg["HY2_PASSWORD"] = _validate_secret_password(cfg["HY2_PASSWORD"], "HY2_PASSWORD")

    if not cfg.get("XRAY_UUID"):
        cfg["XRAY_UUID"] = str(uuid.uuid4())
        generated["XRAY_UUID"] = cfg["XRAY_UUID"]
    else:
        cfg["XRAY_UUID"] = _validate_uuid(cfg["XRAY_UUID"], "XRAY_UUID")

    if not cfg.get("WS_PATH"):
        cfg["WS_PATH"] = f"/edge-sync-{secrets.token_hex(10)}"
        generated["WS_PATH"] = cfg["WS_PATH"]
    else:
        cfg["WS_PATH"] = _validate_ws_path(cfg["WS_PATH"], "WS_PATH")

    # Optional Backup Node validation (Direction B multi-node matrix)
    b_ip_raw = cfg.get("BACKUP_VPS_IP", "").strip()
    b_dom_raw = cfg.get("BACKUP_PROXY_DOMAIN", "").strip()
    if bool(b_ip_raw) != bool(b_dom_raw):
        raise ValueError("BACKUP_VPS_IP and BACKUP_PROXY_DOMAIN must either both be set or both be blank.")

    if b_ip_raw:
        bip = ipaddress.ip_address(b_ip_raw)
        if bip.version != 4:
            raise ValueError(f"BACKUP_VPS_IP must be an IPv4 address, got: {b_ip_raw}")
        if str(bip) == str(ip):
            raise ValueError("BACKUP_VPS_IP must differ from primary VPS_IP.")
        cfg["BACKUP_VPS_IP"] = str(bip)
        cfg["BACKUP_PROXY_DOMAIN"] = validate_fqdn(b_dom_raw, "BACKUP_PROXY_DOMAIN")
        if cfg["BACKUP_PROXY_DOMAIN"] == cfg["PROXY_DOMAIN"]:
            raise ValueError("BACKUP_PROXY_DOMAIN must differ from primary PROXY_DOMAIN.")

        cfg["BACKUP_FALLBACK_TRANSPORT"] = cfg["BACKUP_FALLBACK_TRANSPORT"].strip().lower()
        if cfg["BACKUP_FALLBACK_TRANSPORT"] not in VALID_FALLBACK_TRANSPORTS:
            raise ValueError(f"BACKUP_FALLBACK_TRANSPORT must be one of {VALID_FALLBACK_TRANSPORTS}")
        cfg["BACKUP_XHTTP_MODE"] = cfg["BACKUP_XHTTP_MODE"].strip().lower()
        if cfg["BACKUP_XHTTP_MODE"] not in VALID_XHTTP_MODES:
            raise ValueError(f"BACKUP_XHTTP_MODE must be one of {VALID_XHTTP_MODES}")

        for bk in ("BACKUP_HY2_PORT", "BACKUP_HY2_HOP_START", "BACKUP_HY2_HOP_END", "BACKUP_HY2_HOP_INTERVAL", "BACKUP_XRAY_LOCAL_PORT"):
            bval = int(cfg[bk])
            if bval <= 0:
                raise ValueError(f"{bk} must be positive, got: {bval}")
            if bk != "BACKUP_HY2_HOP_INTERVAL" and not (1 <= bval <= 65535):
                raise ValueError(f"{bk} out of port range 1..65535: {bval}")
        if int(cfg["BACKUP_HY2_HOP_START"]) >= int(cfg["BACKUP_HY2_HOP_END"]):
            raise ValueError("BACKUP_HY2_HOP_START must be strictly smaller than BACKUP_HY2_HOP_END.")

        if not cfg.get("BACKUP_HY2_PASSWORD"):
            cfg["BACKUP_HY2_PASSWORD"] = secrets.token_hex(32)
            generated["BACKUP_HY2_PASSWORD"] = cfg["BACKUP_HY2_PASSWORD"]
        else:
            cfg["BACKUP_HY2_PASSWORD"] = _validate_secret_password(cfg["BACKUP_HY2_PASSWORD"], "BACKUP_HY2_PASSWORD")

        if not cfg.get("BACKUP_XRAY_UUID"):
            cfg["BACKUP_XRAY_UUID"] = str(uuid.uuid4())
            generated["BACKUP_XRAY_UUID"] = cfg["BACKUP_XRAY_UUID"]
        else:
            cfg["BACKUP_XRAY_UUID"] = _validate_uuid(cfg["BACKUP_XRAY_UUID"], "BACKUP_XRAY_UUID")

        if not cfg.get("BACKUP_WS_PATH"):
            cfg["BACKUP_WS_PATH"] = f"/edge-sync-{secrets.token_hex(10)}"
            generated["BACKUP_WS_PATH"] = cfg["BACKUP_WS_PATH"]
        else:
            cfg["BACKUP_WS_PATH"] = _validate_ws_path(cfg["BACKUP_WS_PATH"], "BACKUP_WS_PATH")

    if not is_example and cfg["PROXY_DOMAIN"].endswith(".example.com"):
        print(
            "[WARN] PROXY_DOMAIN is still using an example.com placeholder. "
            "Replace it in `.env` before deploying to production.",
            file=sys.stderr,
        )

    return cfg, generated


def build_caddy_fallback_block(cfg: dict[str, str]) -> str:
    transport = cfg["FALLBACK_TRANSPORT"]
    ws_path = cfg["WS_PATH"]
    local_port = cfg["XRAY_LOCAL_PORT"]

    if transport == "ws":
        return (
            "\t@vless_ws {\n"
            f"\t\tpath {ws_path}\n"
            "\t\theader Upgrade websocket\n"
            "\t}\n"
            "\thandle @vless_ws {\n"
            f"\t\treverse_proxy 127.0.0.1:{local_port} {{\n"
            "\t\t\tflush_interval -1\n"
            "\t\t\theader_up -X-Forwarded-For\n"
            "\t\t}\n"
            "\t}"
        )

    xhttp_mode = cfg["XHTTP_MODE"]
    methods = "POST" if xhttp_mode == "stream-one" else "GET POST"
    return (
        "\t@vless_xhttp {\n"
        f"\t\tpath {ws_path} {ws_path}/*\n"
        f"\t\tmethod {methods}\n"
        "\t}\n"
        "\thandle @vless_xhttp {\n"
        f"\t\treverse_proxy h2c://127.0.0.1:{local_port} {{\n"
        "\t\t\tflush_interval -1\n"
        "\t\t\theader_up -X-Forwarded-For\n"
        "\t\t}\n"
        "\t}"
    )


def _build_vless_proxy_block(
    name: str,
    server_ip: str,
    domain: str,
    xray_uuid: str,
    transport: str,
    ws_path: str,
    xhttp_mode: str,
    indent: int = 0,
) -> str:
    pad = " " * indent
    common = [
        f"{pad}- name: {name}",
        f"{pad}  type: vless",
        f"{pad}  server: {server_ip}",
        f"{pad}  port: 443",
        f"{pad}  uuid: {xray_uuid}",
        f"{pad}  tls: true",
        f"{pad}  servername: {domain}",
        f"{pad}  skip-cert-verify: false",
        f"{pad}  client-fingerprint: chrome",
    ]
    if transport == "ws":
        extra = [
            f"{pad}  alpn:",
            f"{pad}  - http/1.1" if indent == 0 else f"{pad}    - http/1.1",
            f"{pad}  udp: true",
            f"{pad}  network: ws",
            f"{pad}  ws-opts:",
            f"{pad}    path: {ws_path}",
            f"{pad}    headers:",
            f"{pad}      Host: {domain}",
        ]
    else:
        extra = [
            f"{pad}  alpn:",
            f"{pad}  - h2" if indent == 0 else f"{pad}    - h2",
            f"{pad}  udp: true",
            f"{pad}  network: xhttp",
            f"{pad}  xhttp-opts:",
            f"{pad}    path: {ws_path}",
            f"{pad}    host: {domain}",
            f"{pad}    mode: {xhttp_mode}",
            f'{pad}    x-padding-bytes: "100-1000"',
        ]
    return "\n".join(common + extra)


def build_client_fallback_proxy_block(cfg: dict[str, str], indent: int = 0) -> str:
    return _build_vless_proxy_block(
        name="Fallback-VLESS-TCP443",
        server_ip=cfg["VPS_IP"],
        domain=cfg["PROXY_DOMAIN"],
        xray_uuid=cfg["XRAY_UUID"],
        transport=cfg["FALLBACK_TRANSPORT"],
        ws_path=cfg["WS_PATH"],
        xhttp_mode=cfg["XHTTP_MODE"],
        indent=indent,
    )


def build_backup_proxies_block(cfg: dict[str, str], indent: int = 0, is_mobile: bool = False) -> str:
    if not has_backup_node(cfg):
        return ""
    pad = " " * indent
    up_mbps = cfg["MOBILE_UP_MBPS"] if is_mobile else cfg["PC_UP_MBPS"]
    down_mbps = cfg["MOBILE_DOWN_MBPS"] if is_mobile else cfg["PC_DOWN_MBPS"]
    hy2_lines = [
        f"{pad}- name: Backup-Node-Hysteria2",
        f"{pad}  type: hysteria2",
        f"{pad}  server: {cfg['BACKUP_VPS_IP']}",
        f"{pad}  port: {cfg['BACKUP_HY2_PORT']}",
        f"{pad}  ports: {cfg['BACKUP_HY2_HOP_START']}-{cfg['BACKUP_HY2_HOP_END']}",
        f"{pad}  hop-interval: {cfg['BACKUP_HY2_HOP_INTERVAL']}",
        f'{pad}  password: "{cfg["BACKUP_HY2_PASSWORD"]}"',
        f"{pad}  up: {up_mbps} Mbps",
        f"{pad}  down: {down_mbps} Mbps",
        f"{pad}  sni: {cfg['BACKUP_PROXY_DOMAIN']}",
        f"{pad}  skip-cert-verify: false",
        f"{pad}  udp: true",
    ]
    vless_block = _build_vless_proxy_block(
        name="Backup-Node-VLESS-TCP443",
        server_ip=cfg["BACKUP_VPS_IP"],
        domain=cfg["BACKUP_PROXY_DOMAIN"],
        xray_uuid=cfg["BACKUP_XRAY_UUID"],
        transport=cfg["BACKUP_FALLBACK_TRANSPORT"],
        ws_path=cfg["BACKUP_WS_PATH"],
        xhttp_mode=cfg["BACKUP_XHTTP_MODE"],
        indent=indent,
    )
    return "\n".join(hy2_lines) + "\n\n" + vless_block


def build_mihomo_failover_fields(cfg: dict[str, str], indent: int) -> str:
    """同一 VPS 的主备通道共用探测策略；多 VPS 的有序回退另行保留。"""
    fields = ("type: url-test", "timeout: 5000", "tolerance: 150") if (
        cfg.get("MIHOMO_FAILOVER_MODE") == "latency"
    ) else ("type: fallback", "timeout: 3000")
    return "\n".join(" " * indent + field for field in fields)


def build_backup_proxy_groups_block(cfg: dict[str, str], is_mobile: bool = False) -> str:
    if not has_backup_node(cfg):
        return ""
    primary_hy2 = "Primary-Hy2-PortHop" if is_mobile else "Primary-Hysteria2"
    if not is_mobile:
        return (
            "- name: Backup-Auto-Failover\n"
            f"{build_mihomo_failover_fields(cfg, 2)}\n"
            "  proxies:\n"
            "  - Backup-Node-Hysteria2\n"
            "  - Backup-Node-VLESS-TCP443\n"
            "  url: https://www.gstatic.com/generate_204\n"
            "  interval: 15\n"
            "  lazy: false\n"
            "- name: Multi-Node-Failover\n"
            "  type: fallback\n"
            "  proxies:\n"
            f"  - {primary_hy2}\n"
            "  - Fallback-VLESS-TCP443\n"
            "  - Backup-Node-Hysteria2\n"
            "  - Backup-Node-VLESS-TCP443\n"
            "  url: https://www.gstatic.com/generate_204\n"
            "  interval: 15\n"
            "  timeout: 3000\n"
            "  lazy: false\n"
            "- name: Multi-Node-Auto\n"
            "  type: url-test\n"
            "  proxies:\n"
            f"  - {primary_hy2}\n"
            "  - Backup-Node-Hysteria2\n"
            "  url: https://www.gstatic.com/generate_204\n"
            "  interval: 60\n"
            "  tolerance: 50"
        )
    return (
        "\n"
        "  - name: Backup-Auto-Failover\n"
        f"{build_mihomo_failover_fields(cfg, 4)}\n"
        "    proxies:\n"
        "      - Backup-Node-Hysteria2\n"
        "      - Backup-Node-VLESS-TCP443\n"
        "    url: https://www.gstatic.com/generate_204\n"
        "    interval: 15\n"
        "    lazy: false\n"
        "\n"
        "  - name: Multi-Node-Failover\n"
        "    type: fallback\n"
        "    proxies:\n"
        f"      - {primary_hy2}\n"
        "      - Fallback-VLESS-TCP443\n"
        "      - Backup-Node-Hysteria2\n"
        "      - Backup-Node-VLESS-TCP443\n"
        "    url: https://www.gstatic.com/generate_204\n"
        "    interval: 15\n"
        "    timeout: 3000\n"
        "    lazy: false\n"
        "\n"
        "  - name: Multi-Node-Auto\n"
        "    type: url-test\n"
        "    proxies:\n"
        f"      - {primary_hy2}\n"
        "      - Backup-Node-Hysteria2\n"
        "    url: https://www.gstatic.com/generate_204\n"
        "    interval: 60\n"
        "    tolerance: 50"
    )


def build_singbox_config(
    cfg: dict[str, str],
    is_mobile: bool,
    with_cn_games: bool,
    ai_domains: list[str],
) -> tuple[dict[str, Any], list[str]]:
    """Build a modern zero-warning sing-box (>= 1.12 / v1.14+) JSON configuration."""
    notes: list[str] = []
    multi = has_backup_node(cfg)
    extras = [d.strip() for d in cfg.get("EXTRA_DIRECT_DOMAINS", "").split(",") if d.strip()]
    own_domains = [cfg["PROXY_DOMAIN"]] + extras
    predefined_hosts: dict[str, list[str]] = {cfg["PROXY_DOMAIN"]: [cfg["VPS_IP"]]}
    for d in extras:
        predefined_hosts[d] = [cfg["VPS_IP"]]
    route_exclude = [f"{cfg['VPS_IP']}/32", "192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12"]
    own_ip_cidrs = [f"{cfg['VPS_IP']}/32"]

    if multi:
        own_domains.append(cfg["BACKUP_PROXY_DOMAIN"])
        predefined_hosts[cfg["BACKUP_PROXY_DOMAIN"]] = [cfg["BACKUP_VPS_IP"]]
        route_exclude.insert(1, f"{cfg['BACKUP_VPS_IP']}/32")
        own_ip_cidrs.append(f"{cfg['BACKUP_VPS_IP']}/32")

    up_mbps = int(cfg["MOBILE_UP_MBPS"] if is_mobile else cfg["PC_UP_MBPS"])
    down_mbps = int(cfg["MOBILE_DOWN_MBPS"] if is_mobile else cfg["PC_DOWN_MBPS"])

    outbounds: list[dict[str, Any]] = [
        {
            "type": "hysteria2",
            "tag": "Primary-Hysteria2",
            "server": cfg["VPS_IP"],
            "server_port": int(cfg["HY2_PORT"]),
            "server_ports": [f"{cfg['HY2_HOP_START']}:{cfg['HY2_HOP_END']}"],
            "hop_interval": f"{cfg['HY2_HOP_INTERVAL']}s",
            "up_mbps": up_mbps,
            "down_mbps": down_mbps,
            "password": cfg["HY2_PASSWORD"],
            "tls": {
                "enabled": True,
                "server_name": cfg["PROXY_DOMAIN"],
                "insecure": False,
            },
        }
    ]

    primary_members = ["Primary-Hysteria2"]
    if cfg["FALLBACK_TRANSPORT"] == "ws":
        outbounds.append(
            {
                "type": "vless",
                "tag": "Fallback-VLESS-TCP443",
                "server": cfg["VPS_IP"],
                "server_port": 443,
                "uuid": cfg["XRAY_UUID"],
                "tls": {
                    "enabled": True,
                    "server_name": cfg["PROXY_DOMAIN"],
                    "insecure": False,
                    "alpn": ["http/1.1"],
                    "utls": {"enabled": True, "fingerprint": "chrome"},
                },
                "transport": {
                    "type": "ws",
                    "path": cfg["WS_PATH"],
                    "headers": {"Host": cfg["PROXY_DOMAIN"]},
                },
            }
        )
        primary_members.append("Fallback-VLESS-TCP443")
    else:
        notes.append(
            "Sing-box official core does not yet support Xray `xhttp` transport; "
            "rendered sing-box profile with Hysteria 2 primary only (use FALLBACK_TRANSPORT=ws for dual-protocol sing-box parity)."
        )

    backup_members: list[str] = []
    if multi:
        outbounds.append(
            {
                "type": "hysteria2",
                "tag": "Backup-Node-Hysteria2",
                "server": cfg["BACKUP_VPS_IP"],
                "server_port": int(cfg["BACKUP_HY2_PORT"]),
                "server_ports": [f"{cfg['BACKUP_HY2_HOP_START']}:{cfg['BACKUP_HY2_HOP_END']}"],
                "hop_interval": f"{cfg['BACKUP_HY2_HOP_INTERVAL']}s",
                "up_mbps": up_mbps,
                "down_mbps": down_mbps,
                "password": cfg["BACKUP_HY2_PASSWORD"],
                "tls": {
                    "enabled": True,
                    "server_name": cfg["BACKUP_PROXY_DOMAIN"],
                    "insecure": False,
                },
            }
        )
        backup_members.append("Backup-Node-Hysteria2")
        if cfg["BACKUP_FALLBACK_TRANSPORT"] == "ws":
            outbounds.append(
                {
                    "type": "vless",
                    "tag": "Backup-Node-VLESS-TCP443",
                    "server": cfg["BACKUP_VPS_IP"],
                    "server_port": 443,
                    "uuid": cfg["BACKUP_XRAY_UUID"],
                    "tls": {
                        "enabled": True,
                        "server_name": cfg["BACKUP_PROXY_DOMAIN"],
                        "insecure": False,
                        "alpn": ["http/1.1"],
                        "utls": {"enabled": True, "fingerprint": "chrome"},
                    },
                    "transport": {
                        "type": "ws",
                        "path": cfg["BACKUP_WS_PATH"],
                        "headers": {"Host": cfg["BACKUP_PROXY_DOMAIN"]},
                    },
                }
            )
            backup_members.append("Backup-Node-VLESS-TCP443")

    outbounds.append(
        {
            "type": "urltest",
            "tag": "Auto-Failover",
            "outbounds": list(primary_members),
            "url": "https://www.gstatic.com/generate_204",
            "interval": "15s",
            "tolerance": 500,
        }
    )

    if multi:
        outbounds.append(
            {
                "type": "urltest",
                "tag": "Backup-Auto-Failover",
                "outbounds": list(backup_members),
                "url": "https://www.gstatic.com/generate_204",
                "interval": "15s",
                "tolerance": 500,
            }
        )
        outbounds.append(
            {
                "type": "urltest",
                "tag": "Multi-Node-Failover",
                "outbounds": primary_members + backup_members,
                "url": "https://www.gstatic.com/generate_204",
                "interval": "15s",
                "tolerance": 500,
            }
        )
        proxy_choices = ["Multi-Node-Failover", "Auto-Failover", "Backup-Auto-Failover"] + primary_members + backup_members + ["direct"]
        proxy_default = "Multi-Node-Failover"
        # AI stays strictly pinned to Primary VPS `Auto-Failover` by default (never auto-hops regions, never allows direct)
        ai_choices = ["Auto-Failover"] + primary_members + ["Backup-Auto-Failover"]
    else:
        proxy_choices = ["Auto-Failover"] + primary_members + ["direct"]
        proxy_default = "Auto-Failover"
        ai_choices = ["Auto-Failover"] + primary_members

    outbounds.extend(
        [
            {
                "type": "selector",
                "tag": "AI",
                "outbounds": ai_choices,
                "default": "Auto-Failover",
            },
            {
                "type": "selector",
                "tag": "PROXY",
                "outbounds": proxy_choices,
                "default": proxy_default,
            },
            {
                "type": "direct",
                "tag": "direct",
            },
        ]
    )

    # DNS rules: reject AAAA, resolve own domains statically, AI domains via FakeIP, CN via local IP-DoH, catch-all FakeIP
    cn_direct_suffixes = ["qq.com", "tencent.com", "wechat.com", "weixin.qq.com", "bilibili.com", "bilivideo.com", "hdslb.com"]
    if is_mobile:
        cn_direct_suffixes += ["icloud.com.cn", "icloud-content.com.cn", "apple.cn", "mzstatic.com"]
    elif with_cn_games:
        cn_direct_suffixes += CN_GAME_SUFFIXES_BARE

    dns_rules: list[dict[str, Any]] = [
        {"query_type": ["AAAA"], "action": "reject"},
        {"domain": own_domains, "server": "hosts_dns"},
        {"domain_suffix": ai_domains, "query_type": ["A"], "server": "fakeip"},
        {"domain_suffix": cn_direct_suffixes, "server": "local"},
        {"rule_set": ["geosite-private", "geosite-cn"], "server": "local"},
        {"query_type": ["A"], "server": "fakeip"},
    ]

    route_rules: list[dict[str, Any]] = [
        {"action": "sniff"},
        {"protocol": "dns", "action": "hijack-dns"},
        {"ip_version": 6, "action": "reject"},
        {"ip_cidr": own_ip_cidrs, "outbound": "direct"},
        {"ip_is_private": True, "outbound": "direct"},
        {"domain": own_domains, "outbound": "direct"},
        {"rule_set": ["geosite-private"], "outbound": "direct"},
        # Layer 2: All 77 curated AI + anti-fraud/CAPTCHA/fingerprinting/telemetry/billing domains pinned ABOVE domestic rules
        {"domain_suffix": ai_domains, "outbound": "AI"},
    ]

    if not is_mobile and with_cn_games:
        route_rules.append({"process_name": CN_GAME_PROCESS_NAMES, "outbound": "direct"})
        route_rules.append({"domain_suffix": CN_GAME_SUFFIXES_BARE, "outbound": "direct"})

    if is_mobile:
        route_rules.append({"rule_set": ["geosite-apple-cn"], "outbound": "direct"})

    route_rules.extend(
        [
            {"domain_suffix": cn_direct_suffixes, "outbound": "direct"},
            # Layer 4: WebRTC / STUN UDP lock
            {"network": "udp", "port": WEBRTC_STUN_UDP_PORTS, "outbound": "PROXY"},
            # Layer 5-7: Domestic domain & IP direct (FakeIP domains won't match geoip-cn without remote resolution)
            {"rule_set": ["geosite-cn", "geoip-cn"], "outbound": "direct"},
        ]
    )

    rule_sets = [
        {
            "tag": "geosite-private",
            "type": "remote",
            "format": "binary",
            "url": "https://raw.githubusercontent.com/SagerNet/sing-geosite/rule-set/geosite-private.srs",
            "download_detour": "PROXY",
        },
        {
            "tag": "geosite-cn",
            "type": "remote",
            "format": "binary",
            "url": "https://raw.githubusercontent.com/SagerNet/sing-geosite/rule-set/geosite-cn.srs",
            "download_detour": "PROXY",
        },
        {
            "tag": "geoip-cn",
            "type": "remote",
            "format": "binary",
            "url": "https://raw.githubusercontent.com/SagerNet/sing-geoip/rule-set/geoip-cn.srs",
            "download_detour": "PROXY",
        },
    ]
    if is_mobile:
        rule_sets.append(
            {
                "tag": "geosite-apple-cn",
                "type": "remote",
                "format": "binary",
                "url": "https://raw.githubusercontent.com/SagerNet/sing-geosite/rule-set/geosite-apple@cn.srs",
                "download_detour": "PROXY",
            }
        )

    experimental: dict[str, Any] = {
        "cache_file": {
            "enabled": True,
            "store_fakeip": True,
        }
    }
    if not is_mobile:
        experimental["clash_api"] = {
            "external_controller": "127.0.0.1:9090",
        }

    doc: dict[str, Any] = {
        "log": {"level": "warn" if is_mobile else "info"},
        "dns": {
            "servers": [
                {"tag": "remote", "type": "https", "server": "1.1.1.1", "detour": "Auto-Failover"},
                {"tag": "local", "type": "https", "server": "223.5.5.5"},
                {"tag": "hosts_dns", "type": "hosts", "predefined": predefined_hosts},
                {"tag": "fakeip", "type": "fakeip", "inet4_range": "198.18.0.0/15"},
            ],
            "rules": dns_rules,
            "final": "remote",
            "strategy": "ipv4_only",
        },
        "inbounds": [
            {
                "type": "tun",
                "tag": "tun-in",
                "address": ["172.19.0.1/30"],
                "auto_route": True,
                "strict_route": True,
                "stack": "mixed",
                "route_exclude_address": route_exclude,
            }
        ],
        "outbounds": outbounds,
        "route": {
            "rules": route_rules,
            "rule_set": rule_sets,
            "final": "PROXY",
            "auto_detect_interface": True,
            "default_domain_resolver": "local",
        },
        "experimental": experimental,
    }
    return doc, notes


def build_replacements(cfg: dict[str, str], with_cn_games: bool) -> dict[str, str]:
    multi = has_backup_node(cfg)
    # 备用服务端的配置投影不含客户端选项。
    latency_failover = cfg.get("MIHOMO_FAILOVER_MODE") == "latency"
    extras = [d.strip() for d in cfg.get("EXTRA_DIRECT_DOMAINS", "").split(",") if d.strip()]
    all_own = [cfg["PROXY_DOMAIN"]] + extras
    extra_direct_domains = list(extras)
    extra_host_pairs: list[tuple[str, str]] = [(d, cfg["VPS_IP"]) for d in extras]

    if multi:
        all_own.append(cfg["BACKUP_PROXY_DOMAIN"])
        extra_direct_domains.append(cfg["BACKUP_PROXY_DOMAIN"])
        extra_host_pairs.append((cfg["BACKUP_PROXY_DOMAIN"], cfg["BACKUP_VPS_IP"]))

    extra_direct_rules = "\n".join(f"- DOMAIN,{d},DIRECT" for d in extra_direct_domains)
    ios_extra_direct_rules = "\n".join(f"  - DOMAIN,{d},DIRECT" for d in extra_direct_domains)
    extra_fake_ip_filters = "\n".join(f"  - '{d}'" for d in extra_direct_domains)
    ios_extra_fake_ip_filters = "\n".join(f"    - '{d}'" for d in extra_direct_domains)
    extra_hosts = "\n".join(f"  '{d}': {ip_s}" for d, ip_s in extra_host_pairs)

    cn_game_rules = ""
    cn_game_fake_ip_filters = ""
    cn_app_policy = list(BASE_CN_APP_POLICY_DOMAINS)

    if with_cn_games:
        addon_path = ROOT / "client" / "windows-clash-verge" / "rules-game-cn-addon.yaml"
        addon_lines = [
            line
            for line in addon_path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        cn_game_rules = "\n".join(addon_lines)
        cn_game_fake_ip_filters = "\n".join(f"  - '{d}'" for d in CN_GAME_DOMAINS)
        cn_app_policy = CN_GAME_DOMAINS + cn_app_policy

    if multi:
        proxy_group_backup_top = "  - Multi-Node-Failover\n  - Multi-Node-Auto"
        proxy_group_backup_tail = "  - Backup-Auto-Failover\n  - Backup-Node-Hysteria2\n  - Backup-Node-VLESS-TCP443"
        ai_group_backup_manual = "  - Backup-Auto-Failover"
        backup_direct_ip_rule = f"- IP-CIDR,{cfg['BACKUP_VPS_IP']}/32,DIRECT,no-resolve"
        backup_route_exclude = f"  - {cfg['BACKUP_VPS_IP']}/32"

        mobile_proxy_group_backup_top = "      - Multi-Node-Failover\n      - Multi-Node-Auto"
        mobile_proxy_group_backup_tail = (
            "      - Backup-Auto-Failover\n"
            "      - Backup-Node-Hysteria2\n"
            "      - Backup-Node-VLESS-TCP443"
        )
        mobile_ai_group_backup_manual = "      - Backup-Auto-Failover"
        mobile_backup_direct_ip_rule = f"  - IP-CIDR,{cfg['BACKUP_VPS_IP']}/32,DIRECT,no-resolve"
    else:
        proxy_group_backup_top = ""
        proxy_group_backup_tail = ""
        ai_group_backup_manual = ""
        backup_direct_ip_rule = ""
        backup_route_exclude = ""

        mobile_proxy_group_backup_top = ""
        mobile_proxy_group_backup_tail = ""
        mobile_ai_group_backup_manual = ""
        mobile_backup_direct_ip_rule = ""

    return {
        "__VPS_IP__": cfg["VPS_IP"],
        "__PROXY_DOMAIN__": cfg["PROXY_DOMAIN"],
        "__HY2_PORT__": cfg["HY2_PORT"],
        "__HY2_HOP_START__": cfg["HY2_HOP_START"],
        "__HY2_HOP_END__": cfg["HY2_HOP_END"],
        "__HY2_HOP_INTERVAL__": cfg["HY2_HOP_INTERVAL"],
        "__XRAY_LOCAL_PORT__": cfg["XRAY_LOCAL_PORT"],
        "__FALLBACK_TRANSPORT__": cfg["FALLBACK_TRANSPORT"],
        "__MIHOMO_FAILOVER_FIELDS__": build_mihomo_failover_fields(cfg, 2),
        "__MIHOMO_MOBILE_FAILOVER_FIELDS__": build_mihomo_failover_fields(cfg, 4),
        "__MIHOMO_UNIFIED_DELAY__": "false" if latency_failover else "true",
        "__MIHOMO_PROFILE_SETTINGS__": "unified-delay: false" if latency_failover else "",
        "__XHTTP_MODE__": cfg["XHTTP_MODE"],
        "__SERVER_UP_MBPS__": cfg["SERVER_UP_MBPS"],
        "__SERVER_DOWN_MBPS__": cfg["SERVER_DOWN_MBPS"],
        "__PC_UP_MBPS__": cfg["PC_UP_MBPS"],
        "__PC_DOWN_MBPS__": cfg["PC_DOWN_MBPS"],
        "__MOBILE_UP_MBPS__": cfg["MOBILE_UP_MBPS"],
        "__MOBILE_DOWN_MBPS__": cfg["MOBILE_DOWN_MBPS"],
        "__HY2_PASSWORD__": cfg["HY2_PASSWORD"],
        "__XRAY_UUID__": cfg["XRAY_UUID"],
        "__WS_PATH__": cfg["WS_PATH"],
        "__CADDY_FALLBACK_BLOCK__": build_caddy_fallback_block(cfg),
        "__FALLBACK_PROXY_BLOCK__": build_client_fallback_proxy_block(cfg, indent=0),
        "__MOBILE_FALLBACK_PROXY_BLOCK__": build_client_fallback_proxy_block(cfg, indent=2),
        "__BACKUP_PROXIES_BLOCK__": build_backup_proxies_block(cfg, indent=0, is_mobile=False),
        "__MOBILE_BACKUP_PROXIES_BLOCK__": build_backup_proxies_block(cfg, indent=2, is_mobile=True),
        "__BACKUP_PROXY_GROUPS_BLOCK__": build_backup_proxy_groups_block(cfg, is_mobile=False),
        "__MOBILE_BACKUP_PROXY_GROUPS_BLOCK__": build_backup_proxy_groups_block(cfg, is_mobile=True),
        "__PROXY_GROUP_BACKUP_TOP__": proxy_group_backup_top,
        "__PROXY_GROUP_BACKUP_TAIL__": proxy_group_backup_tail,
        "__AI_GROUP_BACKUP_MANUAL__": ai_group_backup_manual,
        "__BACKUP_DIRECT_IP_RULE__": backup_direct_ip_rule,
        "__BACKUP_ROUTE_EXCLUDE__": backup_route_exclude,
        "__MOBILE_PROXY_GROUP_BACKUP_TOP__": mobile_proxy_group_backup_top,
        "__MOBILE_PROXY_GROUP_BACKUP_TAIL__": mobile_proxy_group_backup_tail,
        "__MOBILE_AI_GROUP_BACKUP_MANUAL__": mobile_ai_group_backup_manual,
        "__MOBILE_BACKUP_DIRECT_IP_RULE__": mobile_backup_direct_ip_rule,
        "__EXTRA_DIRECT_RULES__": extra_direct_rules,
        "__IOS_EXTRA_DIRECT_RULES__": ios_extra_direct_rules,
        "__EXTRA_FAKE_IP_FILTERS__": extra_fake_ip_filters,
        "__IOS_EXTRA_FAKE_IP_FILTERS__": ios_extra_fake_ip_filters,
        "__EXTRA_HOSTS__": extra_hosts,
        "__CN_GAME_RULES__": cn_game_rules,
        "__CN_GAME_FAKE_IP_FILTERS__": cn_game_fake_ip_filters,
        "__POLICY_OWN_DOMAINS__": ",".join(all_own),
        "__POLICY_CN_APPS__": ",".join(cn_app_policy),
    }


def render_text(content: str, mapping: dict[str, str]) -> str:
    out = content
    for token, value in mapping.items():
        if value == "":
            out = re.sub(rf"^{re.escape(token)}\r?\n", "", out, flags=re.M)
            out = out.replace(token, "")
        else:
            out = out.replace(token, value)
    leftover = re.findall(r"__[A-Z0-9_]+__", out)
    if leftover:
        raise RuntimeError(f"Unreplaced template placeholders found: {sorted(set(leftover))}")
    return out


def write_lf(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _release_inputs() -> tuple[str, str, str]:
    """从当前检出和锁文件读取发布信息，不记录路径、域名或凭据。"""
    lock = (ROOT / "deploy/bare-metal.lock.tsv").read_text(encoding="utf-8")

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=ROOT, check=True, capture_output=True,
            encoding="utf-8", errors="replace", timeout=5,
        ).stdout.strip()

    try:
        top, commit = git("rev-parse", "--show-toplevel", "HEAD").splitlines()
        if Path(top).resolve() == ROOT and re.fullmatch(r"[a-f0-9]{40}", commit):
            return lock, commit, "true" if git("status", "--porcelain") else "false"
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return lock, "unavailable", "unknown"


def _render_server_bundle(
    node_cfg: dict[str, str], target_server_dir: Path, release: tuple[str, str, str]
) -> None:
    repl = build_replacements(node_cfg, with_cn_games=False)
    xray_src = (
        "server/xray/config-xhttp.json.tmpl"
        if node_cfg["FALLBACK_TRANSPORT"] == "xhttp"
        else "server/xray/config.json.tmpl"
    )
    server_templates = [
        ("server/caddy/Caddyfile.tmpl", "caddy/Caddyfile"),
        ("server/caddy/edgeguard-site-snippet.caddy.tmpl", "caddy/edgeguard-site-snippet.caddy"),
        ("server/hysteria2/server.yaml.tmpl", "hysteria2/server.yaml"),
        (xray_src, "xray/config.json"),
        ("server/firewall/hysteria2-firewall.sh.tmpl", "firewall/hysteria2-firewall"),
        ("server/firewall/hysteria2-firewall-remove.sh.tmpl", "firewall/hysteria2-firewall-remove"),
        ("server/cert-sync/sync-caddy-hysteria2-cert.sh.tmpl", "cert-sync/sync-caddy-hysteria2-cert.sh"),
        ("deploy/docker/docker-compose.yml.tmpl", "docker/docker-compose.yml"),
    ]
    server_static = [
        ("scripts/install-state.py", "ops/install-state.py"),
        ("scripts/install-caddy.py", "ops/install-caddy.py"),
        ("server/caddy/www/index.html", "caddy/www/index.html"),
        ("server/caddy/www/robots.txt", "caddy/www/robots.txt"),
        ("server/hysteria2/hysteria2.service", "hysteria2/hysteria2.service"),
        ("server/xray/xray-fallback.service", "xray/xray-fallback.service"),
        ("server/firewall/hysteria2-firewall.service", "firewall/hysteria2-firewall.service"),
        ("server/cert-sync/sync-caddy-hysteria2-cert.service", "cert-sync/sync-caddy-hysteria2-cert.service"),
        ("server/cert-sync/sync-caddy-hysteria2-cert.timer", "cert-sync/sync-caddy-hysteria2-cert.timer"),
        ("server/monitoring/alert.env.example", "monitoring/alert.env.example"),
        ("server/monitoring/edgeguard-monitor.service", "monitoring/edgeguard-monitor.service"),
        ("server/monitoring/edgeguard-monitor.timer", "monitoring/edgeguard-monitor.timer"),
        ("scripts/healthcheck-server.sh", "monitoring/healthcheck-server.sh"),
        ("scripts/alert-monitor.py", "monitoring/alert-monitor.py"),
        ("server/sysctl/99-hysteria2-udp.conf", "sysctl/99-hysteria2-udp.conf"),
        ("server/sysctl/99-tcp-bbr.conf", "sysctl/99-tcp-bbr.conf"),
        ("deploy/docker/README.md", "docker/README.md"),
    ]
    for src_rel, dst_rel in server_templates:
        rendered = render_text((ROOT / src_rel).read_text(encoding="utf-8"), repl)
        write_lf(target_server_dir / dst_rel, rendered)
    for src_rel, dst_rel in server_static:
        write_lf(target_server_dir / dst_rel, (ROOT / src_rel).read_text(encoding="utf-8"))
    json.loads((target_server_dir / "xray/config.json").read_text(encoding="utf-8"))
    lock, commit, dirty = release
    digest = hashlib.sha256(lock.encode("utf-8")).hexdigest()
    write_lf(target_server_dir / "release-lock.tsv", lock)
    entries = []
    for entry in sorted(target_server_dir.rglob("*"), key=lambda p: p.relative_to(target_server_dir).as_posix()):
        if entry.is_file():
            entries.append(f"{hashlib.sha256(entry.read_bytes()).hexdigest()}  {entry.relative_to(target_server_dir).as_posix()}\n")
    manifest = "".join(entries)
    write_lf(target_server_dir / "bundle-files.sha256", manifest)
    write_lf(
        target_server_dir / "release-info.txt",
        "schema=2\n"
        f"source_commit={commit}\n"
        f"source_dirty={dirty}\n"
        f"fallback_transport={node_cfg['FALLBACK_TRANSPORT']}\n"
        f"lock_sha256={digest}\n"
        f"bundle_sha256={hashlib.sha256(manifest.encode('utf-8')).hexdigest()}\n",
    )


def _extract_backup_server_cfg(cfg: dict[str, str]) -> dict[str, str]:
    return {
        "VPS_IP": cfg["BACKUP_VPS_IP"],
        "PROXY_DOMAIN": cfg["BACKUP_PROXY_DOMAIN"],
        "EXTRA_DIRECT_DOMAINS": "",
        "HY2_PORT": cfg["BACKUP_HY2_PORT"],
        "HY2_HOP_START": cfg["BACKUP_HY2_HOP_START"],
        "HY2_HOP_END": cfg["BACKUP_HY2_HOP_END"],
        "HY2_HOP_INTERVAL": cfg["BACKUP_HY2_HOP_INTERVAL"],
        "XRAY_LOCAL_PORT": cfg["BACKUP_XRAY_LOCAL_PORT"],
        "FALLBACK_TRANSPORT": cfg["BACKUP_FALLBACK_TRANSPORT"],
        "XHTTP_MODE": cfg["BACKUP_XHTTP_MODE"],
        "SERVER_UP_MBPS": cfg["SERVER_UP_MBPS"],
        "SERVER_DOWN_MBPS": cfg["SERVER_DOWN_MBPS"],
        "PC_UP_MBPS": cfg["PC_UP_MBPS"],
        "PC_DOWN_MBPS": cfg["PC_DOWN_MBPS"],
        "MOBILE_UP_MBPS": cfg["MOBILE_UP_MBPS"],
        "MOBILE_DOWN_MBPS": cfg["MOBILE_DOWN_MBPS"],
        "HY2_PASSWORD": cfg["BACKUP_HY2_PASSWORD"],
        "XRAY_UUID": cfg["BACKUP_XRAY_UUID"],
        "WS_PATH": cfg["BACKUP_WS_PATH"],
        "BACKUP_VPS_IP": "",
        "BACKUP_PROXY_DOMAIN": "",
    }


OUTPUT_MARKER = ".edgeguard-render.sha256"


def _linked(path: Path) -> bool:
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def _output_digest(folder: Path) -> str:
    """连同目录名一起核对，避免替换手工增加的文件、空目录或链接。"""
    digest = hashlib.sha256()
    for item in sorted(folder.rglob("*"), key=lambda p: p.relative_to(folder).as_posix()):
        rel = item.relative_to(folder).as_posix()
        if _linked(item):
            raise ValueError("Output directory contains a link; choose a new empty directory.")
        if rel == OUTPUT_MARKER:
            continue
        if item.is_dir():
            value = "directory"
        elif item.is_file():
            value = hashlib.sha256(item.read_bytes()).hexdigest()
        else:
            raise ValueError("Output directory contains a special file.")
        digest.update(rel.encode("utf-8") + b"\0" + value.encode("ascii") + b"\0")
    return digest.hexdigest()


def _check_output(folder: Path) -> None:
    if any(_linked(p) for p in (folder, *folder.parents)) or folder.resolve() in (ROOT, *ROOT.parents):
        raise ValueError("Unsafe output directory; select an ordinary dedicated folder.")
    if not folder.exists():
        return
    if not folder.is_dir():
        raise ValueError("Output path is not a directory.")
    if not any(folder.iterdir()):
        return
    marker = folder / OUTPUT_MARKER
    if _linked(marker) or not marker.is_file() or marker.read_bytes() != (_output_digest(folder) + "\n").encode("ascii"):
        raise ValueError("Output has local changes or no ownership record. Keep it and render into a new empty directory.")


def render_all(
    raw_cfg: dict[str, str],
    out_dir: Path,
    with_cn_games: bool = False,
    is_example: bool = False,
    save_secrets_env: Path | None = None,
) -> dict[str, str]:
    out_dir = out_dir.absolute()
    _check_output(out_dir)
    cfg, generated = validate_and_fill(raw_cfg, is_example=is_example)
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".tmp-edgeguard-render-", dir=out_dir.parent))
    fresh, old = work / "candidate", work / "previous"
    keep_backup = False
    try:
        _render_into(cfg, fresh, with_cn_games, is_example)
        write_lf(fresh / OUTPUT_MARKER, _output_digest(fresh) + "\n")
        _check_output(out_dir)
        if save_secrets_env is not None and generated and not is_example:
            save_generated_secrets_to_env(save_secrets_env, generated)
        if out_dir.exists():
            out_dir.rename(old)
        try:
            if old.exists():
                _check_output(old)
            fresh.rename(out_dir)
        except BaseException:
            if old.exists():
                keep_backup = True
                if not out_dir.exists():
                    old.rename(out_dir)
                    keep_backup = False
            raise
    finally:
        # 仅移除本次 mkdtemp 创建的临时树；旧目录无法复原则完整保留。
        if not keep_backup and work.parent == out_dir.parent and not _linked(work):
            shutil.rmtree(work)
    return cfg


def _render_into(cfg: dict[str, str], out_dir: Path, with_cn_games: bool, is_example: bool) -> None:

    repl = build_replacements(cfg, with_cn_games=with_cn_games)

    # 1. Server bundle(s)
    release = _release_inputs()
    _render_server_bundle(cfg, out_dir / "server", release)
    if has_backup_node(cfg):
        _render_server_bundle(_extract_backup_server_cfg(cfg), out_dir / "server-backup", release)

    # 2. Mihomo 5-platform clients
    client_templates = [
        ("client/windows-clash-verge/profile.yaml.tmpl", "client/windows-clash-verge/profile.yaml"),
        ("client/windows-clash-verge/dns_config.yaml.tmpl", "client/windows-clash-verge/dns_config.yaml"),
        ("client/windows-clash-verge/config.yaml.example", "client/windows-clash-verge/config.yaml.example"),
        ("client/macos-clash-verge/profile.yaml.tmpl", "client/macos-clash-verge/profile.yaml"),
        ("client/macos-clash-verge/dns_config.yaml.tmpl", "client/macos-clash-verge/dns_config.yaml"),
        ("client/macos-clash-verge/config.yaml.example", "client/macos-clash-verge/config.yaml.example"),
        ("client/linux-clash-verge/profile.yaml.tmpl", "client/linux-clash-verge/profile.yaml"),
        ("client/linux-clash-verge/dns_config.yaml.tmpl", "client/linux-clash-verge/dns_config.yaml"),
        ("client/linux-clash-verge/config.yaml.example", "client/linux-clash-verge/config.yaml.example"),
        ("client/android-flclash/flclash-android.yaml.tmpl", "client/android-flclash/flclash-android.yaml"),
        ("client/ios-clash-mi/clashmi-ios.yaml.tmpl", "client/ios-clash-mi/clashmi-ios.yaml"),
    ]
    for src_rel, dst_rel in client_templates:
        rendered = render_text((ROOT / src_rel).read_text(encoding="utf-8"), repl)
        write_lf(out_dir / dst_rel, rendered)

    # 3. Sing-box desktop & mobile clients (Direction A)
    ai_domains = load_canonical_ai_domains()
    sb_desktop, sb_notes = build_singbox_config(cfg, is_mobile=False, with_cn_games=with_cn_games, ai_domains=ai_domains)
    sb_mobile, _ = build_singbox_config(cfg, is_mobile=True, with_cn_games=False, ai_domains=ai_domains)
    write_lf(out_dir / "client/sing-box/desktop-tun.json", json.dumps(sb_desktop, indent=2, ensure_ascii=False) + "\n")
    write_lf(out_dir / "client/sing-box/mobile-tun.json", json.dumps(sb_mobile, indent=2, ensure_ascii=False) + "\n")
    if sb_notes and not is_example:
        for note in sb_notes:
            print(f"[INFO] {note}", file=sys.stderr)

    # 4. Syntax-check rendered JSON (always) and YAML (if PyYAML is installed)
    json.loads((out_dir / "client/sing-box/desktop-tun.json").read_text(encoding="utf-8"))
    json.loads((out_dir / "client/sing-box/mobile-tun.json").read_text(encoding="utf-8"))
    try:
        import yaml  # type: ignore

        yaml_targets = [
            "server/hysteria2/server.yaml",
            "server/docker/docker-compose.yml",
            "client/windows-clash-verge/profile.yaml",
            "client/windows-clash-verge/dns_config.yaml",
            "client/windows-clash-verge/config.yaml.example",
            "client/macos-clash-verge/profile.yaml",
            "client/macos-clash-verge/dns_config.yaml",
            "client/macos-clash-verge/config.yaml.example",
            "client/linux-clash-verge/profile.yaml",
            "client/linux-clash-verge/dns_config.yaml",
            "client/linux-clash-verge/config.yaml.example",
            "client/android-flclash/flclash-android.yaml",
            "client/ios-clash-mi/clashmi-ios.yaml",
        ]
        if has_backup_node(cfg):
            yaml_targets.extend(
                [
                    "server-backup/hysteria2/server.yaml",
                    "server-backup/docker/docker-compose.yml",
                ]
            )
        for yrel in yaml_targets:
            yaml.safe_load((out_dir / yrel).read_text(encoding="utf-8"))
    except ImportError:
        pass

def main() -> int:
    parser = argparse.ArgumentParser(description="Render EdgeGuard-Proxy templates into dist/")
    parser.add_argument("--env", default=str(ROOT / ".env"), help="Path to local .env file")
    parser.add_argument("--output-dir", default=str(ROOT / "dist"), help="Destination output directory")
    parser.add_argument("--with-cn-games", action="store_true", help="Include optional CN game / ACE / UU Remote direct rules")
    parser.add_argument("--fallback-transport", choices=VALID_FALLBACK_TRANSPORTS, default=None, help="Override FALLBACK_TRANSPORT (ws or xhttp)")
    parser.add_argument("--mihomo-failover-mode", choices=VALID_MIHOMO_FAILOVER_MODES,
                        help="Override MIHOMO_FAILOVER_MODE (fallback or latency)")
    parser.add_argument("--xhttp-mode", choices=VALID_XHTTP_MODES, default=None, help="Override XHTTP_MODE when FALLBACK_TRANSPORT=xhttp")
    parser.add_argument("--save-secrets", action="store_true", help="Persist auto-generated secrets back into `.env`")
    parser.add_argument("--example-check", action="store_true", help="Render using RFC placeholder values (for CI/testing)")
    parser.add_argument("--example-multi-node", action="store_true", help="Render multi-node example with RFC primary + backup VPS")
    args = parser.parse_args()

    env_path = Path(args.env)
    is_ex = args.example_check or args.example_multi_node
    raw_cfg = (
        example_values(with_backup_node=args.example_multi_node)
        if is_ex
        else parse_env_file(env_path)
    )
    if args.fallback_transport:
        raw_cfg["FALLBACK_TRANSPORT"] = args.fallback_transport
        if args.example_multi_node:
            raw_cfg["BACKUP_FALLBACK_TRANSPORT"] = args.fallback_transport
    if args.mihomo_failover_mode:
        raw_cfg["MIHOMO_FAILOVER_MODE"] = args.mihomo_failover_mode
    if args.xhttp_mode:
        raw_cfg["XHTTP_MODE"] = args.xhttp_mode
        if args.example_multi_node:
            raw_cfg["BACKUP_XHTTP_MODE"] = args.xhttp_mode

    out_dir = Path(args.output_dir)
    cfg = render_all(
        raw_cfg=raw_cfg,
        out_dir=out_dir,
        with_cn_games=args.with_cn_games,
        is_example=is_ex,
        save_secrets_env=env_path if args.save_secrets else None,
    )

    transport_desc = cfg["FALLBACK_TRANSPORT"]
    if transport_desc == "xhttp":
        transport_desc = f"xhttp ({cfg['XHTTP_MODE']})"

    print(f"Rendered EdgeGuard-Proxy configs into: {out_dir}")
    print(
        f"  Primary : {cfg['PROXY_DOMAIN']} ({cfg['VPS_IP']}) | "
        f"Fallback: {transport_desc} | CN-games addon: {args.with_cn_games}"
    )
    if has_backup_node(cfg):
        print(f"  Backup  : {cfg['BACKUP_PROXY_DOMAIN']} ({cfg['BACKUP_VPS_IP']}) -> rendered dist/server-backup/ & Multi-Node groups")
    print("  Clients : Mihomo (Win/macOS/Linux/Android/iOS) + Sing-box (desktop-tun.json / mobile-tun.json)")
    if args.save_secrets and not is_ex:
        print(f"  Persisted any newly generated credentials into: {env_path}")
    if not is_ex:
        print("  NOTE: Keep `dist/` and `.env` private; both are ignored by `.gitignore`.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
