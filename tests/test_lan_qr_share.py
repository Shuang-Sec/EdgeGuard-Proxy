import importlib.util
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


qr_mod = load_module("lan_qr_share", "scripts/lan-qr-share.py")


def decode_qr_byte_payload(mat: list[list[int]]) -> str:
    """Independent ISO/IEC 18004 pixel decoder, structural verifier & GF(256) RS syndrome verifier."""
    size = len(mat)
    ver = (size - 17) // 4

    # Strictly verify ISO/IEC 18004 timing patterns (catches clobbered (6,8)/(8,6)!)
    for i in range(8, size - 8):
        expected_timing = 1 if i % 2 == 0 else 0
        assert mat[6][i] == expected_timing, f"Horizontal timing mismatch at (6, {i})"
        assert mat[i][6] == expected_timing, f"Vertical timing mismatch at ({i}, 6)"

    # Strictly verify fixed dark module and all 3 finder patterns + white separators
    assert mat[size - 8][8] == 1, "Fixed dark module (size-8, 8) must be 1"
    for fr, fc in ((3, 3), (3, size - 4), (size - 4, 3)):
        for dr in range(-4, 5):
            for dc in range(-4, 5):
                r, c = fr + dr, fc + dc
                if 0 <= r < size and 0 <= c < size:
                    dist = max(abs(dr), abs(dc))
                    exp = 1 if (dist != 2 and dist != 4) else 0
                    assert mat[r][c] == exp, f"Finder/separator mismatch at ({r}, {c})"

    # Verify version information blocks match ISO BCH(18,6) for V7+
    if ver >= 7:
        exp_vbits = qr_mod._qr_version_bits(ver)
        got_bl = 0
        got_tr = 0
        for i in range(18):
            a = size - 11 + (i % 3)
            b = i // 3
            got_bl |= mat[a][b] << i
            got_tr |= mat[b][a] << i
        assert got_bl == exp_vbits and got_tr == exp_vbits, f"Version info mismatch for V{ver}"

    fbits_a = 0
    for i in range(6):
        fbits_a |= mat[i][8] << i
    fbits_a |= (mat[7][8] << 6) | (mat[8][8] << 7) | (mat[8][7] << 8)
    for i in range(9, 15):
        fbits_a |= mat[8][14 - i] << i

    fbits_b = 0
    for i in range(8):
        fbits_b |= mat[8][size - 1 - i] << i
    for i in range(8, 15):
        fbits_b |= mat[size - 15 + i][8] << i

    assert fbits_a == fbits_b
    raw_fmt = fbits_a ^ 0x5412
    ecc = (raw_fmt >> 13) & 0b11
    mask = (raw_fmt >> 10) & 0b111
    assert ecc == 0b01

    is_func = [[False] * size for _ in range(size)]
    for i in range(size):
        is_func[6][i] = is_func[i][6] = True
    for fr, fc in ((3, 3), (3, size - 4), (size - 4, 3)):
        for dr in range(-4, 5):
            for dc in range(-4, 5):
                if 0 <= fr + dr < size and 0 <= fc + dc < size:
                    is_func[fr + dr][fc + dc] = True
    centers = qr_mod._QR_ALIGNMENT_CENTERS[ver]
    for i, ar in enumerate(centers):
        for j, ac in enumerate(centers):
            if (i == 0 and j == 0) or (i == 0 and j == len(centers) - 1) or (i == len(centers) - 1 and j == 0):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    is_func[ar + dr][ac + dc] = True
    for i in range(9):
        is_func[8][i] = is_func[i][8] = True
    for i in range(8):
        is_func[8][size - 1 - i] = is_func[size - 1 - i][8] = True
    is_func[size - 8][8] = True
    if ver >= 7:
        for i in range(18):
            a = size - 11 + (i % 3)
            b = i // 3
            is_func[a][b] = is_func[b][a] = True

    bits: list[int] = []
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
                    bits.append(mat[r][c] ^ (1 if qr_mod._mask_condition(mask, r, c) else 0))
        upward = not upward
        col -= 2

    cw = []
    for i in range(0, len(bits) - (len(bits) % 8), 8):
        b = 0
        for bit in bits[i : i + 8]:
            b = (b << 1) | bit
        cw.append(b)

    _, ec_cw, g1_b, g1_cw, g2_b, g2_cw, _ = qr_mod._QR_V_TABLE_L[ver]
    block_lens = [g1_cw] * g1_b + [g2_cw] * g2_b
    nblocks = len(block_lens)
    dblocks: list[list[int]] = [[] for _ in range(nblocks)]
    idx = 0
    for i in range(max(block_lens)):
        for bi in range(nblocks):
            if i < block_lens[bi]:
                dblocks[bi].append(cw[idx])
                idx += 1
    eblocks: list[list[int]] = [[] for _ in range(nblocks)]
    for _ in range(ec_cw):
        for bi in range(nblocks):
            eblocks[bi].append(cw[idx])
            idx += 1

    # Verify all Reed-Solomon syndromes equal 0
    for bi in range(nblocks):
        full_blk = dblocks[bi] + eblocks[bi]
        alpha = 1
        for _ in range(ec_cw):
            syn = 0
            for x in full_blk:
                syn = qr_mod._gf_mul(syn, alpha) ^ x
            assert syn == 0
            alpha = qr_mod._gf_mul(alpha, 2)

    flat = [b for blk in dblocks for b in blk]
    dbits = [(b >> s) & 1 for b in flat for s in range(7, -1, -1)]
    assert int("".join(str(x) for x in dbits[:4]), 2) == 0b0100
    clen = 8 if ver <= 9 else 16
    nbytes = int("".join(str(x) for x in dbits[4 : 4 + clen]), 2)
    out = bytearray()
    pos = 4 + clen
    for _ in range(nbytes):
        out.append(int("".join(str(x) for x in dbits[pos : pos + 8]), 2))
        pos += 8
    return out.decode("utf-8")


