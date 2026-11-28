#!/usr/bin/env bash
# EdgeGuard-Proxy Server Operational Healthcheck (Read-Only, Zero Secret Output)
# Checks systemd units, RAM usage, TLS cert expiry, sysctl UDP/BBR, iptables port-hop counters,
# Xray fallback (WS or XHTTP) errors, and masquerade root/anti-probe HTTP behavior.
set -euo pipefail

DOMAIN=""
HOURS=24
JSON_MODE=0

usage() {
  cat <<'EOF'
Usage: sudo bash scripts/healthcheck-server.sh [OPTIONS]

Options:
  --domain <fqdn>   Domain to probe TLS cert & HTTPS masquerade (auto-detected from /etc/hysteria2/certs if omitted)
  --hours <int>     Lookback window in hours for Xray & Caddy fallback checks (default: 24)
  --json            Emit machine-readable JSON summary
  -h, --help        Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --domain)
      DOMAIN="$2"
      shift 2
      ;;
    --hours)
      HOURS="$2"
      shift 2
      ;;
    --json)
      JSON_MODE=1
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

if [[ -z "${DOMAIN}" && -d /etc/hysteria2/certs ]]; then
  first_crt="$(find /etc/hysteria2/certs -maxdepth 1 -type f -name '*.crt' 2>/dev/null | head -n 1 || true)"
  if [[ -n "${first_crt}" ]]; then
    DOMAIN="$(basename "${first_crt}" .crt)"
  fi
fi

FAILURES=0

check_service() {
  local svc="$1"
  local state
  state="$(systemctl is-active "${svc}" 2>/dev/null || true)"
  [[ -z "${state}" ]] && state="inactive"
  if [[ "${state}" != "active" ]]; then
    FAILURES=$((FAILURES + 1))
  fi
  printf "%s" "${state}"
}

get_mem_mb() {
  local svc="$1"
  local raw
  raw="$(systemctl show -p MemoryCurrent --value "${svc}" 2>/dev/null || echo 0)"
  python3 -c "v=int('${raw}') if '${raw}'.isdigit() else 0; v=v if v < (1 << 60) else 0; print(round(v/1048576, 1))"
}

ST_CADDY="$(check_service caddy)"
ST_HY2="$(check_service hysteria2)"
ST_XRAY="$(check_service xray-fallback)"
ST_FW="$(check_service hysteria2-firewall)"
ST_TIMER="$(check_service sync-caddy-hysteria2-cert.timer)"

MEM_CADDY="$(get_mem_mb caddy)"
MEM_HY2="$(get_mem_mb hysteria2)"
MEM_XRAY="$(get_mem_mb xray-fallback)"

RMEM_MAX="$(sysctl -n net.core.rmem_max 2>/dev/null || echo 0)"
WMEM_MAX="$(sysctl -n net.core.wmem_max 2>/dev/null || echo 0)"
TCP_CC="$(sysctl -n net.ipv4.tcp_congestion_control 2>/dev/null || echo unknown)"

CERT_DAYS="-1"
if [[ -n "${DOMAIN}" && -f "/etc/hysteria2/certs/${DOMAIN}.crt" ]]; then
  END_DATE="$(openssl x509 -in "/etc/hysteria2/certs/${DOMAIN}.crt" -noout -enddate 2>/dev/null | cut -d= -f2 || true)"
  if [[ -n "${END_DATE}" ]]; then
    CERT_DAYS="$(python3 - "${END_DATE}" <<'PYEOF'
import datetime, sys
dt = datetime.datetime.strptime(sys.argv[1].strip(), "%b %d %H:%M:%S %Y %Z").replace(tzinfo=datetime.timezone.utc)
now = datetime.datetime.now(datetime.timezone.utc)
print(int((dt - now).total_seconds() // 86400))
PYEOF
)"
    if [[ "${CERT_DAYS}" -lt 7 ]]; then
      FAILURES=$((FAILURES + 1))
    fi
  fi
fi

XRAY_ERRS="$(journalctl -u xray-fallback --since "${HOURS} hours ago" --no-pager 2>/dev/null | awk '/xray\[/ && (/\[(Error|Fatal)\]/ || /Failed to start/) {c++} END {print c+0}')"
UDP_RCVBUF_ERRS="$(nstat -az UdpRcvbufErrors 2>/dev/null | awk '/UdpRcvbufErrors/{print $2}' || echo 0)"
[[ -z "${UDP_RCVBUF_ERRS}" ]] && UDP_RCVBUF_ERRS="0"
NAT_HOPS="$(iptables -t nat -L PREROUTING -v -n 2>/dev/null | awk '/REDIRECT.*udp/{sum+=$1} END{print sum+0}')"

FALLBACK_TRANSPORT="unknown"
FALLBACK_MODE="unknown"
FALLBACK_PATH=""
if [[ -r /usr/local/etc/xray/config.json ]]; then
  XRAY_META="$(python3 - <<'PYEOF' 2>/dev/null || true
import json
cfg = json.load(open('/usr/local/etc/xray/config.json', encoding='utf-8'))
ss = cfg['inbounds'][0].get('streamSettings', {})
net = ss.get('network', 'unknown')
mode = net
path = ''
if net == 'ws':
    path = ss.get('wsSettings', {}).get('path', '')
    mode = 'ws'
elif net == 'xhttp':
    xs = ss.get('xhttpSettings', {})
    path = xs.get('path', '')
    mode = xs.get('mode', 'auto')
print(f"{net}\t{mode}\t{path}")
PYEOF
)"
  if [[ -n "${XRAY_META}" ]]; then
    IFS=$'\t' read -r FALLBACK_TRANSPORT FALLBACK_MODE FALLBACK_PATH <<< "${XRAY_META}"
  fi
