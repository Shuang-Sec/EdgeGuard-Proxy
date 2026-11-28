# EdgeGuard-Proxy

[![CI](https://github.com/Shuang-Sec/EdgeGuard-Proxy/actions/workflows/ci.yml/badge.svg)](https://github.com/Shuang-Sec/EdgeGuard-Proxy/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/VPS-Ubuntu%20%7C%20Debian%20(arm64%20%2F%20amd64)-informational)]()
[![Client](https://img.shields.io/badge/Client-Clash%20Verge%20Rev%20%7C%20Clash%20Mi%20iOS-success)]()

[中文](README.md) | [English](README.en.md)

> **A battle-tested, single-VPS personal proxy architecture & reproducible toolkit featuring dual-protocol auto-failover (invariant exit IP), anti-DNS-deadlock engineering, and zero-leak AI/anti-fraud routing.**

**EdgeGuard-Proxy** is purpose-built for **individual self-hosted personal deployments** on a single Linux VPS (`amd64` or `arm64`, `< 35 MB` combined proxy RAM footprint). Every design decision in this repository comes from real-world troubleshooting across evening ISP UDP blackholes, high packet loss, and strict AI anti-fraud checks:

1. **ISP UDP Blackhole Resilience with Invariant Exit IP**: Pairs **Hysteria 2** (QUIC + Brutal + 1,000-port UDP hopping) as primary transport with **Xray VLESS-WS behind Caddy on TCP 443** as automatic fallback. Both transports enforce IPv4-only egress (`direct.mode: 4` / `UseIPv4`), so failover happens silently in ~12 seconds with **zero external IP change**.
2. **Immune to Circular DNS Bootstrap Deadlocks**: Client profiles connect by pure IPv4 (`route-exclude-address`) while enforcing strict SNI TLS verification (`skip-cert-verify: false`), backed by static `hosts` and IP-literal DoH (`223.5.5.5` / `1.12.12.12`). Neither `Rule` nor `Global` mode can deadlock when a tunnel drops.
3. **8-Layer Defense-in-Depth Zero-Leak Routing**: Pins AI web apps plus third-party anti-fraud, fingerprinting, CAPTCHA, telemetry, auth, and billing SDKs above all domestic rules, fixes `GEOIP,CN,DIRECT,no-resolve`, blocks both `AAAA` DNS and literal IPv6 packets in `0 ms` on dual-stack networks, and locks browser WebRTC/STUN UDP traffic to the VPS IP.
4. **Cross-Platform Client Support + Automated Verification**: Ships templates for Windows **Clash Verge Rev** (with an optional domestic gaming/anti-cheat direct add-on) and iPadOS/iOS **Clash Mi** (`.mrs` binary rulesets tuned for the iOS 50 MB NetworkExtension ceiling), plus reproducible zero-leak verification and self-cleaning UDP blackhole chaos testing scripts.

---

## Verified Real-World Highlights (Sanitized)

Full methodology and data tables are documented in [docs/BENCHMARKS.md](docs/BENCHMARKS.md) and [docs/POSTMORTEMS.md](docs/POSTMORTEMS.md):

- **30+ Hours Continuous Stability**: Zero restarts, zero deadlocks, zero DNS timeouts across evening peak hours; `2.3 GB+` transferred smoothly on `< 35 MB` server RAM (`Hysteria 2` + `Xray`).
- **28s Simulated UDP Blackhole Chaos Test**: Automatic failover from Hysteria 2 to `VLESS-TCP443` in **`12.2 s`** and automatic recovery back to Hysteria 2 in **`20.9 s`**, with invariant exit IPv4 throughout.
- **20% Raw Cross-Border Loss Survival**: Maintained stable connectivity and `9.0 Mbps` sustained throughput over Hysteria 2 Brutal while raw direct TCP handshakes stalled for `1.9–6.5 s`.
- **Zero-Leak AI Audit**: **`161/161`** live third-party CSP domains extracted from major AI platforms + 59 curated anti-fraud/unknown canary domains resolved 100% via FakeIP; **`40/40`** interleaved random-subdomain DNS tests showed `0` local ISP DNS leaks; literal IPv6 blocked in `0 ms`; UDP STUN reflected the exact VPS IPv4 on both transports.

---

## Quick Start

See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) for the complete guide.

```bash
git clone https://github.com/Shuang-Sec/EdgeGuard-Proxy.git
cd EdgeGuard-Proxy
cp .env.example .env
# Edit .env with your VPS_IP and PROXY_DOMAIN (leave secret fields blank to auto-generate)

python3 scripts/render-configs.py --save-secrets                 # Standard profile
# or: python3 scripts/render-configs.py --save-secrets --with-cn-games

# On your Ubuntu/Debian VPS (amd64 or arm64):
sudo bash scripts/install-server.sh --dist-dir ./dist/server --dry-run
sudo bash scripts/install-server.sh --dist-dir ./dist/server
sudo bash scripts/healthcheck-server.sh                          # Operational healthcheck

# On your client after importing dist/client/windows-clash-verge/profile.yaml:
python3 scripts/verify-client.py --expected-vps-ip <YOUR_VPS_IP> --proxy-domain <YOUR_DOMAIN> --dns-rounds 20 --check-csp
```

> Full troubleshooting FAQ: [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | Automated tests: `python3 -m unittest discover -s tests -v` | Clean rollback: `sudo bash scripts/uninstall-server.sh --dry-run`

---

## Privacy & Security Guarantee

This repository ships **templates and tooling only** (using RFC 5737 `203.0.113.10` and RFC 2606 `proxy.example.com` placeholders). Every commit and full Git history is continuously gated by `scripts/audit-sanitization.py` in GitHub Actions CI. Please review [docs/SECURITY.md](docs/SECURITY.md) and [docs/PRIVACY_CHECKLIST.md](docs/PRIVACY_CHECKLIST.md) before deploying or forking.

## License

[MIT License](LICENSE) © 2026 [Shuang-Sec](https://github.com/Shuang-Sec)
