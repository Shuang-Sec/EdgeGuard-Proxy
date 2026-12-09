# 候选版发布状态

**2026-12-09（北京时间）：功能验收通过，暂不推荐用本轮公开锁文件新装或升级生产服务。** 下表的上游稳定发行物包含已公开的高危依赖问题。维护者 VPS 单独部署了从稳定标签构建并升级依赖的二进制，见[生产实测](RUNTIME_EVIDENCE.md)。这次部署未改变公开安装器的依赖锁。

| 核对的 Linux / amd64 官方发行物 | 二进制记录的 `github.com/klauspost/compress` 版本 |
| --- | --- |
| [Caddy v2.11.9](https://github.com/caddyserver/caddy/releases/tag/v2.11.9) | v1.20.1 |
| [Hysteria 2 v2.14.0](https://github.com/HyNetwork/hysteria/releases/tag/app/v2.14.0) | v1.17.9 |
| [Xray v26.11.9](https://github.com/XTLS/Xray-core/releases/tag/v26.11.9) | v1.20.1 |

对已通过官方 SHA-256 核对的三个程序运行 `govulncheck -mode=binary`，再用 `go version -m` 核对依赖。三者均匹配 [GO-2026-6865](https://pkg.go.dev/vuln/GO-2026-6865) / [CVE-2026-116591](https://nvd.nist.gov/vuln/detail/CVE-2026-116591)。[上游公告](https://github.com/advisories/GHSA-fpmh-frq8-7rj8)标为 **High**，修复版本为 **v1.20.2**。扫描发现对应符号，不能证明当前配置会触发问题，也不代表线上发生过攻击。切换前也核对了维护者 VPS 上原 ARM64 程序的模块版本，与上表所列版本一致。

核验工具为 Go 1.27.5 / govulncheck v1.1.4，Go 漏洞数据库返回的更新时间为 2026-12-04 21:12:45 UTC。扫描还返回了其他公告；这里列的是足以决定暂缓发布的一项，不能据此推断没有其他问题。12 月 9 日查询三个项目的 GitHub 最新稳定发行，均与表中版本一致。

**维护者部署所用构建：** Linux amd64 和 arm64 的自建二进制使用 `compress v1.20.5`，扫描不再匹配 GO-2026-6865。当日 18:43 补丁将 Caddy 的独立日志模块 `go.opentelemetry.io/otel/sdk/log` 从 `v0.22.0` 升至 `v1.48.0`，高于[中危公告 GHSA-q7gw-24fr-5p69](https://github.com/advisories/GHSA-q7gw-24fr-5p69) 所列的最低修复版本 `v1.47.0`。用上述数据库复扫两种架构的 Caddy，均无符号级匹配；生产确认运行修复版 `v2.11.9-edgeguard.2`。这些二进制为维护者自建，未作为公开发行物提供。

**恢复发布的条件：** 选定含上游修复的受支持发行物，更新 amd64 与 arm64 锁值；对实际文件重新核对版本、摘要和公开公告。再按[安装与回退报告](INSTALL_VALIDATION.md)复验原站点及两条通道，并在目标架构上留存结果。不要只改锁文件中的标签，也不要把现有的 [ARM64 运行采样](RUNTIME_EVIDENCE.md)当作新版安装验证。若改由本项目自行构建依赖，则需要单独承担双架构产物的构建、签名、更新和持续维护。

**已归档的质量记录。** 12 月 9 日在 `69e9150` 的干净检出上，Debian 12 严格验收 12/12 项通过、零跳过，含 118 项单测。全部 `scripts/*.py` 的语句覆盖率为 3179/3534（89.95%，严格矩阵）及 3128/3534（88.51%，仅单测）。这两项是该提交的结果；后续候选须用同一口径重新统计。覆盖率不含 Shell 路径、手工演练或官方二进制内部代码。
