# 轻量级服务端监控与告警扩展（Monitoring & Alerts）

EdgeGuard-Proxy 坚持个人单机极简哲学，不引入 Prometheus / Grafana 等重型组件。本扩展直接复用只读巡检脚本 `scripts/healthcheck-server.sh --json`，配合零第三方依赖的 `scripts/alert-monitor.py` 与 `systemd` 定时器（默认每 15 分钟检查一次），在后台以近乎零内存占用的方式守护你的节点。

---

## 一、默认告警触发条件

| 检查维度 | 默认阈值（可在 `alert.env` 调整） | 级别 | 说明 |
| :--- | :--- | :--- | :--- |
| **核心服务异常** | `caddy` / `hysteria2` / `xray-fallback` / `hysteria2-firewall` / `sync-caddy-hysteria2-cert.timer` 任一非 `active` | `CRITICAL` | 立即触发告警 |
| **TLS 证书即将到期** | `< 15` 天（`ALERT_CERT_DAYS_THRESHOLD=15`）触发 `WARNING`；`< 7` 天升级为 `CRITICAL` | `WARNING` / `CRITICAL` | 提前半个月发现 ACME 续期或证书同步异常 |
| **Xray 兜底错误日志** | `>= 5` 条/24h（`ALERT_XRAY_ERRORS_THRESHOLD=5`） | `WARNING` | 提示兜底通道可能存在配置或连接异常 |
| **HTTPS 伪装站根路径探针失败** | `GET /` 非 `HTTP 200` | `CRITICAL` | 提示 Caddy 或 TLS 出现异常 |

Caddy 的 WebSocket `101` 表示入口完成协议升级。服务端看不到客户端选择 TCP 的原因；请求存活时间、传输字节数和连续的 `101` 都不能用于统计 UDP → TCP 策略切换。要判断客户端选路，使用[隔离回退演练](FAILOVER_REHEARSAL.md)核对实际连接记录；要比较速度和失败方向，使用[三路对照](LINE_DIAGNOSTICS.md)。

从旧巡检升级时，请同时更新巡检和告警脚本。旧 `ALERT_FALLBACK_24H_THRESHOLD` 配置项已停用，可从现有配置删除。为兼容字段名称，服务端及告警负载仍输出 `real_fallback_sessions_in_window`，值为 `null`；多节点摘要的 `fallbacks_24h` 同样为 `null`。新版告警器可读取旧版包含整数的报告，但不使用该值发送告警；服务、证书、首页和 Xray 错误判断仍照常执行。

---

## 二、隐私脱敏与防告警风暴设计

1. **全量出站载荷脱敏**：通知消息**绝不包含**你的 VPS 公网 IP、真实域名、隐藏 WS/XHTTP 路径、UUID、密码或原始访问日志，仅发送你自定义的匿名 `NODE_LABEL`（如 `edgeguard-node-1`）与抽象统计指标；即便误在标签中写入了 IP/UUID/长十六进制串，也会被自动脱敏为 `[redacted-ip]` / `[redacted-uuid]` / `[redacted-secret]`。
2. **指纹去重与冷却期**：通过 `/var/lib/edgeguard-monitor/state.json` 记录告警指纹与上次推送时间：
   - 首次故障立即推送；
   - 同一告警在冷却期内（默认 `ALERT_COOLDOWN_MINUTES=360` = 6 小时）静默抑制，杜绝每 15 分钟刷屏；
   - 一旦新增其他故障或级别升级（指纹变化），立即突破冷却推送；
   - 收到完整巡检报告、且全部指标恢复健康后，发送一次 `[EdgeGuard-Proxy RECOVERED]`（可通过 `ALERT_NOTIFY_RECOVERY=false` 关闭）。

   如采集超时、命令失败、JSON 不完整或命令退出码与报告矛盾，告警器以退出码 **2** 记录 `status=report_unavailable`，不发恢复通知，并保留上次告警状态。可在本机运行 `journalctl -u edgeguard-monitor.service -n 20 --no-pager` 查看。自定义采集器应保留内置巡检的五个服务状态、布尔 `healthy`、证书天数、Xray 错误计数、UDP 接收缓冲错误计数和首页 HTTP 读数；未配置首页时该读数为 `skipped`。内置巡检以 0 表示健康，1 表示已取得异常报告。
3. **强制 HTTPS 传输**：默认拒绝明文 `http://` Webhook 地址，防止令牌明文泄露。

---

## 三、安装与配置步骤

### 1. 部署服务端时启用可选监控组件
```bash
sudo bash scripts/install-server.sh --dist-dir ./dist/server --with-monitoring
```
安装器会部署：
- `/usr/local/sbin/edgeguard-healthcheck.sh`
- `/usr/local/sbin/edgeguard-alert-monitor.py`
- `/etc/edgeguard-monitor/alert.env`（权限严格 `0600`，重复执行安装脚本时若已存在则自动保留不覆盖）
- `/etc/systemd/system/edgeguard-monitor.service` 与 `edgeguard-monitor.timer`

### 2. 编辑 `/etc/edgeguard-monitor/alert.env` 配置通知渠道
可同时开启一个或多个渠道（留空的渠道自动跳过）：

#### 渠道 A：Telegram Bot
```ini
NODE_LABEL=edgeguard-node-1
ALERT_TELEGRAM_BOT_TOKEN=<YOUR_BOT_TOKEN>
ALERT_TELEGRAM_CHAT_ID=<YOUR_CHAT_ID>
```

#### 渠道 B：飞书 / Lark 自定义机器人（支持官方签名校验）
```ini
NODE_LABEL=edgeguard-node-1
ALERT_FEISHU_WEBHOOK_URL=https://open.feishu.cn/open-apis/bot/v2/hook/<YOUR_HOOK_ID>
# 若在飞书机器人安全设置中开启了“签名校验”，填入对应密钥（自动计算 HMAC-SHA256）：
ALERT_FEISHU_SECRET=<OPTIONAL_SIGN_SECRET>
```

#### 渠道 C：通用 HTTPS JSON Webhook（如自建推送、ntfy、Bark 中转、Discord/Slack 网关）
```ini
NODE_LABEL=edgeguard-node-1
ALERT_WEBHOOK_URL=https://hooks.example.com/edgeguard
ALERT_WEBHOOK_BEARER_TOKEN=<OPTIONAL_BEARER_TOKEN>
```

### 3. 一键渠道连通性自检与本地试跑演练
配置完 `/etc/edgeguard-monitor/alert.env` 后，可直接发送一条**不触碰 `state.json` 冷却状态**的脱敏测试通知，验证 Webhook / Telegram / 飞书签名连通性：
```bash
# 先预览脱敏载荷（不实际发网）
sudo python3 /usr/local/sbin/edgeguard-alert-monitor.py --test-alert --dry-run

# 正式向已配置渠道发送 [EdgeGuard-Proxy TEST] 自检通知（不影响真实故障冷却状态）
sudo python3 /usr/local/sbin/edgeguard-alert-monitor.py --test-alert
```

如需模拟具体阈值（例如证书 11 天到期、Xray 记录 5 条错误），可用 `--input-json ... --dry-run` 试跑；定时器单元已默认启用 `ProtectSystem=strict`、`PrivateDevices=true`、`ProtectHome=true`、`PrivateTmp=true`、`NoNewPrivileges=true` 等 `systemd` 隔离选项。

查看定时器运行记录：
```bash
systemctl list-timers edgeguard-monitor.timer
journalctl -u edgeguard-monitor.service -n 20 --no-pager
```
