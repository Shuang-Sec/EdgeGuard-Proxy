# 晚高峰缓慢或断线：同一目标的三路对照

当 UDP 仍然显示健康，却比 TCP 更慢，或者只有某个设备间歇断线时，在**发生问题的那台设备、同一网络和同一时段**执行采样。这个工具比较三种新建 HTTPS 请求：不经显式 HTTP 代理、固定 Hysteria 2 / UDP、固定 VLESS / TCP。采样不会切换你的日常策略，不需要在 VPS 上安装新版本。

## 开始前

- 使用本分支的脚本，准备 Python 3、PyYAML（在 Python 环境运行 `python3 -m pip install PyYAML`）、curl，以及已经安装的 Mihomo 核心。若 `mihomo` 不在 PATH，用 `--mihomo` 指定核心的可执行文件。
- 用现有生成配置的 Mihomo YAML，例如 `dist/client/windows-clash-verge/profile.yaml`；公开 `v3.0.0` 的桌面和移动端 YAML 无需重新生成或导入。移动端配置会保留主 UDP 节点的端口跳跃；用另一台机器读取这份 YAML 时，测到的是执行脚本的机器和网络。VLESS 后备可为 WebSocket 或 XHTTP。指定 `--node backup` 时，两条通道均固定在同一备用 VPS；移动端同机的固定端口条目不算备用 VPS。
- 选择自己管理、三条路径都可访问的 HTTPS 小响应（不超过 128 KiB），证书受信，最好不需要登录。把示例域名换成真实的目标；`--status 204` 可测返回 204 的健康端点。跟随跳转会改变测量目标，因此脚本不会跟随。避免使用包含登录信息或访问令牌的 URL。
- 「直连」只禁用 curl 的显式代理。系统 VPN、TUN、DNS 或透明路由仍可能影响它及临时核心。若要对比真正的本机外网直连，在能保持相同网络条件时临时停用系统 VPN、TUN 后再采样；报告中说明这一点。

## 采集与保留证据

~~~bash
python3 scripts/check-line.py \
  --profile dist/client/windows-clash-verge/profile.yaml \
  --url https://probe.example.com/health \
  --rounds 40 --interval 15 --json > line-report.json
~~~

每轮并行三次请求，间隔从该轮结束开始计。建议保存一次平稳期和一次故障期的报告，尽量使用相同目标、核心版本和客户端网络。Windows PowerShell 可用 `python`，并把 `\` 换成单行命令；如有空格，用引号包住 `--mihomo` 路径。快速试跑可用 `--rounds 3 --interval 1`，真正观察晚高峰建议至少 20 轮。按 `Ctrl+C` 停止时，已完成的轮次仍可输出，但未达到计划轮数的报告会标记为不完整。

三路都验证目标 TLS 并要求预期 HTTP 状态；两个代理入口还要求 curl 的 CONNECT 成功。测速看成功请求的总耗时，首字节和总耗时仅能用于同一窗口对照。报告 `p95_ms` 至少要有 20 次该路径成功样本，否则为 `null`。

| 现象 | 下一步 |
| --- | --- |
| `udp_slower`，两条通道仍成功 | 确认 UDP 慢出现在多轮，结合故障时间看 [Mihomo 按时延切换](DEPLOYMENT.md#晚高峰按时延切换)。该设定影响新请求，「固定通道」报告不反映日常客户端最终选了哪条。 |
| `udp_failed_tcp_ok` / `tcp_failed_udp_ok` | 查是哪一轮、错误是 timeout、TLS 还是 HTTP 状态，再用另一网络复测一次。两路对照可缩小范围，不能单凭它判定责任方。 |
| `tunnels_failed_direct_ok` | 检查 VPS 服务、监听与证书；两条通道共用 VPS 或可能共用基础网络，不能当作独立故障域。 |
| `all_failed` 或 `direct_failed_tunnels_ok` | 先确认健康页、DNS 与客户端当前网络。这说明了当时的组合，不能直接推断 VPS 不可用。 |
| `incomplete` | 查看 `unavailable`、计划与完成轮次、本机工具或核心启动错误。未采到信息不算通道失败。 |

配对时延信号只使用同一轮两条隧道均成功的样本。至少要有 3 对并达到计划轮次的一半，其中至少三分之二在同一方向超过门槛（默认 150 ms）。按需要调整 `--threshold-ms`。状态码 `0` 表示本窗口无失败也无持续时延差信号，`1` 表示观察到失败或相对差异，`2` 表示不完整或采样无法启动；如果命令在采样前失败，诊断写入标准错误，可能没有 JSON。

临时 Mihomo 只在本机两个回环端口监听，未匹配请求会被拒绝，进程退出时清理临时目录。报告只输出路线、相对时延、响应状态、时间和样本数，不含配置路径、目标 URL、节点地址、密码、UUID、响应正文或原始日志。分享前仍请检查时间戳与样本内容，并只附客户端版本、网络环境类别和必要的观测窗口，勿上传原配置。此工具不测长连接连续性、公网出口一致性、最大吞吐或物理线路归属。
