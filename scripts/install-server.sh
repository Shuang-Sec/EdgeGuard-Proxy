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
USE_EXISTING_CADDY=0
PREFLIGHT_ROOT=""
ARCH_OVERRIDE=""
ASSET_DIR=""

usage() {
  cat <<'EOF'
Usage: sudo bash scripts/install-server.sh [OPTIONS]

Options:
  --dist-dir <path>      Path to rendered server directory (default: ./dist/server)
  --dry-run              Check the bundle and Caddy ownership without writing or downloading
  --skip-caddy-install   Assume Caddy is already installed
  --use-existing-caddy   Keep a shared Caddyfile and service; merge and apply the site snippet first
  --with-monitoring      Also install optional edgeguard-monitor.timer (Webhook/Telegram/Feishu alerts)
  --upgrade-binaries     Reinstall the locked Hysteria 2 and Xray components (SHA-256 verified)
  --preflight-root PATH  Read host files under PATH instead of / (only with --dry-run)
  --arch amd64|arm64     Preview target architecture (only with --dry-run)
  --asset-dir PATH       Use official release files from a local directory; enforce the same SHA-256
  -h, --help             Show this help message
EOF
}

fail() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

file_sha256() {
  sha256sum < "$1" | cut -d ' ' -f 1
}

load_release_lock() {
  local component architecture version digest extra key
  local -a info
  mapfile -t info < "$DIST_DIR/release-info.txt"
  [[ "${#info[@]}" -eq 6 && "${info[0]}" == "schema=2" \
    && "${info[1]}" =~ ^source_commit=([a-f0-9]{40}|unavailable)$ \
    && "${info[2]}" =~ ^source_dirty=(true|false|unknown)$ \
    && "${info[3]}" =~ ^fallback_transport=(ws|xhttp)$ \
    && "${info[4]}" =~ ^lock_sha256=[a-f0-9]{64}$ \
    && "${info[5]}" =~ ^bundle_sha256=[a-f0-9]{64}$ ]] || fail "Invalid bundle release-info.txt; render into an empty directory with this version."
  [[ "$(file_sha256 "$DIST_DIR/release-lock.tsv")" == "${info[4]#lock_sha256=}" ]] \
    || fail "Bundle lock digest mismatch; render again using one checkout."
  SOURCE_COMMIT="${info[1]#source_commit=}"
  SOURCE_DIRTY="${info[2]#source_dirty=}"
  [[ "$(file_sha256 "$DIST_DIR/bundle-files.sha256")" == "${info[5]#bundle_sha256=}" ]] \
    || fail "Bundle manifest digest mismatch; re-upload the complete rendered directory."
  local row rel cursor
  local row_pattern='^([a-f0-9]{64})  ([A-Za-z0-9._/-]+)$'
  while IFS= read -r row || [[ -n "$row" ]]; do
    [[ "$row" =~ $row_pattern ]] || fail "Malformed bundle manifest."
    digest="${BASH_REMATCH[1]}"
    rel="${BASH_REMATCH[2]}"
    [[ "$rel" != /* && "/$rel/" != */../* && "/$rel/" != */./* && "$rel" != -* \
      && -z "${BUNDLE_HASH[$rel]:-}" ]] || fail "Invalid or duplicate file in bundle manifest."
    cursor="$rel"
    while :; do
      [[ ! -L "$DIST_DIR/$cursor" ]] || fail "Bundle contains a symbolic link: $rel"
      [[ "$cursor" == */* ]] || break
      cursor="${cursor%/*}"
    done
    [[ -f "$DIST_DIR/$rel" ]] || fail "Missing bundle file: $rel"
    BUNDLE_HASH[$rel]="$digest"
  done < "$DIST_DIR/bundle-files.sha256"
  for rel in "${REQUIRED_FILES[@]}"; do
    case "$rel" in release-info.txt|bundle-files.sha256) continue ;; esac
    [[ -n "${BUNDLE_HASH[$rel]:-}" ]] || fail "Unlisted required bundle file: $rel"
  done
  (cd -- "$DIST_DIR" && sha256sum --check --strict --quiet bundle-files.sha256) >&2 \
    || fail "Batch contains files from different renders; re-upload the whole server directory."
  while read -r component architecture version digest extra || [[ -n "$component" ]]; do
    [[ -n "$component" && "$component" != \#* ]] || continue
    [[ "$component" =~ ^(caddy|hysteria|xray)$ && "$architecture" =~ ^(amd64|arm64)$ \
      && "$version" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ \
      && "$digest" =~ ^[a-f0-9]{64}$ && -z "$extra" ]] || fail "Malformed release-lock.tsv row."
    key="$component,$architecture"
    [[ -z "${PINNED_VERSION[$key]:-}" ]] || fail "Duplicate release lock key: $key"
    PINNED_VERSION[$key]="$version"
    PINNED_DIGEST[$key]="$digest"
  done < "$DIST_DIR/release-lock.tsv"
  for component in caddy hysteria xray; do
    for architecture in amd64 arm64; do
      [[ -n "${PINNED_VERSION[$component,$architecture]:-}" ]] \
        || fail "Missing release lock key: $component,$architecture"
    done
  done
}

plan_caddyfile() {
  local recorded=""
  CADDY_ORIGINAL_SHA=""
  if [[ "$USE_EXISTING_CADDY" -eq 1 ]]; then
    [[ -f "$CADDYFILE" ]] || fail "--use-existing-caddy requires an existing Caddyfile."
    CADDY_ACTION=preserve
    return
  fi
  if [[ ! -e "$CADDYFILE" && ! -L "$CADDYFILE" ]]; then
    CADDY_ACTION=create
    return
  fi
  if [[ -f "$CADDYFILE" && ! -L "$CADDYFILE" ]]; then
    CADDY_ORIGINAL_SHA="$(file_sha256 "$CADDYFILE")"
    if cmp -s -- "$CADDYFILE" "$DIST_DIR/caddy/Caddyfile"; then
      CADDY_ACTION=reuse
      return
    fi
    if [[ -f "$CADDY_RECEIPT" && ! -L "$CADDY_RECEIPT" ]]; then
      read -r recorded < "$CADDY_RECEIPT" || true
    fi
    if [[ "$recorded" =~ ^[a-f0-9]{64}$ && "$CADDY_ORIGINAL_SHA" == "$recorded" ]]; then
      CADDY_ACTION=replace-managed
      return
    fi
  fi
  fail "Found an unmanaged Caddyfile ($CADDYFILE). Merge the rendered site snippet and apply it, then use --use-existing-caddy."
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dist-dir|--preflight-root|--arch|--asset-dir)
      [[ $# -ge 2 && -n "$2" && "$2" != --* ]] || fail "$1 requires a value."
      case "$1" in
        --dist-dir) DIST_DIR="$2" ;;
        --preflight-root) PREFLIGHT_ROOT="$2" ;;
        --arch) ARCH_OVERRIDE="$2" ;;
        --asset-dir) ASSET_DIR="$2" ;;
      esac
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
    --use-existing-caddy)
      USE_EXISTING_CADDY=1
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

