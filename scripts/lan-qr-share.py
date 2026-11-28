#!/usr/bin/env python3
"""EdgeGuard-Proxy Ephemeral LAN QR-Code Profile Share Server (100% Offline, Stdlib-Only).

Serves a single rendered `dist/client/...` YAML profile directly over your local
Wi-Fi / LAN for effortless iPad / iPhone / Android import without uploading private
credentials to any cloud, chat app, or third-party subscription converter.

Security & Privacy Design:
  - Strictly binds ONLY to an RFC 1918 private LAN IPv4 (refuses 0.0.0.0 and public IPs).
  - Avoids Clash/Mihomo TUN adapters (198.18.0.0/15) during LAN IP auto-detection.
  - Protects the profile behind a 192-bit cryptographically random one-time URL token
    verified via constant-time `hmac.compare_digest`.
  - Self-destructs immediately after 1 successful download (default `--max-downloads 1`)
    OR when the hard auto-shutdown timer expires (default `--timeout 60` seconds).
  - Pure-Python ISO/IEC 18004 QR Code encoder (zero third-party pip packages required).
"""

import argparse
import hmac
import ipaddress
import os
import re
import secrets
import socket
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PROFILE_SHORTCUTS = {
    "ios": Path("dist/client/ios-clash-mi/clashmi-ios.yaml"),
    "android": Path("dist/client/android-flclash/flclash-android.yaml"),
    "windows": Path("dist/client/windows-clash-verge/profile.yaml"),
    "macos": Path("dist/client/macos-clash-verge/profile.yaml"),
    "linux": Path("dist/client/linux-clash-verge/profile.yaml"),
    "singbox-mobile": Path("dist/client/sing-box/mobile-tun.json"),
    "singbox-desktop": Path("dist/client/sing-box/desktop-tun.json"),
}

# ==============================================================================
# Pure-Python ISO/IEC 18004 QR Code Encoder (Byte Mode, ECC Level L, V1-V15)
# ==============================================================================
# Table: version -> (total_data_cw, ec_cw_per_block, g1_blocks, g1_data_cw, g2_blocks, g2_data_cw, rem_bits)
_QR_V_TABLE_L: dict[int, tuple[int, int, int, int, int, int, int]] = {
    1: (19, 7, 1, 19, 0, 0, 0),
    2: (34, 10, 1, 34, 0, 0, 7),
    3: (55, 15, 1, 55, 0, 0, 7),
    4: (80, 20, 1, 80, 0, 0, 7),
    5: (108, 26, 1, 108, 0, 0, 7),
    6: (136, 18, 2, 68, 0, 0, 7),
    7: (156, 20, 2, 78, 0, 0, 0),
    8: (194, 24, 2, 97, 0, 0, 0),
    9: (232, 30, 2, 116, 0, 0, 0),
    10: (274, 18, 2, 68, 2, 69, 0),
    11: (324, 20, 4, 81, 0, 0, 0),
    12: (370, 24, 2, 92, 2, 93, 0),
    13: (428, 26, 4, 107, 0, 0, 0),
    14: (461, 30, 3, 115, 1, 116, 3),
    15: (523, 22, 5, 87, 1, 88, 3),
}

_QR_ALIGNMENT_CENTERS: dict[int, list[int]] = {
    1: [],
    2: [6, 18],
    3: [6, 22],
    4: [6, 26],
    5: [6, 30],
    6: [6, 34],
    7: [6, 22, 38],
    8: [6, 24, 42],
    9: [6, 26, 46],
    10: [6, 28, 50],
    11: [6, 30, 54],
    12: [6, 32, 58],
    13: [6, 34, 62],
    14: [6, 26, 46, 66],
    15: [6, 26, 48, 70],
}


def _gf_mul(a: int, b: int) -> int:
    """Multiply two elements in GF(256) with primitive polynomial 0x11D."""
    res = 0
    for _ in range(8):
        if b & 1:
            res ^= a
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x1D
        b >>= 1
    return res


def _rs_generator(degree: int) -> list[int]:
    poly = [1]
    root = 1
    for _ in range(degree):
        nxt = [0] * (len(poly) + 1)
        for i, coeff in enumerate(poly):
            nxt[i] ^= coeff
            nxt[i + 1] ^= _gf_mul(coeff, root)
        poly = nxt
        root = _gf_mul(root, 2)
    return poly


