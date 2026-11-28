#!/usr/bin/env bash
# EdgeGuard-Proxy Idempotent Server Installer (Ubuntu / Debian, amd64 & arm64)
# Deploys:
#   - Sysctl UDP 16MB buffer & TCP BBR tuning
#   - Caddy (TCP 80/443 ACME TLS + static masquerade + WS/XHTTP reverse proxy)
#   - Hysteria 2 (primary QUIC/Brutal + 1000-port UDP hopping + private ACL)
#   - Xray-core VLESS-WS / VLESS-XHTTP (loopback TCP 443 fallback + SHA-256 verification + UseIPv4)
#   - Daily systemd timer syncing Caddy TLS certs to Hysteria 2
#   - Optional lightweight health monitoring & Webhook/Telegram/Feishu alert timer (--with-monitoring)
set -euo pipefail

DIST_DIR="./dist/server"
DRY_RUN=0
SKIP_CADDY_INSTALL=0
WITH_MONITORING=0
UPGRADE_BINARIES=0

usage() {
  cat <<'EOF'
Usage: sudo bash scripts/install-server.sh [OPTIONS]

Options:
  --dist-dir <path>      Path to rendered server directory (default: ./dist/server)
  --dry-run              Validate dist files and print planned actions without modifying the host
  --skip-caddy-install   Assume Caddy is already installed
  --with-monitoring      Also install optional edgeguard-monitor.timer (Webhook/Telegram/Feishu alerts)
  --upgrade-binaries     Force-reinstall latest official Hysteria 2 & Xray-core (SHA-256 verified)
  -h, --help             Show this help message
EOF
}

resolve_github_latest_tag() {
  local repo="$1"
  local effective tag
  # Prefer HTTP redirect lookup on /releases/latest to avoid unauthenticated GitHub REST API 403 rate limits.
  effective="$(curl -fsSLI -o /dev/null -w '%{url_effective}' "https://github.com/${repo}/releases/latest" 2>/dev/null || true)"
  if [[ "${effective}" == *"/releases/tag/"* ]]; then
    tag="${effective##*/releases/tag/}"
    tag="${tag%%[\?#]*}"
    if [[ -n "${tag}" ]]; then
      printf "%s" "${tag}"
      return 0
    fi
  fi
  if [[ -n "${GITHUB_TOKEN:-}" ]]; then
    curl -fsSL -H "Authorization: Bearer ${GITHUB_TOKEN}" -H "Accept: application/vnd.github+json" \
      "https://api.github.com/repos/${repo}/releases/latest" \
      | python3 -c "import sys,json; print(json.load(sys.stdin)['tag_name'])"
  else
    curl -fsSL -H "Accept: application/vnd.github+json" \
      "https://api.github.com/repos/${repo}/releases/latest" \
      | python3 -c "import sys,json; print(json.load(sys.stdin)['tag_name'])"
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dist-dir)
      DIST_DIR="$2"
      shift 2
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --skip-caddy-install)
      SKIP_CADDY_INSTALL=1
      shift
      ;;
    --with-monitoring)
      WITH_MONITORING=1
      shift
      ;;
    --upgrade-binaries)
      UPGRADE_BINARIES=1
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

REQUIRED_FILES=(
  "caddy/Caddyfile"
  "caddy/www/index.html"
  "caddy/www/robots.txt"
  "hysteria2/server.yaml"
  "hysteria2/hysteria2.service"
  "xray/config.json"
  "xray/xray-fallback.service"
  "firewall/hysteria2-firewall"
  "firewall/hysteria2-firewall-remove"
  "firewall/hysteria2-firewall.service"
  "cert-sync/sync-caddy-hysteria2-cert.sh"
  "cert-sync/sync-caddy-hysteria2-cert.service"
  "cert-sync/sync-caddy-hysteria2-cert.timer"
  "sysctl/99-hysteria2-udp.conf"
  "sysctl/99-tcp-bbr.conf"
)

if [[ "${WITH_MONITORING}" -eq 1 ]]; then
  REQUIRED_FILES+=(
    "monitoring/alert.env.example"
    "monitoring/edgeguard-monitor.service"
    "monitoring/edgeguard-monitor.timer"
    "monitoring/healthcheck-server.sh"
    "monitoring/alert-monitor.py"
  )
fi

for rel in "${REQUIRED_FILES[@]}"; do
  if [[ ! -f "${DIST_DIR}/${rel}" ]]; then
    echo "ERROR: Missing rendered file: ${DIST_DIR}/${rel}" >&2
    echo "Run \`python3 scripts/render-configs.py\` first." >&2
    exit 1
  fi
done

ARCH="$(uname -m)"
case "${ARCH}" in
  x86_64|amd64)
    HY2_ARCH="amd64"
    XRAY_ASSET="Xray-linux-64.zip"
    ;;
  aarch64|arm64)
    HY2_ARCH="arm64"
    XRAY_ASSET="Xray-linux-arm64-v8a.zip"
    ;;
  *)
    echo "ERROR: Unsupported architecture: ${ARCH}" >&2
    exit 1
    ;;
