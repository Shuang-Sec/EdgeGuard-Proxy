# 开源发布前隐私自查清单（Privacy Checklist）

如果你 Fork 本仓库或基于本项目整理自己的个人运维笔记，在执行 `git push` 到公开仓库之前，请逐项核对：

- [ ] **Git 提交身份**：已为当前仓库单独设置匿名提交邮箱，避免把个人真实邮箱写入 Git 历史：
  ```bash
  git config user.name "<YourGitHubHandle>"
  git config user.email "<id>+<YourGitHubHandle>@users.noreply.github.com"
  ```
- [ ] **忽略产物确认**：确认 `.env`、`dist/`、`*.key`、`*.crt`、`*.local.yaml` 均未被 `git add -f` 误加入暂存区。
- [ ] **IP 与域名脱敏**：全部示例 IP 使用 RFC 5737 文档网段（`192.0.2.0/24`、`198.51.100.0/24`、`203.0.113.0/24`），全部示例域名使用 RFC 2606 保留域（`example.com`）。
- [ ] **日志与截图审查**：不提交原始服务器日志、客户端连接日志或包含真实公网 IP / Wi-Fi 名称 / 主机名 / 订阅链接的截图。
- [ ] **运行自动化脱敏门禁**：
  ```bash
  python3 scripts/audit-sanitization.py --check-git-history
  ```
  确认输出 `PASSED: 0 privacy/secret leaks, 0 BOM/CRLF violations.` 后再执行推送。
