# Changelog

All notable changes to **EdgeGuard-Proxy** are documented in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/).

## [Unreleased]

当前候选已验收功能，但锁定的上游发行物仍命中高危公告。生产发布条件见[发布状态](docs/RELEASE_STATUS.md)。

- 服务端监控遇到残缺报告时保留原告警；多节点巡检区分采集失败和确实不健康。客户端诊断和本地看板不再把缺测当成功，看板可在控制器稍后启动时重新连接。带宽调优分别标明实测、未测、模拟、计数器重置，只有可用读数才能改写配置。[读数与退出码](docs/OBSERVATIONS.md)。
- 局域网扫码分享分别记录已完成和进行中的下载；多个请求同时取配置时，最后一个名额实际送达后再结束分享。
- 向导重新配置同一 IPv4 和域名时可复用凭据。输入中断或生成目录拒绝覆盖时保留原 `.env`；成功替换前另存备份。
- Mihomo 配置可选同一 VPS 的按时延切换。当 UDP 还可用但请求慢于 TCP 时，可按[部署指南](docs/DEPLOYMENT.md#晚高峰按时延切换)启用；重新运行向导时保留该选项。
- 增加[客户端三路对照](docs/LINE_DIAGNOSTICS.md)，同轮比较同一 HTTPS 目标的直连、固定 UDP 和固定 TCP，并导出脱敏的失败与配对时延。无需改动当前选路或 VPS。
- 用[本机隔离回退演练](docs/FAILOVER_REHEARSAL.md)替换旧的 SSH 演练。以每个成功请求的实际路径确认 UDP、TCP 接管和恢复回切，不再根据出口 IP 判断，也不再改动生产防火墙。
- 裸机安装按 `amd64` / `arm64` 版本清单下载 Caddy、Hysteria 2 和 Xray 产物，核对 SHA-256；生成包附带配置来源记录。
- 预检确认目标架构和 Caddyfile 归属。默认拒绝接管未管理或已手工修改的 Caddyfile；共享模式保留既有 Caddy 配置与运行实例。
- 安装前在暂存区验证 Caddy / Xray，备份受管配置、组件及服务状态；失败时尝试自动恢复，快照附有可独立运行的手动恢复工具。渲染保护非空旧目录，安装预检拒绝混包；迁移步骤见[部署指南](docs/DEPLOYMENT.md#升级与回退)。
- 用[本地验收入口](docs/LOCAL_VALIDATION.md)接替仓库的远端工作流，提供 16 种配置组合；可选工具缺失明确计为跳过。
- iOS 的 Mihomo 配置将进程匹配模式明确写成字符串 `"off"`，经 YAML 工具再次导出时仍能通过客户端核心校验。
- 增加项目标识、双语 README 横幅、GitHub 分享图和发布文案。12 月 8 日的[实测记录](docs/RUNTIME_EVIDENCE.md)保留一次 TCP 超时、五轮切换和 30 分钟逐分钟数据。

## [3.0.0](https://github.com/Shuang-Sec/EdgeGuard-Proxy/releases/tag/v3.0.0)

发布内容包括 Sing-box 客户端生成、多节点配置、Docker / Ansible 部署及本地诊断看板。更早的 [v2.0.2](https://github.com/Shuang-Sec/EdgeGuard-Proxy/releases/tag/v2.0.2) 维护说明保留在对应发布页。

## [2.0.1] - 2026-11-28

### Fixed
- **QR Code Encoder Timing Pattern & Terminal Compatibility (`scripts/lan-qr-share.py`)**:
  - Fixed an ISO/IEC 18004 timing-pattern bug where reserving the format area clobbered modules `(6, 8)` and `(8, 6)` from `1` to `0`, which broke real external QR decoders on multiple versions (V1, V3, V5, etc.); verified V1–V15 end-to-end with strict timing-pattern checks and OpenCV `QRCodeDetector`.
  - Extended pure-Python QR capacity from V1–V10 (271 bytes) to V1–V15 (520 bytes) to comfortably accommodate long `--file` + `--clash-scheme` deep links.
  - Fixed `UnicodeEncodeError` crashes on Windows GBK (`cp936`) consoles via automatic ASCII fallback when stdout cannot render Unicode half-blocks, and aligned `--ascii` dark/light polarity with Unicode mode.
  - Fixed `detect_lan_ipv4_candidates()` so routed LAN host IPs always outrank `.1` virtual host-only adapters (VMware VMnet1/8, VirtualBox, WSL, Hyper-V).
  - Hardened `EphemeralProfileServer` with `Connection: close`, brief TCP drain grace before shutdown, quiet `handle_error` on client RST, one-time slot rollback if a mid-transfer `BrokenPipeError`/`ConnectionResetError` aborts delivery, and clean CLI error/socket cleanup.
- **Server Upgrade & Healthcheck Reliability (`scripts/install-server.sh`, `scripts/healthcheck-server.sh`)**:
  - Fixed `install-server.sh` to explicitly restart `xray-fallback` and `hysteria2-firewall` (not only `caddy` and `hysteria2`) so re-running the installer to migrate `ws` ↔ `xhttp` or rotate secrets activates the new Xray config immediately.
  - Fixed `healthcheck-server.sh` so failed `curl` probes report clean `000` instead of `000000`, excluded normal Xray startup banners from `xray_errors_in_window`, and clamped systemd `UINT64_MAX` memory values to `0.0`.
- **Alert Delivery Verification & State Safety (`scripts/alert-monitor.py`)**:
  - Parsed HTTP-200 JSON responses for Feishu (`code`/`StatusCode != 0`) and Telegram (`ok != true`) so silent API errors (e.g. Feishu signature mismatch `code=19021`) are caught as delivery failures instead of advancing cooldown state.
  - Stopped persisting cooldown `active=true` when zero notification channels are configured, preventing 6-hour alert suppression after first-time setup.
  - Added IPv6 & email redaction to `sanitize_text()`, CRLF header-injection validation for Bearer tokens, and atomic `state.json` writes (`0600`).
- **Renderer & Wizard Input Hardening (`scripts/render-configs.py`, `scripts/init-wizard.py`)**:
  - Fixed `save_generated_secrets_to_env()` to read `.env` with `utf-8-sig` so Windows BOM-prefixed `.env` files are cleaned without duplicating keys.
  - Added strict validation for `PROXY_DOMAIN`, `EXTRA_DIRECT_DOMAINS`, `XRAY_UUID`, `WS_PATH` (rejects `/` root override, trailing-slash normalization, rejects spaces/quotes/`..`), and `HY2_PASSWORD`, and quoted `password` across all server & client YAML templates.
  - Fixed `init-wizard.py` default `hy2_hop_end` exceeding `65535` when `hy2_hop_start > 65435`, prevented low-bandwidth Brutal recommendations from exceeding actual ISP speeds, and honored declining auto-secret generation instead of immediately overwriting `.env`.
- **CI & DNS Policy Parity**:
  - Added `XHTTP_MODE=auto` validation across Mihomo, Xray-core, and Caddy in `.github/workflows/ci.yml`, authenticated GitHub API release lookups with `GITHUB_TOKEN` to prevent shared-runner HTTP 403 rate limits, and synced `nameserver-policy` domestic CDN suffixes across macOS/Linux/Android templates.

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
