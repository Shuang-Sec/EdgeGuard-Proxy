# Docker Compose 容器化部署指南（可选方案）

EdgeGuard-Proxy 默认推荐 **原生 `systemd` 非特权裸机部署**（`scripts/install-server.sh`），内存更低（合计 `< 35 MB`）、无需 Docker 守护进程。如果你偏好容器编排与镜像版本固定，可直接采用渲染生成的 **`dist/server/docker/docker-compose.yml`**。

---

## 安全与性能设计

- **最小权限容器沙箱**：全部 4 个容器均开启 `read_only: true`、`cap_drop: [ALL]`、`security_opt: [no-new-privileges:true]` 与严格内存上限（`mem_limit`），仅 `caddy` 授予 `NET_BIND_SERVICE`。
- **零 NAT 开销宿主机网络（`network_mode: host`）**：避免 Docker bridge 对大并发 UDP 端口跳跃的连接跟踪性能瓶颈，与 `iptables` 端口跳跃规则天然协同。
- **隔离证书同步 Sidecar（`cert-sync`）**：以只读方式挂载 Caddy ACME 卷，首次 30 秒内完成同步、此后每 12 小时原子同步证书至独立共享卷 `hy2_certs`，`hysteria2` 容器仅以 `:ro` 挂载证书，不触碰 Caddy 私密目录。

---

## 部署步骤

1. 在本地或 VPS 渲染配置：
   ```bash
   python3 scripts/render-configs.py --save-secrets
   ```
2. 在 VPS 上应用内核调优（16MB UDP 缓冲 + TCP BBR）与可选端口跳跃防火墙：
   ```bash
   sudo install -m 0644 dist/server/sysctl/*.conf /etc/sysctl.d/
   sudo sysctl --system
   sudo bash dist/server/firewall/hysteria2-firewall
   ```
3. 启动容器栈（请确保宿主机 `TCP 80/443` 未被其他进程占用）：
   ```bash
   cd dist/server/docker
   docker compose config -q && docker compose up -d
   docker compose ps
   ```
4. 停止与清理：
   ```bash
   cd dist/server/docker
   docker compose down
   ```
