# Changelog

All notable changes to **EdgeGuard-Proxy** are documented in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/).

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
