# 验证自动回退：每个成功请求实际走了哪条通道？

要判断某条线路是否更慢，先用[三路同目标对照](LINE_DIAGNOSTICS.md)。要验证 **UDP 中断时是否切到 TCP、恢复后是否回到 UDP**，用本页的演练。它使用临时 Mihomo 和现有两条通道，不需要修改 VPS、防火墙、系统代理或日常客户端。

用候选分支的脚本，准备 Python 3.10 或以上、PyYAML、已安装的 Mihomo，以及部署可用的 EdgeGuard Mihomo YAML。公开 `v3.0.0` 生成的配置可以直接作为输入。目标用你维护的、可经两路访问且证书受信的 HTTPS 小响应（最多 128 KiB）；默认要求 200，若用 204 健康页，附加 `--status 204`。不要用含凭据的链接。演练复用所选 VPS 的两条通道和策略类型、检查间隔与容差，健康检查和采样都使用指定的自有目标。

~~~bash
python3 scripts/rehearse-failover.py \
  --profile dist/client/windows-clash-verge/profile.yaml \
  --url https://probe.example.com/health \
  --json > failover-report.json
~~~

Windows 在 PowerShell 用 `python`，写成一行；Mihomo 不在 PATH 时加入 `--mihomo "C:\path\to\mihomo.exe"`。如已生成备用 VPS 配置，用 `--node backup` 在该 VPS 内单独演练。默认每阶段最多观察 45 秒；若配置的健康周期较长，可用 `--phase-timeout 90`。这是新连接的离散采样，`first_ms` 是已确认的连续成功序列中第一笔完成时间，`confirmed_ms` 是第二笔完成时间，均相对于所在阶段起点。

| 阶段 | 通过依据 |
| --- | --- |
| `baseline` | 两笔连续新请求都经 UDP，完成 TLS 验证及指定 HTTP 响应。UDP 没有确认成功时，跳过中断。 |
| `cut` | 只在临时核心的回环 UDP 转发器阻断数据报。必须确认有数据报被拦截，且连续两笔请求经 TCP 完成。 |
| `restored` | 撤销阻断，再看到连续两笔新请求经 UDP 成功。即使中断段未通过，也会尝试观察恢复。 |

每次新连接在 TLS 建立后保持打开，由临时 Mihomo 的只读 `/connections` 接口按本地源端口匹配代理链，接着读取同一连接的 HTTPS 响应。控制器与认证代理都绑定回环。演练不会主动点击测速或调用 delay API。出口地址相同、策略组显示某节点、HTTPS 成功但读不到真实路径，都不足以认定切换成功。报告不保存控制器响应、地址、源端口、URL、节点名或凭据。

- `0 / verified`：三段全部确认。查看 `first_ms` 和 `confirmed_ms`，比较调整前后的回退时间。
- `1 / not_observed`：在窗口内没有看到所要求的通道。例如时延策略的基线已经偏向 TCP 时，报告 `baseline_not_udp`，没有加故障；应先用三路对照确认当下 UDP 表现。
- `2 / incomplete`：证据缺失或工具未就绪，例如 `route_unverified` 或 `no_udp_drop_observed`。配置或核心启动失败时可能只有标准错误，没有 JSON。

演练只测试固定 UDP 端口、新建 HTTPS 请求与同一 VPS 内的回退。它不验证端口跳跃策略、长连接连续性、出口一致性、跨 VPS 选路或真实接入网故障。若需要复核真实晚高峰，在出问题的设备另做[三路同目标对照](LINE_DIAGNOSTICS.md)。

历史命令 `chaos-udp-failover.py --ssh-target …` 需要改生产防火墙，且仅凭相同出口 IP 无法独立证明切换。候选分支已用本命令替换它；迁移时用现有 `--profile` 和 `--url`，不用 SSH。

参考做法来自 [Tailscale 的故障前后记录和路径辨识](https://tailscale.com/docs/reference/tailscale-cli)、[Mihomo 策略组](https://wiki.metacubex.one/en/config/proxy-groups/)与[只读连接接口](https://wiki.metacubex.one/en/api/#connections)，以及 [Outline 对客户端与管理接口的区分](https://github.com/outlinefoundation/outline-server/blob/master/src/shadowbox/README.md)。
