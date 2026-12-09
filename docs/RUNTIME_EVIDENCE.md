# 运行实测记录

这份记录存放维护者 VPS 上的脱敏采样。弱网演练和长时间连续运行结果另见[历史实测基准](BENCHMARKS.md)。

## 2026-12-09：现网双通道复核

10:14–10:18（北京时间），在 Windows / Mihomo v1.19.33 上，每轮分别直连、经 Hysteria 2、经 VLESS-WebSocket 请求维护者自有 HTTPS 首页。每条路径 20 次；要求首页 HTTP 200、TLS 验证通过，代理通道还要求 CONNECT 200。服务端为同一台 Ubuntu 24.04 / ARM64 VPS，运行 Caddy v2.11.9、Hysteria 2 v2.14.0、Xray v26.11.9。

| 路径 | 成功 / 尝试 | 成功请求总耗时：中位 / 最长 |
| --- | ---: | ---: |
| 直连 | 20 / 20 | 651.8 / 1663.3 ms |
| Hysteria 2 | 20 / 20 | 437.3 / 961.3 ms |
| VLESS-WebSocket | 20 / 20 | 1093.4 / 1376.2 ms |

末次复测三路各 **6/6**；10:34 复核时三个服务仍为 `active`，运行实例与初次检查一致。连续抽样窗口内，全机累计 UDP 接收缓冲错误计数增量为 0。

另从最近 72 小时本站 Caddy 访问日志摘录 30,190 条匹配记录，其中有 **29,331** 条 WebSocket 升级 `101`、**12** 条 `499`，无本站 `5xx`。`101` 表示升级完成，`499` 只表示响应结束前取消；无法由此判断隧道后续是否稳定，也无法推断 Hysteria 2 或 Xray 的完整日志情况。HTTPS 对照为早间单点样本；现场生效配置未能对应到唯一 Git 提交。

## 2026-12-09：UDP 时延隔离对照

10:30–10:31（北京时间），用同版本的隔离 Mihomo 客户端、同一台 VPS 和同一自有 HTTPS 首页，对比默认顺序后备和实验性时延选路。仅在测试客户端的回环 UDP 路径上给收、发各加 340 ms 时延，未改 VPS 或其网络。固定通道各请求 5 次，均成功。

| 固定通道 | 成功请求总耗时中位数 |
| --- | ---: |
| Hysteria 2 · UDP | 1827.0 ms |
| VLESS-WebSocket · TCP | 1099.7 ms |

此时默认顺序策略仍将 UDP 判为健康，继续用 UDP；时延策略改经 TCP 完成新请求，撤掉时延后切回 UDP。完整请求耗时与客户端核心的探测延迟口径不同。这是针对 UDP 延时的对照，未模拟丢包，也未验证已建立的长连接能否延续。时延策略是隔离实验候选，未加进本页引用的 `v3.0.0` 快速开始。

## 2026-12-09 09:08：生产 ARM64 的只读预检复核

北京时间 09:08:45，在同一台 Ubuntu 24.04 / ARM64 VPS 上，取提交 `2c4ceba` 的源码归档，在私有临时目录生成样例，仅执行安装器 `--dry-run`。两组预检都未执行正式安装：

| 输入 | 默认模式 | 共享 Caddy 模式 |
| --- | --- | --- |
| RFC 示例站点，现场无对应路由 | 拒绝接管现有 Caddyfile | 拒绝不匹配的路由，退出码 1 |
| 使用现场已存在的域名、WS 路径和回环端口；认证信息仍用示例值 | 拒绝接管现有 Caddyfile | 在磁盘上的 Caddy 配置中匹配到预期路由，退出码 0 |

前后 Caddyfile 摘要一致，三个服务均为 active，systemd 运行实例标识一致。匹配的是磁盘上的路由，不是新版本已在生产转发的证明。真实域名、路径和服务实例标识未写入公开记录。下面的 HTTPS 测试来自前一晚的部署。

## 2026-12-08 23:07–23:38：每分钟固定通道采样

北京时间（UTC+08:00），Windows / Mihomo `v1.19.33`，服务端为同一台 Ubuntu 24.04 / ARM64 VPS。客户端开两个隔离实例，各自固定一条通道，每分钟对同一自有 HTTPS 首页各发一个 GET。含第 0 分钟与第 30 分钟两个端点，共 31 轮。成功须同时满足 curl 退出码 0、代理 CONNECT 200、首页 HTTP 200、TLS 验证通过。

| 固定通道 | 成功 / 尝试 | 成功请求总耗时：最低 / 中位 / 最高 |
| --- | ---: | --- |
| Hysteria 2 · UDP | **31 / 31** | 438.7 / 688.2 / 1505.3 ms |
| VLESS-WebSocket · TCP | **31 / 31** | 1071.4 / 2408.6 / 6826.8 ms |

