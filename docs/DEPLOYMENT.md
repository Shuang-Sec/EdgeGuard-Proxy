# 从零部署指南（Deployment Guide）

本指南适用于任意具备独立公网 IPv4 的 **Ubuntu 22.04/24.04 或 Debian 12**（支持 `amd64` 与 `arm64`）个人 VPS。

---

## 一、前置准备

1. **域名 DNS 解析**：在域名托管商处为你的二级域名（例如 `proxy.example.com`）添加一条 `A` 记录指向 VPS 公网 IPv4（无需开启 CDN 代理/小黄云）。
2. **云厂商防火墙 / 安全组放行**：
   - 入站 `TCP 80`（Caddy ACME HTTP-01 自动签发与续期证书）
   - 入站 `TCP 443`（Caddy HTTPS 伪装站 + VLESS-WS 兜底通道）
   - 入站 `UDP 24443`（Hysteria 2 主端口）
   - 入站 `UDP 24444–25443`（Hysteria 2 端口跳跃区间，可按 `.env` 自定义）

---

## 二、本地渲染专属配置（私钥永不入库）

```bash
git clone https://github.com/Shuang-Sec/EdgeGuard-Proxy.git
cd EdgeGuard-Proxy
cp .env.example .env
```

编辑 `.env`（已被 `.gitignore` 忽略），填入你的真实参数：
- `VPS_IP`：你的 VPS 公网 IPv4
- `PROXY_DOMAIN`：指向该 IP 的域名
- `EXTRA_DIRECT_DOMAINS`（可选）：托管在同一台 VPS 上的其他业务域名（逗号分隔），会自动加入客户端静态 `hosts` 与直连规则，避免访问同机服务绕圈
- `HY2_PASSWORD` / `XRAY_UUID` / `WS_PATH`：**保持留空即可**，渲染脚本会自动生成高熵随机密钥

运行渲染器：
```bash
# 通用个人版
python3 scripts/render-configs.py

# 如果日常在 Windows 上玩国内大型游戏（三角洲行动/英雄联盟/WeGame/ACE/UU 远程）
python3 scripts/render-configs.py --with-cn-games
```

渲染完成后，所有可直接部署的文件均位于 `dist/`：
- `dist/server/`：服务端完整配置与脚本
- `dist/client/windows-clash-verge/`：Windows Clash Verge Rev 配置
- `dist/client/ios-clash-mi/`：iPadOS / iOS Clash Mi 配置

---

## 三、服务端一键幂等安装

将 `dist/server` 拷贝到 VPS（或直接在 VPS 渲染后执行）：

```bash
scp -r dist/server <user>@<YOUR_VPS_IP>:~/edgeguard-server
ssh <user>@<YOUR_VPS_IP>
```

在 VPS 上先试跑检查，再正式安装：
```bash
# 1. 试跑检查（不修改系统）
sudo bash ~/edgeguard-server/../../scripts/install-server.sh --dist-dir ~/edgeguard-server --dry-run
# 如果只上传了 dist/server 和 scripts/install-server.sh：
sudo bash install-server.sh --dist-dir ~/edgeguard-server --dry-run

# 2. 正式部署
sudo bash install-server.sh --dist-dir ~/edgeguard-server
```

安装完成后可立即在 VPS 核验：
```bash
# 1. 4 个核心服务与每日证书同步定时器均为 active
systemctl is-active caddy xray-fallback hysteria2-firewall hysteria2 sync-caddy-hysteria2-cert.timer

# 2. 普通访问伪装站返回 HTTP 200，探测隐藏 WS 路径返回 HTTP 404
curl -fsS -o /dev/null -w "root -> HTTP %{http_code}\n" https://<YOUR_DOMAIN>/
```

> **提示**：如果 VPS 上已经运行着其他 Caddy 站点，不要直接覆盖原有 `/etc/caddy/Caddyfile`，而是将 `dist/server/caddy/Caddyfile` 中的 `__PROXY_DOMAIN__` 站点块合并进你的现有 Caddyfile 后执行 `sudo caddy validate` 与 `sudo systemctl restart caddy`。

---

## 四、客户端导入与系统加固

### 1. Windows（Clash Verge Rev）
1. 导入 `dist/client/windows-clash-verge/profile.yaml` 并设为当前生效配置。
2. 在 Clash Verge 设置中开启 **TUN 模式**，并对照 `dist/client/windows-clash-verge/config.yaml.example` 确认：
   - `stack: mixed`、`strict-route: true`、`ipv6: false`
   - `route-exclude-address` 包含私有网段与 `<YOUR_VPS_IP>/32`
3. 启用自定义 DNS 覆写，将 `dist/client/windows-clash-verge/dns_config.yaml` 内容写入 Clash Verge DNS 配置。
4. 运行模式保持 **`Rule`（规则模式）**，策略组 `PROXY`、`AI`、`GLOBAL` 均保持选中 **`Auto-Failover`**。
5. （推荐）以管理员身份运行一次动态端口池扩充脚本，防止宽带闪断时触发 Windows 端口耗尽（`Tcpip 4231/4266`）：
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts/windows-expand-dynamic-ports.ps1
   ```
6. 确认浏览器（Chrome / Edge）中的“安全 DNS（DoH）”保持默认跟随系统，未手动指定国内第三方 DoH。

### 2. iPadOS / iOS（Clash Mi）
1. 将 `dist/client/ios-clash-mi/clashmi-ios.yaml` 通过隔空投送或文件导入 Clash Mi。
2. 首次启动会自动通过 `Auto-Failover` 拉取 `.mrs` 轻量规则集，日常保持 **`Rule` 规则模式 + `Auto-Failover`** 即可。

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
