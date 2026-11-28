# 架构设计原理（Architecture）

本文档说明 **EdgeGuard-Proxy** 背后的核心工程取舍与防泄露/防断流原理。

---

## 1. 为什么采用“单机同出口 IP 双协议自动兜底”？

纯 UDP 代理（如 Hysteria 2 / TUIC）在高丢包跨洋链路上性能极佳，但面临一个现实痛点：**部分省级宽带运营商在晚高峰会对特定 `客户端 IP ↔ VPS IP` 的 UDP 流量实施临时全端口黑洞（连端口跳跃一起静默丢弃），而同期同一台服务器的 `TCP 443` 端口依然 100% 畅通**。

如果在此时切到另一台服务器或第三方机场节点，虽然能连上网，但**出口 IP 突然跳变**极易触发 Claude、OpenAI、Stripe 等平台的多地登录风控。

EdgeGuard-Proxy 的解法：
- **主通道**：`Hysteria 2` 监听 `UDP 24443`，配合 `iptables nat PREROUTING` 将 `UDP 24444–25443`（1,000 个端口）无感重定向至 `24443`，客户端每 30 秒跳端口并开启温和 Brutal（如 PC 端 `≤ 150–180 Mbps` / 移动端 `≤ 120 Mbps`，可通过 `scripts/init-wizard.py` 自动按宽带速度测算，避免激进发包触发运营商 UDP 熔断）。
- **兜底通道（支持 `WS` 默认与 `XHTTP` 可选）**：同一台 VPS 上用 `Xray-core` 仅监听本机回环 `127.0.0.1:28443`，前端由已管理 `TCP 80/443` 的 `Caddy` 进行 TLS 1.3 终结与路径反代：
  - **默认 `ws`（WebSocket）**：全平台兼容性最高；Caddy 仅在同时命中隐藏路径 `__WS_PATH__` **且**携带 `Upgrade: websocket` 请求头时反代至 Xray。
  - **可选 `xhttp`（HTTP/2 h2c）**：支持多路复用与随机长度填充混淆（`x-padding-bytes`）；推荐 `stream-one` 模式下 Caddy 通过 `h2c://127.0.0.1:__XRAY_LOCAL_PORT__` 转发并限定 `method POST`，普通 `GET` 探测依旧返回静态伪装站 **HTTP 404**（详对比见 [docs/TRANSPORTS.md](TRANSPORTS.md)）。
- **双通道同出口 IPv4 锁死**：Hysteria 2 配置 `direct.mode: 4`，Xray 出站配置 `sockopt.domainStrategy: UseIPv4`，且两边配置完全等价的私网/回环/CGNAT 黑洞 ACL。因此，无论 `Auto-Failover` 策略组在两者之间如何自动切换，外部站点看到的**永远是同一台 VPS 的同一个 IPv4 地址**。

---

## 2. 无冲突的统一 TLS 证书生命周期

若 Hysteria 2 与 Web 服务同时尝试独立管理 ACME 证书，容易在 `TCP 80/443` 上产生端口争抢，导致首次签发成功但 60 天后自动续期失败。

本方案将全部 `TCP 80/443` 与 ACME 生命周期**统一收口给 Caddy**：
1. Caddy 自动完成 Let's Encrypt 证书签发与续期；
2. `sync-caddy-hysteria2-cert.timer` 每日定时运行 `sync-caddy-hysteria2-cert.sh`：用 `cmp -s` 比对证书指纹，仅当证书更新时以 `0640 root:hysteria` 原子替换至 `/etc/hysteria2/certs/` 并平滑重启 `hysteria2.service`；
3. 客户端不硬编码自签证书指纹（`fingerprint`），而是通过 `sni` / `servername` 配合 `skip-cert-verify: false` 严格校验证书链，证书自动轮换对客户端完全无感；
4. 可选的 `edgeguard-monitor.timer`（[docs/MONITORING.md](MONITORING.md)）会在证书剩余 `< 15` 天时提前通过 Webhook / Telegram / 飞书发出脱敏告警。

---

## 3. 如何从根本上根除 DNS 循环死锁？

传统配置在 `Global` 模式下容易触发如下死锁：
```text
节点填域名 (TTL 60s) -> 隧道短暂断开 -> 60s 后域名缓存过期
  -> 内核查 DoH 解析节点域名 -> Global 模式把 DoH 请求路由回已断开的隧道 -> 100% 全网瘫痪
```

