# 兜底传输协议对比与切换指南：WebSocket (WS) vs XHTTP

EdgeGuard-Proxy 的核心韧性来自**单机同出口 IP 双协议自动兜底**：主通道始终为高性能 **Hysteria 2（QUIC + Brutal + 1,000 端口跳跃）**，当运营商晚高峰实施 UDP 黑洞时，客户端在 ~12 秒内自动无缝切换至同台 VPS 的 **TCP 443 兜底通道**（由 Caddy 终结 TLS 1.3 并反代至回环隔离的 `Xray-core`）。

从 **v2.0.0** 起，TCP 443 兜底通道同时支持两种模式：
- **`ws`（默认，WebSocket over TLS 1.3）**：久经实战考验、全平台兼容性最稳的默认方案。
- **`xhttp`（可选下一代传输，Xray XHTTP over HTTP/2 h2c）**：基于原生 HTTP/2 多路复用与可选双向流/分包模式，消除 HTTP/1.1 队头阻塞并支持随机填充混淆（`x-padding-bytes`）。

---

## 一、核心对比矩阵

| 对比维度 | `FALLBACK_TRANSPORT=ws`（默认） | `FALLBACK_TRANSPORT=xhttp`（可选下一代） |
| :--- | :--- | :--- |
| **TLS / ALPN 特征** | TLS 1.3 + `http/1.1` + `Upgrade: websocket` | TLS 1.3 + **`h2`（原生 HTTP/2 多路复用）** |
| **Caddy → Xray 后端链路** | `127.0.0.1:28443`（明文 WS） | **`h2c://127.0.0.1:28443`**（明文 HTTP/2） |
| **并发与队头阻塞** | 每条代理流需独立 WS 连接 | HTTP/2 单连接多路复用 + `x-padding-bytes` 随机填充 |
| **防主动探测行为** | Caddy 要求 `path == __WS_PATH__` **且** `Upgrade: websocket`；普通 GET 返回 **HTTP 404** | **`stream-one` 模式**下 Caddy 要求 `method POST`；普通 GET 仍返回 **HTTP 404** |
| **客户端内核要求** | 几乎所有 Clash / Mihomo / V2Ray / Sing-box 客户端 | 需 **Mihomo ≥ v1.19**（最新版 Clash Verge Rev、FlClash、Clash Mi 均已支持） |
| **CDN 兼容性** | 高（主流 CDN 原生支持 WS） | `packet-up` / `auto` 模式兼容 CDN；`stream-one` 适合直连 Caddy |
| **推荐适用人群** | 追求零折腾、跨老旧设备最高兼容性 | 全部客户端已更新至新版 Mihomo，希望兜底通道体验更接近原生 HTTP/2 |

---

## 二、XHTTP 的三种传输模式（`XHTTP_MODE`）

当 `.env` 中设置 `FALLBACK_TRANSPORT=xhttp` 时，可通过 `XHTTP_MODE` 选择具体子模式：

1. **`stream-one`（默认推荐）**
   - 上下行复用同一条持久 HTTP/2 `POST` 双向流，延迟最低、额外开销最小。
   - Caddy 仅放行 `POST __WS_PATH__`，任何扫描器发起的普通 `GET` 探测均直接回落静态站点返回 **HTTP 404**，保持与 WS 模式等价的反探测强度。
   - 适合 EdgeGuard-Proxy 的直连 VPS + Caddy 架构。
2. **`packet-up`**
   - 下行使用长连接 `GET`，上行分拆为离散 `POST` 请求包，可穿透禁止双向流式上传的严格中间件或 CDN。
   - 对应 Caddy 规则匹配 `method GET POST`。
3. **`auto`**
   - 由 Xray 与客户端自动协商最佳传输方式（对应 Caddy 规则匹配 `method GET POST`）。

---

## 三、从默认 `ws` 切换至 `xhttp`（或无痛回退）

无需改动域名、证书或 Hysteria 2 主通道，只需两步：

### 1. 修改 `.env` 并重新渲染
在 `.env` 中设置（或运行渲染器时加 `--fallback-transport xhttp`）：
```ini
FALLBACK_TRANSPORT=xhttp
XHTTP_MODE=stream-one
```
重新渲染（会保留你已有的 `HY2_PASSWORD`、`XRAY_UUID`、`WS_PATH`）：
```bash
python3 scripts/render-configs.py --save-secrets
# 或临时命令行覆写：
python3 scripts/render-configs.py --save-secrets --fallback-transport xhttp --xhttp-mode stream-one
```

