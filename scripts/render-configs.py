#!/usr/bin/env python3
"""Render EdgeGuard-Proxy server and client templates from local `.env` into `dist/`.

Design goals:
- Keep all real IPs, domains, passwords, UUIDs, and WebSocket paths out of Git.
- Auto-generate cryptographically random credentials when left blank in `.env`.
- Optionally persist auto-generated secrets back into `.env` (`--save-secrets`) so
  future re-renders preserve deployed credentials.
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
            f"Copy `.env.example` to `.env` and fill in VPS_IP and PROXY_DOMAIN first."
        )
    for raw_line in path.read_text(encoding="utf-8").splitlines():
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
    lines = env_path.read_text(encoding="utf-8").splitlines()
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


def example_values() -> dict[str, str]:
    return {
        "VPS_IP": "203.0.113.10",
        "PROXY_DOMAIN": "proxy.example.com",
        "EXTRA_DIRECT_DOMAINS": "app.example.com",
        "HY2_PORT": "24443",
        "HY2_HOP_START": "24444",
        "HY2_HOP_END": "25443",
        "HY2_HOP_INTERVAL": "30",
        "XRAY_LOCAL_PORT": "28443",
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

    # Validate IPv4
    ip = ipaddress.ip_address(cfg["VPS_IP"])
    if ip.version != 4:
        raise ValueError(f"VPS_IP must be an IPv4 address, got: {cfg['VPS_IP']}")

    # Defaults
    defaults = {
        "EXTRA_DIRECT_DOMAINS": "",
        "HY2_PORT": "24443",
        "HY2_HOP_START": "24444",
        "HY2_HOP_END": "25443",
        "HY2_HOP_INTERVAL": "30",
        "XRAY_LOCAL_PORT": "28443",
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

    # Auto-generate secrets if left blank
    generated: dict[str, str] = {}
    if not cfg.get("HY2_PASSWORD"):
        cfg["HY2_PASSWORD"] = secrets.token_hex(32)
        generated["HY2_PASSWORD"] = cfg["HY2_PASSWORD"]
    if not cfg.get("XRAY_UUID"):
        cfg["XRAY_UUID"] = str(uuid.uuid4())
        generated["XRAY_UUID"] = cfg["XRAY_UUID"]
    if not cfg.get("WS_PATH"):
        cfg["WS_PATH"] = f"/edge-sync-{secrets.token_hex(10)}"
        generated["WS_PATH"] = cfg["WS_PATH"]
    if not cfg["WS_PATH"].startswith("/"):
        cfg["WS_PATH"] = "/" + cfg["WS_PATH"]

    if not is_example and cfg["PROXY_DOMAIN"].endswith(".example.com"):
        print(
            "[WARN] PROXY_DOMAIN is still using an example.com placeholder. "
            "Replace it in `.env` before deploying to production.",
            file=sys.stderr,
        )

    return cfg, generated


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
        "__SERVER_UP_MBPS__": cfg["SERVER_UP_MBPS"],
        "__SERVER_DOWN_MBPS__": cfg["SERVER_DOWN_MBPS"],
        "__PC_UP_MBPS__": cfg["PC_UP_MBPS"],
        "__PC_DOWN_MBPS__": cfg["PC_DOWN_MBPS"],
        "__MOBILE_UP_MBPS__": cfg["MOBILE_UP_MBPS"],
        "__MOBILE_DOWN_MBPS__": cfg["MOBILE_DOWN_MBPS"],
        "__HY2_PASSWORD__": cfg["HY2_PASSWORD"],
        "__XRAY_UUID__": cfg["XRAY_UUID"],
        "__WS_PATH__": cfg["WS_PATH"],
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

    template_map = [
        ("server/caddy/Caddyfile.tmpl", "server/caddy/Caddyfile"),
        ("server/caddy/edgeguard-site-snippet.caddy.tmpl", "server/caddy/edgeguard-site-snippet.caddy"),
        ("server/hysteria2/server.yaml.tmpl", "server/hysteria2/server.yaml"),
        ("server/xray/config.json.tmpl", "server/xray/config.json"),
        ("server/firewall/hysteria2-firewall.sh.tmpl", "server/firewall/hysteria2-firewall"),
        ("server/firewall/hysteria2-firewall-remove.sh.tmpl", "server/firewall/hysteria2-firewall-remove"),
        ("server/cert-sync/sync-caddy-hysteria2-cert.sh.tmpl", "server/cert-sync/sync-caddy-hysteria2-cert.sh"),
        ("client/windows-clash-verge/profile.yaml.tmpl", "client/windows-clash-verge/profile.yaml"),
        ("client/windows-clash-verge/dns_config.yaml.tmpl", "client/windows-clash-verge/dns_config.yaml"),
        ("client/windows-clash-verge/config.yaml.example", "client/windows-clash-verge/config.yaml.example"),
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
    parser.add_argument("--save-secrets", action="store_true", help="Persist auto-generated secrets back into `.env`")
    parser.add_argument("--example-check", action="store_true", help="Render using RFC placeholder values (for CI/testing)")
    args = parser.parse_args()

    env_path = Path(args.env)
    raw_cfg = example_values() if args.example_check else parse_env_file(env_path)
    out_dir = Path(args.output_dir)
    cfg = render_all(
        raw_cfg=raw_cfg,
        out_dir=out_dir,
        with_cn_games=args.with_cn_games,
        is_example=args.example_check,
        save_secrets_env=env_path if args.save_secrets else None,
    )

    print(f"Rendered EdgeGuard-Proxy configs into: {out_dir}")
    print(f"  Domain: {cfg['PROXY_DOMAIN']} | VPS IP: {cfg['VPS_IP']} | CN-games addon: {args.with_cn_games}")
    if args.save_secrets and not args.example_check:
        print(f"  Persisted any newly generated credentials into: {env_path}")
    if not args.example_check:
        print("  NOTE: Keep `dist/` and `.env` private; both are ignored by `.gitignore`.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
