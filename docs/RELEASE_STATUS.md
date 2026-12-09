# 候选版发布状态

**2026-12-09（北京时间）：功能验收通过，暂不推荐用本轮锁文件新装或升级生产服务。** 当前官方服务端二进制包含已公开的高危依赖问题。已部署的维护者 VPS 未为此候选版更换组件。运行正常和依赖风险是两项独立结论。

| 核对的 Linux / amd64 官方发行物 | 二进制记录的 `github.com/klauspost/compress` 版本 |
| --- | --- |
| [Caddy v2.11.9](https://github.com/caddyserver/caddy/releases/tag/v2.11.9) | v1.20.1 |
| [Hysteria 2 v2.14.0](https://github.com/HyNetwork/hysteria/releases/tag/app/v2.14.0) | v1.17.9 |
| [Xray v26.11.9](https://github.com/XTLS/Xray-core/releases/tag/v26.11.9) | v1.20.1 |

对已通过官方 SHA-256 核对的三个程序运行 `govulncheck -mode=binary`，再用 `go version -m` 核对依赖。三者均匹配 [GO-2026-6865](https://pkg.go.dev/vuln/GO-2026-6865) / [CVE-2026-116591](https://nvd.nist.gov/vuln/detail/CVE-2026-116591)。[上游公告](https://github.com/advisories/GHSA-fpmh-frq8-7rj8)标为 **High**，修复版本为 **v1.20.2**。这份二进制扫描发现了对应符号，不能证明当前配置会触发问题，也不代表线上发生过攻击。此次没有扫描生产文件或从 ARM64 二进制获取同等结论。

核验工具为 Go 1.27.5 / govulncheck v1.1.4，Go 漏洞数据库返回的更新时间为 2026-12-04 21:12:45 UTC。扫描还返回了其他公告；这里列的是足以决定暂缓发布的一项，不能据此推断没有其他问题。12 月 9 日查询三个项目的 GitHub 最新稳定发行，均与表中版本一致。

**恢复发布的条件：** 选定含上游修复的受支持发行物，更新 amd64 与 arm64 锁值；对实际文件重新核对版本、摘要和公开公告。再按[安装与回退报告](INSTALL_VALIDATION.md)复验原站点及两条通道，并在目标架构上留存结果。不要只改锁文件中的标签，也不要把现有的 [ARM64 运行采样](RUNTIME_EVIDENCE.md)当作新版安装验证。若改由本项目自行构建依赖，则需要单独承担双架构产物的构建、签名、更新和持续维护。

**当前质量记录。** 在 `079951b` 的干净检出上，Debian 12 严格验收 12/12 项通过、零跳过，Windows 与 Debian 各通过 86 项单测。独立统计单测执行到的 Python 语句：全部 `scripts/*.py` 为 2448/3420（71.58%），其中快照恢复助手 95.72%，配置渲染器 93.16%。全仓 90% 目标仍未达到；该统计不含 Shell 路径、手工演练或官方二进制内部代码。
