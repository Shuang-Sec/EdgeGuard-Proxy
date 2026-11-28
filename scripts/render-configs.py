#!/usr/bin/env python3
"""Render EdgeGuard-Proxy server and cross-platform client templates from `.env` into `dist/`.

Design goals:
- Keep all real IPs, domains, passwords, UUIDs, and fallback paths out of Git.
- Auto-generate cryptographically random credentials when left blank in `.env`.
- Optionally persist auto-generated secrets back into `.env` (`--save-secrets`) so
  future re-renders preserve deployed credentials.
- Support both default `ws` (WebSocket) and optional next-gen `xhttp` fallback transports
  (`FALLBACK_TRANSPORT=ws|xhttp`, `XHTTP_MODE=stream-one|packet-up|auto`).
- Render cross-platform clients: Windows, macOS, Linux desktop (Clash Verge Rev / Mihomo),
  Android (FlClash / CMFA `.mrs`), and iPadOS/iOS (Clash Mi `.mrs`).
- Support `--with-cn-games` to inject optional domestic game/anti-cheat direct rules.
- Support `--example-check` using RFC 5737 / RFC 2606 placeholders for CI validation.
"""

import argparse
import ipaddress
import json
import os
import re
import secrets
import shutil
import stat
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

VALID_FALLBACK_TRANSPORTS = ("ws", "xhttp")
VALID_XHTTP_MODES = ("stream-one", "packet-up", "auto")
DOMAIN_LABEL_RE = re.compile(r"^(?!-)[A-Za-z0-9-]{1,63}(?<!-)$")
WS_PATH_RE = re.compile(r"^/[A-Za-z0-9._~/-]+$")


def validate_fqdn(raw: str, key: str) -> str:
    val = raw.strip().lower()
    if not val or "://" in val or "/" in val or any(ch.isspace() for ch in val):
        raise ValueError(f"{key} must be a bare FQDN without scheme/path/whitespace, got: {raw!r}")
    labels = val.split(".")
    if len(labels) < 2 or any(not DOMAIN_LABEL_RE.match(lbl) for lbl in labels) or labels[-1].isdigit():
        raise ValueError(f"{key} is not a valid FQDN: {raw!r}")
    return val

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


