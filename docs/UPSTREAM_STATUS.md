# 服务端上游发行物状态

**2026-12-09（北京时间）：暂不推荐用下列发行物新装或升级生产服务。** 这是对上游 Linux / amd64 官方文件的检查，并非对实际部署的远程漏洞测试。本次文档更新没有更换生产组件。

| 核对的 Linux / amd64 官方发行物 | 二进制记录的 `github.com/klauspost/compress` 版本 |
| --- | --- |
| [Caddy v2.11.9](https://github.com/caddyserver/caddy/releases/tag/v2.11.9) | v1.20.1 |
| [Hysteria 2 v2.14.0](https://github.com/HyNetwork/hysteria/releases/tag/app/v2.14.0) | v1.17.9 |
| [Xray v26.11.9](https://github.com/XTLS/Xray-core/releases/tag/v26.11.9) | v1.20.1 |

对已通过官方 SHA-256 核对的三个程序运行 `govulncheck -mode=binary`，再用 `go version -m` 核对依赖。三者均匹配 [GO-2026-6865](https://pkg.go.dev/vuln/GO-2026-6865) / [CVE-2026-116591](https://nvd.nist.gov/vuln/detail/CVE-2026-116591)。[上游公告](https://github.com/advisories/GHSA-fpmh-frq8-7rj8)标为 **High**，修复版本为 **v1.20.2**。这份二进制扫描发现了对应符号，不能证明当前配置会触发问题，也不代表线上发生过攻击。此次没有扫描生产文件或从 ARM64 二进制获取同等结论。

核验工具为 Go 1.27.5 / govulncheck v1.1.4，Go 漏洞数据库返回的更新时间为 2026-12-04 21:12:45 UTC。扫描还返回了其他公告；这里列的是足以决定暂缓发布的一项，不能据此推断没有其他问题。12 月 9 日查询三个项目的 GitHub 最新稳定发行，均与表中版本一致。

如需新装或升级，先核对所用发行物、公告与修复版本，之后在隔离环境验证。实际的 ARM64 部署抽样见[运行记录](RUNTIME_EVIDENCE.md)。
