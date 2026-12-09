# 本地验收

在完整 Git 检出的仓库根目录运行，使用 Python 3.10+、PyYAML 和 Git。不需要 GitHub 令牌，不调用 GitHub Actions，不自动下载工具、规则库或容器镜像。命令只执行本地校验，不需要管理员权限。

```bash
python3 scripts/check-local.py
```

Windows PowerShell 可直接运行 `python -X utf8 scripts/check-local.py`。有 GNU Make 时可用 `make check-local`，Windows 上可指定 `PYTHON=python`。如需保留产物以复核，运行 `python3 scripts/check-local.py --only examples --keep`。程序会打印新建的 `.tmp-local-check-*` 目录名；默认运行结束即清理。示例渲染不使用本机 `.env`，不覆盖 `dist/`，不会保存生成的凭据。脱敏审计按原有规则单独检查本地文件和 Git 历史，因此应在不含私人配置的开发检出中执行。

## 如何判断结果

| 输出 | 含义 |
| --- | --- |
| `[PASS]` | 该项实际执行并通过；Hysteria 项只表示已读取版本。 |
| `[SKIP]` | 缺少列明的可选程序或离线数据，或单测存在因前置条件而跳过的用例。输出列出原因；默认模式继续，跳过不算通过。 |
| `[FAIL]` | 已执行的检查失败，或缺少必需的基础条件；立即停止，退出码为 1。 |

使用 `--require-tools` 时，所选检查出现任何 `[SKIP]` 也返回 1；默认模式在只有通过和跳过时返回 0。只要存在跳过项，就不能据此写“全部工具校验通过”。`--only` 可重复，例如：

```bash
# 只执行 Python 编译、完整单测及 Git 历史审计
python3 scripts/check-local.py --only python --only tests --only audit

# 需要 Bash 和 ShellCheck 均通过，否则返回非零
python3 scripts/check-local.py --only bash --only shellcheck --require-tools

# 启用严格模式，使用已准备好的 Mihomo 数据（不会修改该目录）
python3 scripts/check-local.py --require-tools --mihomo-data ./.tmp-offline-mihomo
```

Make 的严格入口是 `make check-local-strict`；例如可加 `CHECK_ARGS="--mihomo-data ./.tmp-offline-mihomo"`。

## 每项检查了什么

| 检查 | 数据与实际动作 |
| --- | --- |
| `python` / `tests` | 编译 `scripts/`、`tests/` 下全部 Python 文件；运行 unittest 全量发现，包括本地回环服务的测试。 |
| `audit` | 先验证 Git 对象在本地齐全，再对当前树、已有 Git 历史和提交作者运行脱敏审计，合并提交也检查相对第一父提交的改动。无 Git、浅克隆或缺失历史对象都会失败；不会自动补取。 |
| `examples` | 单节点/双节点 × WS、XHTTP stream-one、packet-up、auto × 游戏规则关闭/开启，共 **16 组**。每组生成五个平台的 Mihomo 配置、桌面与移动 sing-box 配置及服务端文件，双节点另含备用服务端。渲染器实际解析 YAML/JSON，另检查 Ansible playbook 的目标。 |
| `bash` / `shellcheck` | 对源脚本与生成的证书同步、防火墙脚本运行 `bash -n` / `shellcheck -S warning`。三次安装预检以临时空目录为主机，覆盖普通安装、监控选项和 XHTTP；另外运行卸载脚本的 `--dry-run`。这些检查不会更改系统。Bash 需要支持关联数组；Windows 优先使用 Git Bash。 |
| `compose` | 用 Docker CLI 的 Compose v2 插件校验每个主备服务端的 Compose 文件（`config -q`）。使用临时空环境文件，不运行容器。 |
| `xray` / `caddy` | 分别通过本机 `xray run -test`、`caddy fmt` 和 `caddy validate` 检查生成的主备配置与 Caddy 站点片段；Caddy 验证副本把访问日志和静态站点路径改到临时目录。 |
| `sing-box` | 用本机 `sing-box check` 检查全部桌面、移动 JSON；不启动 TUN 或转发数据。 |
| `mihomo` | 用本机 `mihomo -t` 检查五个平台的示例和独立规则集。为保持离线，临时副本将移动端规则提供者改为本地文件，并关闭地理数据的在线更新；原始示例不改动。 |
| `hysteria` | 读取本机 `hysteria version`；服务端 YAML 的语法在 `examples` 中检查。两者都不能证明 QUIC 握手、证书或服务运行正常。 |

Mihomo 还需通过 `--mihomo-data` 传入已有缓存：根目录的 `GeoSite.dat`、`GeoIP.dat`（文件名不限大小写），及 `ruleset/` 下的 `private-domain.mrs`、`private-ip.mrs`、`proxy-domain.mrs`、`cn-domain.mrs`、`cn-ip.mrs`、`apple-cn.mrs`。缺少任一项会列为跳过；工具返回错误则报告失败。其余程序从 PATH 查找，运行器不负责安装。比较上游版本前，请保留对应可执行文件与数据版本，再用同一命令复验。

## 验证边界

本地配置与脚本通过不能证明五种操作系统上的客户端均已实际运行，也不能证明 systemd、防火墙、证书签发、真实 WS/XHTTP 数据转发或外部网络可用。原工作流的自动下载最新版本、公网中继探测、每周定时检查和失败时写 GitHub Issue 已停止；本命令不会补做这些动作。平台实测需单独记录平台、工具版本和观察结果。
