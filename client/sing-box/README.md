# EdgeGuard-Proxy — Sing-box 全平台原生客户端配置（桌面 + 移动）

EdgeGuard-Proxy 原生提供与 Mihomo（Clash Verge Rev / FlClash / Clash Mi）**100% 架构安全不变量对齐**的 **Sing-box（`>= 1.12` / 已在官方 `v1.14.6` 零警告实测通过）** 配置生成器，覆盖：
- **桌面端**（Windows SFW / macOS SFM / Linux `sing-box run`）：`dist/client/sing-box/desktop-tun.json`
- **移动端**（Android SFA / iOS·iPadOS SFI）：`dist/client/sing-box/mobile-tun.json`

---

## 核心安全不变量对齐（零降级）

| 安全维度 | Sing-box 落地实现 |
| :--- | :--- |
| **反 DNS 循环死锁** | 全部出站节点均以纯 IPv4 建连（`server: <VPS_IP>`）+ 严格 SNI 校验（`tls.insecure: false`）+ `hosts` DNS 静态映射 + 纯 IP DoH（`223.5.5.5` / `1.1.1.1`）+ `route_exclude_address` |
| **8 层 AI 零泄露分流** | 自动从仓库 `rulesets/ai-core.yaml` 与 `rulesets/ai-antifraud.yaml` 同步全部 **77 个 AI 主站与第三方风控/指纹/支付/遥测域**，显式置顶于一切国内规则之前，并绑定无 `direct` 的 `AI` 策略组 |
| **IPv6 零侧漏** | DNS 层显式 `{"query_type": ["AAAA"], "action": "reject"}` + 路由层 `{"ip_version": 6, "action": "reject"}` + `strategy: ipv4_only` |
| **WebRTC / STUN 防泄露** | 显式将 UDP `3478 / 5349 / 19302 / 19305-19309` 锁定至 `PROXY` |
| **多节点 AI 固定出口（可选）** | 配置备用 VPS 后，`AI` 仍默认锁定主节点同 IP 双协议容灾（`Auto-Failover`），`PROXY` 自动获得跨节点容灾（`Multi-Node-Failover`） |
| **本地诊断看板联动** | 桌面配置默认在 `127.0.0.1:9090` 暴露 `clash_api`，可直接用 `python3 scripts/edgeguard-dash.py` 实时查看通道与零泄露状态 |

---

## 关于 `FALLBACK_TRANSPORT=xhttp` 的重要兼容说明

- **官方 `sing-box`（实测截至 `v1.14.6`）原生支持 `Hysteria 2`（含端口跳跃 + Brutal）与 `VLESS + WebSocket (ws)`，暂未原生支持 Xray 的 `xhttp` 传输协议。**
- 因此：
  - 若你的客户端生态同时包含 **Mihomo 与 Sing-box**，推荐在 `.env` 中保持默认 **`FALLBACK_TRANSPORT=ws`**，即可在 Sing-box 上获得完整的 **Hysteria 2 + VLESS-WS TCP 443 双协议自动兜底**。
  - 若 `.env` 选择了 `FALLBACK_TRANSPORT=xhttp`，`render-configs.py` 会自动跳过 Sing-box 尚不支持的 `xhttp` 出站、仅输出 `Hysteria 2` 有效节点并打印清晰提示，确保 `sing-box check` 始终 100% 零报错通过。

---

## 快速导入

1. 生成配置：
   ```bash
   python3 scripts/render-configs.py --save-secrets
   ```
2. **移动端（Android SFA / iOS SFI）离线局域网扫码导入**：
   ```bash
   python3 scripts/lan-qr-share.py --profile singbox-mobile
   ```
3. **Linux / macOS / Windows CLI 校验与运行**：
   ```bash
   sing-box check -c dist/client/sing-box/desktop-tun.json
   sudo sing-box run -c dist/client/sing-box/desktop-tun.json
   ```