### 2. 更新服务端 Caddy + Xray 并重新导入客户端配置
1. 可直接重新运行幂等安装器（如需顺便将旧版 Xray 升级到支持 XHTTP 的最新版，附加 `--upgrade-binaries`）：
   ```bash
   sudo bash scripts/install-server.sh --dist-dir ./dist/server --upgrade-binaries
   ```
   或手动将新生成的 `dist/server/caddy/Caddyfile`（或 `edgeguard-site-snippet.caddy`）与 `dist/server/xray/config.json` 覆盖至 VPS 并验证重启：
   ```bash
   sudo caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
   sudo -u xray /usr/local/bin/xray run -test -config /usr/local/etc/xray/config.json
   sudo systemctl restart xray-fallback caddy
   ```
   > 确认 VPS 上的 Xray-core 为支持 `xhttp` 的最新版本（`xray version` ≥ v24.11+；实测 **Xray v26.11.9** 起已正式提示 WebSocket 进入弃用提示并推荐迁移至 XHTTP H2/H3）。
2. 将新渲染的 `dist/client/...` 配置导入各端（移动端可用 `python3 scripts/lan-qr-share.py --profile ios|android` 扫码导入）。
3. 在 VPS 上运行只读巡检确认 `xray-fallback` 显示 `transport=xhttp/<mode>` 且 `masquerade` 探针正常：
   ```bash
   sudo bash scripts/healthcheck-server.sh
   ```
4. 如需随时切回默认 `ws`，将 `.env` 改回 `FALLBACK_TRANSPORT=ws` 并重复上述两步即可。

---

## 四、实机端到端对比验收（已脱敏）

在真实 ARM64 Ubuntu 24.04 VPS（`Caddy v2.11.9` TLS 1.3 + `h2c://` + `Xray v26.11.9`）与 Windows 11 客户端（`Mihomo Meta v1.19.33`）组成的隔离实机环境中，对全部 4 种兜底模式执行了同条件 A/B 端到端数据面实测：

| 传输模式 | 反探测 `GET /` · `GET <path>` · `GET <path>/probe` | 10 并发 HTTPS 总耗时 | 5MB 控制变量下载 | 3× UDP STUN 反射一致性 | `Auto-Failover` 接管与错误日志 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`xhttp:stream-one`（推荐）** | **`200` · `404` · `404`**（零子路径指纹） | **`2.54 s`**（10/10，最快） | **`3.72 Mbps`（`+33%` vs WS）** | **3/3 同一 VPS IPv4** | 自动接管 · `HTTP/2.0` · **0 错误** |
| **`xhttp:packet-up`** | `200` · `404` · `400`（子路径由 Xray 响应） | `8.72 s`（10/10） | `4.11 Mbps`（`+47%` vs WS） | **3/3 同一 VPS IPv4** | 自动接管 · `HTTP/2.0` · **0 错误** |
| **`xhttp:auto`** | `200` · `404` · `400` | `6.58 s`（10/10） | **`5.19 Mbps`（`+85%` vs WS）** | **3/3 同一 VPS IPv4** | 自动接管 · `HTTP/2.0` · **0 错误** |
| **`ws`（兼容默认）** | **`200` · `404` · `404`** | `3.62 s`（10/10） | `2.80 Mbps`（基线） | **3/3 同一 VPS IPv4** | 自动接管 · `HTTP/1.1 101` · **0 错误** |

> **选型结论**：
> - 若你的全部客户端均已使用新版 Mihomo（≥ v1.19，如最新版 Clash Verge Rev / FlClash / Clash Mi），**强烈推荐 `FALLBACK_TRANSPORT=xhttp` + `XHTTP_MODE=stream-one`**：兼具 **`GET <path>` 与子路径全 404 反探测**、**最低 10 并发延迟（`2.54 s`）**、**高于 WS 的下载吞吐**、**100% UDP STUN 反射一致**以及完全规避 Xray 新版 WebSocket 弃用提示。
> - 若仍需兼容老旧内核客户端，保持默认 `ws` 同样稳定可靠。
