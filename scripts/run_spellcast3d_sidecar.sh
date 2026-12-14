#!/usr/bin/env bash
# Safely launch Spellcast3D sidecar on 127.0.0.1:8795 under gpu-lease HIGH.
set -euo pipefail

SIDECAR_DIR="${SPELLCAST3D_DIR:-/mnt/c/ai_tools/spellcast3d}"
HOST="127.0.0.1"
PORT="${SPELLCAST3D_PORT:-8795}"
GPU_LEASE_BIN="${GPU_LEASE_BIN:-/home/justin/.local/bin/gpu-lease}"

case "$PORT" in
  8790|8188|8080|8082|8083|8770)
    echo "ERROR: Port ${PORT} conflicts with an active workstation service. Choose another port (default: 8795)." >&2
    exit 1
    ;;
esac

if [[ ! -d "${SIDECAR_DIR}" ]]; then
  echo "ERROR: Spellcast3D sidecar not found at ${SIDECAR_DIR}. Run ./scripts/setup_spellcast3d_sidecar.sh --install first." >&2
  exit 1
fi

export HF_HUB_OFFLINE="${HF_HUB_OFFLINE:-1}"
export SPELLCAST3D_HOST="${HOST}"
export SPELLCAST3D_PORT="${PORT}"
export SPELLCAST3D_EXPORT_DIR="${SIDECAR_DIR}/exports"

PY_BIN="${SIDECAR_DIR}/repo/code/venvs/hub/bin/python"
if [[ ! -x "${PY_BIN}" ]]; then
  PY_BIN="${SIDECAR_DIR}/venv/bin/python"
fi
if [[ ! -x "${PY_BIN}" ]]; then
  echo "ERROR: Isolated venv missing at ${PY_BIN}" >&2
  exit 1
fi

echo "Launching Spellcast3D sidecar on http://${HOST}:${PORT} via gpu-lease..."
if [[ -d "${SIDECAR_DIR}/repo/code/spellcast" ]]; then
  cd "${SIDECAR_DIR}/repo/code"
  exec "${GPU_LEASE_BIN}" run --class HIGH --tag 3d-factory:spellcast3d -- \
    "${PY_BIN}" -m spellcast --host "${HOST}" --port "${PORT}" --no-install
elif [[ -f "${SIDECAR_DIR}/repo/app.py" ]]; then
  exec "${GPU_LEASE_BIN}" run --class HIGH --tag 3d-factory:spellcast3d -- \
    "${PY_BIN}" "${SIDECAR_DIR}/repo/app.py" --host "${HOST}" --port "${PORT}"
elif [[ -f "${SIDECAR_DIR}/repo/launch.py" ]]; then
  exec "${GPU_LEASE_BIN}" run --class HIGH --tag 3d-factory:spellcast3d -- \
    "${PY_BIN}" "${SIDECAR_DIR}/repo/launch.py" --host "${HOST}" --port "${PORT}"
else
  echo "ERROR: Could not locate Spellcast3D entrypoint (spellcast/app.py/launch.py) in ${SIDECAR_DIR}/repo" >&2
  exit 1
fi