if [[ "$DRY_RUN" -eq 0 && ( -n "$PREFLIGHT_ROOT" || -n "$ARCH_OVERRIDE" ) ]]; then
  fail "--preflight-root and --arch require --dry-run."
fi
[[ -z "$PREFLIGHT_ROOT" || -d "$PREFLIGHT_ROOT" ]] || fail "Preflight root is not a directory."
STATE_DIR="${PREFLIGHT_ROOT%/}/var/lib/edgeguard-proxy"
CADDYFILE="${PREFLIGHT_ROOT%/}/etc/caddy/Caddyfile"
CADDY_RECEIPT="$STATE_DIR/caddy-managed.sha256"

REQUIRED_FILES=(
  "release-info.txt"
  "release-lock.tsv"
  "bundle-files.sha256"
  "ops/install-caddy.py"
  "ops/install-state.py"
  "caddy/edgeguard-site-snippet.caddy"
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

ARCH="${ARCH_OVERRIDE:-$(uname -m)}"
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

declare -A PINNED_VERSION PINNED_DIGEST BUNDLE_HASH
load_release_lock
plan_caddyfile

CADDY_VER="${PINNED_VERSION[caddy,$HY2_ARCH]}"
HY2_VER="${PINNED_VERSION[hysteria,$HY2_ARCH]}"
XRAY_VER="${PINNED_VERSION[xray,$HY2_ARCH]}"
CADDY_ASSET="caddy_${CADDY_VER#v}_linux_${HY2_ARCH}.deb"

check_shared() {
  command -v caddy >/dev/null 2>&1 || fail "Shared Caddy is not installed."
  systemctl is-active --quiet caddy || fail "Shared Caddy is not active."
  command -v python3 >/dev/null 2>&1 || fail "Shared-route preflight requires Python 3."
  python3 "$DIST_DIR/ops/install-caddy.py" check-shared "$(command -v caddy)" "$DIST_DIR/caddy/edgeguard-site-snippet.caddy"
  echo "Shared route present on disk; verify the live TCP path with a client after deployment."
}

if [[ "${DRY_RUN}" -eq 1 ]]; then
  echo "[DRY-RUN] Verified all ${#REQUIRED_FILES[@]} rendered files under ${DIST_DIR}."
  echo "[DRY-RUN] Bundle source: ${SOURCE_COMMIT} (dirty=${SOURCE_DIRTY})."
  echo "[DRY-RUN] Target architecture: ${HY2_ARCH}; pinned caddy=${CADDY_VER}, hysteria=${HY2_VER}, xray=${XRAY_VER}."
  echo "[DRY-RUN] Assets: ${CADDY_ASSET}, hysteria-linux-${HY2_ARCH}, ${XRAY_ASSET}."
  echo "[DRY-RUN] Caddyfile action: ${CADDY_ACTION}; file: ${CADDYFILE}."
  if [[ -z "$PREFLIGHT_ROOT" ]]; then
    if [[ "$CADDY_ACTION" == "preserve" ]]; then
      check_shared
    elif command -v caddy >/dev/null 2>&1; then
      caddy adapt --config "$DIST_DIR/caddy/Caddyfile" --adapter caddyfile >/dev/null \
        || fail "Caddy configuration did not pass syntax adaptation."
    elif [[ "$SKIP_CADDY_INSTALL" -eq 1 ]]; then
      fail "Caddy is required by the selected install mode but was not found."
    fi
  else
    echo "[DRY-RUN] Filesystem fixture only: running services and active routes were not checked."
  fi
  echo "[DRY-RUN] Planned services: hysteria2-firewall, xray-fallback, sync-caddy-hysteria2-cert.timer, hysteria2."
  [[ "$CADDY_ACTION" == "preserve" ]] || echo "[DRY-RUN] Planned Caddy service restart."
  [[ "$WITH_MONITORING" -eq 0 ]] || echo "[DRY-RUN] Planned optional edgeguard-monitor.timer."
  echo "[DRY-RUN] Existing components are retained unless explicitly upgraded (upgrade_binaries=${UPGRADE_BINARIES})."
  echo "[DRY-RUN] No host changes were made."
  exit 0
fi

if [[ "${EUID}" -ne 0 ]]; then
  echo "ERROR: Please run as root (e.g., sudo bash scripts/install-server.sh)." >&2
  exit 1
fi

command -v flock >/dev/null || fail "Install util-linux (flock) first."
INSTALL_LOCK="/run/lock/edgeguard-proxy.install"
exec 9>"$INSTALL_LOCK"
flock -n 9 || fail "Another EdgeGuard install is in progress."
STAGING="$(mktemp -d /var/tmp/edgeguard-install.XXXXXXXX)"
BACKUP_ID=""
SERVICES_TOUCHED=0
FINISHED=0
PACKAGE_DEFAULT=""
CANDIDATE_CADDY="${BUNDLE_HASH[caddy/Caddyfile]}"
finish_install() {
  local rc=$? current=""
  trap - EXIT INT TERM
  set +e
  if [[ "$rc" -ne 0 && "$FINISHED" -eq 0 && "$BACKUP_ID" =~ ^[0-9]{8}T[0-9]{6}Z-[a-f0-9]{12}$ ]]; then
    local -a restore=(restore "$BACKUP_ID")
    [[ "$SERVICES_TOUCHED" -eq 1 ]] || restore+=(--files-only)
    if [[ "$CADDY_ACTION" != "preserve" ]]; then
      if [[ -f "$CADDYFILE" && ! -L "$CADDYFILE" ]]; then current="$(file_sha256 "$CADDYFILE")"; fi
      if [[ -L "$CADDYFILE" || ( -e "$CADDYFILE" && -z "$current" ) || ( -n "$current" && "$current" != "$CANDIDATE_CADDY" && "$current" != "$CADDY_ORIGINAL_SHA" && "$current" != "$PACKAGE_DEFAULT" ) ]]; then
        restore+=(--keep-caddyfile)
      fi
    fi
    echo "Install failed; restoring snapshot $BACKUP_ID." >&2
    if python3 "$DIST_DIR/ops/install-state.py" "${restore[@]}"; then
      echo "Managed state restored from $BACKUP_ID." >&2
    else
      echo "Automatic recovery incomplete. Inspect snapshot $BACKUP_ID before continuing." >&2
    fi
  fi
  # 路径由本进程的 mktemp 创建；只清理该私有暂存目录，绝不跟随链接或跨磁盘。
  if [[ "$STAGING" == /var/tmp/edgeguard-install.???????? && -d "$STAGING" && ! -L "$STAGING" && -O "$STAGING" ]]; then
    find "$STAGING" -xdev -depth \( -type f -o -type l -o -type d -empty \) -delete
  fi
  exit "$rc"
}
trap finish_install EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# 冻结已验证的文件并再次校验；正式步骤仅使用此副本。
SOURCE_INFO_SHA="$(file_sha256 "$DIST_DIR/release-info.txt")"
install -d -m 0700 "$STAGING/bundle"
(cd -- "$DIST_DIR" && tar -cf - -- release-info.txt bundle-files.sha256 "${!BUNDLE_HASH[@]}") \
  | tar --no-same-owner -xf - -C "$STAGING/bundle"
DIST_DIR="$STAGING/bundle"
[[ "$(file_sha256 "$DIST_DIR/release-info.txt")" == "$SOURCE_INFO_SHA" ]] || fail "Bundle changed during staging."
PINNED_VERSION=() PINNED_DIGEST=() BUNDLE_HASH=()
load_release_lock
plan_caddyfile

if [[ "$SKIP_CADDY_INSTALL" -eq 1 ]]; then
  command -v caddy >/dev/null 2>&1 || fail "Caddy is required by the selected install mode but was not found."
fi
if [[ "$USE_EXISTING_CADDY" -eq 1 ]]; then check_shared; fi

fetch_locked() {
  local component="$1" name="$2" url="$3" dest="$4" code="" rc=0 attempt
  if [[ -n "$ASSET_DIR" ]]; then
    [[ -f "$ASSET_DIR/$name" ]] || fail "Offline artifact not found: $name"
    cp -- "$ASSET_DIR/$name" "$dest"
  else
    for attempt in 1 2; do
      if code="$(curl --proto '=https' --proto-redir '=https' --connect-timeout 15 --max-time 300 \
            -fsSL -w '%{http_code}' "$url" -o "$dest")"; then break; else rc=$?; fi
      [[ "$attempt" == 1 ]] || fail "Could not fetch $name (curl=$rc, HTTP=$code)."
      if [[ "$code" == 429 ]]; then sleep 20
      elif [[ "$code" =~ ^5[0-9]{2}$ || "$rc" == 28 ]]; then sleep 2
      else fail "Could not fetch $name (curl=$rc, HTTP=$code)."; fi
    done
  fi
  [[ "$(file_sha256 "$dest")" == "${PINNED_DIGEST[$component,$HY2_ARCH]}" ]] \
    || fail "SHA-256 mismatch for locked $component artifact (architecture: $HY2_ARCH)."
}

echo "[1/8] Preparing required system tools and locked release artifacts..."
base_packages=()
for item in curl:curl unzip:unzip iptables:iptables openssl:openssl python3:python3 runuser:util-linux sysctl:procps; do
  command -v "${item%%:*}" >/dev/null || base_packages+=("${item#*:}")
done
if (( ${#base_packages[@]} )); then
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq ca-certificates "${base_packages[@]}"
fi
if [[ "$SKIP_CADDY_INSTALL" -eq 0 ]] && ! command -v caddy >/dev/null 2>&1; then
  fetch_locked caddy "$CADDY_ASSET" "https://github.com/caddyserver/caddy/releases/download/$CADDY_VER/$CADDY_ASSET" "$STAGING/caddy.deb"
  dpkg-deb -x "$STAGING/caddy.deb" "$STAGING/deb-root"
  CADDY_CHECK="$STAGING/deb-root/usr/bin/caddy"
  if [[ -f "$STAGING/deb-root/etc/caddy/Caddyfile" ]]; then PACKAGE_DEFAULT="$(file_sha256 "$STAGING/deb-root/etc/caddy/Caddyfile")"; fi
else
  CADDY_CHECK="$(command -v caddy)"
fi
if [[ ! -x /usr/local/bin/hysteria || "$UPGRADE_BINARIES" -eq 1 ]]; then
  fetch_locked hysteria "hysteria-linux-$HY2_ARCH" "https://github.com/HyNetworks/hysteria/releases/download/app/$HY2_VER/hysteria-linux-$HY2_ARCH" "$STAGING/hysteria"
  chmod 0755 "$STAGING/hysteria"
  "$STAGING/hysteria" version >/dev/null
fi
if [[ ! -x /usr/local/bin/xray || "$UPGRADE_BINARIES" -eq 1 ]]; then
  fetch_locked xray "$XRAY_ASSET" "https://github.com/XTLS/Xray-core/releases/download/$XRAY_VER/$XRAY_ASSET" "$STAGING/xray.zip"
  unzip -q "$STAGING/xray.zip" xray geoip.dat geosite.dat -d "$STAGING"
fi

echo "[2/8] Checking candidate Caddy and Xray configurations before changing managed files..."
id -u hysteria >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin hysteria
id -u xray >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin xray
chmod 0711 "$STAGING"
install -d -m 0700 "$STAGING/caddy-check"
if [[ "$CADDY_ACTION" != "preserve" ]]; then
  python3 "$DIST_DIR/ops/install-caddy.py" validate "$CADDY_CHECK" "$DIST_DIR/caddy/Caddyfile" "$STAGING/caddy-check"
fi
install -d -m 0750 -o root -g xray "$STAGING/xray-check"
install -m 0640 -o root -g xray "$DIST_DIR/xray/config.json" "$STAGING/xray-check/config.json"
XRAY_CHECK=/usr/local/bin/xray
XRAY_ASSETS=/usr/local/share/xray
if [[ -f "$STAGING/xray" ]]; then
  XRAY_CHECK="$STAGING/xray-check/xray"
  XRAY_ASSETS="$STAGING/xray-check"
  install -m 0755 "$STAGING/xray" "$XRAY_CHECK"
  install -m 0644 "$STAGING/geoip.dat" "$STAGING/geosite.dat" "$XRAY_ASSETS/"
fi
runuser -u xray -- env XRAY_LOCATION_ASSET="$XRAY_ASSETS" "$XRAY_CHECK" run -test -config "$STAGING/xray-check/config.json" >/dev/null

echo "[3/8] Snapshotting managed files, sysctls and units..."
plan_caddyfile
snap=(snapshot --bundle "$DIST_DIR")
[[ "$USE_EXISTING_CADDY" -eq 0 ]] || snap+=(--shared-caddy)
[[ "$WITH_MONITORING" -eq 0 ]] || snap+=(--with-monitoring)
BACKUP_ID="$(python3 "$DIST_DIR/ops/install-state.py" "${snap[@]}")"
[[ "$BACKUP_ID" =~ ^[0-9]{8}T[0-9]{6}Z-[a-f0-9]{12}$ ]] || fail "Could not create a complete private snapshot."
echo "Snapshot: $BACKUP_ID"
if [[ -f "$STAGING/caddy.deb" ]]; then
  if [[ "$CADDY_ACTION" == "create" && ( -e "$CADDYFILE" || -L "$CADDYFILE" ) ]]; then fail "Caddyfile appeared before package installation."; fi
  SERVICES_TOUCHED=1
  DEBIAN_FRONTEND=noninteractive apt-get -o Dpkg::Options::=--force-confold install -y -qq "$STAGING/caddy.deb"
fi

echo "[4/8] Installing validated binaries and configuration..."
if [[ "$CADDY_ACTION" != "preserve" ]]; then
  if [[ ! -d /var/log/caddy ]]; then install -d -o caddy -g caddy -m 0750 /var/log/caddy; fi
  python3 "$DIST_DIR/ops/install-caddy.py" publish "$DIST_DIR/caddy/Caddyfile" "$CADDY_ACTION" "$CANDIDATE_CADDY" \
    --old "$CADDY_ORIGINAL_SHA" --package-default "$PACKAGE_DEFAULT"
fi
if [[ -f "$STAGING/hysteria" ]]; then install -m 0755 "$STAGING/hysteria" /usr/local/bin/hysteria; fi
if [[ -f "$STAGING/xray" ]]; then
  install -m 0755 "$STAGING/xray" /usr/local/bin/xray
  install -d -m 0755 /usr/local/share/xray
  install -m 0644 "$STAGING/geoip.dat" "$STAGING/geosite.dat" /usr/local/share/xray/
fi
# 先用原有 ExecStop 撤去旧端口规则，再替换对应的脚本。
if systemctl is-active --quiet hysteria2-firewall && ! cmp -s -- "$DIST_DIR/firewall/hysteria2-firewall-remove" /usr/local/sbin/hysteria2-firewall-remove; then
  SERVICES_TOUCHED=1
  systemctl stop hysteria2-firewall
fi

echo "[5/8] Applying only the sysctls managed by EdgeGuard..."
for conf in 99-hysteria2-udp.conf 99-tcp-bbr.conf; do
  install -m 0644 "$DIST_DIR/sysctl/$conf" "/etc/sysctl.d/$conf"
  sysctl -p "/etc/sysctl.d/$conf" >/dev/null
done

echo "[6/8] Installing service inputs and units..."
install -d -m 0755 /var/www/edgeguard-masq /etc/hysteria2 /usr/local/etc/xray
install -m 0644 "$DIST_DIR/caddy/www/index.html" /var/www/edgeguard-masq/index.html
install -m 0644 "$DIST_DIR/caddy/www/robots.txt" /var/www/edgeguard-masq/robots.txt
install -o root -g xray -m 0640 "$DIST_DIR/xray/config.json" /usr/local/etc/xray/config.json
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

echo "[7/8] Activating services..."
SERVICES_TOUCHED=1
systemctl daemon-reload
systemctl enable --now xray-fallback hysteria2-firewall sync-caddy-hysteria2-cert.timer
if [[ "$CADDY_ACTION" != "preserve" ]]; then systemctl enable --now caddy; fi
if [[ "$WITH_MONITORING" -eq 1 ]]; then
  systemctl enable --now edgeguard-monitor.timer
  systemctl restart edgeguard-monitor.timer
fi
systemctl restart hysteria2-firewall xray-fallback
if [[ "$CADDY_ACTION" != "preserve" ]]; then systemctl restart caddy; fi
CERT_READY=0
for _ in $(seq 1 30); do
  if output="$(/usr/local/sbin/sync-caddy-hysteria2-cert.sh)" && [[ "$output" == *"Synced"* || "$output" == *"up-to-date"* ]]; then
    CERT_READY=1
    break
  fi
  sleep 2
done
[[ "$CERT_READY" == 1 ]] || fail "Certificate sync did not complete within 60 seconds."
systemctl enable --now hysteria2
systemctl restart hysteria2

echo "[8/8] Checking services and recording the validated bundle..."
SERVICES_TO_CHECK=(caddy xray-fallback hysteria2-firewall hysteria2 sync-caddy-hysteria2-cert.timer)
[[ "$WITH_MONITORING" == 0 ]] || SERVICES_TO_CHECK+=(edgeguard-monitor.timer)
for svc in "${SERVICES_TO_CHECK[@]}"; do
  systemctl is-active --quiet "$svc" || fail "Service did not activate: $svc"
  printf "  %-34s : active\n" "$svc"
done
install -m 0600 "$DIST_DIR/release-info.txt" "$STATE_DIR/release-info.txt"
if [[ "$CADDY_ACTION" != "preserve" ]]; then
  python3 "$DIST_DIR/ops/install-caddy.py" register "$CANDIDATE_CADDY"
fi
FINISHED=1
echo "Service checks passed. Validate both client paths; systemd status does not verify forwarding."
echo "Rollback: sudo flock -n $INSTALL_LOCK python3 $STATE_DIR/backups/$BACKUP_ID/restore.py restore $BACKUP_ID"
