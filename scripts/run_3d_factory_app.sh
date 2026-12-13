#!/usr/bin/env bash
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT="${1:-8790}"
echo "Starting 3D Factory Local Studio on http://127.0.0.1:${PORT} ..."
exec python3 "${REPO_ROOT}/src/web_app/server.py" --port "${PORT}"