[逐分钟数据（CSV）](evidence/2026-12-08-minute-samples.csv)只保留时间、每条通道的状态码和请求耗时。第 0、15、30 分钟读取了三个服务的 systemd 状态：三次均为 active，运行实例标识前后一致。Caddy 的内存读数为 43.1 / 55.7 / 43.6 MiB，Hysteria 2 为 27.9 / 22.7 / 26.2 MiB，Xray 为 10.7 / 16.2 / 14.4 MiB。这些是三个时间点的读数，不是峰值。单点、低频请求不能证明两次采样之间持续可用；本窗口不与下面的 20 次连续抽样合并。

## 2026-12-08 23:07–23:10：五轮客户端切换与恢复

另一个隔离 Mihomo 实例使用顺序后备策略。切断、恢复的都是该实例的本地 UDP 测试链路；未改 VPS 防火墙或日常客户端。健康检查间隔 15 秒，超时 3 秒；请求结束后约 1 秒再次尝试。每次以**首次成功的 HTTPS 响应和该请求的 Mihomo 路由记录**同时确认所走通道。以下时间包含探测、建连和取回响应的时间。

| 轮次 | 停用 UDP → 首次 TCP 成功 | 恢复 UDP → 首次 UDP 成功 |
| ---: | ---: | ---: |
| 1 | 25.38 s | 4.75 s |
| 2 | 32.05 s | 13.53 s |
| 3 | 32.61 s | 14.39 s |
| 4 | 15.89 s | 14.16 s |
| 5 | 16.00 s | 13.84 s |
| **中位数** | **25.38 s** | **13.84 s** |

五轮均成功切换并回切。测试的是新建请求；没有检验已建立的长连接能否保持，也没有独立接收端核对出口 IP。这个测试与上面的固定通道观察同时进行，不能把两个窗口当作独立的性能基准。现场部署使用 Caddy `v2.11.9`、Hysteria 2 `v2.14.0`、Xray `26.11.9`；没有现场部署清单可确认唯一 Git 提交。这些数据不能作为新安装器已在生产部署的证据。

## 2026-12-08 22:55–22:57：固定通道 HTTPS 重复抽样

同一 ARM64 / Ubuntu 24.04 VPS，Caddy `v2.11.9`、Hysteria 2 `v2.14.0`、Xray `26.11.9`；客户端为 Windows / Mihomo `v1.19.33`。每轮使用独立的 Mihomo 实例和单一通道，通过回环代理请求维护者自有 HTTPS 首页。请求串行，每次完成后间隔 1.5 秒；连接超时 6 秒、总超时 10 秒。未改动服务器或日常客户端的配置。

| 时间（北京时间） | 固定通道 | 成功 / 尝试 | 成功请求总耗时：最低 / 中位 / 最高 |
| --- | --- | ---: | --- |
| 22:55:32–22:56:14 | Hysteria 2（UDP） | **20 / 20** | 420.9 / 662.4 / 1329.6 ms |
| 22:56:15–22:57:30 | VLESS-WebSocket（TCP 443） | **19 / 20** | 1074.7 / 2020.8 / 4006.7 ms |

成功条件为 curl 退出码 0、代理 CONNECT 200、首页 HTTP 200 且 TLS 校验结果为 0。TCP 样本中另有 **1 次总超时**：代理 CONNECT 返回 200，但没有收到首页 HTTP 响应（curl 退出码 28）。表中总耗时为成功请求的 curl `time_total`，包含建连和取首页的时间。这是单起点、单目标、依次采样的记录，未复测自动切换、出口一致性或长期可用性。现场生效配置仍未能追溯到唯一 Git 提交。

## 2026-12-08 22:51：候选安装器 ARM64 预检

把当时的 RFC 示例包复制到同一 VPS 的临时目录后，仅执行 `--dry-run`。默认模式识别并拒绝接管未受管理的 Caddyfile；带 `--use-existing-caddy` 的预检通过，选择保留该文件。前后比对发现 Caddyfile 摘要一致，Caddy、Hysteria 2、Xray 的服务状态和 systemd 运行实例标识均保持一致。这是**当时工作版本的 ARM64 预检**；后续增加的包清单、共享路由匹配和自动回退不包含在此证据内。没有执行生产安装、服务重启或生产回退。

## 2026-12-08：单台 VPS 巡检与双通道抽样

