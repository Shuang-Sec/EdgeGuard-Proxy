# Ansible 一键幂等编排与多节点批量部署指南

`deploy/ansible/playbook.yml` 复用了经过实机验证的 `scripts/install-server.sh` 与 `scripts/healthcheck-server.sh --json`，让你在拥有单台或主/备多台 VPS 时，一条命令完成安全上传、校验部署、自动清理临时凭据与部署后健康断言。

---

## 使用方法

1. 先在本地渲染主节点（及可选备用节点）服务端配置：
   ```bash
   python3 scripts/render-configs.py --save-secrets
   ```
2. 复制示例清单并填写你的实际主机（**切勿将含真实 IP 的清单提交至 Git**）：
   ```bash
   cp deploy/ansible/inventory.example.ini /tmp/edgeguard-inventory.ini
   # 编辑 /tmp/edgeguard-inventory.ini 填入你的 VPS IP 与 SSH 用户名
   ```
3. 先语法检查，再执行一键部署：
   ```bash
   ansible-playbook --syntax-check -i /tmp/edgeguard-inventory.ini deploy/ansible/playbook.yml
   ansible-playbook -i /tmp/edgeguard-inventory.ini deploy/ansible/playbook.yml
   ```
4. 如需批量原地升级全机群的 Hysteria 2 与 Xray-core 二进制：
   ```bash
   ansible-playbook -i /tmp/edgeguard-inventory.ini deploy/ansible/playbook.yml -e edgeguard_upgrade_binaries=true
   ```