def _rs_compute_remainder(data: list[int], ec_count: int) -> list[int]:
    gen = _rs_generator(ec_count)
    rem = [0] * ec_count
    for byte in data:
        factor = byte ^ rem[0]
        rem = rem[1:] + [0]
        for i in range(ec_count):
            rem[i] ^= _gf_mul(gen[i + 1], factor)
    return rem


def _qr_format_bits(mask: int) -> int:
    # ECC Level L indicator = 0b01
    data = (0b01 << 3) | mask
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return ((data << 10) | rem) ^ 0x5412


def _qr_version_bits(version: int) -> int:
    rem = version
    for _ in range(12):
        rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
    return (version << 12) | rem


def _select_qr_version(byte_len: int) -> int:
    for ver in range(1, 16):
        total_data_cw = _QR_V_TABLE_L[ver][0]
        count_bits = 8 if ver <= 9 else 16
        capacity_bits = total_data_cw * 8
        needed_bits = 4 + count_bits + byte_len * 8
        if needed_bits <= capacity_bits:
            return ver
    raise ValueError(f"Payload too long for QR Version 1-15 ({byte_len} bytes; max 520 bytes).")


def _encode_qr_codewords(payload: bytes, version: int) -> list[int]:
    total_data_cw, ec_cw, g1_blocks, g1_cw, g2_blocks, g2_cw, _ = _QR_V_TABLE_L[version]
    count_bits = 8 if version <= 9 else 16
    bits: list[int] = []

    def append_bits(val: int, length: int) -> None:
        for shift in range(length - 1, -1, -1):
            bits.append((val >> shift) & 1)

    # Byte mode indicator = 0100
    append_bits(0b0100, 4)
    append_bits(len(payload), count_bits)
    for b in payload:
        append_bits(b, 8)

    cap_bits = total_data_cw * 8
    # Terminator (up to 4 zero bits)
    term = min(4, cap_bits - len(bits))
    bits.extend([0] * term)
    # Pad to byte boundary
    while len(bits) % 8 != 0:
        bits.append(0)

    data_cw: list[int] = []
    for i in range(0, len(bits), 8):
        byte_val = 0
        for bit in bits[i : i + 8]:
            byte_val = (byte_val << 1) | bit
        data_cw.append(byte_val)

    pad_bytes = (0xEC, 0x11)
    pad_idx = 0
    while len(data_cw) < total_data_cw:
        data_cw.append(pad_bytes[pad_idx % 2])
        pad_idx += 1

    # Split into RS blocks
    data_blocks: list[list[int]] = []
    ec_blocks: list[list[int]] = []
    offset = 0
    for count, size in ((g1_blocks, g1_cw), (g2_blocks, g2_cw)):
        for _ in range(count):
            blk = data_cw[offset : offset + size]
            offset += size
            data_blocks.append(blk)
            ec_blocks.append(_rs_compute_remainder(blk, ec_cw))

    # Interleave data codewords, then EC codewords
    interleaved: list[int] = []
    max_data_len = max(len(b) for b in data_blocks)
    for i in range(max_data_len):
        for blk in data_blocks:
            if i < len(blk):
                interleaved.append(blk[i])
    for i in range(ec_cw):
        for blk in ec_blocks:
            interleaved.append(blk[i])
    return interleaved


