# Changelog

All notable changes to **EdgeGuard-Proxy** are documented in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/).

## [2.0.0] - 2026-11-28

### Added
- **Full 5-Platform Cross-Platform Client Suite**:
  - **macOS (`client/macos-clash-verge/`)**: Clash Verge Rev (Mihomo) profile, anti-deadlock DNS template (`geosite:apple-cn`, iCloud CN, WeChat/QQ/WeCom/DingTalk/Feishu suffix-free process direct rules), and macOS `utun` (`stack: system`) reference config.
  - **Linux Desktop (`client/linux-clash-verge/`)**: Clash Verge Rev / standalone Mihomo profile, anti-deadlock DNS template, Linux domestic desktop process rules (`wechat`, `linuxqq`, `feishu`, `dingtalk`), and `stack: system` TUN config.
  - **Android (`client/android-flclash/flclash-android.yaml.tmpl`)**: Self-contained lightweight `.mrs` binary ruleset profile for FlClash / Clash Meta for Android with Android package-name direct rules (`com.tencent.mm`, `com.tencent.mobileqq`, `tv.danmaku.bili`, Alipay/Taobao/JD/Douyin/Amap) placed strictly below the 77-domain AI/anti-fraud layer and above the WebRTC STUN lock.
  - **iOS Parity**: Added remaining 5 IP-checker domains (`ip.sb`, `ifconfig.me`, `ident.me`, `icanhazip.com`, `whoer.net`) to `client/ios-clash-mi/clashmi-ios.yaml.tmpl` for 100% 77-domain AI/anti-fraud parity across all 5 platforms.
- **Optional Next-Gen Xray `XHTTP` Fallback Transport (`FALLBACK_TRANSPORT=xhttp`)**:
  - Preserves `ws` (WebSocket) as the default rock-solid cross-platform fallback while adding full `xhttp` support (`XHTTP_MODE=stream-one|packet-up|auto`) via `server/xray/config-xhttp.json.tmpl`, Caddy `h2c://` reverse proxying (`method POST` anti-probing in `stream-one` so plain GET still returns HTTP 404), and Mihomo `network: xhttp` (`alpn: [h2]`, `x-padding-bytes: 100-1000`) across all 5 client platforms.
  - Added CLI overrides `--fallback-transport` and `--xhttp-mode` in `scripts/render-configs.py`, XHTTP transport auto-detection in `scripts/healthcheck-server.sh`, and detailed comparison/migration guide in `docs/TRANSPORTS.md`.
- **Lightweight Server Monitoring & Sanitized Alert Extension**:
  - Added `scripts/alert-monitor.py` (Python 3 stdlib-only) consuming `scripts/healthcheck-server.sh --json` with alert evaluation for degraded services, TLS certificate `< 15` days remaining (`< 7` days critical), high-frequency 24h TCP 443 fallback takeovers (`>= 10`), Xray errors, and masquerade probe failures.
  - Supports Generic HTTPS JSON Webhook (with optional Bearer auth), Telegram Bot API, and Feishu/Lark Custom Bot Webhook (with official HMAC-SHA256 signing), strictly sanitized zero-PII payloads, fingerprint-based cooldown deduplication, and recovery notifications.
  - Added `server/monitoring/{alert.env.example,edgeguard-monitor.service,edgeguard-monitor.timer}`, optional `--with-monitoring` installation flag in `scripts/install-server.sh`, clean removal in `scripts/uninstall-server.sh`, and documentation in `docs/MONITORING.md`.
- **Offline Ephemeral LAN QR-Code Import Server (`scripts/lan-qr-share.py`)**:
  - Zero-dependency pure-Python ISO/IEC 18004 QR Code encoder (Byte mode, ECC L, V1–V10) with Unicode half-block and `--ascii` / `--invert` terminal rendering plus optional `--clash-scheme` deep-link encoding.
  - Enforces strict RFC 1918 LAN-only binding (rejects `0.0.0.0`, public IPs, and FakeIP/TUN `198.18.0.0/15`), 192-bit constant-time verified one-time token, immediate self-destruction after 1 successful `GET` download (without consuming slot on `HEAD` or `404`), and a 60-second hard auto-shutdown timer.
