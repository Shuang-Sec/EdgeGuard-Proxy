# EdgeGuard-Proxy

[![CI](https://github.com/Shuang-Sec/EdgeGuard-Proxy/actions/workflows/ci.yml/badge.svg)](https://github.com/Shuang-Sec/EdgeGuard-Proxy/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/VPS-Ubuntu%20%7C%20Debian%20(arm64%20%2F%20amd64)-informational)]()
[![Client](https://img.shields.io/badge/Clients-Win%20%7C%20macOS%20%7C%20Linux%20%7C%20Android%20%7C%20iOS-success)]()

[中文](README.md) | [English](README.en.md)

> **A battle-tested, single-VPS personal proxy architecture & cross-platform toolkit featuring dual-protocol auto-failover (`Hysteria 2` + `WS`/`XHTTP` with invariant exit IP), anti-DNS-deadlock engineering, zero-leak AI/anti-fraud routing, ephemeral LAN QR sharing, and lightweight sanitized alerting.**

**EdgeGuard-Proxy** is purpose-built for **individual self-hosted personal deployments** on a single Linux VPS (`amd64` or `arm64`, `< 35 MB` combined proxy RAM footprint). Every design decision in this repository comes from real-world troubleshooting across evening ISP UDP blackholes, high packet loss, and strict AI anti-fraud checks:

1. **ISP UDP Blackhole Resilience with Invariant Exit IP (`WS` default + optional `XHTTP`)**: Pairs **Hysteria 2** (QUIC + Brutal + 1,000-port UDP hopping) as primary transport with **Xray VLESS behind Caddy on TCP 443** as automatic fallback — defaulting to rock-solid `WebSocket` (`ws`) with an optional next-gen `XHTTP` (`h2c` HTTP/2 multiplexed) mode ([docs/TRANSPORTS.md](docs/TRANSPORTS.md)). Both transports enforce IPv4-only egress (`direct.mode: 4` / `UseIPv4`), so failover happens silently in ~12 seconds with **zero external IP change**.
2. **Immune to Circular DNS Bootstrap Deadlocks**: Client profiles across all 5 platforms connect by pure IPv4 (`route-exclude-address`) while enforcing strict SNI TLS verification (`skip-cert-verify: false`), backed by static `hosts` and IP-literal DoH (`223.5.5.5` / `1.12.12.12`).
3. **8-Layer Zero-Leak AI/Anti-Fraud Routing + Standalone Reusable Rulesets**: Pins AI web apps plus 77 curated anti-fraud, fingerprinting, CAPTCHA, telemetry, auth, billing, and IP-checker domains above all domestic rules, fixes `GEOIP,CN,DIRECT,no-resolve`, blocks both `AAAA` DNS and literal IPv6 packets in `0 ms`, and locks WebRTC/STUN UDP traffic. Existing Clash/Mihomo users can subscribe directly to our standalone rulesets under [`rulesets/`](rulesets/README.md).
4. **Full 5-Platform Client Suite + Interactive Wizard + Ephemeral LAN QR Share**:
   - Templates for **Windows / macOS / Linux (`Clash Verge Rev` / Mihomo)**, **Android (`FlClash` / CMFA `.mrs`)**, and **iPadOS/iOS (`Clash Mi` `.mrs`)**.
   - Interactive setup wizard (`scripts/init-wizard.py`) computing safe anti-blackhole Brutal caps from real broadband/VPS speeds.
   - Offline ephemeral LAN QR import server (`scripts/lan-qr-share.py`, pure stdlib ISO/IEC 18004 QR encoder): binds strictly to an RFC 1918 LAN IP, issues a 192-bit one-time token, and self-destructs immediately after 1 download or 60 seconds.
5. **Lightweight Optional Server Monitoring & Sanitized Alerts**: Built on `scripts/healthcheck-server.sh --json` with a `systemd` timer + `scripts/alert-monitor.py` supporting Generic Webhook, Telegram Bot, and Feishu/Lark (with HMAC-SHA256 signing) — strictly zero-PII payloads, cooldown deduplication, alerting on TLS cert `< 15` days, degraded services, or high-frequency 24h TCP 443 fallback takeovers ([docs/MONITORING.md](docs/MONITORING.md)).

---

## Verified Real-World Highlights (Sanitized)

Full methodology and data tables are documented in [docs/BENCHMARKS.md](docs/BENCHMARKS.md) and [docs/POSTMORTEMS.md](docs/POSTMORTEMS.md):

- **30+ Hours Continuous Stability**: Zero restarts, zero deadlocks, zero DNS timeouts across evening peak hours; `2.3 GB+` transferred smoothly on `< 35 MB` server RAM (`Hysteria 2` + `Xray`).
- **28s Simulated UDP Blackhole Chaos Test**: Automatic failover from Hysteria 2 to `VLESS-TCP443` in **`12.2 s`** and automatic recovery back to Hysteria 2 in **`20.9 s`**, with invariant exit IPv4 throughout.
- **20% Raw Cross-Border Loss Survival**: Maintained stable connectivity and `9.0 Mbps` sustained throughput over Hysteria 2 Brutal while raw direct TCP handshakes stalled for `1.9–6.5 s`.
- **Zero-Leak AI Audit**: **`161/161`** live third-party CSP domains extracted from major AI platforms + 59 curated anti-fraud/unknown canary domains resolved 100% via FakeIP; **`40/40`** interleaved random-subdomain DNS tests showed `0` local ISP DNS leaks; literal IPv6 blocked in `0 ms`; UDP STUN reflected the exact VPS IPv4 across Hysteria 2, VLESS-WS, and all 3 Xray XHTTP modes (`12/12` pass).
- **Live ARM64 XHTTP & Hardened `systemd` Monitor Verification**: `xhttp:stream-one` completed 10-way concurrent HTTPS in **`2.54 s`** (vs `3.62 s` on WS), achieved **`+33%`** controlled throughput over WS with strict `HTTP 404` anti-probe on both path and subpaths, and `edgeguard-monitor.service` passed full alert/cooldown/recovery testing under `ProtectSystem=strict` with zero PII leakage across Webhook, Telegram, and Feishu HMAC-SHA256.

---

## Quick Start

See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for the complete guide.

```bash
git clone https://github.com/Shuang-Sec/EdgeGuard-Proxy.git
cd EdgeGuard-Proxy

# Option A (Recommended): Interactive wizard with safe Brutal cap recommendations
python3 scripts/init-wizard.py

# Option B: Manual .env + renderer (WS default or optional XHTTP)
cp .env.example .env
python3 scripts/render-configs.py --save-secrets
# or: python3 scripts/render-configs.py --save-secrets --with-cn-games
# or: python3 scripts/render-configs.py --save-secrets --fallback-transport xhttp

# On your Ubuntu/Debian VPS (amd64 or arm64):
sudo bash scripts/install-server.sh --dist-dir ./dist/server --dry-run
sudo bash scripts/install-server.sh --dist-dir ./dist/server --with-monitoring
sudo bash scripts/healthcheck-server.sh

# Effortless offline LAN QR import for iPad / iPhone / Android (self-destructs after 1 scan or 60s):
python3 scripts/lan-qr-share.py --profile ios
python3 scripts/lan-qr-share.py --profile android

# End-to-end zero-leak client verification:
python3 scripts/verify-client.py --expected-vps-ip <YOUR_VPS_IP> --proxy-domain <YOUR_DOMAIN> --dns-rounds 20 --check-csp
```

> Troubleshooting FAQ: [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | Transports: [docs/TRANSPORTS.md](docs/TRANSPORTS.md) | Monitoring: [docs/MONITORING.md](docs/MONITORING.md) | Standalone Rulesets: [rulesets/README.md](rulesets/README.md) | Tests: `python3 -m unittest discover -s tests -v`

---

## Privacy & Security Guarantee

This repository ships **templates and tooling only** (using RFC 5737 `203.0.113.10` and RFC 2606 `proxy.example.com` placeholders). Every commit and full Git history is continuously gated by `scripts/audit-sanitization.py` in GitHub Actions CI, alongside real **Mihomo, Xray-core (SHA-256 verified), and Caddy** validation across both `WS` and `XHTTP` modes and all standalone rulesets. Review [docs/SECURITY.md](docs/SECURITY.md) and [docs/PRIVACY_CHECKLIST.md](docs/PRIVACY_CHECKLIST.md) before deploying or forking.

## License

[MIT License](LICENSE) © 2026 [Shuang-Sec](https://github.com/Shuang-Sec)
