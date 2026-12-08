# 运行实测记录

这份记录存放维护者 VPS 上的脱敏采样。弱网演练和长时间连续运行结果另见[历史实测基准](BENCHMARKS.md)。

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
curl --noproxy '' --proxy http://127.0.0.1:18089 --max-time 8 \
  --silent --show-error --output /dev/null \
  --write-out 'connect=%{http_connect} http=%{http_code} tls=%{ssl_verify_result}\n' \
  https://proxy.example.com/
~~~

在第一条通道采样结束后，关闭临时实例，再用另一条通道重复。检查 curl 退出码以及输出中的 `connect=200 http=200 tls=0`。实验配置含真实凭据，留在本机并在采样后清理。

后续记录新样本时，建议同时给出时间、节点与客户端版本、实际传输、样本数和命令口径。部署版本只有能核实来源时才应填写 Git 提交。公开记录只保留允许披露的结果，不保留真实域名、地址、认证信息或原始访问日志。