- **Interactive Setup Wizard (`scripts/init-wizard.py`) & Standalone Reusable Rulesets (`rulesets/`)**:
  - Added `scripts/init-wizard.py` to guide non-ops users through `.env` setup with IPv4/FQDN validation, anti-UDP-blackhole Hysteria 2 Brutal bandwidth recommendations, transport selection, auto-generated high-entropy secrets, backup-on-overwrite safety, and optional immediate rendering.
  - Extracted reusable Mihomo `rule-providers` into `rulesets/{ai-core.yaml,ai-antifraud.yaml,ai-zero-leak-classical.yaml,webrtc-stun-lock.yaml,cn-games-direct.yaml,README.md}` for drop-in subscription in any existing Clash/Mihomo setup.
- **Expanded Automated Testing & Three-Core CI**:
  - Expanded `tests/` from 14 to 30 unit & security-invariant tests covering all 5 client platforms, `WS` + `XHTTP`, alert evaluation/sanitization/cooldown/mock-server delivery, ISO/IEC 18004 QR round-trip decoding & ephemeral HTTP self-destruction, wizard validation/recommendations, and ruleset-to-template parity.
  - Upgraded `.github/workflows/ci.yml` to validate all 5 client platforms across `WS` and `XHTTP` + all 5 standalone rulesets in real **Mihomo**, validate both `WS` and `XHTTP` server configs in real **Xray-core** and **Caddy**, and dry-run `--with-monitoring`.

## [1.0.0] - 2026-11-28

### Added
- **Single-VPS Dual-Protocol Architecture**: Primary Hysteria 2 (QUIC + Brutal + 1,000-port iptables NAT hopping) paired with loopback-isolated Xray-core VLESS-WS behind Caddy on TCP 443, locking both transports to the exact same IPv4 egress (`direct.mode: 4` / `UseIPv4`) with equivalent private-CIDR ACLs.
- **Unified Zero-Conflict TLS Lifecycle**: Caddy manages ACME TLS 1.3 certificates and serves a static masquerade host (returning HTTP 404 on plain GET probes to the WS path) while a daily `systemd` timer atomically syncs updated certificates (`0640 root:hysteria`) to Hysteria 2.
- **Standalone Caddy Snippet**: `server/caddy/edgeguard-site-snippet.caddy.tmpl` for non-intrusive integration onto servers already hosting other Caddy sites.
- **Cross-Platform Client Templates**:
  - Windows `Clash Verge Rev` (Mihomo) with pure-IP anti-DNS-deadlock endpoints, IP-literal DoH, 8-layer zero-leak AI/anti-fraud routing (`GEOIP,CN,DIRECT,no-resolve`), and optional `--with-cn-games` domestic gaming/ACE/UU Remote direct rules.
  - iPadOS / iOS `Clash Mi` profile using lightweight binary `.mrs` rulesets optimized for the 50 MB NetworkExtension memory limit.
- **Full Operational & Verification Tooling**:
  - `scripts/render-configs.py` with auto-generated secrets, `--save-secrets` persistence, `--with-cn-games`, and `--example-check`.
  - `scripts/install-server.sh` (idempotent Ubuntu/Debian `amd64`/`arm64` installer with Xray SHA-256 verification and `--dry-run`) and `scripts/uninstall-server.sh` (clean rollback).
  - `scripts/healthcheck-server.sh` (read-only VPS operational check with `--json` mode).
  - `scripts/verify-client.py` (FakeIP, live AI CSP audit, random-subdomain DNS leak, literal IPv6, UDP STUN) and `scripts/chaos-udp-failover.py` (self-cleaning UDP blackhole failover verification).
  - `scripts/audit-sanitization.py` + `scripts/install-git-hooks.sh` (local & CI privacy leak gate).
  - `scripts/windows-expand-dynamic-ports.ps1` (expands Windows TCP/UDP dynamic ports to 49,152).
- **Automated Test Suite & Three-Core CI**:
  - `tests/` unit and architectural security-invariant test suite.
  - GitHub Actions CI (`actions/checkout@v7`, `actions/setup-python@v7`) running sanitization audit, `unittest`, `ShellCheck`, plus real official `Mihomo`, `Xray-core`, and `Caddy` validation against rendered example configs.
- **Bilingual Documentation & Sanitized Engineering Reports**: `README.md`, `README.en.md`, `docs/{ARCHITECTURE,DEPLOYMENT,BENCHMARKS,POSTMORTEMS,TROUBLESHOOTING,SECURITY,PRIVACY_CHECKLIST}.md`.
