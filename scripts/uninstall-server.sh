#!/usr/bin/env bash
# EdgeGuard-Proxy Clean Idempotent Server Uninstaller / Rollback Script
set -euo pipefail

DRY_RUN=0
PURGE_BINARIES=0

usage() {
  cat <<'EOF'
Usage: sudo bash scripts/uninstall-server.sh [OPTIONS]

Safely removes EdgeGuard-Proxy systemd units (including optional monitoring timer),
firewall NAT rules, sysctl files, and Hysteria 2 / Xray configurations. Leaves Caddy
installed and preserves any Caddyfile backups so unrelated web services stay intact.

Options:
  --dry-run          Print planned removal steps without modifying the host
  --purge-binaries   Also delete /usr/local/bin/hysteria and /usr/local/bin/xray
  -h, --help         Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --purge-binaries)
      PURGE_BINARIES=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage
      exit 1
      ;;
  esac
done

run_cmd() {
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "[DRY-RUN] $*"
  else
    "$@"
  fi
}

if [[ "${DRY_RUN}" -eq 0 && "${EUID}" -ne 0 ]]; then
  echo "ERROR: Please run as root (e.g., sudo bash scripts/uninstall-server.sh)." >&2
  exit 1
fi

echo "[1/5] Stopping and disabling EdgeGuard-Proxy systemd services..."
for unit in edgeguard-monitor.timer edgeguard-monitor.service sync-caddy-hysteria2-cert.timer sync-caddy-hysteria2-cert.service hysteria2.service xray-fallback.service hysteria2-firewall.service; do
  run_cmd systemctl disable --now "${unit}" 2>/dev/null || true
done

echo "[2/5] Removing iptables port-hopping rules (if present)..."
if [[ -x /usr/local/sbin/hysteria2-firewall-remove ]]; then
  run_cmd /usr/local/sbin/hysteria2-firewall-remove || true
fi

echo "[3/5] Removing systemd unit files, helper scripts, and sysctl tuning..."
FILES_TO_REMOVE=(
  /etc/systemd/system/edgeguard-monitor.timer
  /etc/systemd/system/edgeguard-monitor.service
  /etc/systemd/system/sync-caddy-hysteria2-cert.timer
  /etc/systemd/system/sync-caddy-hysteria2-cert.service
  /etc/systemd/system/hysteria2.service
  /etc/systemd/system/xray-fallback.service
  /etc/systemd/system/hysteria2-firewall.service
  /usr/local/sbin/edgeguard-healthcheck.sh
  /usr/local/sbin/edgeguard-alert-monitor.py
  /usr/local/sbin/hysteria2-firewall
  /usr/local/sbin/hysteria2-firewall-remove
  /usr/local/sbin/sync-caddy-hysteria2-cert.sh
  /etc/sysctl.d/99-hysteria2-udp.conf
  /etc/sysctl.d/99-tcp-bbr.conf
)
for f in "${FILES_TO_REMOVE[@]}"; do
  if [[ -e "${f}" || "${DRY_RUN}" -eq 1 ]]; then
    run_cmd rm -f "${f}"
  fi
done
run_cmd systemctl daemon-reload
run_cmd sysctl --system >/dev/null || true

echo "[4/5] Removing Hysteria 2, Xray, and monitoring config directories..."
run_cmd rm -rf /etc/hysteria2 /usr/local/etc/xray /etc/edgeguard-monitor /var/lib/edgeguard-monitor

if [[ "${PURGE_BINARIES}" -eq 1 ]]; then
  echo "[5/5] Purging /usr/local/bin/hysteria, /usr/local/bin/xray, and /usr/local/share/xray..."
  run_cmd rm -rf /usr/local/bin/hysteria /usr/local/bin/xray /usr/local/share/xray
else
  echo "[5/5] Kept binaries in /usr/local/bin/ (pass --purge-binaries to delete them)."
fi

echo "Done. Caddy was left installed intentionally; remove your site block from /etc/caddy/Caddyfile if no longer needed."
