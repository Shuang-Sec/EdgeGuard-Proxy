# 多节点 / 多地区 AI 固定出口矩阵指南（Multi-Node Matrix）

EdgeGuard-Proxy 默认采用**单台 VPS 极简双协议架构**（`BACKUP_VPS_IP` 留空时不增加任何多余节点与策略组）。当你拥有第二台备用 VPS（例如主节点美西专攻 Claude/OpenAI，备节点日本/新加坡用于日常低延迟浏览与极端故障容灾）时，只需在 `.env` 中补填备用节点参数即可自动开启**多节点智能矩阵**。

---

## 一、核心设计哲学：为什么 `AI` 绝不做跨地区自动负载均衡？

普通机场或多节点配置常将所有流量放入 `url-test` 自动测速切换，这对重度 AI 用户极具风险：
- 当你在 Claude / ChatGPT / Cursor / Stripe 对话或支付过程中，因跨洋延迟波动从美国节点突然自动跳到日本或新加坡节点，风控系统（Sift / Fingerprint / Cloudflare / Stripe）会立即判定为**异常异地会话劫持或共享账号**。

因此，EdgeGuard-Proxy 的多节点矩阵执行**严格分层策略**：

| 策略组 | 默认路由路径 | 容灾行为 | 设计目的 |
| :--- | :--- | :--- | :--- |
| **`AI`** | **`Auto-Failover`**（仅限主 VPS 的 `Primary-Hysteria2` → `Fallback-VLESS-TCP443`） | 主 VPS 晚高峰 UDP 黑洞时，12s 内切到**同一台主 VPS 的 TCP 443**，**外部出口 IPv4 零变化**；仅保留 `Backup-Auto-Failover` 供用户在主 VPS 整机宕机时**手动切换**，**永不自动跨区跳 IP，永不含 `DIRECT`** | 绝对消除 AI 账号跨国 IP 漂移风控 |
| **`PROXY`** | **`Multi-Node-Failover`**（`Primary-Hy2` → `Primary-TCP443` → `Backup-Hy2` → `Backup-TCP443`） | 4 路径全自动跨节点容灾，同时提供 **`Multi-Node-Auto`**（主备 Hy2 `url-test` 选最低延迟） | 日常海外检索、GitHub、文档与流媒体享受最高可用性与低延迟 |

---

## 二、快速启用多节点

### 1. 在本地 `.env` 中补充备用节点字段
```ini
# 主节点（AI 固定纯净出口，例如美西）
VPS_IP=203.0.113.10
PROXY_DOMAIN=proxy.example.com

# 可选备用节点（例如日本/新加坡）
BACKUP_VPS_IP=198.51.100.20
BACKUP_PROXY_DOMAIN=backup.example.com
BACKUP_HY2_PORT=24443
BACKUP_HY2_HOP_START=24444
BACKUP_HY2_HOP_END=25443
BACKUP_HY2_HOP_INTERVAL=30
BACKUP_XRAY_LOCAL_PORT=28443
BACKUP_FALLBACK_TRANSPORT=ws
BACKUP_XHTTP_MODE=stream-one
# 留空即可自动生成与主节点完全隔离的高熵独立凭据
BACKUP_HY2_PASSWORD=
BACKUP_XRAY_UUID=
BACKUP_WS_PATH=
```

### 2. 一键渲染主/备双端与全平台客户端
```bash
python3 scripts/render-configs.py --save-secrets
```
渲染器会自动完成：
1. 生成主节点服务端配置 `dist/server/` 与备用节点服务端配置 `dist/server-backup/`（各自独立的密码、UUID、隐藏路径与 TLS 域名，零凭据复用）。
2. 自动将主、备双节点的域名与 IPv4 全部注入客户端 `DIRECT` 顶层规则、静态 `hosts`、`fake-ip-filter`、`nameserver-policy` 与 `tun.route-exclude-address`，确保主备任一节点永不发生 DNS 死锁。
3. 同步更新 **Windows / macOS / Linux / Android / iOS（Mihomo）** 与 **Sing-box（桌面/移动）** 全部客户端配置。

### 3. 多节点并行只读巡检
使用 `scripts/multi-node-check.py` 一键并行聚合检查全部节点健康度（绝不输出 IP/域名/密钥）：
```bash
# 通过 SSH 别名并行只读巡检多台 VPS
python3 scripts/multi-node-check.py --ssh-nodes primary=vps-us,backup=vps-jp

# 输出脱敏 JSON 报告
python3 scripts/multi-node-check.py --ssh-nodes primary=vps-us,backup=vps-jp --json
```
也可配合 `deploy/ansible/playbook.yml` 一键批量部署与巡检主备多台 VPS（详见 [deploy/ansible/README.md](../deploy/ansible/README.md)）。
