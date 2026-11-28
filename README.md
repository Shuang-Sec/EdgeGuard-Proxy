# EdgeGuard-Proxy

[![CI](https://github.com/Shuang-Sec/EdgeGuard-Proxy/actions/workflows/ci.yml/badge.svg)](https://github.com/Shuang-Sec/EdgeGuard-Proxy/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/VPS-Ubuntu%20%7C%20Debian%20(arm64%20%2F%20amd64)-informational)]()
[![Client](https://img.shields.io/badge/Clients-Mihomo%20%2B%20Sing--box%20(5%20OS)-success)]()
[![Upstream Watchdog](https://github.com/Shuang-Sec/EdgeGuard-Proxy/actions/workflows/upstream-compat.yml/badge.svg)](https://github.com/Shuang-Sec/EdgeGuard-Proxy/actions/workflows/upstream-compat.yml)

[中文](README.md) | [English](README.en.md)

> **一套面向个人自建、经过真实弱网与晚高峰全链路压测验证的高韧性双协议代理方案与全平台双内核（Mihomo + Sing-box）可复现工程套件。**

**EdgeGuard-Proxy** 不是多用户机场面板，而是专为**个人单台或主/备双台 VPS** 打造的极简、低占用、防断流、零泄露生产级代理架构。重点解决个人自建代理在日常重度使用 AI 工具、科研开发、跨端办公与国内娱乐时的核心工程难题：

1. **深夜运营商 UDP 黑洞导致断网 + 可选多节点 AI 固定出口矩阵** → 单机部署 **Hysteria 2（主通道）+ Caddy/Xray VLESS TCP 443（自动兜底，支持默认 `WebSocket` 与可选下一代 `XHTTP` HTTP/2 h2c）**，12 秒内自动无感切流且双通道严格锁定同一 IPv4 出口；可选在 `.env` 配置第二台备用 VPS，**`AI` 仍默认锁定主 VPS 唯一出口 IP（绝不跨国乱跳触发风控）**，`PROXY` 自动获得 4 路径跨节点容灾（详见 [docs/MULTI_NODE.md](docs/MULTI_NODE.md)）。
2. **断流后引发全局 DNS 循环死锁（连国内网都打不开）** → 全平台双内核客户端采用**纯 IP 建连 + 严格 SNI 证书校验 + 静态 Hosts + 纯 IP DoH**，彻底根除 `Rule` 与 `Global` 模式下的 DNS 自举死锁。
3. **规则模式下担心向 AI / 风控网站泄露原始 IP 或 DNS** → 设计 **8 层纵深零泄露分流架构**，将 AI 主站及 77 个第三方风控/指纹/验证码/支付/遥测域显式置顶，补齐 `GEOIP,CN,DIRECT,no-resolve`，在双栈 Wi-Fi 下连字面量 IPv6 也能 `0 ms` 拦截；同时拆出**独立可复用规则集 [`rulesets/`](rulesets/README.md)**。
4. **双主流内核全平台 + Brutal 自动调参 + 离线诊断看板 + 局域网扫码** → 原生同时生成 **Mihomo 5 端（Win / macOS / Linux / Android / iOS）** 与 **Sing-box（`>= 1.12` 桌面/移动，详见 [client/sing-box/README.md](client/sing-box/README.md)）** 配置，配套交互式向导、**Brutal 带宽与晚高峰抖动自校准工具（`scripts/tune-brutal.py`）**、**纯离线本地诊断 Web 看板 / TUI（`scripts/edgeguard-dash.py`，自动直连 Clash Verge Rev / Mihomo / Sing-box）**与**离线局域网阅后即焚二维码分发器**。
5. **多元部署（裸机 / Docker / Ansible）+ 脱敏监控 + 每周上游 5 内核兼容守望** → 支持 `systemd` 裸机幂等安装、加固只读 **Docker Compose**（[deploy/docker/README.md](deploy/docker/README.md)）与多机 **Ansible Playbook**（[deploy/ansible/README.md](deploy/ansible/README.md)），配套 9 项强沙箱 `systemd` 监控脱敏告警与每周自动拉取最新上游 5 大内核（Mihomo / Sing-box / Xray-core / Caddy / Hysteria 2）的实时数据面 CI。

---

## 系统架构

```mermaid
flowchart LR
    subgraph Client["全平台客户端（Win / macOS / Linux / Android / iOS）"]
        App1["AI / 浏览器 / 科研流量"]
        App2["国内网站 / 微信 / QQ / Apple CN / 游戏"]
        Mihomo["Mihomo TUN (Rule模式 / FakeIP / 8层分流 / IPv6=false)"]
        FB["Auto-Failover (fallback: 15s探测 / 3s超时)"]
        App1 --> Mihomo
        App2 --> Mihomo
        Mihomo -->|AI & 未知海外域名| FB
        Mihomo -->|明确国内域名/进程/包名| Direct["本地直连 (IP-DoH 真IP)"]
    end

    subgraph VPS["单台 Linux VPS (amd64 / arm64 · 唯一 IPv4 出口)"]
        NAT["iptables NAT 端口跳跃<br/>UDP 24444-25443 -> 24443"]
        Hy2["Hysteria 2 (主通道)<br/>QUIC + Brutal + 私网ACL"]
        Caddy["Caddy (TCP 80/443)<br/>ACME自动证书 + 静态伪装站<br/>WS Upgrade 或 XHTTP POST h2c 反代"]
        Xray["Xray VLESS-WS / XHTTP (兜底通道)<br/>127.0.0.1:28443 非特权隔离"]
        Timer["systemd 定时器<br/>每日同步证书 + 可选 15m 脱敏告警"]
        Exit["唯一 IPv4 出口 (UseIPv4)<br/>切流前后外部 IP 零漂移"]

        NAT --> Hy2
        Caddy -->|普通 HTTPS GET| Static["静态伪装站 (HTTP 200/404)"]
        Caddy -->|WS Upgrade / XHTTP POST| Xray
        Timer -.->|0640 原子同步| Hy2
        Hy2 --> Exit
        Xray --> Exit
    end

    FB ==>|主用: 纯IP建连 0 DNS依赖| NAT
    FB -.->|UDP黑洞时自动接管| Caddy
```

---

## 实测稳定性与零泄露验收战绩（已脱敏）

所有指标均来自单台海外 ARM64 VPS + 某省级移动家庭宽带的真实环境实测（详见 [docs/BENCHMARKS.md](docs/BENCHMARKS.md)）：

| 验收维度 | 实测方法 | 实测结果 |
| :--- | :--- | :--- |
| **30+ 小时连续运行稳定性** | 跨越周五晚高峰（`20:00–24:00`）与次日白天连续在线监控 | 零重启、零死锁、零 DNS 超时，累计平稳转发 `2.3 GB+`，服务端内存占用极低（Hy2 `~25 MB` + Xray `~8.4 MB`） |
| **真实 28 秒 UDP 黑洞混沌测试** | 在 VPS 临时对测试端 IP 的 UDP 跳跃端口段注入 28s `DROP` | **`12.2 s` 自动切至 `VLESS-TCP443`**，解除后 **`20.9 s` 自动切回 Hy2**，全程外部出口 IP 纹丝不动 |
| **晚高峰真实抖动自动兜底** | 24 小时统计 Caddy 兜底通道真实接管日志 | 静默接管 **4 次**短时 UDP 抖动（最长 `112.4 s`）并自动回切，`xray-fallback` 期间 `0` 错误日志 |
| **20% 物理跨境丢包生存能力** | 物理直 `ping` 出现 20% 丢包、直连 TCP 耗时 1.9–6.5s 场景 | Hysteria 2 Brutal 仍保持不断流、`claude.ai` 首包 `1.14 s`、稳定吞吐 `9.0 Mbps`（常态 `42–137 Mbps`） |
| **16MB UDP 缓冲调优** | `rmem_max` / `wmem_max` 从 4MB 提升至 16MB 后压测 200MB+ | 服务端内核 `receive buffer errors` 由 3 分钟 612 次降至 **0** |
| **AI 线上真实 CSP 全域审计** | 实时抓取主流 AI 站点响应头 `Content-Security-Policy` 第三方域名 | **`161/161`**（129 + 32）+ 59 个专项风控/未知域 **100% FakeIP 远端解析（0 漏流）** |
| **随机子域 DNS 防泄露** | 国内查询与 32-hex 随机子域 `edns.ip-api.com` 穿插实测 | 累计 **`40/40`** 均返回海外远端 DNS（**0 中国 ISP DNS 泄露**） |
| **IPv6 & WebRTC STUN 防泄露** | 在分配有公网 IPv6 的双栈 Wi-Fi 下测试 `AAAA`、字面量 IPv6 与双通道 STUN | `AAAA` 全阻断、**字面量 IPv6 `0 ms` 拦截**；Hy2、VLESS-WS 与 XHTTP 全模式 STUN 均 100% 反射同一 VPS IPv4 |
| **XHTTP 实机数据面 & 强沙箱监控** | ARM64 VPS + Windows Mihomo 实测 XHTTP 3 模式与 `ProtectSystem=strict` `systemd` 告警 | `xhttp:stream-one` 10 并发 `2.54 s`（快于 WS `3.62 s`）、5MB 控制变量下载 `+33%`、子路径全 `404`；3 通道脱敏告警 0 泄露 |

---

## 仓库结构

```text
EdgeGuard-Proxy/
├── .env.example                               # 本地配置参数模板（支持 WS/XHTTP + 可选多节点，全 RFC 占位符）
├── server/                                    # 服务端脱敏模板（Caddy / Hy2 / Xray WS+XHTTP / 防火墙 / 证书同步 / 强沙箱监控 / sysctl）
├── deploy/
│   ├── docker/                                # 加固只读 Docker Compose 模板与零冲突部署指南
│   └── ansible/                               # 单机/多机幂等 Ansible Playbook 与示例清单
├── client/
│   ├── windows-clash-verge/                   # Windows Clash Verge Rev (Mihomo) + 可选国产游戏/ACE/UU 远程扩展
│   ├── macos-clash-verge/                     # macOS Clash Verge Rev (Mihomo)（无后缀进程 + Apple CN/iCloud CN 直连）
│   ├── linux-clash-verge/                     # Linux 桌面 Clash Verge Rev / Mihomo 模板
│   ├── android-flclash/                       # Android FlClash / CMFA 轻量 .mrs 二进制规则集 + 应用包名直连模板
│   ├── ios-clash-mi/                          # iPadOS/iOS Clash Mi 轻量 .mrs 二进制规则集模板（50MB 内存优化）
│   └── sing-box/                              # Sing-box (>= 1.12 / v1.14+) 全平台桌面 + 移动零警告生成器与说明
├── rulesets/                                  # 独立可复用 AI / 风控反欺诈 / WebRTC 防泄露 / 国内游戏 rule-providers
├── scripts/
│   ├── init-wizard.py                         # 交互式 .env 配置向导（自动推荐防黑洞 Brutal 上限 + 一键渲染）
│   ├── render-configs.py                      # 全栈渲染器（Mihomo 5 端 + Sing-box 2 端 + 多节点主/备服务端 + Docker Compose）
│   ├── tune-brutal.py                         # 自动化 Brutal 带宽与晚高峰抖动自校准工具（联动 VPS UDP 缓冲丢包）
│   ├── edgeguard-dash.py                      # 纯离线本地诊断 Web 看板 & TUI（127.0.0.1 独占，直连 Clash Verge/Mihomo/Sing-box）
│   ├── multi-node-check.py                    # 多节点机群并发只读巡检聚合器（支持 --local-script 零预装巡检）
│   ├── lan-qr-share.py                        # 离线局域网阅后即焚二维码分发器（支持 Clash / Sing-box，单次/60s 自毁）
│   ├── install-server.sh                      # Ubuntu/Debian (amd64/arm64) 幂等部署脚本（--with-monitoring / --upgrade-binaries）
│   ├── uninstall-server.sh                    # 服务端一键幂等卸载与安全回滚脚本（保留 Caddy 不影响他站）
│   ├── healthcheck-server.sh                  # 服务端只读巡检工具（支持 WS/XHTTP 模式识别与 --json 输出）
│   ├── alert-monitor.py                       # 轻量监控告警脚本（--test-alert 自检 + 脱敏载荷 + Webhook / Telegram / 飞书签名）
│   ├── verify-client.py                       # 客户端一键全维度零泄露验收脚本（含 --check-csp 实时 CSP 审计）
│   ├── chaos-udp-failover.py                  # 自清理 UDP 黑洞混沌演练脚本（验证自动切 TCP 443 与自动回切）
│   ├── audit-sanitization.py                  # 开源脱敏门禁扫描器（拦截真实 IP/UUID/密钥/本地路径/个人邮箱）
│   ├── install-git-hooks.sh                   # 一键安装本地 Git pre-commit 防泄露钩子
│   └── windows-expand-dynamic-ports.ps1       # Windows IPv4 动态端口池扩充脚本（16,384 -> 49,152）
├── tests/                                     # 单元测试与架构安全不变量自动化回归套件（45 项全量覆盖）
└── docs/
    ├── ARCHITECTURE.md                        # 核心架构原理、8 层防泄露规则与防 DNS 循环死锁解析
    ├── DEPLOYMENT.md                          # 从零部署全流程（VPS、5 端客户端、局域网扫码导入）
    ├── TRANSPORTS.md                          # 兜底协议对比与切换指南：WebSocket (WS) vs Xray XHTTP
    ├── MULTI_NODE.md                          # 多节点 / 多地区 AI 固定出口矩阵与跨机容灾指南
    ├── MONITORING.md                          # 轻量级服务端监控与 Webhook / Telegram / 飞书脱敏告警指南
    ├── BENCHMARKS.md                          # 脱敏实测基准与验收证据汇总
    ├── POSTMORTEMS.md                         # 6 大真实故障排错复盘（踩坑血泪总结）
    ├── TROUBLESHOOTING.md                     # 常见排障 FAQ 与日常运维巡检手册
    ├── SECURITY.md                            # 安全模型、最小权限清单与合规声明
    └── PRIVACY_CHECKLIST.md                   # 二次开发/Fork 用户的发布前隐私自查清单
```

---

## 快速开始（5 分钟复现）

> 完整图文步骤与云厂商防火墙放行说明请查看 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)。如果只想在现有 Clash/Mihomo 中复用 AI 防泄露规则，请直接查阅 [rulesets/README.md](rulesets/README.md)。

### 1. 交互式初始化 `.env` 并渲染全端配置（推荐）
确保你的域名（例如 `proxy.example.com`）已添加 A 记录指向 VPS 公网 IPv4，且云安全组已放行 `TCP 80/443` 与 `UDP 24443-25443`。

```bash
git clone https://github.com/Shuang-Sec/EdgeGuard-Proxy.git
cd EdgeGuard-Proxy

# 交互式向导：引导填写 IP/域名、选择 WS 或 XHTTP、按宽带速度自动测算防黑洞 Brutal 上限并直接渲染 dist/
python3 scripts/init-wizard.py
```

或手动编辑 `.env` 后渲染：
```bash
cp .env.example .env
python3 scripts/render-configs.py --save-secrets                        # 默认 WS 兜底
# python3 scripts/render-configs.py --save-secrets --with-cn-games      # 附带 Windows 国内游戏/ACE/UU 远程直连
# python3 scripts/render-configs.py --save-secrets --fallback-transport xhttp  # 可选 Xray XHTTP (HTTP/2 h2c) 兜底
```

### 2. 一键部署服务端（Ubuntu / Debian，自动识别 `amd64` / `arm64`）
将生成的 `dist/server/` 上传到你的 VPS（或在 VPS 本地渲染），执行：
```bash
# 先试跑检查渲染文件与架构
sudo bash scripts/install-server.sh --dist-dir ./dist/server --dry-run

# 正式幂等安装（可选加 --with-monitoring 同步部署每 15 分钟巡检与脱敏告警定时器）
sudo bash scripts/install-server.sh --dist-dir ./dist/server --with-monitoring
```

### 3. 导入全平台客户端并执行自动化验收
- **Windows / macOS / Linux（Clash Verge Rev / Mihomo）**：导入 `dist/client/<os>-clash-verge/profile.yaml` 并按对应 `dns_config.yaml` 与 `config.yaml.example` 开启 TUN（`strict-route: true` + `ipv6: false`），保持 **`Rule` 规则模式 + `Auto-Failover`**。
- **iPadOS / iOS（Clash Mi）与 Android（FlClash / CMFA）**：在同局域网电脑上运行离线阅后即焚二维码分发器，手机直接扫码导入（下载 1 次或 60 秒后立刻自毁）：
  ```bash
  python3 scripts/lan-qr-share.py --profile ios       # 或 --profile android
  ```
- **运行自动化零泄露验收 / 本地诊断看板 / Brutal 带宽自校准**：
  ```bash
  # 1) 启动纯离线本地诊断看板（默认 127.0.0.1:18088，自动直连 Clash Verge / Mihomo / Sing-box）
  python3 scripts/edgeguard-dash.py --open
  # 或终端只读 TUI 快照 + 即时零泄露体检：
  python3 scripts/edgeguard-dash.py --tui --run-audit

  # 2) Brutal 带宽与晚高峰抖动自校准（可选 --apply 写回 .env）：
  python3 scripts/tune-brutal.py --isp-down 300 --isp-up 50 --vps-bw 500 --probe-host <YOUR_VPS_IP>

  # 3) 全维度命令行零泄露验收（含实时 CSP 审计）：
  python3 scripts/verify-client.py --expected-vps-ip <YOUR_VPS_IP> --proxy-domain <YOUR_DOMAIN> --dns-rounds 20 --check-csp
  ```

---

## 安全边界与声明

- **绝对零隐私残留设计**：本仓库严格通过 `scripts/audit-sanitization.py` 与 GitHub Actions CI 对全部文件及完整 Git 历史执行脱敏扫描，并由官方 **Mihomo、Xray-core（SHA-256 校验）与 Caddy** 三大真核心持续验证全部 WS/XHTTP 模板与独立规则集。
- **合规使用声明**：本项目为个人网络工程研究、加密隧道高可用架构与 DNS/IPv6/WebRTC 防泄露验证的技术参考，请严格遵守所在国家或地区的相关法律法规。详见 [docs/SECURITY.md](docs/SECURITY.md)。

---

## License

[MIT License](LICENSE) © 2026 [Shuang-Sec](https://github.com/Shuang-Sec)
