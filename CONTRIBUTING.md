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

```bash
# 1. 建议首次克隆后安装本地 pre-commit 防泄露钩子
bash scripts/install-git-hooks.sh

# 2. 运行完整单元测试与安全不变量校验
python3 -m unittest discover -s tests -v

# 3. 运行强脱敏门禁（含 Git 历史检查）
python3 scripts/audit-sanitization.py --check-git-history

# 4. 示例渲染检查（标准版 + 国产游戏扩展版）
python3 scripts/render-configs.py --example-check --output-dir .tmp-ci-std
python3 scripts/render-configs.py --example-check --with-cn-games --output-dir .tmp-ci-games
```

## 编码与行尾规范

- 所有文本文件统一使用 **UTF-8（无 BOM）** 与 **LF** 行尾（仓库已通过 `.gitattributes` 强制约束）。
- 在 Windows 上开发时请确保仓库局部配置 `git config core.autocrlf false`。
