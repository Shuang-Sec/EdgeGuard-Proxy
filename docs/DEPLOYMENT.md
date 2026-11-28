# 从零部署指南（Deployment Guide）

本指南适用于任意具备独立公网 IPv4 的 **Ubuntu 22.04/24.04 或 Debian 12**（支持 `amd64` 与 `arm64`）个人 VPS，涵盖全平台客户端（Windows / macOS / Linux / Android / iPadOS・iOS）部署与局域网阅后即焚扫码导入。

---

## 一、前置准备

1. **域名 DNS 解析**：在域名托管商处为你的二级域名（例如 `proxy.example.com`）添加一条 `A` 记录指向 VPS 公网 IPv4（无需开启 CDN 代理/小黄云）。
2. **云厂商防火墙 / 安全组放行**：
   - 入站 `TCP 80`（Caddy ACME HTTP-01 自动签发与续期证书）
   - 入站 `TCP 443`（Caddy HTTPS 伪装站 + VLESS-WS / XHTTP 兜底通道）
   - 入站 `UDP 24443`（Hysteria 2 主端口）
   - 入站 `UDP 24444–25443`（Hysteria 2 端口跳跃区间，可按 `.env` 自定义）

---

## 二、本地生成 `.env` 与渲染专属配置（私钥永不入库）

### 方式 A（推荐）：交互式初始化向导
非运维用户可直接运行交互式向导，向导会根据你的家庭宽带上下行与 VPS 带宽**自动计算防运营商 UDP 黑洞的安全 Brutal 上限**、引导选择 `ws` / `xhttp` 兜底传输、自动生成高熵随机凭据并直接渲染 `dist/`：

```bash
git clone https://github.com/Shuang-Sec/EdgeGuard-Proxy.git
cd EdgeGuard-Proxy
python3 scripts/init-wizard.py
```

### 方式 B：手动编辑 `.env` 并渲染
```bash
cp .env.example .env
```

编辑 `.env`（已被 `.gitignore` 忽略），填入你的真实参数：
- `VPS_IP`：你的 VPS 公网 IPv4
- `PROXY_DOMAIN`：指向该 IP 的域名
- `EXTRA_DIRECT_DOMAINS`（可选）：托管在同一台 VPS 上的其他业务域名（逗号分隔），会自动加入全端静态 `hosts` 与直连规则
- `FALLBACK_TRANSPORT`（可选，默认 `ws`）：默认 `ws`（全平台最稳）；如需启用下一代 HTTP/2 多路复用兜底，可设为 `xhttp`（`XHTTP_MODE=stream-one`，详见 [docs/TRANSPORTS.md](TRANSPORTS.md)）
- `HY2_PASSWORD` / `XRAY_UUID` / `WS_PATH`：**保持留空即可**，配合 `--save-secrets` 渲染脚本会自动生成高熵随机密钥并回写至 `.env`

运行渲染器：
```bash
# 标准个人版（自动持久化随机密钥到 .env）
python3 scripts/render-configs.py --save-secrets

# Windows 国内大型游戏（三角洲行动/英雄联盟/WeGame/ACE/UU 远程）直连扩展
python3 scripts/render-configs.py --save-secrets --with-cn-games

# 可选：启用 Xray XHTTP (HTTP/2 h2c) 兜底传输
python3 scripts/render-configs.py --save-secrets --fallback-transport xhttp
```

渲染完成后，所有可直接部署的文件均位于 `dist/`（全量被 `.gitignore` 忽略）：
- `dist/server/`：服务端完整配置、脚本与可选监控扩展
- `dist/client/windows-clash-verge/`：Windows `Clash Verge Rev`
- `dist/client/macos-clash-verge/`：macOS `Clash Verge Rev`
- `dist/client/linux-clash-verge/`：Linux 桌面 `Clash Verge Rev` / `Mihomo`
- `dist/client/android-flclash/`：Android `FlClash` / `Clash Meta for Android`（轻量 `.mrs`）
- `dist/client/ios-clash-mi/`：iPadOS / iOS `Clash Mi`（轻量 `.mrs`）

---

## 三、服务端一键幂等安装（含可选监控告警）

将 `dist/server` 与 `scripts/install-server.sh` 拷贝到 VPS（或直接在 VPS 本地渲染后执行）：

```bash
scp -r dist/server scripts/install-server.sh <user>@<YOUR_VPS_IP>:~/edgeguard-deploy/
ssh <user>@<YOUR_VPS_IP>
cd ~/edgeguard-deploy
```

先试跑检查，再正式安装：
```bash
# 1. 试跑检查（不修改系统）
sudo bash install-server.sh --dist-dir ./server --dry-run

# 2. 正式部署（标准版）
sudo bash install-server.sh --dist-dir ./server

# 或附带轻量监控告警定时器（支持 Webhook / Telegram / 飞书，详见 docs/MONITORING.md）
sudo bash install-server.sh --dist-dir ./server --with-monitoring
```

