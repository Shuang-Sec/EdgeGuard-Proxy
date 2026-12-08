# 脱敏实测基准与全维度验收报告（Benchmarks）

> 本页记录历史实验。维护者 VPS 最近一次只读核验见[运行实测记录](RUNTIME_EVIDENCE.md)；两类记录的采样口径不同。

本报告汇总了 **EdgeGuard-Proxy** 在真实生产环境下从 v1 迭代至 v5.1 的全量实测数据。所有真实公网 IP、个人域名与区域标识均已按 RFC 5737 / RFC 2606 脱敏处理（文中 `203.0.113.10` 与 `proxy.example.com` 均代表测试用单台海外 ARM64 VPS）。

---

## 1. 实测环境概览

- **服务端**：单台海外云厂商 ARM64（aarch64）VPS，Ubuntu 24.04 LTS，Linux 内核 BBR + 16MB UDP 缓冲调优，运行 `Caddy` + `Hysteria 2` + `Xray-core`（非特权隔离）。
- **客户端**：Windows 11（Intel Wi-Fi 7，双栈 IPv4+IPv6 家庭宽带，Clash Verge Rev / Mihomo v1.19+）与 iPadOS（Clash Mi `.mrs` 规则版）。
- **宽带环境**：某省级移动家庭宽带（典型高晚高峰丢包、晚间存在跨国 IP 对 UDP QoS 黑洞与公网 IPv6 分配场景）。

---

## 2. 优化前后核心指标对比

| 验收维度 | 初始基线（v1） | 最终架构（v5.1） | 工程收益 |
| :--- | :--- | :--- | :--- |
| **拥塞控制 (`tx`)** | `tx: 0`（退化为普通拥塞控制） | 稳定激活 Brutal（PC `150 Mbps` / 移动 `120 Mbps`） | 高丢包环境下吞吐抗衰减显著 |
| **服务端 UDP 接收缓冲丢包** | 4MB 默认缓冲；3 分钟新增 `612` 次 `receive buffer errors` | `16MB` 缓冲调优；200MB+ 压测新增 **`0` 次**；24h 丢包率 `0.001%` | 消除高带宽突发导致的内核丢包 |
| **端口跳跃防单端口限速** | 固定单端口 `UDP 24443` | `UDP 24444–25443` / 30s 跳跃（NAT 累计命中 `28,998` 包） | 跨跳跃长连接 `31/31` 零断连 |
| **TUN 下载与上传吞吐** | `gvisor` 栈 `13.3 MB/s` | `mixed` 栈常态峰值 **`137 Mbps` (`17.1 MB/s`)**，晚间正常态 `42.5–71.7 Mbps`；上传贴合宽带上限 `~41.5 Mbps` | 吞吐提升 `+28.6%` 且无持续掉速 |
| **20% 物理跨境丢包生存力** | 直连 TCP 握手卡顿 `1.9–6.5 s` | Hysteria 2 仍维持 **`9.0 Mbps`** 稳定下载、`1.14 s` 首包、0 断连 | 极端弱网下保持可用 |
| **国内高频站直连耗时** | 绕美 `970–1815 ms` | 百度 `106–145 ms` / B 站 `78–128 ms` / 知乎 `116 ms` / 微信直连 | **国内访问提速 6–17 倍** |
| **服务端常驻内存开销** | 单进程运行 | `Hysteria 2` `~25 MB` + `Xray` `~8.4 MB` + `Caddy` `~23.8 MB` | 1GB 内存小机亦可轻松常驻 |

---

## 3. 真实 28 秒 UDP 黑洞混沌演练实录

通过 `scripts/chaos-udp-failover.py` 在 VPS 对测试客户端 IP 的 `UDP 24443–25443` 注入 28 秒 `DROP` 规则（完全模拟运营商深夜静默黑洞，SSH TCP 22 与 Caddy TCP 443 不受影响）：

