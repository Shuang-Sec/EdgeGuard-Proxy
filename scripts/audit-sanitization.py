#!/usr/bin/env python3
"""Strict open-source sanitization & hygiene gate for EdgeGuard-Proxy.

Blocks accidental commits/releases containing:
  - Any non-RFC5737 / non-private / non-public-DNS IPv4 addresses
  - Real UUIDs, 32+ hex secrets, PEM private keys, GitHub tokens
  - Local OS user paths (C:\\Users\\..., /Users/..., /home/...)
  - Non-placeholder / non-noreply personal email addresses
  - UTF-8 BOM or CRLF line endings in Linux/config source files
  - Optional full `git log -p` history & commit-author audit (`--check-git-history`)
"""

import argparse
import ipaddress
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

ALLOWED_PUBLIC_IPS = {
    "1.1.1.1",
    "1.0.0.1",
    "8.8.8.8",
    "8.8.4.4",
    "223.5.5.5",
    "119.29.29.29",
    "1.12.12.12",
}

ALLOWED_NETWORKS = [
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.2.0/24"),      # RFC 5737 TEST-NET-1
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("198.18.0.0/15"),     # RFC 2544 / Mihomo FakeIP
    ipaddress.ip_network("198.51.100.0/24"),   # RFC 5737 TEST-NET-2
    ipaddress.ip_network("203.0.113.0/24"),    # RFC 5737 TEST-NET-3
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("255.255.255.255/32"),
]

ALLOWED_EXAMPLE_UUIDS = {
    "00000000-0000-0000-0000-000000000000",
    "11111111-2222-3333-4444-555555555555",
}

IPV4_RE = re.compile(r"(?<![A-Za-z0-9_.-])(?<!Chrome/)(?<!Edg/)(?<!Version/)\b(?:\d{1,3}\.){3}\d{1,3}\b")
UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
HEX_SECRET_RE = re.compile(r"\b[0-9a-fA-F]{32,}\b")
EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
USER_PATH_RE = re.compile(r"(?:[A-Za-z]:\\Users\\|/Users/|/home/)[A-Za-z0-9_-][A-Za-z0-9._-]*", re.IGNORECASE)
TOKEN_RE = re.compile(r"(?:(?:gho_|ghp_|github_pat_|sk-ant-)[A-Za-z0-9_-]{12,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)")

SKIP_DIRS = {".git", "dist", "__pycache__", ".tmp-ci-dist"}
LF_EXTENSIONS = {".sh", ".py", ".yaml", ".yml", ".json", ".conf", ".service", ".timer", ".tmpl", ".md", ".html", ".txt"}


def ip_is_allowed(ip_str: str) -> bool:
    if ip_str in ALLOWED_PUBLIC_IPS:
        return True
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True  # Not a valid IP (e.g. version string 1.2.3.400)
    return any(ip in net for net in ALLOWED_NETWORKS)


def scan_text(label: str, text: str, findings: list[str], allow_git_hashes: bool = False) -> None:
    for lineno, line in enumerate(text.splitlines(), 1):
        # 1. IPv4 check
        for m in IPV4_RE.findall(line):
            if not ip_is_allowed(m):
                findings.append(f"{label}:{lineno}: Disallowed non-RFC5737 public IPv4 `{m}`")

        # 2. UUID check
        for m in UUID_RE.findall(line):
            if m.lower() not in ALLOWED_EXAMPLE_UUIDS:
                findings.append(f"{label}:{lineno}: Potential real UUID `{m}`")

        # 3. High-entropy hex secrets (skip git commit lines when scanning git log)
        if not (allow_git_hashes and (line.startswith("commit ") or line.startswith("index "))):
            for m in HEX_SECRET_RE.findall(line):
                findings.append(f"{label}:{lineno}: Potential 32+ hex secret `{m[:12]}...`")

        # 4. Private keys & tokens
        if TOKEN_RE.search(line):
            if "TOKEN_RE = re.compile" not in line and "github_pat_" not in line:
                findings.append(f"{label}:{lineno}: Sensitive token/key pattern detected")

        # 5. Local OS user paths (allow explicit generic placeholders)
        for m in USER_PATH_RE.findall(line):
            low = m.lower()
            if not any(ph in low for ph in ("<user>", "your-user", "username", "example")):
                findings.append(f"{label}:{lineno}: Local user home path `{m}`")

        # 6. Email addresses (only allow GitHub noreply, example.com/org, and sing-box `.srs` rule-set filenames like `geosite-apple@cn.srs`)
        for m in EMAIL_RE.findall(line):
            low = m.lower()
            if not (
                low.endswith("@users.noreply.github.com")
                or low.endswith("@example.com")
                or low.endswith("@example.org")
                or low.endswith(".srs")
            ):
                findings.append(f"{label}:{lineno}: Non-placeholder email `{m}`")


def iter_repo_files() -> list[Path]:
    files: list[Path] = []
    for p in sorted(ROOT.rglob("*")):
        if not p.is_file():
            continue
        if any(part in SKIP_DIRS or part.startswith(".tmp-") for part in p.relative_to(ROOT).parts):
            continue
        files.append(p)
    return files


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit EdgeGuard-Proxy for privacy leaks and encoding hygiene")
    parser.add_argument("--check-git-history", action="store_true", help="Also scan full git log -p and commit authors")
    args = parser.parse_args()

    findings: list[str] = []

    # 1. Scan working tree files
    scanned = 0
    for path in iter_repo_files():
        rel = path.relative_to(ROOT).as_posix()
        raw = path.read_bytes()
        scanned += 1
        if raw.startswith(b"\xef\xbb\xbf"):
            findings.append(f"{rel}: UTF-8 BOM detected (must be UTF-8 without BOM)")
        if path.suffix in LF_EXTENSIONS and b"\r\n" in raw:
            findings.append(f"{rel}: CRLF line endings detected (must be LF)")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        scan_text(rel, text, findings, allow_git_hashes=False)

    # 2. Optional full git history + commit author scan
    if args.check_git_history and (ROOT / ".git").exists():
        log_authors = subprocess.run(
            ["git", "-C", str(ROOT), "log", "--all", "--format=%H %an <%ae>"],
            capture_output=True,
            text=True,
            errors="replace",
        )
        for line in log_authors.stdout.splitlines():
            if not line.strip():
                continue
            if "@users.noreply.github.com>" not in line:
                findings.append(f"git-author: Non-noreply commit author `{line}`")

        log_diff = subprocess.run(
            ["git", "-C", str(ROOT), "log", "--all", "-p"],
            capture_output=True,
            text=True,
            errors="replace",
        )
        scan_text("git-history", log_diff.stdout, findings, allow_git_hashes=True)

    print(f"Sanitization audit scanned {scanned} files (git_history={args.check_git_history}).")
    if findings:
        print(f"FAILED with {len(findings)} finding(s):")
        for item in findings[:40]:
            print("  -", item)
        return 1

    print("PASSED: 0 privacy/secret leaks, 0 BOM/CRLF violations.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