def _mask_condition(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask == 5:
        return ((r * c) % 2) + ((r * c) % 3) == 0
    if mask == 6:
        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
    return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0


def _penalty_score(mat: list[list[int]]) -> int:
    size = len(mat)
    score = 0

    # Rule 1: runs of 5+ identical modules in rows/cols
    for line in mat:
        run_color = line[0]
        run_len = 1
        for cell in line[1:]:
            if cell == run_color:
                run_len += 1
            else:
                if run_len >= 5:
                    score += 3 + (run_len - 5)
                run_color = cell
                run_len = 1
        if run_len >= 5:
            score += 3 + (run_len - 5)

    for c in range(size):
        run_color = mat[0][c]
        run_len = 1
        for r in range(1, size):
            cell = mat[r][c]
            if cell == run_color:
                run_len += 1
            else:
                if run_len >= 5:
                    score += 3 + (run_len - 5)
                run_color = cell
                run_len = 1
        if run_len >= 5:
            score += 3 + (run_len - 5)

    # Rule 2: 2x2 blocks of same color
    for r in range(size - 1):
        for c in range(size - 1):
            v = mat[r][c]
            if v == mat[r][c + 1] == mat[r + 1][c] == mat[r + 1][c + 1]:
                score += 3

    # Rule 3: finder-like patterns in rows/cols
    p1 = [1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0]
    p2 = [0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1]
    for r in range(size):
        row = mat[r]
        for c in range(size - 10):
            seg = row[c : c + 11]
            if seg == p1 or seg == p2:
                score += 40
    for c in range(size):
        col = [mat[r][c] for r in range(size)]
        for r in range(size - 10):
            seg = col[r : r + 11]
            if seg == p1 or seg == p2:
                score += 40

    # Rule 4: dark module ratio balance
    dark = sum(sum(row) for row in mat)
    total = size * size
    k = abs(dark * 20 - total * 10) // total
    score += k * 10
    return score


def generate_qr_matrix(text: str) -> list[list[int]]:
    """Encode UTF-8 string into an ISO/IEC 18004 QR Code matrix (1=dark, 0=light)."""
    payload = text.encode("utf-8")
    version = _select_qr_version(len(payload))
    size = version * 4 + 17
    codewords = _encode_qr_codewords(payload, version)
    rem_bits = _QR_V_TABLE_L[version][6]

    data_bits: list[int] = []
    for cw in codewords:
        for shift in range(7, -1, -1):
            data_bits.append((cw >> shift) & 1)
    data_bits.extend([0] * rem_bits)

    base = [[0] * size for _ in range(size)]
    is_func = [[False] * size for _ in range(size)]

    def set_func(r: int, c: int, val: int) -> None:
        if 0 <= r < size and 0 <= c < size:
            base[r][c] = val
            is_func[r][c] = True

    # 1. Timing patterns
    for i in range(size):
        set_func(6, i, 1 if i % 2 == 0 else 0)
        set_func(i, 6, 1 if i % 2 == 0 else 0)

    # 2. Finder patterns + separators
    for fr, fc in ((3, 3), (3, size - 4), (size - 4, 3)):
        for dr in range(-4, 5):
            for dc in range(-4, 5):
                dist = max(abs(dr), abs(dc))
                val = 1 if (dist != 2 and dist != 4) else 0
                set_func(fr + dr, fc + dc, val)

    # 3. Alignment patterns
    centers = _QR_ALIGNMENT_CENTERS[version]
    for i, ar in enumerate(centers):
        for j, ac in enumerate(centers):
            if (i == 0 and j == 0) or (i == 0 and j == len(centers) - 1) or (i == len(centers) - 1 and j == 0):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    val = 1 if max(abs(dr), abs(dc)) != 1 else 0
                    set_func(ar + dr, ac + dc, val)

    # 4. Reserve format information areas + dark module (skip timing pattern row/col 6!)
    for i in range(9):
        if i == 6:
            continue
        set_func(8, i, 0)
        set_func(i, 8, 0)
    for i in range(8):
        set_func(8, size - 1 - i, 0)
        set_func(size - 1 - i, 8, 0)
    set_func(size - 8, 8, 1)  # Fixed dark module

    # 5. Version information blocks (V7+)
    if version >= 7:
        vbits = _qr_version_bits(version)
        for i in range(18):
            bit = (vbits >> i) & 1
            a = size - 11 + (i % 3)
            b = i // 3
            set_func(a, b, bit)
            set_func(b, a, bit)

    # 6. Place data codewords in zigzag order
    bit_idx = 0
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not is_func[r][c]:
                    base[r][c] = data_bits[bit_idx] if bit_idx < len(data_bits) else 0
                    bit_idx += 1
        upward = not upward
        col -= 2
    if bit_idx != len(data_bits):
        raise RuntimeError(f"QR bit placement mismatch for V{version}: placed={bit_idx}, expected={len(data_bits)}")

    # 7. Evaluate all 8 masks and apply format bits
    def apply_format(mat: list[list[int]], mask: int) -> None:
        fbits = _qr_format_bits(mask)
        # Top-left vertical/horizontal
        for i in range(6):
            mat[i][8] = (fbits >> i) & 1
        mat[7][8] = (fbits >> 6) & 1
        mat[8][8] = (fbits >> 7) & 1
        mat[8][7] = (fbits >> 8) & 1
        for i in range(9, 15):
            mat[8][14 - i] = (fbits >> i) & 1
        # Top-right & bottom-left
        for i in range(8):
            mat[8][size - 1 - i] = (fbits >> i) & 1
        for i in range(8, 15):
            mat[size - 15 + i][8] = (fbits >> i) & 1
        mat[size - 8][8] = 1

    best_mat: list[list[int]] | None = None
    best_score = 10**9
    for mask in range(8):
        cand = [row[:] for row in base]
        for r in range(size):
            for c in range(size):
                if not is_func[r][c] and _mask_condition(mask, r, c):
                    cand[r][c] ^= 1
        apply_format(cand, mask)
        sc = _penalty_score(cand)
        if sc < best_score:
            best_score = sc
            best_mat = cand

    assert best_mat is not None
    return best_mat


def render_qr_terminal(matrix: list[list[int]], ascii_only: bool = False, invert: bool = False, border: int = 4) -> str:
    """Render QR matrix as compact Unicode half-blocks or pure ASCII with ISO quiet zone."""
    size = len(matrix)
    padded_w = size + border * 2
    grid = [[0] * padded_w for _ in range(border)]
    for row in matrix:
        grid.append([0] * border + row + [0] * border)
    grid.extend([[0] * padded_w for _ in range(border)])

    if ascii_only:
        # Match Unicode dark-terminal polarity by default (light quiet zone = `##`, dark module = `  `).
        # Pass `--invert` for light-background terminals.
        dark_tok = "##" if invert else "  "
        light_tok = "  " if invert else "##"
        return "\n".join("".join(dark_tok if cell else light_tok for cell in row) for row in grid)

    # Compact 2-rows-per-line rendering using Unicode half blocks.
    # Default polarity paints light modules (0) as bright foreground (`█`) and dark modules (1)
    # as terminal background (` `), producing standard dark-on-light QR on dark terminals.
    # Pass `--invert` for light-background terminals.
    lines: list[str] = []
    h = len(grid)
    for r in range(0, h, 2):
        top = grid[r]
        bot = grid[r + 1] if r + 1 < h else [0] * padded_w
        chars: list[str] = []
        for t, b in zip(top, bot):
            if invert:
                t, b = 1 - t, 1 - b
            if t == 0 and b == 0:
                chars.append("█")
            elif t == 0 and b == 1:
                chars.append("▀")
            elif t == 1 and b == 0:
                chars.append("▄")
            else:
                chars.append(" ")
        lines.append("".join(chars))
    return "\n".join(lines)


# ==============================================================================
# Strict LAN-Only Binding & Ephemeral One-Time HTTP Server
# ==============================================================================
RFC1918_NETS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)


