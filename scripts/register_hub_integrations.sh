#!/usr/bin/env bash
# Safe dry-run preview script for registering Spoke B (3d-factory) into Hub :8770 & Hermes trusted skills.
# Default is --dry-run (NEVER modifies Hub files without explicit manual approval).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODE="dry-run"
if [[ "${1:-}" == "--apply" ]]; then
  MODE="apply"
fi

GATEWAY_PY="/mnt/c/ai_tools/mcp-gateway/gateway.py"
TRUSTED_SKILLS="/mnt/c/ai_projects/agent_skills/trusted"

echo "=== Hub Integration Plan (mode=${MODE}) ==="
echo "1. Mount FastMCP servers in ${GATEWAY_PY} BACKEND_CMD:"
cat <<EOF
   "create_factory": ("${REPO_ROOT}/src/mcp_servers/create_server.py", []),
   "game_factory":   ("${REPO_ROOT}/src/mcp_servers/game_server.py", []),
EOF
echo "2. Symlink Hermes delegate skill:"
echo "   ${REPO_ROOT}/skills/3d-factory-hermes-delegate -> ${TRUSTED_SKILLS}/3d-factory-hermes-delegate"
echo ""

if [[ "${MODE}" == "dry-run" ]]; then
  echo "[DRY-RUN] No Hub files or systemd services were modified."
  exit 0
fi

ln -sfn "${REPO_ROOT}/skills/3d-factory-hermes-delegate" "${TRUSTED_SKILLS}/3d-factory-hermes-delegate"
echo "Symlinked Hermes skill. Please update ${GATEWAY_PY} manually and reload mcp-gateway when ready."
