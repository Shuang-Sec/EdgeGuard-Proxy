# EdgeGuard-Proxy

![EdgeGuard-Proxy · Shuang-Sec](docs/assets/edgeguard-banner.svg)

**一台 VPS，两条通道，运行状态有据可查。** 我是 [Shuang-Sec](https://github.com/Shuang-Sec)。我把自己维护单台 VPS 时用到的配置向导、部署工具和故障记录整理成了这个项目：平时用 Hysteria 2，UDP 不通时还能用同机的 VLESS / TCP 443。

[![最新发布](https://img.shields.io/github/v/release/Shuang-Sec/EdgeGuard-Proxy)](https://github.com/Shuang-Sec/EdgeGuard-Proxy/releases)
[![MIT License](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

中文 · [English](README.en.md) · [快速开始](#快速开始) · [运行实测](#运行实测) · [文档索引](#文档索引)

**候选版状态（2026-12-09）：** 新安装器已通过隔离机上的部署与回退验证。锁定的三个官方服务端程序均命中一条上游高危依赖公告，暂不建议使用这组产物新装或升级生产服务。见[发布状态、影响范围与后续条件](docs/RELEASE_STATUS.md)。

EdgeGuard-Proxy 是一套供个人自托管的配置模板和运维工具。当 UDP 路径不可用但 TCP 443 仍然可达时，客户端可以改用同一台 VPS 上的后备通道。在 VPS 只有一个公网 IPv4 出口的前提下，同机换协议会保留这个出口地址。仓库提供一套共用参数，可生成服务端与 Mihomo、Sing-box 客户端配置。

## 设计与取舍

~~~mermaid
flowchart LR
    App["应用流量"] --> Rules["Mihomo / Sing-box<br/>TUN + DNS + 分流"]
    Rules -->|"局域网与已匹配的直连流量"| Direct["本地网络"]
    Rules -->|"代理流量"| Select["客户端策略组选路"]
    subgraph VPS["一台 VPS"]
        Hy2["Hysteria 2"]
        Caddy["Caddy · TLS"]
        Xray["Xray · VLESS · 回环监听"]
        Exit["公网 IPv4 出口"]
        Caddy -->|"WebSocket / 可选 XHTTP"| Xray
        Hy2 --> Exit
        Xray --> Exit
    end
    Select -->|"UDP / QUIC"| Hy2
    Select -->|"TCP 443"| Caddy
~~~

| 场景 | 项目如何处理 | 使用时要知道 |
| --- | --- | --- |
| UDP 不稳定 | 默认部署 Hysteria 2 + VLESS-WebSocket；Mihomo 的 `Auto-Failover` 检查两条通道，优先选择列表中首个健康通道 | 切换速度取决于探测和网络状态；切换时已有连接可能重建 |
| 离不开代理才能解析代理域名 | 以节点 IPv4 建连，仍按域名校验 TLS；配置静态 Hosts、DNS 和 TUN 排除项 | 导入桌面配置后还需要应用对应的 DNS 和 TUN 设置 |
| AI 与其他流量有不同的出口要求 | 已覆盖的 AI 相关规则优先；`AI` 组默认用主 VPS、不含 `DIRECT`。配置备用 VPS 后，`PROXY` 可自动跨节点，`AI` 需手动选备 | 切到另一台 VPS 可能改变出口 IP；规则覆盖范围以当前配置为准 |

一台 VPS 上的两条通道仍共享宿主机和上游网络。整机故障需要独立的备用节点；本仓库面向个人部署，未提供多用户面板或托管服务。详见[架构说明](docs/ARCHITECTURE.md)、[多节点指南](docs/MULTI_NODE.md)和[安全边界](docs/SECURITY.md)。

## 运行实测

2026-12-09 早间对同一 HTTPS 首页做了三路对照：直连、Hysteria 2、VLESS-WebSocket 各 **20/20**。[最新现场记录](docs/RUNTIME_EVIDENCE.md)还列出 72 小时的本站 Caddy 采样，以及 UDP 仍可用但变慢时的隔离切换复验。

2026-12-08（北京时间），用 Windows / Mihomo 通过同一台 Ubuntu 24.04 / ARM64 VPS 访问我的 HTTPS 首页。成功请求均校验 TLS 并返回 HTTP 200。[运行记录](docs/RUNTIME_EVIDENCE.md)有组件版本、逐轮数据和复核步骤。

| 现场实际测了什么 | 观测结果 |
| --- | --- |
| 22:55–22:57，每条通道连续请求 20 次 | Hysteria 2 **20/20**；VLESS-WebSocket **19/20**，另 1 次建立了代理连接，但首页在 10 秒内未返回 |
| 23:07–23:10，5 轮停用并恢复测试客户端的 UDP 通道 | **5/5** 切到 TCP 并恢复 UDP。首次成功请求的中位时间：切换 **25.38 秒**，恢复 **13.84 秒** |
| 23:07–23:38，每分钟固定通道各请求一次 | 两条通道分别 **31/31**；三个核心服务在三次快照中均保持活动。[逐分钟 CSV](docs/evidence/2026-12-08-minute-samples.csv) |

这次没有独立测量出口 IP，也无法确认线上配置对应的 Git 提交。一台 VPS 的 30 分钟采样不代表长期可用率。[候选版安装与回退实测](docs/INSTALL_VALIDATION.md)另列 Debian 测试机上六种情形及结果。

| 历史实验 | 观测结果 | 范围 |
| --- | --- | --- |
| UDP 路径中断演练 | **12.2 秒**切到 TCP；解除后 **20.9 秒**切回 Hysteria 2；已成功采集的出口 IPv4 一致 | 单次 28 秒演练，Windows/Mihomo 与同一台 VPS |
| 客户端持续运行 | **30+ 小时**，累计转发 **2.3 GB+** | 当次家宽与客户端运行窗口 |
| DNS 抽样 | **40/40** 次随机子域查询返回预期的远端解析结果 | 当次客户端、路由和 DNS 配置 |

历史数据和原始口径见[实测基准报告](docs/BENCHMARKS.md)及[故障复盘](docs/POSTMORTEMS.md)。这些观察值不是可用性承诺；换网络、客户端或传输方式后，请重新验收。

## 快速开始

以下为**单台 VPS + 默认 WebSocket** 路线，命令适用于包含 [裸机版本锁](deploy/bare-metal.lock.tsv)的当前代码。先从本页对应的标签、提交或交付压缩包取得完整代码。从已发布的 [v3.0.0](https://github.com/Shuang-Sec/EdgeGuard-Proxy/tree/v3.0.0) 安装，请使用[该版本指南](https://github.com/Shuang-Sec/EdgeGuard-Proxy/blob/v3.0.0/docs/DEPLOYMENT.md)。需准备：

- 可通过 SSH 管理、具备公网 IPv4 的 Ubuntu 22.04/24.04 或 Debian 12 VPS（`amd64` / `arm64`）。
- 一个 A 记录指向 VPS 的域名，直接解析到 VPS。按默认模板放行入站 TCP **80 / 443**、UDP **24443–25443**；自定义 UDP 端口时同步调整云防火墙。
- 配置生成端安装 Git 和 Python 3（本次本地核验用 3.12）；客户端验收还需要 curl。SSH 和 SCP 用于传输配置。

### 1. 生成配置

~~~bash
python3 scripts/init-wizard.py
~~~

在向导中填写真实 IPv4 和域名，传输方式选择 `ws`，按提示生成到 `dist/`。用同一 IPv4 和域名重新运行时，可沿用已有密码、UUID 和路径。若向导提示输出目录含手工改动或其他文件，用 `--output-dir` 选择新的空目录，并在后续命令中替换 `dist/`。

也可以复制 [`.env.example`](.env.example) 为 `.env`，填写 `VPS_IP` 和 `PROXY_DOMAIN`，再执行 `python3 scripts/render-configs.py --save-secrets`。请私下备份 `.env`，不要提交或公开 `.env`、`dist/` 和客户端二维码。

已有 VPS，晚高峰 UDP 仍能连通但明显变慢？可设 `MIHOMO_FAILOVER_MODE=latency` 后重新生成并导入客户端配置。参见[晚高峰按时延切换](docs/DEPLOYMENT.md#晚高峰按时延切换)，只改切换策略无需重新部署服务器。

### 2. 部署到 VPS

> **已有 Caddy 站点？** 默认安装会拒绝接管已有人工配置。请先按[共享 Caddy 的步骤](docs/DEPLOYMENT.md#已有其他-caddy-站点)合并本次生成的站点片段，验证原站点，再用 `--use-existing-caddy`。该模式保留 Caddyfile 和正在运行的 Caddy 实例。

在生成配置的机器上将 `edgeguard-vps` 替换为自己的 SSH 别名或登录目标（例如 `user@example.com`）：

~~~bash
ssh edgeguard-vps 'install -d -m 0700 ~/edgeguard-deploy'
scp -r dist/server scripts/install-server.sh scripts/healthcheck-server.sh edgeguard-vps:~/edgeguard-deploy/
ssh edgeguard-vps
~~~

以下命令在 VPS 上运行。先看预检输出的文件摘要核验、组件版本、架构和 Caddyfile 处理方式；正式安装成功后应看到服务检查结果和本次快照的恢复命令：

~~~bash
cd ~/edgeguard-deploy
sudo bash install-server.sh --dist-dir ./server --dry-run
sudo bash install-server.sh --dist-dir ./server
sudo bash healthcheck-server.sh
~~~

### 3. 导入客户端并检查链路

| 客户端 | 生成文件（相对于 `dist/client/`） | 启用方式 |
| --- | --- | --- |
| Mihomo · Windows / macOS / Linux | 对应的 `windows-clash-verge/`、`macos-clash-verge/` 或 `linux-clash-verge/` | 导入 `profile.yaml` 后，参照同目录的 DNS 与 TUN 示例启用覆写；策略组保持规则模式下的默认选项 |
| Mihomo · Android / iOS、iPadOS | `android-flclash/flclash-android.yaml` 或 `ios-clash-mi/clashmi-ios.yaml` | 参照[部署指南](docs/DEPLOYMENT.md)的移动端步骤导入，或在可信局域网用 `python3 scripts/lan-qr-share.py --profile android`（iOS 改为 `ios`） |
| Sing-box · 桌面 / 移动 | `sing-box/desktop-tun.json` 或 `sing-box/mobile-tun.json` | 按 [Sing-box 指南](client/sing-box/README.md)导入；有 CLI 时先用 `sing-box check -c` 校验 |

**兼容性选择：** 混用 Mihomo 和 Sing-box 时优先保留 `ws`。选用 [XHTTP](docs/TRANSPORTS.md) 时，支持该传输的 Mihomo 客户端仍可使用对应 TCP 通道；仓库的 Sing-box 生成器会省略该节点的 XHTTP 出站，保留 Hysteria 2。Sing-box 使用延迟探测组，选路行为与 Mihomo 的顺序后备组有区别。

导入后，分别选用两条实际配置的通道，访问一个已知会命中该策略组的 HTTPS 出口检测站点。在客户端的连接记录中核对通道及出口，随后恢复默认策略。Mihomo TUN/FakeIP 环境可进一步执行以下专项检查，先将参数替换为自己的实际值：

~~~bash
python3 scripts/verify-client.py --expected-vps-ip 203.0.113.10 --proxy-domain proxy.example.com --dns-rounds 20
~~~

该脚本会请求外部检查服务并在本地打印 IP 与诊断结果，分享前先脱敏。可用 `python3 scripts/edgeguard-dash.py --open` 打开本地诊断看板；看板只监听回环地址，按需审计会发起网络探测。

## 日常运维

- **节点巡检：** 裸机可运行 `sudo bash scripts/healthcheck-server.sh --json`，多节点可用 `scripts/multi-node-check.py` 汇总脱敏状态。需要周期告警时，按[监控指南](docs/MONITORING.md)启用可选的 `--with-monitoring`。
- **链路调参：** 如果晚高峰出现抖动，先用 `python3 scripts/tune-brutal.py --help` 了解测量和推荐参数，再决定是否用 `--apply` 写回本地 `.env`。
- **升级与回退：** 保留原 `.env`，用同一检出重新生成整个包。首次缺装的组件按锁文件核对 SHA-256；安装器在改写受管配置前保存私有快照。运行失败会尝试恢复，也可用本次输出的命令手动回退。[快照范围、剩余状态与恢复步骤](docs/DEPLOYMENT.md#升级与回退)。

## 文档索引

| 我要做什么 | 从这里开始 |
| --- | --- |
| 从零部署、导入或调整 DNS/TUN | [裸机部署](docs/DEPLOYMENT.md) · [Sing-box 客户端](client/sing-box/README.md) |
| 选择传输、编排或增加一台 VPS | [WS 与 XHTTP](docs/TRANSPORTS.md) · [Docker Compose](deploy/docker/README.md) · [Ansible](deploy/ansible/README.md) · [主备节点](docs/MULTI_NODE.md) |
| 运维、告警和处理异常 | [只读巡检与可选告警](docs/MONITORING.md) · [诊断结果与退出码](docs/OBSERVATIONS.md) · [故障排查](docs/TROUBLESHOOTING.md) |
| 复用分流规则 | [独立规则集](rulesets/README.md)；DNS 和 TUN 仍需按客户端环境配置 |
| 理解能力边界与验证结果 | [架构](docs/ARCHITECTURE.md) · [最新运行记录](docs/RUNTIME_EVIDENCE.md) · [历史基准](docs/BENCHMARKS.md) · [故障复盘](docs/POSTMORTEMS.md) |
| 提交问题、贡献或分享项目 | [贡献指南](CONTRIBUTING.md) · [发布前脱敏检查](docs/PRIVACY_CHECKLIST.md) · [变更日志](CHANGELOG.md) · [品牌与分享](docs/BRAND.md) |

## 本地验证

在完整 Git 检出中运行以下命令。一次执行即可检查 16 种示例组合、单测、安装预检和脱敏。缺少的可选工具单独列为 `SKIP`；严格模式会返回非零。详细的[检查范围与离线工具准备](docs/LOCAL_VALIDATION.md)。

~~~bash
python3 -m venv .tmp-venv
source .tmp-venv/bin/activate
python3 -m pip install PyYAML
python3 scripts/check-local.py
~~~

[MIT License](LICENSE) © 2026 [Shuang-Sec](https://github.com/Shuang-Sec)
