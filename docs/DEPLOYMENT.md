# 从零部署指南（Deployment Guide）

本指南面向具备独立公网 IPv4 的 **Ubuntu 22.04/24.04 或 Debian 12** 个人 VPS（`amd64` / `arm64`），涵盖桌面和移动端导入。所列平台是部署目标，现场已验证的组合见[运行记录](RUNTIME_EVIDENCE.md)。

**目前示例命令供隔离验证。** 截至 2026-12-09，本轮锁定的上游发行物仍命中高危依赖公告；安排生产维护窗口前先看[候选版发布状态](RELEASE_STATUS.md)。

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
在与本页同一提交的完整代码目录中运行向导。向导根据填写的上下行带宽给出初始限速建议，协助选择 `ws` / `xhttp`，生成凭据并把结果写到 `dist/`。实际可用带宽仍要在自己的线路上测量。

```bash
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

## 三、服务端安装、预检与共享 Caddy

本节适用于生成 `release-info.txt`（`schema=2`）、`release-lock.tsv` 和 `bundle-files.sha256` 的版本。已发布的 `v3.0.0` 请以[该标签的部署文档](https://github.com/Shuang-Sec/EdgeGuard-Proxy/blob/v3.0.0/docs/DEPLOYMENT.md)为准。先保留原 `.env` 和旧输出，用新检出重新生成整个包；安装器和生成包必须来自同一检出。旧版或手工编辑过的非空输出目录会被拒绝覆盖，可用 `python3 scripts/render-configs.py --save-secrets --output-dir dist-next`，再把下方的 `dist/server` 改成 `dist-next/server`。

在本机把 `edgeguard-vps` 换成自己的 SSH 别名或登录目标，复制生成包和脚本：

```bash
ssh edgeguard-vps 'install -d -m 0700 ~/edgeguard-deploy'
scp -r dist/server scripts/install-server.sh scripts/healthcheck-server.sh edgeguard-vps:~/edgeguard-deploy/
ssh edgeguard-vps
cd ~/edgeguard-deploy
```

在 VPS 上先试跑，再选择正式部署方式：

```bash
# 1. 核对生成包、目标架构、版本锁、Caddyfile 和服务计划
sudo bash install-server.sh --dist-dir ./server --dry-run

# 2. 独占 Caddy 的默认部署
sudo bash install-server.sh --dist-dir ./server

