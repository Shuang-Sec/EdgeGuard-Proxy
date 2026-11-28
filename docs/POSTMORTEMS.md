# 真实工程排错复盘（Post-Mortems）

本文档记录了在打磨这套个人代理链路过程中遇到的 **6 个最隐蔽、最典型的真实故障**，以及每一步的根因取证与彻底闭环方案。

---

## 复盘 1：Hysteria 2 吞吐不及预期且内核持续丢包（`tx: 0` + 缓冲溢出）

- **现象**：连接虽然可用，但晚间吞吐偏低且偶发卡顿；检查服务端日志发现建连 `tx: 0`，且 `nstat` 显示 3 分钟内新增 `612` 次 `UdpRcvbufErrors`。
- **根因**：
  1. 客户端未配置 `up` / `down` 带宽声明时，Hysteria 2 不会激活 Brutal 拥塞控制，而是退化为传统算法（`tx: 0`）；
  2. Linux 默认 `net.core.rmem_max` 仅 200KB–4MB，在高 RTT（~210ms）大带宽突发下内核 UDP 接收缓冲区直接溢出丢包。
- **闭环方案**：
  - 服务端部署 `server/sysctl/99-hysteria2-udp.conf`（`rmem_max` / `wmem_max` 扩充至 `16 MB`）；
  - 客户端明确配置温和 Brutal 速率（PC `45 / 150 Mbps`，移动端 `30 / 120 Mbps`）并开启 1,000 端口 NAT 跳跃。
- **验证**：服务端确认激活对应 `tx` 速率，200MB+ 压测新增 UDP 接收缓冲溢出归零。

---

## 复盘 2：开启 FakeIP 后新版微信 4.0 / QQNT 重启冷登录失败

- **现象**：电脑重启后，新版 `Weixin.exe` 与 `QQ.exe` 冷启动时反复转圈无法登录。
- **根因**：`dns.fake-ip-filter` 未排除 `geosite:cn` 与腾讯系长连接域名，导致 `short.weixin.qq.com` / `long.weixin.qq.com` 返回 `198.18.0.x` 保留假 IP，触发国产客户端底层网络库对保留网段的兼容性异常。
- **闭环方案**：
  - 在 `dns.fake-ip-filter` 与 `nameserver-policy` 中显式纳入 `geosite:cn` 与腾讯系域名，使其直出真实国内 IP；
  - 开启 `find-process-mode: strict` 并增加 `Weixin.exe` / `QQ.exe` 进程级直连规则；
  - **关键对比验证**：不可通过关闭 `tun.strict-route` 来绕过该问题——实测关闭 `strict-route` 会立刻引发 Windows 多网卡向运营商 DNS 泄露（2/3 次泄露），必须保留 `strict-route: true` 并从 FakeIP 过滤和进程规则处根治。

---

## 复盘 3：AI 验证码域名误落 `GEOSITE,cn` 与 `GEOIP,CN` 缺少 `no-resolve`

- **现象**：
  1. 服务端 SNI 抓包发现 `www.recaptcha.net` 命中了 `GEOSITE,cn` 走直连，导致海外页面触发验证码时出现中外 IP 混用；
  2. 规则末尾的 `- GEOIP,CN,DIRECT` 未携带 `,no-resolve`，遇到尚未收录进 GeoSite 的全新海外域名会在进入 `MATCH,PROXY` 前触发一次额外的本地解析判断。
- **闭环方案**：
  - 将 AI 主站及全套第三方反风控/指纹/验证码/支付/遥测域（Sift、FingerprintJS、Datadog、Statsig、Stripe、Intercom、Turnstile、reCAPTCHA 等）显式置顶于 Layer 2（高于全部国内规则）；
  - 将 `- GEOIP,CN,DIRECT` 严格修正为 **`- GEOIP,CN,DIRECT,no-resolve`**。
- **验证**：实时抓取主流 AI 站点 CSP 的 `161/161` 第三方域 + 59 个专项域 100% 走 FakeIP 远端解析。

---

## 复盘 4：深夜两次全网彻底瘫痪（运营商 UDP 黑洞 + `Global` 模式 DNS 循环死锁）

- **现象**：深夜连续两次出现全网彻底断开，连国内网页都无法打开，重启两次电脑依然无法联网。
- **交叉日志取证**：
  1. **直接导火索**：为了怕规则模式泄露 IP，客户端一直开在 `Global` 模式，国内游戏/直播流量顶着 `300 Mbps` Brutal UDP 灌入跨洋隧道，触发运营商对 `客户端 IP ↔ VPS IP` 的全端口 UDP 临时黑洞（电脑与 iPad 同时建连 30 秒超时）；
  2. **致命死锁**：旧配置节点写的是域名（TTL 60s），UDP 断开 60s 后域名缓存过期；在 `Global` 模式下，解析该节点域名所需的 DoH 请求反而被路由进已经死掉的隧道中，形成 **100% 循环死锁**。
- **闭环方案**：
  - 节点 `server` 改为纯 IP + `sni` 严格校验 + `route-exclude-address` + 静态 `hosts` + IP-DoH，彻底拆掉死锁链条；
  - 同 VPS 部署 `Caddy + Xray VLESS-WS TCP 443` 同出口 IP 兜底通道，并配置 `Auto-Failover`（15s 探测 / 3s 超时）；
  - 下调 PC 端 Brutal `down` 至 `150 Mbps`，日常切回经 161 域 CSP 验证零泄露的 `Rule` 模式。

---

## 复盘 5：宽带波动后 Windows 出现 `Tcpip 4231 / 4266` 临时端口耗尽

- **现象**：网络闪断重试风暴或重度多连接期间，Windows 系统事件日志记录 `Tcpip 4231 / 4266`（无法从动态端口空间分配端口），导致整个系统新建连接卡死。
- **根因**：Windows 默认仅分配 `16,384` 个动态端口（`49152–65535`），在高并发重连与 `TIME_WAIT` 堆积时容易耗尽。
- **闭环方案**：提供 `scripts/windows-expand-dynamic-ports.ps1`，将 IPv4 TCP 与 UDP 动态端口池扩充至 `49,152`（`16384–65535`），并排查清理重复运行抢占连接的旧代理残留进程。

---

## 复盘 6：Caddy 反向代理向 Xray 透传 `X-Forwarded-For` 导致日志刷屏

- **现象**：启用 15 秒一次的 `Auto-Failover` 健康检查后，`xray-fallback` 每 15 秒向 `journald` 输出一条关于 `X-Forwarded-For` 来自 `127.0.0.1` 的告警，既占磁盘又会记录客户端真实 IP。
- **闭环方案**：在 Caddy `@vless_ws` 的 `reverse_proxy` 中显式配置 `header_up -X-Forwarded-For`，同时 Xray 日志设为 `"loglevel": "error", "access": "none"`。
- **验证**：连续健康探测周期内 `journalctl -u xray-fallback` 新增日志为 **`0` 条**。
