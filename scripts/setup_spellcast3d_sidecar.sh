#!/usr/bin/env bash
# Spellcast3D independent sidecar setup & read-only weight symlink script (P2-5C).
# Default mode is --dry-run (safe preview). Pass --install to clone, create venv & symlinks.
# NEVER modifies /mnt/c/ai_models/ or global Python environment.
set -euo pipefail

MODE="dry-run"
SIDECAR_DIR="${SPELLCAST3D_DIR:-/mnt/c/ai_tools/spellcast3d}"
MODELS_SRC="${AI_MODELS_ROOT:-/mnt/c/ai_models}"
REPO_URL="https://github.com/IgorAherne/Spellcast3d.git"

for arg in "$@"; do
  case "$arg" in
    --dry-run) MODE="dry-run" ;;
    --install) MODE="install" ;;
    -h|--help)
      echo "Usage: $0 [--dry-run | --install]"
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 2
      ;;
  esac
done

echo "=== Spellcast3D Sidecar Setup (mode=${MODE}) ==="
echo "Target sidecar : ${SIDECAR_DIR}"
echo "Shared models  : ${MODELS_SRC} (read-only symlinks only)"
echo "Export dir     : ${SIDECAR_DIR}/exports"
echo ""

link_model() {
  local src="$1"
  local rel_dst="$2"
  local dst="${SIDECAR_DIR}/models/${rel_dst}"
  if [[ -e "$src" ]]; then
    echo "  [FOUND] ${src} -> ${dst}"
    if [[ "$MODE" == "install" ]]; then
      mkdir -p "$(dirname "$dst")"
      if [[ ! -e "$dst" && ! -L "$dst" ]]; then
        ln -s "$src" "$dst"
      fi
    fi
  else
    echo "  [SKIP ] missing ${src}"
  fi
}

echo "--- Shared Weight Symlink Plan ---"
link_model "${MODELS_SRC}/3d/trellis2" "trellis2"
link_model "${MODELS_SRC}/3d/moge" "moge"
link_model "${MODELS_SRC}/vision/background_removal_root/background_removal/birefnet.safetensors" "background_removal/birefnet.safetensors"
link_model "${MODELS_SRC}/image/flux/flux3-image-klein" "flux3-image-klein"
link_model "${MODELS_SRC}/image/qwen" "qwen_image"
echo ""

echo "--- Unique Models Potentially Still Needed (download separately) ---"
echo "  - TriFlow (retopology)      [~2-6 GB]"
echo "  - LATO.2  (retopology/UV)   [~2-6 GB]"
echo "  - Marigold-v2 (PBR/normal)  [~3-8 GB]"
echo "  - Hi3D (optional multi-view)"
echo "  Note: Full Spellcast3D fresh install can use up to ~103 GB without symlinks."
echo ""

if [[ "$MODE" == "dry-run" ]]; then
  echo "[DRY-RUN] Would create ${SIDECAR_DIR}/{models,exports,venv} and clone ${REPO_URL} (AGPL-3.0 isolated)."
  echo "[DRY-RUN] Complete. No filesystem changes made."
  exit 0
fi

mkdir -p "${SIDECAR_DIR}/models" "${SIDECAR_DIR}/exports"
if [[ ! -d "${SIDECAR_DIR}/repo/.git" ]]; then
  git clone --depth 1 "${REPO_URL}" "${SIDECAR_DIR}/repo"
else
  echo "Repo already cloned at ${SIDECAR_DIR}/repo (skipping clone)."
fi

if [[ ! -d "${SIDECAR_DIR}/venv" ]]; then
  python3 -m venv "${SIDECAR_DIR}/venv"
  echo "Created isolated venv at ${SIDECAR_DIR}/venv"
fi

echo "Install complete. Next steps:"
echo "  1. Review ${SIDECAR_DIR}/repo/README.md for exact Spellcast3D pip dependencies inside ${SIDECAR_DIR}/venv."
echo "  2. Launch safely via: ./scripts/run_spellcast3d_sidecar.sh"
