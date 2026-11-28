# 安全模型与合规声明（Security & Compliance）

## 1. 服务端最小攻击面与权限隔离

EdgeGuard-Proxy 在单台个人 VPS 上坚持最小权限（Least Privilege）与纵深防御原则：

| 组件 | 运行账户 | 暴露端口 | 安全加固措施 |
| :--- | :--- | :--- | :--- |
| **Caddy** | `caddy`（系统服务） | `TCP 80 / 443` | `admin off` 关闭本地管理接口；隐藏 `Server` 响应头；强制 HSTS/nosniff；`ws` 模式仅当路径与 `Upgrade: websocket` 同时匹配时反代，`xhttp (stream-one)` 模式仅放行 `POST` 至本地 `h2c://`，普通 GET 探测均返回静态 200/404 |
| **Hysteria 2** | `hysteria`（无登录 shell） | `UDP 24443` + NAT 跳跃 | `NoNewPrivileges=true`、`ProtectSystem=strict`、`ProtectHome=true`、`ReadOnlyPaths`；内置 ACL 阻断全部私网/回环/CGNAT/链路本地段，防止 SSRF 与内网横向穿透 |
| **Xray-core** | `xray`（无登录 shell） | **仅 `127.0.0.1:28443`**（不对外暴露） | 官方 Release 二进制强制 SHA-256 校验；`ProtectSystem=strict`；`ws` 与 `xhttp` 两种模式均内置与 Hysteria 2 等价的私网黑洞路由；`access: none` 且 Caddy 剥离 `X-Forwarded-For`，不落盘客户端真实 IP |
| **证书同步** | `root`（每日 oneshot） | 无监听端口 | `openssl x509` 校验有效后再以 `0640 root:hysteria` 原子替换 |
| **可选监控告警** | `systemd` 定时器（15 分钟 oneshot） | 无监听端口 | `/etc/edgeguard-monitor/alert.env` 权限 `0600`；强制 `https://` Webhook 传输；出站载荷强制剥离 IP/UUID/长十六进制串，零隐私字段外发 |

---

## 2. 客户端零泄露与局域网分发安全边界

- **为什么不开启 `skip-cert-verify: true`**：即使客户端连接地址使用纯 IPv4 绕过 DNS 死锁，依然必须配合 `sni` / `servername` 严格校验官方 Let's Encrypt 证书，防止中间人攻击（MITM）。
- **离线局域网扫码分发（`scripts/lan-qr-share.py`）**：严格拒绝 `0.0.0.0`、公网 IP 与 Clash TUN `198.18.0.0/15` 网卡，仅允许绑定 RFC 1918 私有局域网 IPv4；URL 令牌具 192-bit 熵值并使用 `hmac.compare_digest` 恒定时间校验；单次 `GET` 下载成功或 60 秒倒计时结束后立即销毁服务端进程，且响应附带 `Cache-Control: no-store`。
- **浏览器侧注意事项**：若 Chrome / Edge / Firefox 自行启用了第三方安全 DNS（DoH），可能绕过系统 TUN 的 53 端口劫持。请保持浏览器安全 DNS 为“跟随系统默认”。
- **物理断网边界**：当家庭光猫/宽带本身彻底失去物理互联网连接（国内站与 `TCP 443` 均不可达）时，双协议代理无法替代底层物理链路；但在“宽带本身正常、仅运营商限速或黑洞 UDP”的场景下，本方案可在 10–15 秒内全自动无缝兜底。

---

## 3. 凭据管理与合规声明

- 请始终通过 `scripts/render-configs.py` 自动生成高熵随机密码、UUID 与隐藏路径，切勿使用弱口令或将 `.env` / `dist/` 提交至任何公共代码托管平台。
- 本项目仅供个人学习网络协议栈、加密隧道高可用架构及 DNS/IPv6/WebRTC 防泄露工程实践使用。请严格遵守所在国家与地区的法律法规以及云服务商服务条款。
