<h1 align="center">
  <img src="docs/assets/edgeguard-banner.svg" alt="EdgeGuard-Proxy — Shuang-Sec" width="100%" />
</h1>

<p align="center"><strong>一台 VPS，两条通道。把自托管代理从搭起来，做到能检查、能维护。</strong></p>
<p align="center">Hysteria 2 走 UDP，VLESS-WebSocket 走 TCP 443。<br />同一套参数生成服务端、Mihomo 与 sing-box 配置。</p>
<p align="center">
  <a href="#快速开始"><strong>快速开始</strong></a> ·
  <a href="#运行实测">运行实测</a> ·
  <a href="#文档导航">文档导航</a> ·
  <a href="README.en.md">English</a>
</p>
<p align="center">
  <a href="https://github.com/Shuang-Sec/EdgeGuard-Proxy/releases/tag/v3.0.0">v3.0.0 发布说明</a> ·
  <a href="LICENSE">MIT 许可</a> ·
  <a href="https://github.com/Shuang-Sec">Shuang-Sec 维护</a>
</p>

## 这个项目适合谁

如果你有一台自己维护的 VPS，希望在 UDP 不可用时还能经同一台机器走 TCP，EdgeGuard-Proxy 提供从配置生成、安装到链路验证的一套工具。这个项目源于我维护个人节点时遇到的断线与排查问题；[实测](#运行实测)公开记录测试条件和失败样本，方便你判断自己的环境是否适用。

- **同机双通道：** Mihomo 的默认后备组按顺序选第一个健康通道。两条通道共用单公网 IPv4 出口时，同机切换可保留出口地址；已建立的连接可能需要重连。
- **一次配置，多端导入：** 向导生成服务端、Mihomo 和 sing-box 配置。桌面端按指南应用 DNS 与 TUN 设置；跨核心使用时优先选默认的 WebSocket。
- **能巡检、能排查：** 提供服务端健康检查、本地诊断看板和[故障排查步骤](docs/TROUBLESHOOTING.md)。整台 VPS 或其上游故障时，需另备独立节点。

[查看两条通道如何工作 →](docs/ARCHITECTURE.md)

**已有节点，晚高峰却变慢？** 在发生问题的设备上做[三路同目标对照](docs/LINE_DIAGNOSTICS.md)：直连、固定 UDP、固定 TCP，并保存脱敏结果。UDP 仍可用但多轮慢于 TCP 时，再评估[按时延切换](docs/DEPLOYMENT.md#晚高峰按时延切换)。这两项目前在开发候选中，不需要更新 VPS 就能验证客户端行为。

## 快速开始

### 先在本地试，不需要 VPS

需要 Git 和 Python 3。以下只生成一套示例文件，适合先看清服务端与客户端的目录结构。

~~~bash
git clone --branch v3.0.0 https://github.com/Shuang-Sec/EdgeGuard-Proxy.git
cd EdgeGuard-Proxy
python3 scripts/render-configs.py --example-check --output-dir .tmp-edgeguard-preview
~~~

成功后查看 `.tmp-edgeguard-preview/server/` 和 `.tmp-edgeguard-preview/client/`。示例文件不用于实际联网。

### 部署到自己的 VPS

准备带公网 IPv4 的 Ubuntu 22.04/24.04 或 Debian 12 VPS（`amd64` / `arm64`），让域名的 A 记录直指 VPS，并按默认配置放行 TCP **80 / 443** 和 UDP **24443–25443**。

> [!IMPORTANT]
> 以下步骤面向公开的 `v3.0.0`。该版安装器会备份并替换 `/etc/caddy/Caddyfile`；已有 Caddy 站点请按标签文档合并站点片段。准备新装或升级时，先核对[上游发行物状态](docs/UPSTREAM_STATUS.md)；开发候选的生产发布条件见[发布状态](docs/RELEASE_STATUS.md)。

1. **生成。** 在上面检出的目录运行 `python3 scripts/init-wizard.py`。填写自己的 IPv4 和域名，传输方式选 `ws`，产物写入 `dist/`。私下备份 `.env`；不要提交或分享 `.env`、`dist/` 和客户端二维码。
2. **部署。** 按 [v3.0.0 裸机部署指南](https://github.com/Shuang-Sec/EdgeGuard-Proxy/blob/v3.0.0/docs/DEPLOYMENT.md)上传 `dist/server/`、安装器和健康检查脚本。先运行 `sudo bash install-server.sh --dist-dir ./server --dry-run` 检查输入，再按指南安装；随后执行 `sudo bash healthcheck-server.sh`，核对服务状态。Git 标签固定的是本仓库脚本与模板；已发布安装器会为缺失组件解析上游版本。
3. **导入与验收。** 从 `dist/client/` 导入客户端配置。Mihomo 桌面端导入对应目录的 `profile.yaml` 并应用 DNS/TUN 覆写；Android/iOS 见[移动端导入](docs/DEPLOYMENT.md)，其他环境见 [sing-box 指南](client/sing-box/README.md)。分别固定 UDP、TCP 通道访问会命中代理策略的 HTTPS 站点，核对客户端连接记录，再恢复默认策略。

## 运行实测

**2026-12-09 18:19（北京时间），维护者的 ARM64 VPS 完成组件升级。** 保留原站点与客户端配置；切换前后各做 6 轮 HTTPS 实测，直连、Hysteria 2 和 VLESS-WebSocket 均为 **6/6**。这是维护者部署的依赖修复版，公开的 `v3.0.0` 安装包状态另见[候选发布说明](docs/RELEASE_STATUS.md)。

同一测试点早间三条路径各 **20/20** 通过 HTTPS/TLS 校验，末次再测各 **6/6**。早间汇总的同站 72 小时 Caddy 日志记录 **29,331** 次 WebSocket 升级和 **12** 条 `499`，无本站 `5xx`。

**18:43（北京时间）单独修复 Caddy 日志 SDK。** 维护者部署的 `v2.11.9-edgeguard.2` 将日志模块升至 `v1.48.0`，修复 [GHSA-q7gw-24fr-5p69](https://github.com/advisories/GHSA-q7gw-24fr-5p69)。[生产复验](docs/RUNTIME_EVIDENCE.md)和[公开安装包状态](docs/RELEASE_STATUS.md)分别记录。

| 实验 | 观测结果 |
| --- | --- |
| UDP 暂时中断 · 12 月 8 日 | **5/5** 轮新请求切到 TCP，恢复后回到 UDP。首次成功请求的中位时间：切换 **25.38 秒**，回切 **13.84 秒**。 |
| UDP 仍可用、但较慢 · 12 月 9 日 | 注入时延后，完整请求中位 UDP **1.827 秒**、TCP **1.100 秒**。默认顺序策略仍走 UDP；隔离的时延策略改走 TCP，撤掉时延后切回。该策略是实验候选。 |
| 核对每笔请求的路径 · 12 月 9 日 | [隔离演练](docs/FAILOVER_REHEARSAL.md)通过 Mihomo 连接记录证实两种策略都完成 **UDP → TCP → UDP**。默认顺序策略的首笔 TCP、恢复后首笔 UDP 分别在 **20.63 秒、6.69 秒**完成。 |

[查看采样口径、组件版本与复核方法 →](docs/RUNTIME_EVIDENCE.md) · [历史基准](docs/BENCHMARKS.md)

这些观测限于当时的站点、客户端和测试窗口。WebSocket 升级计数不覆盖隧道全程；切换只验证新请求，未验证长连接连续性。18:19 的新进程已核对版本和构建摘要，沿用的站点配置没有重新由仓库模板生成。

## 文档导航

| 我想做什么 | 从这里开始 |
| --- | --- |
| 部署与导入 | [裸机 / 既有 Caddy](docs/DEPLOYMENT.md) · [sing-box](client/sing-box/README.md) · [Docker Compose](deploy/docker/README.md) · [Ansible](deploy/ansible/README.md) |
| 选传输、加备用节点 | [WebSocket 与 XHTTP](docs/TRANSPORTS.md) · [主备 VPS](docs/MULTI_NODE.md) · [独立分流规则](rulesets/README.md) |
| 检查、告警、处理故障 | [三路同目标对照](docs/LINE_DIAGNOSTICS.md) · [自动回退演练](docs/FAILOVER_REHEARSAL.md) · [巡检与告警](docs/MONITORING.md) · [故障排查](docs/TROUBLESHOOTING.md) · [故障复盘](docs/POSTMORTEMS.md) |
| 了解边界和版本 | [架构](docs/ARCHITECTURE.md) · [安全边界](docs/SECURITY.md) · [候选发布状态](docs/RELEASE_STATUS.md) · [本地验收](docs/LOCAL_VALIDATION.md) · [变更日志](CHANGELOG.md) |
| 报告问题或贡献 | [贡献指南](CONTRIBUTING.md) · [脱敏清单](docs/PRIVACY_CHECKLIST.md) · [品牌与分享](docs/BRAND.md) |

如果这套方案对你有用，欢迎点 Star；遇到异常，可按[问题模板](https://github.com/Shuang-Sec/EdgeGuard-Proxy/issues/new/choose)附上脱敏后的客户端版本、症状和复现条件。

[MIT License](LICENSE) · [Shuang-Sec](https://github.com/Shuang-Sec)