fi

ROOT_HTTP="skipped"
WS_PLAIN_HTTP="skipped"
FALLBACK_TAKES="0"

if [[ -n "${DOMAIN}" ]]; then
  ROOT_HTTP="$(curl -sS --max-time 8 -o /dev/null -w '%{http_code}' "https://${DOMAIN}/" 2>/dev/null || true)"
  [[ -z "${ROOT_HTTP}" ]] && ROOT_HTTP="000"
  if [[ "${ROOT_HTTP}" != "200" ]]; then
    FAILURES=$((FAILURES + 1))
  fi
  if [[ -n "${FALLBACK_PATH}" ]]; then
    WS_PLAIN_HTTP="$(curl -sS --max-time 8 -o /dev/null -w '%{http_code}' "https://${DOMAIN}${FALLBACK_PATH}" 2>/dev/null || true)"
    [[ -z "${WS_PLAIN_HTTP}" ]] && WS_PLAIN_HTTP="000"
    if [[ -r /var/log/caddy/access.log ]]; then
      FALLBACK_TAKES="$(python3 - "${FALLBACK_PATH}" "${HOURS}" <<'PYEOF'
import json, sys, time
fb_path, hours = sys.argv[1].rstrip("/"), int(sys.argv[2])
cutoff = time.time() - hours * 3600
hits = 0
with open("/var/log/caddy/access.log", "r", encoding="utf-8", errors="ignore") as f:
    for line in f:
        if fb_path not in line:
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        req_uri = str(d.get("request", {}).get("uri", ""))
        if not (req_uri == fb_path or req_uri.startswith(fb_path + "/") or req_uri.startswith(fb_path + "?")):
            continue
        if float(d.get("ts", 0)) < cutoff:
            continue
        if float(d.get("duration", 0)) > 5 or int(d.get("size", 0)) > 10000:
            hits += 1
print(hits)
PYEOF
)"
    fi
  fi
fi

if [[ "${JSON_MODE}" -eq 1 ]]; then
  python3 - "${ST_CADDY}" "${ST_HY2}" "${ST_XRAY}" "${ST_FW}" "${ST_TIMER}" \
    "${MEM_CADDY}" "${MEM_HY2}" "${MEM_XRAY}" "${RMEM_MAX}" "${WMEM_MAX}" "${TCP_CC}" \
    "${CERT_DAYS}" "${XRAY_ERRS}" "${UDP_RCVBUF_ERRS}" "${NAT_HOPS}" \
    "${ROOT_HTTP}" "${WS_PLAIN_HTTP}" "${FALLBACK_TAKES}" "${FAILURES}" "${FALLBACK_TRANSPORT}" "${FALLBACK_MODE}" <<'PYEOF'
import json, sys
a = sys.argv[1:]
print(json.dumps({
    "services": {
        "caddy": {"status": a[0], "ram_mb": float(a[5])},
        "hysteria2": {"status": a[1], "ram_mb": float(a[6])},
        "xray-fallback": {"status": a[2], "ram_mb": float(a[7])},
        "hysteria2-firewall": {"status": a[3]},
        "sync-caddy-hysteria2-cert.timer": {"status": a[4]},
    },
    "sysctl": {"rmem_max": int(a[8]), "wmem_max": int(a[9]), "tcp_congestion_control": a[10]},
    "fallback_transport": a[19],
    "fallback_mode": a[20],
    "tls_cert_days_remaining": int(a[11]),
    "xray_errors_in_window": int(a[12]),
    "kernel_udp_rcvbuf_errors": int(a[13]),
    "iptables_nat_port_hop_packets": int(a[14]),
    "masquerade_root_http": a[15],
    "ws_plain_get_http": a[16],
    "real_fallback_sessions_in_window": int(a[17]),
    "healthy": int(a[18]) == 0,
}, indent=2))
PYEOF
else
  echo "=== EdgeGuard-Proxy Server Healthcheck ==="
  printf "  %-32s : %-8s (RAM=%s MB)\n" "caddy" "${ST_CADDY}" "${MEM_CADDY}"
  printf "  %-32s : %-8s (RAM=%s MB)\n" "hysteria2" "${ST_HY2}" "${MEM_HY2}"
  printf "  %-32s : %-8s (RAM=%s MB, transport=%s/%s)\n" "xray-fallback" "${ST_XRAY}" "${MEM_XRAY}" "${FALLBACK_TRANSPORT}" "${FALLBACK_MODE}"
  printf "  %-32s : %-8s\n" "hysteria2-firewall" "${ST_FW}"
  printf "  %-32s : %-8s\n" "sync-caddy-hysteria2-cert.timer" "${ST_TIMER}"
  echo "  Sysctl           : rmem_max=${RMEM_MAX}, wmem_max=${WMEM_MAX}, tcp_cc=${TCP_CC}"
  echo "  TLS Cert Expiry  : ${CERT_DAYS} day(s) remaining"
  echo "  UDP RcvbufErrors : ${UDP_RCVBUF_ERRS} | NAT Port-Hop Packets: ${NAT_HOPS}"
  echo "  Last ${HOURS}h Fallback: xray_errors=${XRAY_ERRS}, real_failover_sessions=${FALLBACK_TAKES}"
  echo "  Masquerade Probe : GET / -> HTTP ${ROOT_HTTP} | plain GET fallback-path -> HTTP ${WS_PLAIN_HTTP}"
  if [[ "${FAILURES}" -eq 0 ]]; then
    echo "OVERALL STATUS: HEALTHY"
  else
    echo "OVERALL STATUS: DEGRADED (${FAILURES} check(s) failed)"
  fi
fi

[[ "${FAILURES}" -eq 0 ]]