class TestLanQrShare(unittest.TestCase):
    def test_strict_rfc1918_bind_validation(self):
        for ok in ("192.168.1.50", "10.0.0.15", "172.16.8.4"):
            self.assertEqual(qr_mod.validate_bind_ip(ok), ok)

        for rejected in ("0.0.0.0", "203.0.113.10", "198.18.0.1", "169.254.1.10", "100.64.0.5", "127.0.0.1", "::1"):
            with self.assertRaises(ValueError, msg=f"Should reject {rejected}"):
                qr_mod.validate_bind_ip(rejected, allow_loopback=False)

        self.assertEqual(qr_mod.validate_bind_ip("127.0.0.1", allow_loopback=True), "127.0.0.1")

    def test_qr_encoder_iso18004_tables_and_roundtrip(self):
        # ISO/IEC 18004 Annex C format BCH table for ECC L
        expected_fmt_l = [0x77C4, 0x72F3, 0x7DAA, 0x789D, 0x662F, 0x6318, 0x6C41, 0x6976]
        self.assertEqual([qr_mod._qr_format_bits(m) for m in range(8)], expected_fmt_l)

        # ISO/IEC 18004 Annex D version BCH table for V7-V15
        for ver, exp in {
            7: 0x07C94,
            8: 0x085BC,
            9: 0x09A99,
            10: 0x0A4D3,
            11: 0x0BBF6,
            12: 0x0C762,
            13: 0x0D847,
            14: 0x0E60D,
            15: 0x0F928,
        }.items():
            self.assertEqual(qr_mod._qr_version_bits(ver), exp)

        samples = [
            "hello",
            "http://192.168.1.100:54321/SampleToken_1234567890/clashmi-ios.yaml",
            "clash://install-config?url=http%3A%2F%2F192.168.1.100%3A54321%2Ftok%2Fflclash-android.yaml&name=EdgeGuard-android",
            "a" * 260,
            "b" * 350,
            "c" * 520,
        ]
        for s in samples:
            mat = qr_mod.generate_qr_matrix(s)
            self.assertEqual(len(mat), len(mat[0]))
            self.assertEqual(decode_qr_byte_payload(mat), s)

        mat_url = qr_mod.generate_qr_matrix(samples[1])
        art_unicode = qr_mod.render_qr_terminal(mat_url, ascii_only=False)
        art_ascii = qr_mod.render_qr_terminal(mat_url, ascii_only=True)
        art_ascii_inv = qr_mod.render_qr_terminal(mat_url, ascii_only=True, invert=True)
        self.assertIn("█", art_unicode)
        self.assertIn("##", art_ascii)
        # Quiet zone polarity must match between Unicode and ASCII modes (both light=foreground on dark terminals)
        self.assertTrue(art_unicode.splitlines()[0].startswith("████"))
        self.assertTrue(art_ascii.splitlines()[0].startswith("########"))
        self.assertTrue(art_ascii_inv.splitlines()[0].startswith("        "))

        # Encoding capability check: GBK stream must trigger ASCII fallback cleanly
        class FakeStream:
            def __init__(self, enc: str):
                self.encoding = enc

        self.assertTrue(qr_mod.stdout_supports_unicode_blocks(FakeStream("utf-8")))
        self.assertFalse(qr_mod.stdout_supports_unicode_blocks(FakeStream("gbk")))

        with self.assertRaises(ValueError):
            qr_mod.generate_qr_matrix("z" * 521)

    def test_lan_candidate_ranking_prioritizes_real_routed_host_over_virtual_bridges(self):
        ranked = qr_mod.rank_lan_ipv4_candidates(
            routed_ips=["192.168.50.108"],
            passive_ips=["192.168.10.1", "192.168.137.1", "192.168.50.108", "172.24.0.1", "198.18.0.1"],
        )
        self.assertEqual(ranked[0], "192.168.50.108")
        self.assertNotIn("198.18.0.1", ranked)
        # Real routed 10.x Wi-Fi IP must beat passive 192.168.x.1 VMware adapter
        ranked_10 = qr_mod.rank_lan_ipv4_candidates(
            routed_ips=["10.20.30.40"],
            passive_ips=["192.168.10.1", "192.168.20.1", "10.20.30.40"],
        )
        self.assertEqual(ranked_10[0], "10.20.30.40")

    def test_ephemeral_server_one_time_serve_and_self_destruct(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp) / "clashmi-ios.yaml"
            body = b"mode: rule\nproxies: []\n"
            profile.write_bytes(body)

            srv = qr_mod.EphemeralProfileServer(
                file_path=profile,
                bind_ip="127.0.0.1",
                port=0,
                timeout_sec=15,
                max_downloads=1,
                allow_loopback=True,
            )
            t = threading.Thread(target=srv.serve, daemon=True)
            t.start()
            try:
                # 1. Wrong token -> 404, must NOT consume download
                wrong_url = f"http://127.0.0.1:{srv.port}/wrong-token/clashmi-ios.yaml"
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(wrong_url, timeout=5)
                self.assertEqual(ctx.exception.code, 404)
                self.assertEqual(srv.served_count, 0)

                # 2. Valid HEAD -> 200 with no-store, must NOT consume download
                head_req = urllib.request.Request(srv.url, method="HEAD")
                with urllib.request.urlopen(head_req, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertIn("no-store", resp.headers.get("Cache-Control", ""))
                self.assertEqual(srv.served_count, 0)

                # 3. Valid GET -> 200 with exact YAML bytes and triggers self-destruction
                with urllib.request.urlopen(srv.url, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.read(), body)
                    self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
                    self.assertEqual(resp.headers.get("Connection"), "close")
                    self.assertIn("no-store", resp.headers.get("Cache-Control", ""))

                t.join(timeout=3.0)
                self.assertFalse(t.is_alive(), "Server must self-destruct immediately after 1 download")
                self.assertEqual(srv.served_count, 1)
                self.assertFalse(srv.expired)
            finally:
                srv.stop()

    def test_ephemeral_server_auto_shutdown_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp) / "flclash-android.yaml"
            profile.write_bytes(b"mode: rule\n")

            srv = qr_mod.EphemeralProfileServer(
                file_path=profile,
                bind_ip="127.0.0.1",
                port=0,
                timeout_sec=1,
                max_downloads=1,
                allow_loopback=True,
            )
            start = time.monotonic()
            srv.serve()
            elapsed = time.monotonic() - start
            self.assertTrue(srv.expired)
            self.assertEqual(srv.served_count, 0)
            self.assertLess(elapsed, 4.0)

    def test_cli_flushes_stdout_immediately_when_piped(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp) / "clashmi-ios.yaml"
            body = b"mode: rule\nproxies: []\n"
            profile.write_bytes(body)

            env = dict(os.environ)
            env.pop("PYTHONUNBUFFERED", None)
            env["PYTHONIOENCODING"] = "utf-8"

            proc = subprocess.Popen(
                [
                    sys.executable,
                    str(ROOT / "scripts/lan-qr-share.py"),
                    "--file",
                    str(profile),
                    "--bind",
                    "127.0.0.1",
                    "--allow-loopback",
                    "--timeout",
                    "15",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                env=env,
            )
            try:
                one_time_url = ""
                assert proc.stdout is not None
                t0 = time.monotonic()
                while time.monotonic() - t0 < 5.0:
                    line = proc.stdout.readline()
                    if not line:
                        break
                    m = re.search(r"One-time URL\s*:\s*(http://127\.0\.0\.1:\d+/\S+)", line)
                    if m:
                        one_time_url = m.group(1)
                        break
                self.assertTrue(one_time_url, "CLI must flush QR & One-time URL immediately without PYTHONUNBUFFERED")
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(one_time_url, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.read(), body)
                rc = proc.wait(timeout=5)
                self.assertEqual(rc, 0)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)
                if proc.stdout:
                    proc.stdout.close()
                if proc.stderr:
                    proc.stderr.close()


if __name__ == "__main__":
    unittest.main()
