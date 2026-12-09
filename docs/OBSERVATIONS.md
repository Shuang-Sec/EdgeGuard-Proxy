# 巡检、客户端诊断和调优：怎样读结果

在查看 README 的现场采样后，可在自己的设备上复核。先记录时间、软件版本、测试端点和样本数；本地夹具的测试结果与线上采样应分别记录。

| 使用位置 | 入口与输出 | 遇到缺数据时 |
| --- | --- | --- |
| VPS | [服务端告警](MONITORING.md)读取五个服务状态、证书及计数。完整健康报告可结束上一轮告警。 | 采集超时、报告残缺或退出码与报告矛盾：记录 `report_unavailable`、退出 2，不发送恢复通知，也不改旧状态。 |
| 维护者本机 | `python3 scripts/multi-node-check.py --json-files node-a=report.json --json` 汇总已保存的读数。 | 空服务表、非布尔健康标记和 SSH 错误都不能得到 `all_healthy: true`；查看每个节点的 `error`。服务器日志不观测客户端策略切换，因此 `fallbacks_24h` 为 `null`。 |
| 客户端本机 | `python3 scripts/edgeguard-dash.py --tui --json` 查看一次控制器快照。 | 控制器断开或显式运行的自检未通过时，单次 TUI 退出 1。网页模式会清除旧读数并重新寻找控制器；缺失的路由单列为未知。查看状态只读取控制器，手动运行自检会请求测试端点。 |
| 发生掉速的设备 | [三路同目标对照](LINE_DIAGNOSTICS.md) 固定两条代理通道，和不经显式代理的请求并行测量，保存脱敏逐轮结果。 | 不完整的采样退出 2；连续配对时延差、单侧失败和同轮多侧失败分别读。 |
| 客户端本机 | `scripts/verify-client.py` 的 DNS 检查逐轮统计。 | 名称服务临时失败、工具不可用、返回无效 JSON 或轮次未采齐均不足以标记全部通过。一次 IPv6 连接失败不是永久阻断的证明。 |
| 调优前的本机 | `python3 scripts/tune-brutal.py --skip-download --json` 可离线预览带宽预算；要读 Linux UDP 计数，另加自己的 `--vps-ssh` 别名。 | `vps_telemetry.status` 为 `measured` 时，增量 0 才是实测零；`unavailable`、`counter_reset`、`not_requested` 的增量均为 `null`。成功下载或 UDP 接收缓冲错误出现正增量时才可显式 `--apply`；TCP 建连数据和手输切换次数只用于预览。模拟输入始终标记为 `simulated`。 |

带宽建议中的 `HIGH_LINK_INSTABILITY` 表示输入跨过稳定性门槛，例如 TCP 建连失败比例高或客户端多次确认发生切换。它取代了容易误读的 `HIGH_ISP_POLICING`，不用于识别运营商策略。`--fallback-24h` 只填客户端证据能确认的次数。建议把本机接入类型、测试目标、时段及手动改动记入对照记录。

升级时请注意：脚本使用者应按上表读取退出码，并在计算平均值前排除 JSON 中的 `null`。服务器自定义采集器的报告字段见[监控文档](MONITORING.md)。现有节点配置无需迁移。调优显式应用时会留下本次操作前的独立备份；即使在同一秒重复运行，之前的备份也保留。

有关真实网络的窗口、样本量及一次 TCP 超时，请查看[运行记录](RUNTIME_EVIDENCE.md)。