EdgeGuard-Proxy 在 **5 大客户端平台（Windows / macOS / Linux / Android / iOS）** 统一实施**四重防线**彻底打破循环依赖：
1. **节点层纯 IP 化**：客户端 `proxies` 中 `server` 直接填 `__VPS_IP__`（纯 IPv4），同时通过 `sni` / `servername: __PROXY_DOMAIN__` 严格校验证书——建连和重连过程**完全不需要发起任何 DNS 查询**；
2. **路由表层绕过**：`tun.route-exclude-address` 显式写入 `__VPS_IP__/32`，发往 VPS 的隧道封包在操作系统路由表层直走物理网卡，永不回灌 TUN；
3. **静态 `hosts` 兜底**：`dns.use-hosts: true` 静态映射 `__PROXY_DOMAIN__ -> __VPS_IP__`，直访自建伪装站或同机服务零延迟不绕圈；
4. **国内 DoH 纯 IP 化**：`proxy-server-nameserver` 与 `direct-nameserver` 使用 `https://223.5.5.5/dns-query` 与 `https://1.12.12.12/dns-query`，免去域名型 DoH 的 UDP 53 自举依赖。

---

## 4. 8 层纵深零泄露分流设计与独立可复用规则集

很多用户因担心 `Rule` 模式向 Claude/ChatGPT 等网站暴露原始 IP 而被迫长期开 `Global` 模式，结果把国内视频/游戏大流量灌进跨洋隧道，反过来诱发运营商限速。本方案通过严格的 **8 层规则顺序**让 `Rule` 模式达到与 `Global` 等价的防暴露强度（且 AI 核心、风控反欺诈与 WebRTC 防泄露规则已独立拆分为 [`rulesets/`](../rulesets/README.md)，支持已有 Clash/Mihomo 用户直接订阅复用）：

| 层级 | 匹配内容 | 动作 | 设计目的 |
| :--- | :--- | :--- | :--- |
| **Layer 1** | 自身 VPS 域名/IP、私有局域网 (`private`) | `DIRECT` | 防止隧道套娃回环与局域网/VMware 访问中断 |
| **Layer 2** | **AI 主站 + 全量 77 域第三方风控/指纹/验证码/支付/遥测/IP 检测域** | `AI`（禁止含 `DIRECT`） | **置顶于一切国内规则与进程规则之前**，消除主站走海外但 Sift/Stripe/Datadog/Turnstile/reCAPTCHA 走直连导致的 IP 混用 |
| **Layer 3** | 平台原生国内高带宽应用/进程直连（Win `.exe` / macOS 无后缀进程+Apple CN / Linux 进程 / Android 包名 / iOS Apple CN+B 站）+ 可选国产游戏扩展 | `DIRECT` | 防止高带宽国内流量压垮跨洋隧道；置于 Layer 4 之前可保证国内语音/游戏/远程串流的 UDP `3478` 本地打洞直连 |
| **Layer 4** | `DOMAIN-KEYWORD,stun` + `DST-PORT` (`3478`, `5349`, `19302`, `19305–19309`) | `PROXY` | 锁死浏览器 WebRTC STUN/TURN 探测，防止 UDP 反射本机真实公网 IP |
| **Layer 5** | `DOMAIN,cn.bing.com` | `DIRECT` | 精准修正国内必应被 `geolocation-!cn` 误拉绕美的问题 |
| **Layer 6** | `cloudflare` / `google` / `github` / `geolocation-!cn` | `PROXY` | 已知海外域全部走 FakeIP 远端解析，0 本地 DNS 查询 |
| **Layer 7** | `GEOSITE,cn`（或 `.mrs`）+ **`GEOIP,CN,DIRECT,no-resolve`** | `DIRECT` | 仅明确国内域与直连 IP 直连；**关键的 `no-resolve` 杜绝任何未知新海外域在本地触发 DNS 反查** |
| **Layer 8** | `MATCH,PROXY` | `PROXY` | 严格白名单兜底：一切未知新域默认 100% 走 VPS 远端解析与出站 |

---

## 5. 双栈 Wi-Fi 下的 IPv6 零侧漏、移动端 `.mrs` 优化与局域网离线安全分发

- **IPv6 双层阻断**：配合 `dns.ipv6: false` + 顶层 `ipv6: false` + `tun.strict-route: true`，可在操作系统路由/WFP 层将 `AAAA` 与字面量 IPv6 直连都在 `0 ms` 内拦截。
- **iOS 50MB 内存红线 & Android 省电优化**：`client/ios-clash-mi/clashmi-ios.yaml.tmpl` 与 `client/android-flclash/flclash-android.yaml.tmpl` 放弃笨重的全量 `geosite.dat`，改用 Mihomo 轻量化 `.mrs` 二进制规则集，同时完整保留双协议 `Auto-Failover` 与全量 77 域 AI 防泄露层。
- **局域网阅后即焚安全分发（`scripts/lan-qr-share.py`）**：完全离线零外网依赖，强制仅绑定 RFC 1918 私有局域网 IP（自动避开 Clash TUN `198.18.0.0/15` 虚拟网卡，拒绝 `0.0.0.0`），以 192-bit 一次性随机令牌（恒定时间校验）提供单次下载并在下载完成或 60 秒倒计时后立刻自毁，杜绝通过聊天软件/网盘传输含明文凭据的配置。
