# 常见故障排查与运维手册（Troubleshooting & FAQ）

## 1. 平时很快，为什么某时段突然降速到几 Mbps 或首包变慢？

先在问题设备上做[同一目标的三路对照](LINE_DIAGNOSTICS.md)，再对照服务器同一时间的服务、入口状态与 UDP 接收缓冲区错误增量。

1. 在本地客户端绕过代理直接测试到 VPS IP 的 ICMP 丢包（Windows / macOS / Linux）：
   ```bash
   ping -n 10 <YOUR_VPS_IP>     # Windows
   ping -c 10 <YOUR_VPS_IP>     # Linux / macOS
   ```
2. 在 VPS 上运行一键巡检脚本：
   ```bash
   sudo bash scripts/healthcheck-server.sh
   ```
- ICMP 丢包、TCP 建连失败和 UDP 隧道超时属于不同观测。即使服务器低负载，也不能单靠 `ping` 判断运营商限流。用同一设备换接入网络复测，并记录两条隧道的同轮响应。
- 如果只有 UDP 稳定地失败或偏慢，核对 Hysteria 2 连接日志、实际客户端配置和同窗口的 UDP 计数增量。系统启动以来的累计值，以及没有记录的日志窗口，都不能用于判定当前故障。

---

## 2. 如何确认 `TCP 443` 兜底通道是否正常运行或曾经触发接管？

直接运行服务端只读巡检脚本（不暴露任何密钥或隐藏路径，自动兼容 `ws` 与 `xhttp` 模式）：
```bash
sudo bash scripts/healthcheck-server.sh --hours 24
```
观察以下三项输出：
- `xray-fallback : active (RAM=... MB, transport=ws|xhttp)`（内存通常 `< 15 MB`）
- `Last 24h Xray: errors=0; client failover count: not measured`（巡检读到的 Xray 错误计数；服务端不统计客户端策略切换）
- `Masquerade Probe : GET / -> HTTP 200 | plain GET fallback-path -> HTTP 404`（确认伪装站与防主动探测正常）

要确认自动策略确实切到了 TCP，再回到 UDP，运行[本机隔离回退演练](FAILOVER_REHEARSAL.md)。它把成功的请求与临时核心的实际路径匹配。

---

## 3. 切换 `FALLBACK_TRANSPORT=xhttp` 后客户端报错或无法连通？

请按顺序核查三点（详见 [docs/TRANSPORTS.md](TRANSPORTS.md)）：
1. **客户端 Mihomo 内核版本**：XHTTP 需要 **Mihomo ≥ v1.19**（确保 Clash Verge Rev、FlClash、Clash Mi 已升级到较新版内核）。
2. **服务端 Xray-core 版本**：在 VPS 执行 `/usr/local/bin/xray version`，确认版本 ≥ `v24.11+`；若较旧，删除旧二进制后重新运行 `install-server.sh` 即可自动拉取校验最新版。
3. **Caddy 与 Xray 配置同步**：确认服务端 `Caddyfile` 已更新为 `reverse_proxy h2c://127.0.0.1:<port>`，且两端 `XHTTP_MODE`（推荐 `stream-one`）一致。

---

## 4. 使用 `lan-qr-share.py` 扫码导入时手机无法访问或扫不出？

1. **多网卡（VMware / WSL / Docker）选错网段**：若主机同时存在多个私有网卡，脚本会打印 `Other NICs` 列表，使用 `--bind <你的真实 Wi-Fi 局域网 IP>` 指定即可：
   ```bash
   python3 scripts/lan-qr-share.py --profile ios --bind 192.168.1.100
   ```
2. **Windows / Linux 本机防火墙拦截入站临时端口**：若手机提示连接超时，可指定固定局域网端口（如 `--port 18080`）并在本机防火墙临时放行局域网入站，或切换无线网络配置文件为“专用网络（Private）”。
3. **浅色背景终端二维码反色难识别**：添加 `--invert` 参数翻转明暗极性，或在旧版终端使用 `--ascii` 纯 ASCII 渲染。

---

