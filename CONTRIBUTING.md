# Contributing to EdgeGuard-Proxy

欢迎为 **EdgeGuard-Proxy** 提交 Issue、文档改进、规则补充或工程优化 PR！

## 核心铁律（提交前必读）

1. **零隐私泄露原则**：任何 PR、Issue 或 Commit 中**严禁**包含真实服务器 IP、个人域名、密码、UUID、WebSocket 路径、本机绝对路径或未脱敏日志。所有示例必须使用 RFC 5737 网段（`203.0.113.0/24` 等）与 RFC 2606 示例域（`example.com`）。
2. **不破坏安全不变量**：任何规则调整都必须保持以下底线（已由 `tests/test_rule_invariants.py` 自动守护）：
   - 所有 AI 及第三方反风控域必须位于国内域名规则与进程规则之前；
   - `AI` 策略组绝不包含 `DIRECT`；
   - `GEOIP,CN` / `RULE-SET,cn-ip` 必须携带 `no-resolve`；
   - 客户端节点必须保持纯 IPv4 地址 + `skip-cert-verify: false`；
   - 服务端 Hysteria 2 与 Xray 必须同时锁定 IPv4 出站与同等私网黑洞 ACL。

## 本地开发与校验步骤

仓库不再通过 push、PR 或定时任务触发远端 CI/CD。请在完整的本地 Git 检出中使用 Python 3.10+ 和 PyYAML 运行以下命令；Windows 可将 `python3` 换成 `python`：

```bash
python3 scripts/check-local.py
```

该命令自动运行单测、完整 Git 历史脱敏审计、示例矩阵和已有工具的离线检查。提交时说明哪些检查通过、哪些因缺少工具跳过。需要所有所选工具均通过时使用 `--require-tools`；完整的工具清单、离线资源和结果含义见[本地验收说明](docs/LOCAL_VALIDATION.md)。需要本地提交钩子时可运行 `bash scripts/install-git-hooks.sh`。

## 编码与行尾规范

- 所有文本文件统一使用 **UTF-8（无 BOM）** 与 **LF** 行尾（仓库已通过 `.gitattributes` 强制约束）。
- 在 Windows 上开发时请确保仓库局部配置 `git config core.autocrlf false`。