def example_values(fallback_transport: str = "ws", xhttp_mode: str = "stream-one") -> dict[str, str]:
    return {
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


def validate_and_fill(cfg: dict[str, str], is_example: bool) -> tuple[dict[str, str], dict[str, str]]:
    cfg = dict(cfg)
    required = ["VPS_IP", "PROXY_DOMAIN"]
    for key in required:
        if not cfg.get(key):
            raise ValueError(f"Missing required key `{key}` in configuration.")

    # Validate IPv4 & FQDNs
    ip = ipaddress.ip_address(cfg["VPS_IP"])
    if ip.version != 4:
        raise ValueError(f"VPS_IP must be an IPv4 address, got: {cfg['VPS_IP']}")
    cfg["PROXY_DOMAIN"] = validate_fqdn(cfg["PROXY_DOMAIN"], "PROXY_DOMAIN")

    # Defaults
    defaults = {
        "EXTRA_DIRECT_DOMAINS": "",
        "HY2_PORT": "24443",
        "HY2_HOP_START": "24444",
        "HY2_HOP_END": "25443",
        "HY2_HOP_INTERVAL": "30",
        "XRAY_LOCAL_PORT": "28443",
        "FALLBACK_TRANSPORT": "ws",
        "XHTTP_MODE": "stream-one",
        "SERVER_UP_MBPS": "300",
        "SERVER_DOWN_MBPS": "300",
        "PC_UP_MBPS": "45",
        "PC_DOWN_MBPS": "150",
        "MOBILE_UP_MBPS": "30",
        "MOBILE_DOWN_MBPS": "120",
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

    cfg["XHTTP_MODE"] = cfg["XHTTP_MODE"].strip().lower()
    if cfg["XHTTP_MODE"] not in VALID_XHTTP_MODES:
        raise ValueError(f"XHTTP_MODE must be one of {VALID_XHTTP_MODES}, got: {cfg['XHTTP_MODE']}")

    # Validate integer ports/rates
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

    # Auto-generate secrets if left blank; strictly validate user-supplied secrets
    generated: dict[str, str] = {}
    if not cfg.get("HY2_PASSWORD"):
        cfg["HY2_PASSWORD"] = secrets.token_hex(32)
        generated["HY2_PASSWORD"] = cfg["HY2_PASSWORD"]
    else:
        pw = cfg["HY2_PASSWORD"]
        if any(ord(ch) < 32 or ch in ('"', "\\", "\x7f") for ch in pw):
            raise ValueError("HY2_PASSWORD must not contain control characters, quotes, or backslashes.")

    if not cfg.get("XRAY_UUID"):
        cfg["XRAY_UUID"] = str(uuid.uuid4())
        generated["XRAY_UUID"] = cfg["XRAY_UUID"]
    else:
        try:
            cfg["XRAY_UUID"] = str(uuid.UUID(cfg["XRAY_UUID"]))
        except ValueError as exc:
            raise ValueError(f"XRAY_UUID must be a valid UUID, got: {cfg['XRAY_UUID']!r}") from exc

    if not cfg.get("WS_PATH"):
        cfg["WS_PATH"] = f"/edge-sync-{secrets.token_hex(10)}"
        generated["WS_PATH"] = cfg["WS_PATH"]
    else:
        raw_path = cfg["WS_PATH"].strip()
        if not raw_path.startswith("/"):
            raw_path = "/" + raw_path
        raw_path = raw_path.rstrip("/")
        if not raw_path or raw_path == "/":
            raise ValueError("WS_PATH must be a non-root hidden path (e.g. /edge-sync-...), not '/'.")
        if "//" in raw_path or ".." in raw_path or not WS_PATH_RE.match(raw_path):
            raise ValueError(
                f"WS_PATH contains invalid characters (use URL-safe path characters without spaces/quotes): {cfg['WS_PATH']!r}"
            )
        cfg["WS_PATH"] = raw_path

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

    # XHTTP over HTTP/2 cleartext (h2c) to local Xray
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


def build_client_fallback_proxy_block(cfg: dict[str, str], indent: int = 0) -> str:
    pad = " " * indent
    transport = cfg["FALLBACK_TRANSPORT"]
    common = [
        f"{pad}- name: Fallback-VLESS-TCP443",
        f"{pad}  type: vless",
        f"{pad}  server: {cfg['VPS_IP']}",
        f"{pad}  port: 443",
        f"{pad}  uuid: {cfg['XRAY_UUID']}",
        f"{pad}  tls: true",
        f"{pad}  servername: {cfg['PROXY_DOMAIN']}",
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
            f"{pad}    path: {cfg['WS_PATH']}",
            f"{pad}    headers:",
            f"{pad}      Host: {cfg['PROXY_DOMAIN']}",
        ]
    else:
        extra = [
            f"{pad}  alpn:",
            f"{pad}  - h2" if indent == 0 else f"{pad}    - h2",
            f"{pad}  udp: true",
            f"{pad}  network: xhttp",
            f"{pad}  xhttp-opts:",
            f"{pad}    path: {cfg['WS_PATH']}",
            f"{pad}    host: {cfg['PROXY_DOMAIN']}",
            f"{pad}    mode: {cfg['XHTTP_MODE']}",
            f'{pad}    x-padding-bytes: "100-1000"',
        ]
    return "\n".join(common + extra)


def build_replacements(cfg: dict[str, str], with_cn_games: bool) -> dict[str, str]:
    extras = [d.strip() for d in cfg.get("EXTRA_DIRECT_DOMAINS", "").split(",") if d.strip()]
    all_own = [cfg["PROXY_DOMAIN"]] + extras

    extra_direct_rules = "\n".join(f"- DOMAIN,{d},DIRECT" for d in extras)
    ios_extra_direct_rules = "\n".join(f"  - DOMAIN,{d},DIRECT" for d in extras)
    extra_fake_ip_filters = "\n".join(f"  - '{d}'" for d in extras)
    ios_extra_fake_ip_filters = "\n".join(f"    - '{d}'" for d in extras)
    extra_hosts = "\n".join(f"  '{d}': {cfg['VPS_IP']}" for d in extras)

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

    return {
        "__VPS_IP__": cfg["VPS_IP"],
        "__PROXY_DOMAIN__": cfg["PROXY_DOMAIN"],
        "__HY2_PORT__": cfg["HY2_PORT"],
        "__HY2_HOP_START__": cfg["HY2_HOP_START"],
        "__HY2_HOP_END__": cfg["HY2_HOP_END"],
        "__HY2_HOP_INTERVAL__": cfg["HY2_HOP_INTERVAL"],
        "__XRAY_LOCAL_PORT__": cfg["XRAY_LOCAL_PORT"],
        "__FALLBACK_TRANSPORT__": cfg["FALLBACK_TRANSPORT"],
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


def render_all(
    raw_cfg: dict[str, str],
    out_dir: Path,
    with_cn_games: bool = False,
    is_example: bool = False,
    save_secrets_env: Path | None = None,
) -> dict[str, str]:
    cfg, generated = validate_and_fill(raw_cfg, is_example=is_example)
    if save_secrets_env is not None and generated and not is_example:
        save_generated_secrets_to_env(save_secrets_env, generated)

    repl = build_replacements(cfg, with_cn_games=with_cn_games)

    if out_dir.exists():
        shutil.rmtree(out_dir)

    xray_src = (
        "server/xray/config-xhttp.json.tmpl"
        if cfg["FALLBACK_TRANSPORT"] == "xhttp"
        else "server/xray/config.json.tmpl"
    )

    template_map = [
        ("server/caddy/Caddyfile.tmpl", "server/caddy/Caddyfile"),
        ("server/caddy/edgeguard-site-snippet.caddy.tmpl", "server/caddy/edgeguard-site-snippet.caddy"),
        ("server/hysteria2/server.yaml.tmpl", "server/hysteria2/server.yaml"),
        (xray_src, "server/xray/config.json"),
        ("server/firewall/hysteria2-firewall.sh.tmpl", "server/firewall/hysteria2-firewall"),
        ("server/firewall/hysteria2-firewall-remove.sh.tmpl", "server/firewall/hysteria2-firewall-remove"),
        ("server/cert-sync/sync-caddy-hysteria2-cert.sh.tmpl", "server/cert-sync/sync-caddy-hysteria2-cert.sh"),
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

    static_copies = [
        ("server/caddy/www/index.html", "server/caddy/www/index.html"),
        ("server/caddy/www/robots.txt", "server/caddy/www/robots.txt"),
        ("server/hysteria2/hysteria2.service", "server/hysteria2/hysteria2.service"),
        ("server/xray/xray-fallback.service", "server/xray/xray-fallback.service"),
        ("server/firewall/hysteria2-firewall.service", "server/firewall/hysteria2-firewall.service"),
        ("server/cert-sync/sync-caddy-hysteria2-cert.service", "server/cert-sync/sync-caddy-hysteria2-cert.service"),
        ("server/cert-sync/sync-caddy-hysteria2-cert.timer", "server/cert-sync/sync-caddy-hysteria2-cert.timer"),
        ("server/monitoring/alert.env.example", "server/monitoring/alert.env.example"),
        ("server/monitoring/edgeguard-monitor.service", "server/monitoring/edgeguard-monitor.service"),
        ("server/monitoring/edgeguard-monitor.timer", "server/monitoring/edgeguard-monitor.timer"),
        ("scripts/healthcheck-server.sh", "server/monitoring/healthcheck-server.sh"),
        ("scripts/alert-monitor.py", "server/monitoring/alert-monitor.py"),
        ("server/sysctl/99-hysteria2-udp.conf", "server/sysctl/99-hysteria2-udp.conf"),
        ("server/sysctl/99-tcp-bbr.conf", "server/sysctl/99-tcp-bbr.conf"),
    ]

    for src_rel, dst_rel in template_map:
        src = ROOT / src_rel
        dst = out_dir / dst_rel
        rendered = render_text(src.read_text(encoding="utf-8"), repl)
        write_lf(dst, rendered)

    for src_rel, dst_rel in static_copies:
        src = ROOT / src_rel
        dst = out_dir / dst_rel
        write_lf(dst, src.read_text(encoding="utf-8"))

    # Syntax-check rendered JSON (always) and YAML (if PyYAML is installed)
    json.loads((out_dir / "server/xray/config.json").read_text(encoding="utf-8"))
    try:
        import yaml  # type: ignore

        for yrel in [
            "server/hysteria2/server.yaml",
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
        ]:
            yaml.safe_load((out_dir / yrel).read_text(encoding="utf-8"))
    except ImportError:
        pass

    return cfg


def main() -> int:
    parser = argparse.ArgumentParser(description="Render EdgeGuard-Proxy templates into dist/")
    parser.add_argument("--env", default=str(ROOT / ".env"), help="Path to local .env file")
    parser.add_argument("--output-dir", default=str(ROOT / "dist"), help="Destination output directory")
    parser.add_argument("--with-cn-games", action="store_true", help="Include optional CN game / ACE / UU Remote direct rules")
    parser.add_argument("--fallback-transport", choices=VALID_FALLBACK_TRANSPORTS, default=None, help="Override FALLBACK_TRANSPORT (ws or xhttp)")
    parser.add_argument("--xhttp-mode", choices=VALID_XHTTP_MODES, default=None, help="Override XHTTP_MODE when FALLBACK_TRANSPORT=xhttp")
    parser.add_argument("--save-secrets", action="store_true", help="Persist auto-generated secrets back into `.env`")
    parser.add_argument("--example-check", action="store_true", help="Render using RFC placeholder values (for CI/testing)")
    args = parser.parse_args()

    env_path = Path(args.env)
    raw_cfg = example_values() if args.example_check else parse_env_file(env_path)
    if args.fallback_transport:
        raw_cfg["FALLBACK_TRANSPORT"] = args.fallback_transport
    if args.xhttp_mode:
        raw_cfg["XHTTP_MODE"] = args.xhttp_mode

    out_dir = Path(args.output_dir)
    cfg = render_all(
        raw_cfg=raw_cfg,
        out_dir=out_dir,
        with_cn_games=args.with_cn_games,
        is_example=args.example_check,
        save_secrets_env=env_path if args.save_secrets else None,
    )

    transport_desc = cfg["FALLBACK_TRANSPORT"]
    if transport_desc == "xhttp":
        transport_desc = f"xhttp ({cfg['XHTTP_MODE']})"

    print(f"Rendered EdgeGuard-Proxy configs into: {out_dir}")
    print(
        f"  Domain: {cfg['PROXY_DOMAIN']} | VPS IP: {cfg['VPS_IP']} | "
        f"Fallback: {transport_desc} | CN-games addon: {args.with_cn_games}"
    )
    print("  Clients: windows-clash-verge, macos-clash-verge, linux-clash-verge, android-flclash, ios-clash-mi")
    if args.save_secrets and not args.example_check:
        print(f"  Persisted any newly generated credentials into: {env_path}")
    if not args.example_check:
        print("  NOTE: Keep `dist/` and `.env` private; both are ignored by `.gitignore`.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