def is_rfc1918_ipv4(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return ip.version == 4 and any(ip in net for net in RFC1918_NETS)


def validate_bind_ip(ip_str: str, allow_loopback: bool = False) -> str:
    """Refuse 0.0.0.0, public IPs, FakeIP/TUN 198.18.0.0/15, and link-local addresses."""
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError as exc:
        raise ValueError(f"Invalid IPv4 bind address: {ip_str}") from exc
    if ip.version != 4:
        raise ValueError(f"Only private IPv4 LAN addresses are permitted, got: {ip_str}")
    if allow_loopback and str(ip) == "127.0.0.1":
        return "127.0.0.1"
    if not is_rfc1918_ipv4(str(ip)):
        raise ValueError(
            f"Refusing to bind to non-LAN IP `{ip_str}`. "
            "Only RFC 1918 private LAN IPv4 addresses (10/8, 172.16/12, 192.168/16) are allowed."
        )
    return str(ip)


def stdout_supports_unicode_blocks(stream: object | None = None) -> bool:
    """Return True if the output stream encoding can render Unicode half-block glyphs (`█▀▄`)."""
    target = sys.stdout if stream is None else stream
    enc = getattr(target, "encoding", None) or "utf-8"
    try:
        "█▀▄".encode(enc)
        return True
    except (UnicodeEncodeError, LookupError):
        return False


def rank_lan_ipv4_candidates(routed_ips: list[str], passive_ips: list[str]) -> list[str]:
    """Rank RFC 1918 LAN IPv4 candidates so real routed host IPs beat `.1` virtual bridges."""
    ordered: list[tuple[str, bool]] = []
    seen: set[str] = set()
    for ip_s in routed_ips:
        if is_rfc1918_ipv4(ip_s) and ip_s not in seen:
            seen.add(ip_s)
            ordered.append((ip_s, True))
    for ip_s in passive_ips:
        if is_rfc1918_ipv4(ip_s) and ip_s not in seen:
            seen.add(ip_s)
            ordered.append((ip_s, False))

    def sort_key(item: tuple[str, bool]) -> tuple[int, int, int, str]:
        ip_s, is_routed = item
        last_octet = int(ip_s.rsplit(".", 1)[1])
        # Virtual host-only adapters (VMware VMnet1/8, VirtualBox, WSL, Docker) almost always end in .1
        is_virtual_gw_like = 1 if last_octet in (1, 254) else 0
        subnet_rank = 0 if ip_s.startswith("192.168.") else (1 if ip_s.startswith("10.") else 2)
        return (is_virtual_gw_like, 0 if is_routed else 1, subnet_rank, ip_s)

    return [ip_s for ip_s, _ in sorted(ordered, key=sort_key)]


def detect_lan_ipv4_candidates() -> list[str]:
    """Detect local RFC 1918 LAN IPv4 addresses offline without touching TUN 198.18/15."""
    routed: list[str] = []
    passive: list[str] = []

    # 1. Offline UDP route lookup toward RFC 1918 gateways (bypasses Clash/Mihomo TUN!)
    for target in ("192.168.1.1", "192.168.0.1", "10.0.0.1", "172.16.0.1"):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect((target, 80))
            routed.append(sock.getsockname()[0])
        except OSError:
            pass
        finally:
            sock.close()

    # 2. Local hostname address enumeration
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            passive.append(str(info[4][0]))
    except OSError:
        pass

    return rank_lan_ipv4_candidates(routed, passive)


class EphemeralProfileServer:
    """Single-file, one-time-token, auto-destructing LAN HTTP server."""

    def __init__(
        self,
        file_path: Path,
        bind_ip: str,
        port: int = 0,
        timeout_sec: int = 60,
        max_downloads: int = 1,
        allow_loopback: bool = False,
        token: str | None = None,
    ) -> None:
        self.bind_ip = validate_bind_ip(bind_ip, allow_loopback=allow_loopback)
        if not file_path.is_file():
            raise FileNotFoundError(f"Profile file not found: {file_path}")
        if not (1 <= timeout_sec <= 600):
            raise ValueError(f"timeout_sec must be between 1 and 600, got: {timeout_sec}")
        if max_downloads < 1:
            raise ValueError(f"max_downloads must be >= 1, got: {max_downloads}")

        self.file_path = file_path
        self.payload = file_path.read_bytes()
        safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", file_path.name) or "profile.yaml"
        self.filename = safe_name
        self.token = token or secrets.token_urlsafe(24)
        self.expected_path = f"/{self.token}/{self.filename}"
        self.timeout_sec = timeout_sec
        self.max_downloads = max_downloads

        self._lock = threading.Lock()
        self.served_count = 0
        self.expired = False
        self._timer: threading.Timer | None = None
        self._httpd = self._build_httpd(port)
        self.port = int(self._httpd.server_address[1])

    @property
    def url(self) -> str:
        return f"http://{self.bind_ip}:{self.port}{self.expected_path}"

    def clash_deep_link(self, name: str = "EdgeGuard-Proxy") -> str:
        encoded = urllib.parse.quote(self.url, safe="")
        safe_label = urllib.parse.quote(name, safe="-_")
        return f"clash://install-config?url={encoded}&name={safe_label}"

    def _build_httpd(self, port: int) -> ThreadingHTTPServer:
        owner = self

        class OneTimeHandler(BaseHTTPRequestHandler):
            server_version = "EdgeGuard-LAN"
            sys_version = ""

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                # Suppress default stderr logging so tokens are never printed to logs.
                return

            def _send_common_headers(self, code: int, length: int) -> None:
                self.send_response(code)
                ctype = "application/json; charset=utf-8" if owner.filename.lower().endswith(".json") else "text/yaml; charset=utf-8"
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(length))
                self.send_header("Content-Disposition", f'attachment; filename="{owner.filename}"')
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
                self.send_header("Pragma", "no-cache")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Connection", "close")
                self.end_headers()

            def _is_valid_path(self) -> bool:
                req_path = urllib.parse.urlsplit(self.path).path
                return hmac.compare_digest(req_path, owner.expected_path)

            def do_HEAD(self) -> None:  # noqa: N802
                if not self._is_valid_path():
                    self.send_error(404)
                    return
                with owner._lock:
                    if owner.served_count >= owner.max_downloads:
                        self.send_error(410)
                        return
                self._send_common_headers(200, len(owner.payload))

            def do_GET(self) -> None:  # noqa: N802
                if not self._is_valid_path():
                    self.send_error(404)
                    return
                with owner._lock:
                    if owner.served_count >= owner.max_downloads:
                        self.send_error(410)
                        return
                    owner.served_count += 1

                completed = False
                try:
                    self._send_common_headers(200, len(owner.payload))
                    self.wfile.write(owner.payload)
                    self.wfile.flush()
                    completed = True
                except (BrokenPipeError, ConnectionResetError, OSError):
                    # Aborted transfer must NOT consume the one-time slot or wedge the server.
                    with owner._lock:
                        if owner.served_count > 0:
                            owner.served_count -= 1
                    return

                should_shutdown = False
                with owner._lock:
                    if completed and owner.served_count >= owner.max_downloads:
                        should_shutdown = True

                if should_shutdown:
                    # Brief drain grace so mobile clients receive a clean TCP FIN before process exit.
                    stop_timer = threading.Timer(0.15, owner.stop)
                    stop_timer.daemon = True
                    stop_timer.start()

        class QuietThreadingHTTPServer(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, request: object, client_address: object) -> None:
                # Suppress noisy tracebacks on client RST/BrokenPipe and never print request paths/tokens.
                return

        return QuietThreadingHTTPServer((self.bind_ip, port), OneTimeHandler)

    def _on_timeout(self) -> None:
        self.expired = True
        self.stop()

    def stop(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
        try:
            self._httpd.shutdown()
        except Exception:
            pass

    def serve(self) -> None:
        self._timer = threading.Timer(self.timeout_sec, self._on_timeout)
        self._timer.daemon = True
        self._timer.start()
        try:
            self._httpd.serve_forever(poll_interval=0.2)
        finally:
            if self._timer is not None:
                self._timer.cancel()
            self._httpd.server_close()


def resolve_profile_path(profile: str | None, file_arg: str | None) -> tuple[Path, str]:
    if file_arg:
        p = Path(file_arg)
        return p, p.stem
    chosen = profile or "ios"
    rel = PROFILE_SHORTCUTS[chosen]
    return ROOT / rel, f"EdgeGuard-{chosen}"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Serve a rendered EdgeGuard-Proxy client profile once over LAN via terminal QR code"
    )
    parser.add_argument(
        "--profile",
        choices=sorted(PROFILE_SHORTCUTS.keys()),
        default="ios",
        help="Shortcut for rendered dist/client/ profile (default: ios)",
    )
    parser.add_argument("--file", default="", help="Custom rendered YAML file path (overrides --profile)")
    parser.add_argument("--bind", default="", help="Explicit RFC 1918 LAN IPv4 to bind (auto-detected if omitted)")
    parser.add_argument("--port", type=int, default=0, help="TCP port to bind (0 = OS ephemeral port)")
    parser.add_argument("--timeout", type=int, default=60, help="Hard auto-shutdown timer in seconds (default: 60)")
    parser.add_argument("--max-downloads", type=int, default=1, help="One-time download limit (default: 1)")
    parser.add_argument(
        "--clash-scheme",
        action="store_true",
        help="Encode `clash://install-config?url=...` deep-link in QR for 1-tap Clash Mi / FlClash import",
    )
    parser.add_argument("--ascii", action="store_true", help="Render QR with pure ASCII (`##` / `  `) instead of Unicode")
    parser.add_argument("--invert", action="store_true", help="Invert QR foreground/background (useful on light-background terminals)")
    parser.add_argument("--allow-loopback", action="store_true", help="Allow 127.0.0.1 bind (automated testing only)")
    args = parser.parse_args()

    profile_path, label = resolve_profile_path(args.profile, args.file or None)
    if not profile_path.is_file():
        print(f"ERROR: Rendered profile not found: {profile_path}", file=sys.stderr)
        print("Run `python3 scripts/render-configs.py --save-secrets` first.", file=sys.stderr)
        return 1

    if args.bind:
        bind_ip = args.bind
        candidates = [bind_ip]
    else:
        candidates = detect_lan_ipv4_candidates()
        if not candidates:
            print(
                "ERROR: Could not auto-detect an RFC 1918 LAN IPv4 address. "
                "Connect to Wi-Fi/LAN or pass `--bind <YOUR_LAN_IP>` explicitly.",
                file=sys.stderr,
            )
            return 1
        bind_ip = candidates[0]

    try:
        server = EphemeralProfileServer(
            file_path=profile_path,
            bind_ip=bind_ip,
            port=args.port,
            timeout_sec=args.timeout,
            max_downloads=args.max_downloads,
            allow_loopback=args.allow_loopback,
        )
    except (ValueError, OSError) as exc:
        print(f"ERROR: Failed to start ephemeral LAN server: {exc}", file=sys.stderr)
        return 1

    try:
        qr_target = server.clash_deep_link(label) if args.clash_scheme else server.url
        qr_matrix = generate_qr_matrix(qr_target)
    except ValueError as exc:
        server._httpd.server_close()
        print(f"ERROR: Unable to encode QR code: {exc}", file=sys.stderr)
        return 1

    use_ascii = args.ascii
    ascii_auto_fallback = False
    if not use_ascii and not stdout_supports_unicode_blocks():
        use_ascii = True
        ascii_auto_fallback = True
    qr_art = render_qr_terminal(qr_matrix, ascii_only=use_ascii, invert=args.invert)

    print("=== EdgeGuard-Proxy Ephemeral LAN QR Share ===")
    print(f"  Profile      : {profile_path.name} ({len(server.payload)} bytes)")
    print(f"  Bound LAN IP : {server.bind_ip}:{server.port} (LAN-only; 0.0.0.0 disabled)")
    if len(candidates) > 1 and not args.bind:
        print(f"  Other NICs   : {', '.join(candidates[1:])} (pass `--bind <ip>` if your phone is on another subnet)")
    print(f"  Security     : 192-bit one-time token | max_downloads={server.max_downloads} | auto-destroy={server.timeout_sec}s")
    print(f"  QR Payload   : {'clash:// deep-link' if args.clash_scheme else 'direct HTTP YAML URL'}")
    if ascii_auto_fallback:
        print("  Terminal     : Auto-switched to ASCII QR because current console encoding cannot render Unicode blocks.")
    print()
    print(qr_art)
    print()
    print(f"  One-time URL : {server.url}")
    if os.name == "nt":
        print("  Firewall tip : Ensure Wi-Fi network profile is set to Private if your phone cannot reach the LAN URL.")
    print("  Waiting for device to scan & download (Ctrl+C to destroy immediately)...", flush=True)

    try:
        server.serve()
    except KeyboardInterrupt:
        server.stop()
        print("\n[DESTROYED] Interrupted by user. Ephemeral server stopped.")
        return 0

    if server.served_count >= server.max_downloads:
        print(f"\n[DESTROYED] Delivered {server.served_count} time(s). Ephemeral server destroyed immediately.")
    elif server.expired:
        print(f"\n[DESTROYED] Auto-shutdown timer ({server.timeout_sec}s) expired. Ephemeral server destroyed.")
    else:
        print("\n[DESTROYED] Ephemeral server stopped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