esac

if [[ "${DRY_RUN}" -eq 1 ]]; then
  echo "[DRY-RUN] Verified all ${#REQUIRED_FILES[@]} rendered files under ${DIST_DIR}."
  echo "[DRY-RUN] Detected architecture: ${ARCH} (Hysteria2=${HY2_ARCH}, Xray=${XRAY_ASSET}, monitoring=${WITH_MONITORING}, upgrade_binaries=${UPGRADE_BINARIES})."
  echo "[DRY-RUN] No host changes were made."
  exit 0
fi

if [[ "${EUID}" -ne 0 ]]; then
  echo "ERROR: Please run as root (e.g., sudo bash scripts/install-server.sh)." >&2
  exit 1
fi

TMPDIR="$(mktemp -d)"
trap 'rm -rf "${TMPDIR}"' EXIT

echo "[1/8] Checking base packages (curl, unzip, iptables, openssl, python3)..."
apt-get update -qq
apt-get install -y -qq curl unzip iptables openssl ca-certificates gnupg debian-keyring debian-archive-keyring apt-transport-https python3

if [[ "${SKIP_CADDY_INSTALL}" -eq 0 ]] && ! command -v caddy >/dev/null 2>&1; then
  echo "[2/8] Installing official Caddy..."
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' -o /etc/apt/sources.list.d/caddy-stable.list
  apt-get update -qq
  apt-get install -y -qq caddy
else
  echo "[2/8] Caddy already installed (or skipped)."
fi

echo "[3/8] Creating isolated unprivileged system users (hysteria, xray)..."
id -u hysteria >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin hysteria
id -u xray >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin xray

echo "[4/8] Installing Hysteria 2 (${HY2_ARCH}) & Xray-core (${XRAY_ASSET}) with SHA-256 verification..."
if [[ ! -x /usr/local/bin/hysteria || "${UPGRADE_BINARIES}" -eq 1 ]]; then
  HY2_VER="$(resolve_github_latest_tag "apernet/hysteria")"
  curl -fsSL "https://github.com/apernet/hysteria/releases/download/${HY2_VER}/hysteria-linux-${HY2_ARCH}" -o "${TMPDIR}/hysteria"
  install -m 0755 "${TMPDIR}/hysteria" /usr/local/bin/hysteria
fi
/usr/local/bin/hysteria version | head -n 2

if [[ ! -x /usr/local/bin/xray || "${UPGRADE_BINARIES}" -eq 1 ]]; then
  XRAY_VER="$(resolve_github_latest_tag "XTLS/Xray-core")"
  XRAY_BASE="https://github.com/XTLS/Xray-core/releases/download/${XRAY_VER}"
  curl -fsSL "${XRAY_BASE}/${XRAY_ASSET}" -o "${TMPDIR}/xray.zip"
  curl -fsSL "${XRAY_BASE}/${XRAY_ASSET}.dgst" -o "${TMPDIR}/xray.zip.dgst"
  EXPECTED_SHA="$(awk -F'= ' '/^SHA2-256=/{print $2}' "${TMPDIR}/xray.zip.dgst" | tr -d ' \r\n')"
  ACTUAL_SHA="$(sha256sum "${TMPDIR}/xray.zip" | awk '{print $1}')"
  if [[ -z "${EXPECTED_SHA}" || "${EXPECTED_SHA}" != "${ACTUAL_SHA}" ]]; then
    echo "ERROR: Xray SHA-256 mismatch! expected=${EXPECTED_SHA} actual=${ACTUAL_SHA}" >&2
    exit 1
  fi
  unzip -q "${TMPDIR}/xray.zip" -d "${TMPDIR}/xray-unpacked"
  install -m 0755 "${TMPDIR}/xray-unpacked/xray" /usr/local/bin/xray
  install -d -m 0755 /usr/local/share/xray
  install -m 0644 "${TMPDIR}/xray-unpacked/geoip.dat" /usr/local/share/xray/geoip.dat
  install -m 0644 "${TMPDIR}/xray-unpacked/geosite.dat" /usr/local/share/xray/geosite.dat
fi
/usr/local/bin/xray version | head -n 2

echo "[5/8] Applying kernel sysctl tuning (16MB UDP buffers + TCP BBR)..."
install -m 0644 "${DIST_DIR}/sysctl/99-hysteria2-udp.conf" /etc/sysctl.d/99-hysteria2-udp.conf
install -m 0644 "${DIST_DIR}/sysctl/99-tcp-bbr.conf" /etc/sysctl.d/99-tcp-bbr.conf
sysctl --system >/dev/null

echo "[6/8] Installing masquerade site, Caddy, Xray, Hysteria 2, firewall & cert-sync configs..."
install -d -m 0755 /var/www/edgeguard-masq /var/log/caddy /etc/hysteria2 /usr/local/etc/xray
install -m 0644 "${DIST_DIR}/caddy/www/index.html" /var/www/edgeguard-masq/index.html
install -m 0644 "${DIST_DIR}/caddy/www/robots.txt" /var/www/edgeguard-masq/robots.txt
chown -R caddy:caddy /var/log/caddy || true

