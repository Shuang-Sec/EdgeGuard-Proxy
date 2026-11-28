# EdgeGuard-Proxy

[![CI](https://github.com/Shuang-Sec/EdgeGuard-Proxy/actions/workflows/ci.yml/badge.svg)](https://github.com/Shuang-Sec/EdgeGuard-Proxy/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/VPS-Ubuntu%20%7C%20Debian%20(arm64%20%2F%20amd64)-informational)]()
[![Client](https://img.shields.io/badge/Client-Clash%20Verge%20Rev%20%7C%20Clash%20Mi%20iOS-success)]()

[中文](README.md) | [English](README.en.md)

> **一套面向个人自建、经过真实弱网与晚高峰全链路压测验证的高韧性双协议代理方案与可复现工程套件。**

**EdgeGuard-Proxy** 不是多用户机场面板，而是专为**个人单台 VPS** 打造的极简、低占用、防断流、零泄露生产级代理架构。它完整沉淀了从基础搭建到深度排障（v1 → v5.1）的全部实战经验，重点解决个人自建代理在日常重度使用 AI 工具、科研开发、跨端办公与国内娱乐时最痛的四个工程难题：

1. **深夜运营商 UDP 黑洞导致断网** → 单机部署 **Hysteria 2（主通道）+ Caddy/Xray VLESS-WS TCP 443（自动兜底）**，12 秒内自动无感切流，且**双通道严格锁定同一个 IPv4 出口**，切换前后外部站点零 IP 漂移。
2. **断流后引发全局 DNS 循环死锁（连国内网都打不开）** → 客户端采用**纯 IP 建连 + 严格 SNI 证书校验 + 静态 Hosts + 纯 IP DoH**，彻底根除 `Rule` 与 `Global` 模式下的 DNS 自举死锁。
3. **规则模式下担心向 AI / 风控网站泄露原始 IP 或 DNS** → 设计 **8 层纵深零泄露分流架构**，将 AI 主站及第三方风控/指纹/验证码/支付/遥测域显式置顶，补齐 `GEOIP,CN,DIRECT,no-resolve`，在双栈 Wi-Fi 下连字面量 IPv6 也能 `0 ms` 拦截。
4. **国产桌面软件/游戏/iOS 客户端兼容性问题** → 原生兼容微信 4.0 / QQNT 冷启动真 IP 直连、可选国产大型游戏与反作弊直连扩展、以及针对 iOS 50MB 内存红线定制的 `.mrs` 二进制规则版 Clash Mi 配置。

---

## 系统架构

```mermaid
flowchart LR
    subgraph Client["客户端（Windows Clash Verge Rev / iPadOS Clash Mi）"]
        App1["AI / 浏览器 / 科研流量"]
        App2["国内网站 / 微信 / QQ / 游戏"]
        Mihomo["Mihomo TUN (Rule模式 / FakeIP / 8层分流 / IPv6=false)"]
        FB["Auto-Failover (fallback: 15s探测 / 3s超时)"]
        App1 --> Mihomo
        App2 --> Mihomo
        Mihomo -->|AI & 未知海外域名| FB
        Mihomo -->|明确国内域名/进程| Direct["本地直连 (IP-DoH 真IP)"]
    end

    subgraph VPS["单台 Linux VPS (amd64 / arm64 · 唯一 IPv4 出口)"]
        NAT["iptables NAT 端口跳跃<br/>UDP 24444-25443 -> 24443"]
        Hy2["Hysteria 2 (主通道)<br/>QUIC + Brutal + 私网ACL"]
        Caddy["Caddy (TCP 80/443)<br/>ACME自动证书 + 静态伪装站<br/>仅匹配WS升级请求反代"]
        Xray["Xray VLESS-WS (兜底通道)<br/>127.0.0.1:28443 非特权隔离"]
        Timer["systemd 每日定时器<br/>同步 Caddy 证书 -> Hy2"]
        Exit["唯一 IPv4 出口 (UseIPv4)<br/>切流前后外部 IP 零漂移"]

        NAT --> Hy2
        Caddy -->|普通 HTTPS GET| Static["静态伪装站 (HTTP 200/404)"]
        Caddy -->|WS Upgrade + 秘钥路径| Xray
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
| **IPv6 & WebRTC STUN 防泄露** | 在分配有公网 IPv6 的双栈 Wi-Fi 下测试 `AAAA`、字面量 IPv6 与双通道 STUN | `AAAA` 全阻断、**字面量 IPv6 `0 ms` 拦截**；Hy2 与 VLESS 两条通道 STUN 均反射同一 VPS IPv4 |

---

## 仓库结构

```text
EdgeGuard-Proxy/
├── .env.example                               # 本地配置参数模板（全 RFC 占位符，不含任何真实密钥）
├── server/                                    # 服务端组件脱敏模板（Caddy / Hysteria 2 / Xray / 防火墙 / 证书同步 / sysctl）
├── client/
│   ├── windows-clash-verge/                   # Clash Verge Rev (Mihomo) 模板 + 可选国产游戏/反作弊直连扩展
│   └── ios-clash-mi/                          # iPadOS/iOS Clash Mi 轻量 .mrs 二进制规则集模板
├── scripts/
│   ├── render-configs.py                      # 读取本地 .env 自动生成随机凭据（支持 --save-secrets / --with-cn-games）
│   ├── install-server.sh                      # Ubuntu/Debian (amd64/arm64) 服务端幂等部署脚本（含 SHA-256 校验）
│   ├── uninstall-server.sh                    # 服务端一键幂等卸载与安全回滚脚本（保留 Caddy 不影响他站）
│   ├── healthcheck-server.sh                  # 服务端只读巡检工具（服务/内存/证书到期/UDP 丢包/兜底接管统计）
│   ├── verify-client.py                       # 客户端一键全维度零泄露验收脚本（含 --check-csp 实时 CSP 审计）
│   ├── chaos-udp-failover.py                  # 自清理 UDP 黑洞混沌演练脚本（验证自动切 TCP 443 与自动回切）
│   ├── audit-sanitization.py                  # 开源脱敏门禁扫描器（拦截真实 IP/UUID/密钥/本地路径/个人邮箱）
│   ├── install-git-hooks.sh                   # 一键安装本地 Git pre-commit 防泄露钩子
│   └── windows-expand-dynamic-ports.ps1       # Windows IPv4 动态端口池扩充脚本（16,384 -> 49,152）
├── tests/                                     # 单元测试与架构安全不变量自动化回归套件
└── docs/
    ├── ARCHITECTURE.md                        # 核心架构原理、8 层防泄露规则与防 DNS 循环死锁解析
    ├── DEPLOYMENT.md                          # 从零部署全流程（VPS 防火墙、DNS、服务端、Windows & iPadOS）
    ├── BENCHMARKS.md                          # 脱敏实测基准与验收证据汇总
    ├── POSTMORTEMS.md                         # 6 大真实故障排错复盘（踩坑血泪总结）
    ├── TROUBLESHOOTING.md                     # 常见排障 FAQ 与日常运维巡检手册
    ├── SECURITY.md                            # 安全模型、最小权限清单与合规声明
    └── PRIVACY_CHECKLIST.md                   # 二次开发/Fork 用户的发布前隐私自查清单
```

---

## 快速开始（5 分钟复现）

> 完整图文步骤与云厂商防火墙放行说明请查看 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)。

### 1. 准备域名与本地 `.env`
确保你的域名（例如 `proxy.example.com`）已添加 A 记录指向 VPS 公网 IPv4，且云安全组已放行 `TCP 80/443` 与 `UDP 24443-25443`。

```bash
git clone https://github.com/Shuang-Sec/EdgeGuard-Proxy.git
cd EdgeGuard-Proxy
cp .env.example .env
# 编辑 .env，仅需填写 VPS_IP 与 PROXY_DOMAIN；密钥字段留空会自动生成强随机凭据
```

### 2. 本地渲染服务端与客户端配置（产物自动被 `.gitignore` 忽略）
```bash
# 标准个人版（--save-secrets 将自动生成的随机凭据回写到 .env，防止下次重新渲染轮换密钥）
python3 scripts/render-configs.py --save-secrets

# 如需附带国内游戏（三角洲行动/英雄联盟/WeGame/ACE/UU远程）直连加速规则
python3 scripts/render-configs.py --save-secrets --with-cn-games
```

### 3. 一键部署服务端（Ubuntu / Debian，自动识别 `amd64` / `arm64`）
将生成的 `dist/server/` 上传到你的 VPS（或在 VPS 本地渲染），执行：
```bash
# 先试跑检查渲染文件与架构
sudo bash scripts/install-server.sh --dist-dir ./dist/server --dry-run

# 正式幂等安装（自动校验 Xray SHA-256、配置 sysctl/iptables/Caddy/证书同步/systemd 沙箱）
sudo bash scripts/install-server.sh --dist-dir ./dist/server
```

### 4. 导入客户端并执行自动化验收
- **Windows（Clash Verge Rev）**：导入 `dist/client/windows-clash-verge/profile.yaml`，按 `dns_config.yaml` 与 `config.yaml.example` 开启 TUN（`mixed` + `strict-route` + `ipv6: false`），并保持 **`Rule` 规则模式 + `Auto-Failover`**。
- **iPadOS / iOS（Clash Mi）**：导入 `dist/client/ios-clash-mi/clashmi-ios.yaml`。
- **运行自动化零泄露验收**：
  ```bash
  python3 scripts/verify-client.py --expected-vps-ip <YOUR_VPS_IP> --proxy-domain <YOUR_DOMAIN> --dns-rounds 20 --check-csp
  ```

---

## 安全边界与声明

- **绝对零隐私残留设计**：本仓库严格通过 `scripts/audit-sanitization.py` 与 GitHub Actions CI 对全部文件及完整 Git 历史执行脱敏扫描，不包含任何个人真实服务器地址、域名、密钥或日志。
- **合规使用声明**：本项目为个人网络工程研究、加密隧道高可用架构与 DNS/IPv6/WebRTC 防泄露验证的技术参考，请严格遵守所在国家或地区的相关法律法规。详见 [docs/SECURITY.md](docs/SECURITY.md)。

---

## License

[MIT License](LICENSE) © 2026 [Shuang-Sec](https://github.com/Shuang-Sec)