# 或附带轻量监控告警定时器（支持 Webhook / Telegram / 飞书，详见 docs/MONITORING.md）
sudo bash install-server.sh --dist-dir ./server --with-monitoring
```

预检不下载、不修改系统。它校验包的清单和实际文件，再打印目标架构、版本和 Caddyfile 计划；混用两次渲染的文件会使安装停止。新建、与候选完全相同、项目已登记且未被手工改动的 Caddyfile 分别标为 `create`、`reuse`、`replace-managed`；其他现有配置默认停止。缺装时下载[裸机锁文件](../deploy/bare-metal.lock.tsv)中的官方产物，按 SHA-256 校验。也可用 `--asset-dir /path/to/releases` 指定按预检所示文件名准备的本地产物，校验相同。已在安装器标准路径发现的组件默认保留；`--upgrade-binaries` 只按锁重装 Hysteria 2 和 Xray。Caddy 已安装时保留，系统依赖由发行版的 apt 管理。已有非标准服务或二进制路径时，先盘点生效路径与单位文件，再决定迁移。

### 已有 Caddy 站点

在维护窗口备份生效的 Caddy 配置，把生成的 `server/caddy/edgeguard-site-snippet.caddy` 合并到现有站点配置。用 Caddy 检查并按原运维方式加载，确认原站点仍可访问。共享预检检查服务是否活动、磁盘配置能否适配，以及域名、匹配条件和反代上游是否包含所需路由。正式安装保留 Caddyfile、运行实例和既有 Caddy 日志权限。仍须发起真实客户端请求来验证已加载的路由：

正式安装前，确认该域名的证书已签发，且 Caddy 将 `<域名>.crt` 与 `<域名>.key` 保存在标准目录 `/var/lib/caddy/.local/share/caddy/certificates/` 下。Hysteria 2 的同步脚本只从该目录读取；共享预检通过不表示证书已就绪。自备证书或自定义存储不能直接使用这一安装路径。找不到证书时，正式安装会在同步等待结束后尝试回退。

```bash
sudo bash install-server.sh --dist-dir ./server --use-existing-caddy --dry-run
sudo bash install-server.sh --dist-dir ./server --use-existing-caddy
```

安装完成后立即核验：
```bash
sudo bash healthcheck-server.sh
sudo cat /var/lib/edgeguard-proxy/release-info.txt
```

版本记录中的 `source_dirty=true` 表示生成时检出包含未提交改动；`source_commit=unavailable` 表示生成端无法确定 Git 提交（例如使用不含 Git 历史的 ZIP）。记录可追溯到配置生成过程，组件实际版本以服务使用的二进制为准。包清单用于发现缺失或混传；请从可信检出取得安装器与整个包。

### 升级与回退

1. 保留原 `.env`、生效配置与可工作的客户端配置。在维护窗口用候选代码渲染到单独目录，先跑预检，并记录原站点与两条通道的测试结果。
2. 正式安装先在暂存区检查 Caddy 和 Xray 候选配置，再把受管文件、受管内核参数及相关服务状态写入 root 私有的 `/var/lib/edgeguard-proxy/backups/<ID>/`。检查失败若发生在已有快照之后，安装器会尝试自动恢复并打印结果；遇到 `Automatic recovery incomplete` 请先查看本机快照和日志，避免重复覆盖。
3. 人工回退可复制安装器最后打印的命令；它与安装共用同一把锁，锁已被占用时立即退出。即使上传目录已清理，恢复助手也在快照里。下面的 ID 由操作者输入，取自本次安装输出的 `Snapshot:`：

   ```bash
   read -r -p 'Snapshot ID: ' snapshot_id
   sudo flock -n /run/lock/edgeguard-proxy.install \
       python3 "/var/lib/edgeguard-proxy/backups/$snapshot_id/restore.py" restore "$snapshot_id"
   ```

4. 回退后核对原站点、服务状态、两条固定通道的真实 HTTPS 响应。共享模式的快照不接管 Caddy；在独占模式下，若需保留之后手工修改的 Caddyfile 和 Caddy 服务状态，恢复命令可加 `--keep-caddyfile`。

快照是项目受管状态的备份，包含可能带有凭据的文件，保存在主机上。它不回退 apt 安装的系统包、临时新增的服务账号、Caddy 自身的证书存储或应用日志，也不是 VPS 整机镜像。`uninstall-server.sh` 用于卸载，不用于回退。恢复需要维护窗口，可能影响已建立的连接。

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

### 晚高峰按时延切换

默认 `MIHOMO_FAILOVER_MODE=fallback` 按通道顺序选择首个可用节点。UDP 能通过健康检查、但完整 HTTPS 请求明显慢于 TCP 时，可试用 `latency`。在已有的私有 `.env` 中设定后重新渲染；先留存当前客户端配置备份。

~~~bash
python3 scripts/render-configs.py --save-secrets --output-dir .tmp-latency
~~~

导入 `.tmp-latency/client/` 中对应平台的客户端文件。生效配置应显示 `Auto-Failover` 为 `url-test`，`interval: 15`、`timeout: 5000`、`tolerance: 150`，且 `unified-delay: false`，以保留不同通道的握手耗时。Clash Verge 的全局覆写可能盖过订阅值，若已开启统一延迟，按生成的 `config.yaml.example` 关闭并核对实际生效值。

同一组的两条通道仍连接同一台 VPS，跨 VPS 的有序回退和 sing-box 配置维持现有策略。健康检查反映指定请求的时延，不能直接度量带宽、丢包或推断已有连接可无损切换。回退时导入留存的客户端配置，或把 `MIHOMO_FAILOVER_MODE` 改回 `fallback` 后重新渲染与导入。两种操作都无需重启 VPS 服务。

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

# 2. （可选）在客户端验证 UDP 中断、TCP 接管及回切
python3 scripts/rehearse-failover.py \
  --profile dist/client/windows-clash-verge/profile.yaml \
  --url https://probe.example.com/health --json
```

用自己的 HTTPS 小响应作为探测目标。见[回退演练与读数说明](FAILOVER_REHEARSAL.md)；演练在临时核心上进行。