```text
[PRE] Initial groups: Auto-Failover=Primary-Hysteria2 | AI=Auto-Failover | PROXY=Auto-Failover
[VPS] BLACKHOLE_ACTIVE
  [t+ 8.0s] Auto-Failover -> Primary-Hysteria2        | claude.ai trace ip=TIMEOUT
  [t+12.2s] Auto-Failover -> Fallback-VLESS-TCP443    | claude.ai trace ip=203.0.113.10
[VPS] BLACKHOLE_CLEARED
  [recover+ 1.1s] Auto-Failover -> Fallback-VLESS-TCP443 | claude.ai trace ip=203.0.113.10
  ...
  [recover+17.5s] Auto-Failover -> Fallback-VLESS-TCP443 | claude.ai trace ip=203.0.113.10
  [recover+20.9s] Auto-Failover -> Primary-Hysteria2     | claude.ai trace ip=203.0.113.10
[CLEANUP] Residual INPUT DROP rules on VPS: 0
[SUMMARY] switched_to_vless=True (ip=203.0.113.10) | recovered_to_hy2=True
```

**本次结果**：黑洞注入后 **`12.2 s`** 自动切至 TCP 443，解除后 **`20.9 s`** 自动回切 Hysteria 2。成功返回的出口 IPv4 样本均为 `203.0.113.10`（脱敏）；探测超时时未获得出口样本。

---

## 4. 30+ 小时连续在线与晚高峰监控结果

- **连续运行时长**：Windows 客户端连续运行 **30+ 小时**，零崩溃、零重启、零 Clash 内核 WARN/ERROR，平稳转发 `2.3 GB+`（下行 `1,673.4 MB` / 上行 `643.1 MB`）。
- **跨路由器闪断自愈**：凌晨 `02:01` 家庭 Wi-Fi 出现 30 秒断开重连后，客户端零 DNS 死锁自动恢复，全天 DNS 超时（Windows Event `1014`）为 **`0` 次**。
- **兜底通道实战触发**：24 小时内 Caddy 日志捕获到 **4 次**真实短时 UDP 抖动被动接管（最长 `112.4 s`），`xray-fallback` 产生 **`0` 条错误日志**，用户侧全程无感知。

---

## 5. 全维度零泄露专项验收矩阵

| 审计项目 | 测试规模与方法 | 实测结果 | 结论 |
| :--- | :--- | :--- | :--- |
| **双通道出口一致性** | 分别锁定 `Primary-Hysteria2` 与 `Fallback-VLESS-TCP443` 测出口 IP 与 STUN | 两条通道 HTTP 出口、`claude.ai` trace、UDP STUN (`3478`/`19302`) **100% 均为 `203.0.113.10`** | **PASS** |
| **AI & 风控 59 域静态审计** | 覆盖 Claude/OpenAI/Gemini/Sift/FingerprintJS/Datadog/Statsig/Stripe/Turnstile/reCAPTCHA + 虚构全新未知域 | **`59/59` 全部返回 `198.18.x.x` FakeIP（0 漏流）** | **PASS** |
| **线上实时 CSP 全子域审计** | 实时抓取 `claude.ai`、`claude.com`、`platform.claude.com`、`chatgpt.com` `Content-Security-Policy` 全部第三方域 | **`161/161`**（`129 + 32`）全部返回 `198.18.x.x` FakeIP（**0 个落入直连或国内 DNS**） | **PASS** |
| **穿插随机子域 DNS 防泄露** | 国内查询与 32-hex 随机子域 `edns.ip-api.com` 交替执行 | 累计 **`40/40`** 均返回海外远端 DNS，**0 次本地 ISP DNS 泄露** | **PASS** |
| **双栈 Wi-Fi IPv6 零侧漏** | 物理网卡存在公网 IPv6 条件下测试 `AAAA` 解析 + `curl -6` 直连字面量 IPv6 | `AAAA` 全部阻断，**字面量 IPv6 连接 `0 ms` 阻断（`rc=7`）** | **PASS** |
| **全局模式抗死锁压测** | 切换 `mode: global` + `ipconfig /flushdns` 验证内外网与自建域直连 | 当次探测均可达，未观测到 DNS 自举循环死锁 | **PASS** |
| **冷重启配置持久化** | 完整退出客户端 → 清空 DNS → 冷启复测 | `verge-mihomo -t` 零警告通过，**`23/23`** 关键配置项完整保留 | **PASS** |
| **国产高频应用 & 游戏直连** | 微信 4.0、QQNT、WeGame、三角洲行动、ACE 反作弊、UU 远程实时抓流 | **100% 精准命中 `ProcessName -> DIRECT` 与真 IP 解析**，不挤占跨洋隧道 | **PASS** |