## 5. VPS 上已经跑了其他 Caddy 站点，如何无感接入？

不要用 `dist/server/caddy/Caddyfile` 覆盖原有配置，改用渲染器自动生成的独立站点片段：
- 打开 `dist/server/caddy/edgeguard-site-snippet.caddy`（已自动适配你选择的 `ws` 或 `xhttp`）
- 将其中 `__PROXY_DOMAIN__ { ... }` 块追加到你原有的 `/etc/caddy/Caddyfile`
- 用当前运行版本校验配置；管理接口可用时，重载配置：
  ```bash
  sudo caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
  sudo systemctl reload caddy
  ```
  > 如果配置使用 `admin off`，先按原站点的管理方式安排维护窗口。进程重启会影响已有连接，耗时取决于当前请求和服务停止期限。见本页的 Caddy 维护检查。

---

## 6. 浏览器里访问 AI 网站时，如何确保浏览器没有私自绕过 TUN？

1. 检查 **Chrome / Edge** 设置 → 隐私和安全 → 安全 → **使用安全 DNS**：保持默认跟随系统（不要手动指定国内 DoH，如阿里/腾讯 DoH）。
2. 运行本仓库自带的全维度零泄露验收脚本（含实时抓取 Claude / ChatGPT 线上 CSP 子域检测）：
   ```bash
   python3 scripts/verify-client.py --expected-vps-ip <YOUR_VPS_IP> --proxy-domain <YOUR_DOMAIN> --dns-rounds 20 --check-csp
   ```

---

## 7. iPadOS / iOS Clash Mi 后台偶发闪退怎么办？

iOS 系统对 VPN `NetworkExtension` 实施严格的 **50 MB 内存硬限制**。请确认：
- 使用的是 `dist/client/ios-clash-mi/clashmi-ios.yaml`（基于 `.mrs` 二进制规则集，而非全量 `geosite.dat`）；
- `find-process-mode` 保持 `off`、`log-level` 保持 `warning`；
- 首次导入时允许规则集下载完成，之后每 24 小时自动增量更新。

---

## 8. 监控告警定时器未收到推送如何排查？

参考 [docs/MONITORING.md](MONITORING.md)，直接运行 `--dry-run` 检查配置解析、阈值触发与脱敏输出，并查看 `journalctl -u edgeguard-monitor.service -n 30 --no-pager`：
- 确认 `/etc/edgeguard-monitor/alert.env` 中的 Webhook / Telegram / 飞书 URL 均以 `https://` 开头；
- 确认未被冷却期抑制（删除 `/var/lib/edgeguard-monitor/state.json` 可重置冷却状态以手动复测）。

---

## 9. Windows 宽带闪断后系统提示无网或事件日志出现 `Tcpip 4231 / 4266`

Windows 默认 IPv4 动态端口仅 `16,384` 个，宽带闪断重连风暴容易打满端口池。以管理员身份运行一次扩充脚本将其扩大到 `49,152`（重启永久生效）：
```powershell
powershell -ExecutionPolicy Bypass -File scripts/windows-expand-dynamic-ports.ps1
```
同时检查任务管理器中是否存在多个重复的旧代理客户端后台进程抢占连接。

## 10. 如何核对 Caddy 重载与二进制切换的影响？

如果只改 Caddyfile，先用当前运行版本验证配置，再执行 `systemctl reload caddy`。默认反向代理仍可能在旧配置卸载时关闭已有 WebSocket；需要延后关闭时，先在测试环境验证 Caddy 的 [stream_close_delay](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy#stream_close_delay)，同时观察旧流、手动回滚及重连峰值。

换二进制需要替换进程。维护前用 `systemctl show caddy -p TimeoutStopUSec -p SendSIGKILL` 确认当前停止期限；安排窗口并写好回退。切换后查同一窗口的 `journalctl -u caddy`，区分旧进程正常退出与 `stop-sigterm` 超时被强制终止。即使新进程正常、三路新请求通过，旧 WebSocket 也可能已经断开。要求长连接连续性时，另行验证独立入口的迁移路径。