- **时间与环境：** 北京时间（UTC+08:00）21:33–21:42；服务器为 Ubuntu 24.04 LTS / ARM64，节点状态通过 SSH 只读采集；链路抽样使用 Windows 上隔离运行的 Mihomo `v1.19.33`。
- **版本归属：** Caddy `v2.11.9`、Hysteria 2 `v2.14.0`、Xray `26.11.9`；现场 TCP 后备使用 WebSocket。文档以仓库 [`v3.0.0`](https://github.com/Shuang-Sec/EdgeGuard-Proxy/releases/tag/v3.0.0) 为基线；没有核实服务器运行配置对应的 Git 提交。

| 验证项 | 实测结果 | 证据口径 |
| --- | --- | --- |
| 核心服务 | Caddy、Hysteria 2、Xray fallback 均为 `active / running` | `systemctl show` 的 `ActiveState` 和 `SubState` |
| 配套单元 | Hysteria 2 防火墙单元 `active / exited`，证书同步定时器 `active / waiting` | 前者是一次性单元，后者在等待下一次执行；可选告警单元未安装 |
| 本机 HTTPS 入口 | **TLS 验证通过，`GET /` 返回 HTTP 200** | 21:35:21 发起 1 次；连接 VPS 回环的 TCP 443，使用实际服务域名校验证书 |
| 服务内存 | Caddy **39.7 MiB**、Hysteria 2 **23.9 MiB**、Xray **10.8 MiB** | `systemd` 的 `MemoryCurrent`，按 1 MiB = 1,048,576 字节换算；单次读数，不是进程 RSS、峰值或整机内存 |

随后从 Windows 对同一自有 HTTPS 首页各发一次普通 GET。每次启动独立的 Mihomo 实例，配置只包含待测通道，未设置 `skip-cert-verify`，规则固定指向该节点；请求显式通过该实例的回环 HTTP 代理。测试实例不启用 TUN、DNS 服务或控制 API，没有切换日常客户端的配置。

| 采集时间（UTC+08:00） | 固定通道 | HTTP CONNECT | 首页 HTTP | curl TLS 校验 | 样本 |
| --- | --- | --- | --- | --- | --- |
| 21:42:09 | Hysteria 2（UDP） | 200 | **200** | `ssl_verify_result=0` | 1/1，退出码 0 |
| 21:42:12 | VLESS-WebSocket（TCP 443） | 200 | **200** | `ssl_verify_result=0` | 1/1，退出码 0 |

VPS 上的回环请求只验证 HTTPS 入口；Windows 的两次请求验证了当时两条代理链路均能转发 HTTPS。采样期间未重启服务器服务、更新服务器配置或注入故障。本次没有触发自动切换，没有测出口一致性、吞吐、持续可用性或 DNS / IPv6 / WebRTC 行为。

## 如何复核

以下命令在自己的 VPS 上执行。第一组读取状态、证书定时器与采样内存，不会读取代理凭据：

~~~bash
date -u '+%Y-%m-%dT%H:%M:%SZ'
uname -m
systemctl show caddy.service hysteria2.service xray-fallback.service \
  --property=Id,ActiveState,SubState,MemoryCurrent --no-pager
systemctl show hysteria2-firewall.service sync-caddy-hysteria2-cert.timer \
  --property=Id,ActiveState,SubState --no-pager
~~~

第二组只检查普通 HTTPS 首页。使用自己的真实域名；`--connect-to` 只改连接地址，TLS 仍校验命令中给出的域名。分享结果前，只摘录状态码，不复制域名或访问日志。

~~~bash
read -r -p '服务域名: ' edgeguard_domain
curl --noproxy '*' --connect-to "${edgeguard_domain}:443:127.0.0.1:443" \
  --max-time 4 --silent --show-error --output /dev/null \
  --write-out 'http_code=%{http_code}\n' "https://${edgeguard_domain}/"
~~~

要复测代理链路，在客户端复制自己已配置的节点到临时 Mihomo 配置。每次只留一个节点，使用 `MATCH,节点名`，监听未占用的回环混合代理端口。使用独立数据目录启动，不启用 TUN、DNS 服务或控制 API。将端口与域名换成自己的值；命令可在 Bash 或 Windows Git Bash 中执行。

~~~bash
curl --noproxy '' --proxy http://127.0.0.1:18089 --connect-timeout 6 --max-time 10 \
  --silent --show-error --output /dev/null \
  --write-out 'connect=%{http_connect} http=%{http_code} tls=%{ssl_verify_result} seconds=%{time_total}\n' \
  https://proxy.example.com/
~~~

重复抽样时，每次 curl 完成后间隔 1.5 秒。第一条通道结束后关闭临时实例，再用另一条通道重复。检查 curl 退出码以及输出中的 `connect=200 http=200 tls=0`，失败样本也计入尝试数。实验配置含真实凭据，留在本机并在采样后清理。

后续记录新样本时，建议同时给出时间、节点与客户端版本、实际传输、样本数和命令口径。部署版本只有能核实来源时才应填写 Git 提交。公开记录只保留允许披露的结果，不保留真实域名、地址、认证信息或原始访问日志。