安装完成后立即核验：
```bash
# 运行只读巡检脚本（不暴露任何密钥或隐藏路径）
sudo bash /usr/local/sbin/edgeguard-healthcheck.sh 2>/dev/null || sudo bash scripts/healthcheck-server.sh
```

> **提示**：如果 VPS 上已经运行着其他 Caddy 站点，不要直接覆盖原有 `/etc/caddy/Caddyfile`，改用 `dist/server/caddy/edgeguard-site-snippet.caddy` 将 `__PROXY_DOMAIN__` 站点块合并进你的现有 Caddyfile 后执行 `sudo caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile && sudo systemctl restart caddy`。

---

## 四、全平台客户端导入与加固

### 1. Windows（Clash Verge Rev）
1. 导入 `dist/client/windows-clash-verge/profile.yaml` 并设为当前生效配置。
2. 开启 **TUN 模式**，对照 `dist/client/windows-clash-verge/config.yaml.example` 确认：`stack: mixed`、`strict-route: true`、`ipv6: false`，且 `route-exclude-address` 包含私有网段与 `<YOUR_VPS_IP>/32`。
3. 启用自定义 DNS 覆写，写入 `dist/client/windows-clash-verge/dns_config.yaml`。
4. 运行模式保持 **`Rule`（规则模式）**，策略组 `PROXY`、`AI` 均保持选中 **`Auto-Failover`**。
5. （推荐）以管理员身份运行一次动态端口池扩充脚本，预防宽带闪断时端口耗尽（`Tcpip 4231/4266`）：
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts/windows-expand-dynamic-ports.ps1
   ```
6. 浏览器（Chrome / Edge）“安全 DNS（DoH）”保持默认跟随系统，未手动指定国内第三方 DoH。

### 2. macOS（Clash Verge Rev）
1. 导入 `dist/client/macos-clash-verge/profile.yaml`（已内置 `WeChat` / `QQ` / `WeCom` / `DingTalk` / `Feishu` 无后缀进程直连与 `apple-cn` / `iCloud CN` 直连规则）。
2. 开启 **TUN 模式**，对照 `dist/client/macos-clash-verge/config.yaml.example` 配置 `stack: system`、`strict-route: true`、`ipv6: false` 与 `route-exclude-address`。
3. 应用 `dist/client/macos-clash-verge/dns_config.yaml` DNS 覆写。

### 3. Linux 桌面（Clash Verge Rev / 独立 Mihomo）
1. 导入 `dist/client/linux-clash-verge/profile.yaml`（已内置 `wechat` / `linuxqq` / `feishu` / `dingtalk` 等 Linux 进程直连规则）。
2. 按 `dist/client/linux-clash-verge/config.yaml.example` 与 `dns_config.yaml` 开启 `stack: system`、`strict-route: true`、`ipv6: false` 与防死锁 DNS。

### 4. Android（FlClash / Clash Meta for Android）与 iPadOS / iOS（Clash Mi）

**推荐：使用离线局域网阅后即焚扫码导入（无需经由任何云盘/聊天软件中转密钥）**

确保手机/iPad 与运行渲染的电脑在同一局域网 Wi-Fi 下，在电脑终端执行：
```bash
# iPadOS / iOS (Clash Mi)
python3 scripts/lan-qr-share.py --profile ios

# Android (FlClash / Clash Meta for Android)
python3 scripts/lan-qr-share.py --profile android

# 如需直接生成 clash:// 一键拉起深链二维码：
python3 scripts/lan-qr-share.py --profile ios --clash-scheme
```
- 工具仅绑定 RFC 1918 私有局域网 IP（自动绕过 Clash TUN `198.18.0.0/15` 网卡，拒绝 `0.0.0.0`），生成 192-bit 一次性随机令牌并在终端打印二维码；
- 手机扫码下载完成 **1 次后立刻自毁关闭**，若 60 秒内未扫码同样自动超时销毁；
- 首次启用配置后会自动通过 `Auto-Failover` 拉取 `.mrs` 轻量规则集，日常保持 **`Rule` 规则模式 + `Auto-Failover`** 即可。

---

## 五、全维度自动化验收

部署完成后，在客户端执行：

```bash
# 1. 全链路零泄露验收（59 域 FakeIP + 线上 AI 实时 CSP 审计 + 20 次随机子域 DNS + IPv6 + STUN）
python3 scripts/verify-client.py \
  --expected-vps-ip <YOUR_VPS_IP> \
  --proxy-domain <YOUR_DOMAIN> \
  --dns-rounds 20 \
  --check-csp

# 2. （可选）28 秒自清理 UDP 黑洞混沌测试，亲自验证自动切 TCP 443 与自动回切
python3 scripts/chaos-udp-failover.py \
  --ssh-target <user>@<YOUR_VPS_IP> \
  --expected-vps-ip <YOUR_VPS_IP>
```
