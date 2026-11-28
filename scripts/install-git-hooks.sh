#!/usr/bin/env bash
# Install a local Git pre-commit hook that runs scripts/audit-sanitization.py before every commit.
set -euo pipefail

REPO_ROOT="$(git rev-parse --show-toplevel)"
HOOK_PATH="${REPO_ROOT}/.git/hooks/pre-commit"

cat > "${HOOK_PATH}" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
echo "[EdgeGuard-Proxy pre-commit] Running privacy & sanitization audit..."
python3 scripts/audit-sanitization.py
EOF

chmod +x "${HOOK_PATH}"
echo "Installed pre-commit sanitization hook at: ${HOOK_PATH}"