if [[ -f /etc/caddy/Caddyfile ]]; then
  cp -a /etc/caddy/Caddyfile "/etc/caddy/Caddyfile.bak-$(date +%Y%m%d-%H%M%S)"
fi
caddy validate --config "${DIST_DIR}/caddy/Caddyfile" --adapter caddyfile
install -m 0644 "${DIST_DIR}/caddy/Caddyfile" /etc/caddy/Caddyfile

install -o root -g xray -m 0640 "${DIST_DIR}/xray/config.json" /usr/local/etc/xray/config.json
sudo -u xray /usr/local/bin/xray run -test -config /usr/local/etc/xray/config.json

install -o root -g hysteria -m 0640 "${DIST_DIR}/hysteria2/server.yaml" /etc/hysteria2/server.yaml
install -m 0755 "${DIST_DIR}/firewall/hysteria2-firewall" /usr/local/sbin/hysteria2-firewall
install -m 0755 "${DIST_DIR}/firewall/hysteria2-firewall-remove" /usr/local/sbin/hysteria2-firewall-remove
install -m 0755 "${DIST_DIR}/cert-sync/sync-caddy-hysteria2-cert.sh" /usr/local/sbin/sync-caddy-hysteria2-cert.sh

install -m 0644 "${DIST_DIR}/firewall/hysteria2-firewall.service" /etc/systemd/system/hysteria2-firewall.service
install -m 0644 "${DIST_DIR}/hysteria2/hysteria2.service" /etc/systemd/system/hysteria2.service
install -m 0644 "${DIST_DIR}/xray/xray-fallback.service" /etc/systemd/system/xray-fallback.service
install -m 0644 "${DIST_DIR}/cert-sync/sync-caddy-hysteria2-cert.service" /etc/systemd/system/sync-caddy-hysteria2-cert.service
install -m 0644 "${DIST_DIR}/cert-sync/sync-caddy-hysteria2-cert.timer" /etc/systemd/system/sync-caddy-hysteria2-cert.timer

if [[ "${WITH_MONITORING}" -eq 1 ]]; then
  echo "  Installing optional lightweight monitoring & alert timer..."
  install -d -m 0750 /etc/edgeguard-monitor
  install -m 0755 "${DIST_DIR}/monitoring/healthcheck-server.sh" /usr/local/sbin/edgeguard-healthcheck.sh
  install -m 0755 "${DIST_DIR}/monitoring/alert-monitor.py" /usr/local/sbin/edgeguard-alert-monitor.py
  install -m 0644 "${DIST_DIR}/monitoring/edgeguard-monitor.service" /etc/systemd/system/edgeguard-monitor.service
  install -m 0644 "${DIST_DIR}/monitoring/edgeguard-monitor.timer" /etc/systemd/system/edgeguard-monitor.timer
  if [[ ! -f /etc/edgeguard-monitor/alert.env ]]; then
    install -m 0600 "${DIST_DIR}/monitoring/alert.env.example" /etc/edgeguard-monitor/alert.env
    echo "  Created /etc/edgeguard-monitor/alert.env (chmod 0600). Edit it to add Webhook/Telegram/Feishu tokens."
  else
    echo "  Preserved existing /etc/edgeguard-monitor/alert.env."
  fi
fi

echo "[7/8] Starting services and syncing ACME TLS certificate..."
systemctl daemon-reload
systemctl enable --now caddy xray-fallback hysteria2-firewall sync-caddy-hysteria2-cert.timer
if [[ "${WITH_MONITORING}" -eq 1 ]]; then
  systemctl enable --now edgeguard-monitor.timer
  systemctl restart edgeguard-monitor.timer
fi
systemctl restart hysteria2-firewall xray-fallback caddy

echo "Waiting up to 20s for Caddy ACME certificate issuance..."
for _ in $(seq 1 10); do
  if /usr/local/sbin/sync-caddy-hysteria2-cert.sh | grep -qE "Synced|up-to-date"; then
    break
  fi
  sleep 2
done

systemctl enable --now hysteria2
systemctl restart hysteria2

echo "[8/8] Post-install service status:"
SERVICES_TO_CHECK=(caddy xray-fallback hysteria2-firewall hysteria2 sync-caddy-hysteria2-cert.timer)
if [[ "${WITH_MONITORING}" -eq 1 ]]; then
  SERVICES_TO_CHECK+=(edgeguard-monitor.timer)
fi
for svc in "${SERVICES_TO_CHECK[@]}"; do
  printf "  %-34s : %s\n" "${svc}" "$(systemctl is-active "${svc}")"
done
echo "Done. Ensure your cloud VCN/security group allows TCP 80/443 and your configured Hysteria 2 UDP port range."
