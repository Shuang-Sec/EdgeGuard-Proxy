# 常见故障排查与运维手册（Troubleshooting & FAQ）

## 1. 平时很快，为什么某时段突然降速到几 Mbps 或首包变慢？

先区分是**服务器负载问题**还是**本地宽带跨国物理丢包**：

1. 在本地客户端绕过代理直接测试到 VPS IP 的 ICMP 丢包（Windows / macOS / Linux）：
   ```bash
   ping -n 10 <YOUR_VPS_IP>     # Windows
   ping -c 10 <YOUR_VPS_IP>     # Linux / macOS
   ```
2. 在 VPS 上运行一键巡检脚本：
   ```bash
   sudo bash scripts/healthcheck-server.sh
   ```
- 若 VPS 负载低（`< 1.0`）、本地服务均 `active`，但直连 `ping` 出现 `10%–25%` 物理丢包，属于运营商晚高峰或周末国际出口拥塞。此时 Hysteria 2 Brutal 仍能维持不断流，等拥塞缓解速度会自动回升。
- 若直连 `ping` 0 丢包但速度依旧慢，检查服务端 `journalctl -u hysteria2 -n 30` 中建连日志的 `"tx"` 字段：若为 `0`，说明客户端未正确配置 `up` / `down` 带宽声明导致 Brutal 未生效。

---

## 2. 如何确认 `TCP 443` 兜底通道是否正常运行或曾经触发接管？

直接运行服务端只读巡检脚本（不暴露任何密钥或隐藏路径）：
```bash
sudo bash scripts/healthcheck-server.sh --hours 24
```
观察以下三项输出：
- `xray-fallback : active`（内存通常 `< 15 MB`）
- `Last 24h Fallback: xray_errors=0, real_failover_sessions=<N>`（`N > 0` 说明过去 24 小时内确实自动帮你顶住了 `N` 次 UDP 抖动/黑洞）
- `Masquerade Probe : GET / -> HTTP 200 | plain GET ws-path -> HTTP 404`（确认伪装站与防主动探测正常）

---

## 3. VPS 上已经跑了其他 Caddy 站点，如何无感接入？

不要用 `dist/server/caddy/Caddyfile` 覆盖原有配置，改用渲染器自动生成的独立站点片段：
- 打开 `dist/server/caddy/edgeguard-site-snippet.caddy`
- 将其中 `__PROXY_DOMAIN__ { ... }` 块追加到你原有的 `/etc/caddy/Caddyfile`
- 校验并平滑重启：
  ```bash
  sudo caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
  sudo systemctl restart caddy
  ```
  > 注：如果原 Caddyfile 开启了 `admin off`，`systemctl reload caddy` 会因管理接口关闭而报错，直接使用 `systemctl restart caddy`（耗时 < 200 ms）即可。

---

## 4. 浏览器里访问 AI 网站时，如何确保浏览器没有私自绕过 TUN？

1. 检查 **Chrome / Edge** 设置 → 隐私和安全 → 安全 → **使用安全 DNS**：保持默认跟随系统（不要手动指定国内 DoH，如阿里/腾讯 DoH）。
2. 运行本仓库自带的全维度零泄露验收脚本（含实时抓取 Claude / ChatGPT 线上 CSP 子域检测）：
   ```bash
   python3 scripts/verify-client.py --expected-vps-ip <YOUR_VPS_IP> --proxy-domain <YOUR_DOMAIN> --dns-rounds 20 --check-csp
   ```

---

## 5. iPadOS / iOS Clash Mi 后台偶发闪退怎么办？

iOS 系统对 VPN `NetworkExtension` 实施严格的 **50 MB 内存硬限制**。请确认：
- 使用的是 `dist/client/ios-clash-mi/clashmi-ios.yaml`（基于 `.mrs` 二进制规则集，而非全量 `geosite.dat`）；
- `find-process-mode` 保持 `off`、`log-level` 保持 `warning`；
- 首次导入时允许规则集下载完成，之后每 24 小时自动增量更新。

---

## 6. Windows 宽带闪断后系统提示无网或事件日志出现 `Tcpip 4231 / 4266`

Windows 默认 IPv4 动态端口仅 `16,384` 个，宽带闪断重连风暴容易打满端口池。以管理员身份运行一次扩充脚本将其扩大到 `49,152`（重启永久生效）：
```powershell
powershell -ExecutionPolicy Bypass -File scripts/windows-expand-dynamic-ports.ps1
```
同时检查任务管理器中是否存在多个重复的旧代理客户端后台进程抢占连接。
