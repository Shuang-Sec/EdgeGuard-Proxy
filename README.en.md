# EdgeGuard-Proxy

[![CI](https://github.com/Shuang-Sec/EdgeGuard-Proxy/actions/workflows/ci.yml/badge.svg)](https://github.com/Shuang-Sec/EdgeGuard-Proxy/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/VPS-Ubuntu%20%7C%20Debian%20(arm64%20%2F%20amd64)-informational)]()
[![Client](https://img.shields.io/badge/Clients-Mihomo%20%2B%20Sing--box%20(5%20OS)-success)]()
[![Upstream Watchdog](https://github.com/Shuang-Sec/EdgeGuard-Proxy/actions/workflows/upstream-compat.yml/badge.svg)](https://github.com/Shuang-Sec/EdgeGuard-Proxy/actions/workflows/upstream-compat.yml)

[中文](README.md) | [English](README.en.md)

> **A battle-tested personal proxy architecture & dual-core (`Mihomo` + `Sing-box`) cross-platform engineering suite featuring dual-protocol auto-failover (`Hysteria 2` + `WS`/`XHTTP`), optional multi-node AI exit-IP pinning, Brutal auto-tuning, offline local diagnostics, and bare-metal / Docker / Ansible deployment.**

**EdgeGuard-Proxy** is purpose-built for **individual self-hosted personal deployments** on a single VPS (or an optional primary + backup multi-region pair) with `< 35 MB` combined proxy RAM footprint:

1. **ISP UDP Blackhole Resilience + Optional Multi-Node AI Exit Matrix**: Pairs **Hysteria 2** (QUIC + Brutal + 1,000-port UDP hopping) with **Xray VLESS behind Caddy on TCP 443** (`ws` default or optional `xhttp` HTTP/2 h2c, [docs/TRANSPORTS.md](docs/TRANSPORTS.md)). When an optional backup VPS is added in `.env` ([docs/MULTI_NODE.md](docs/MULTI_NODE.md)), **`AI` stays strictly pinned to the primary VPS's invariant exit IP** (preventing cross-region IP-jump fraud flags) while `PROXY` gets 4-path cross-node failover.
2. **Immune to Circular DNS Bootstrap Deadlocks**: Pure IPv4 endpoints + strict SNI TLS verification + static `hosts` + IP-literal DoH (`223.5.5.5` / `1.12.12.12`) across both Mihomo and Sing-box.
3. **8-Layer Zero-Leak AI/Anti-Fraud Routing + Standalone Rulesets**: Pins AI web apps plus 77 curated anti-fraud/CAPTCHA/fingerprinting/telemetry/billing domains above all domestic rules, fixes `GEOIP,CN,DIRECT,no-resolve`, blocks both `AAAA` DNS and literal IPv6 packets in `0 ms`, and locks WebRTC/STUN UDP traffic ([rulesets/README.md](rulesets/README.md)).
4. **Dual-Core Client Suite (`Mihomo` + `Sing-box`) + Auto-Tuner + Offline Local Dashboard + Ephemeral LAN QR**:
   - Generates configs for **Windows / macOS / Linux / Android / iOS (Mihomo)** AND **Sing-box `>= 1.12` / `v1.14+` desktop & mobile** ([client/sing-box/README.md](client/sing-box/README.md)).
   - Automated Brutal bandwidth & jitter calibrator (`scripts/tune-brutal.py`), offline local 127.0.0.1 Web/TUI diagnostic dashboard (`scripts/edgeguard-dash.py`, auto-discovering Clash Verge Rev Named Pipe / Unix socket / Mihomo / Sing-box Clash API), and ephemeral 1-download/60s LAN QR sharing (`scripts/lan-qr-share.py`).
5. **Bare-Metal / Docker / Ansible IaC + Hardened Monitoring + Weekly 5-Core Upstream Watchdog CI**:
   - Supports `scripts/install-server.sh` (`--with-monitoring`, `--upgrade-binaries`), hardened read-only **Docker Compose** ([deploy/docker/README.md](deploy/docker/README.md)), and **Ansible Playbook** ([deploy/ansible/README.md](deploy/ansible/README.md)), backed by weekly live 5-core compatibility checks (`Mihomo`, `Sing-box`, `Xray-core`, `Caddy`, `Hysteria 2`).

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