---

## 6. v2.0+ 工程扩展全链路实机验证（ARM64 VPS + Windows 11）

除上述生产基线外，下表记录在 ARM64 Ubuntu 24.04 VPS 与 Windows 11 宿主机（开启 Clash Verge TUN 与 VMware 多虚拟网卡）上验证过的扩展能力及各自的测试范围：

| 验证模块 | 实机测试方法 | 实测结果 | 结论 |
| :--- | :--- | :--- | :--- |
| **Xray XHTTP 全模式数据面** | Windows `Mihomo v1.19.33` → `Caddy v2.11.9`（TLS 1.3 `h2` → `h2c://`）→ `Xray v26.11.9`（ARM64）实测 `stream-one` / `packet-up` / `auto` 与 `ws` 同条件对比 | `stream-one` 10 并发 **`2.54 s`**（优于 WS `3.62 s`）、5MB 控制变量下载 **`+33%`**（`auto` `+85%`）、`GET /` → `200` 且 `GET <path>` / 子路径均返回 **`404`**、UDP STUN **12/12（4 模式×3 次）100% 返回同一 VPS IPv4**、0 错误日志 | **PASS** |
| **`systemd` 强沙箱监控告警** | 在 ARM64 Ubuntu 24.04 上以 `ProtectSystem=strict` + `PrivateDevices=true` + `ProtectHome=true` + `PrivateTmp=true` + `NoNewPrivileges=true` 跑完健康→故障→冷却抑制→恢复 4 周期 | 4 周期全绿，`state.json` 严格 `0600`；Webhook（Bearer 鉴权）、Telegram、飞书（HMAC-SHA256 签名验真）全部送达；故意注入伪造 IP/邮箱/UUID 后 6 条实收载荷 **0 隐私泄露** | **PASS** |
| **离线局域网阅后即焚扫码** | Windows 11 开启 Clash Verge TUN（`198.18.0.1`）+ VMware VMnet1/8（`.1`）环境下启动 `lan-qr-share.py` | 自动优选物理 Wi-Fi IPv4、错令牌 `404`、HEAD 探活 `200` 不耗配额、真实局域网 GET 返回完整 9,700B YAML 后立刻自毁、GBK（`cp936`）控制台自动切换 ASCII 二维码零崩溃 | **PASS** |
| **交互向导与线上独立规则集** | 实测 `init-wizard.py`（WS+游戏 / XHTTP 双路径）并用真实 `verge-mihomo` 实时订阅拉取 GitHub 线上 5 份 `rulesets/*.yaml` | 5 端配置全过 `verge-mihomo -t`；5 份远端规则集 `< 1s` 拉取加载成功（规则数 `22 / 55 / 77 / 9 / 40` 精确一致，0 错误） | **PASS** |
| **Sing-box v1.14.6 全平台与真核数据面** | 在 ARM64 VPS 上用官方 `sing-box v1.14.6` 校验单机/多机/WS/XHTTP 共 6 份配置，并实测 `sing-box → Caddy TLS 1.3 → Xray WS → claude.ai` | 6/6 零警告通过 `sing-box check`；实时数据面返回同一 VPS IPv4、`TLSv1.3`、0 错误日志 | **PASS** |
| **Brutal 自校准 / 多节点巡检 / 本地诊断看板 / Docker** | 晚高峰实测 `tune-brutal.py`、`multi-node-check.py --local-script`、`edgeguard-dash.py`（自动直连 Windows Clash Verge Named Pipe）及真实 `docker compose v5.8.0` | `tune-brutal` 精准采集晚高峰抖动与 VPS `+0` UDP 丢包；`multi-node-check` 实时输出 `5/5 HEALTHY`；`edgeguard-dash` 零配置直连内核、审计活跃 AI 连接 0 泄露、CSP/CSRF 100% 生效；`docker compose config` 零警告通过 | **PASS** |
