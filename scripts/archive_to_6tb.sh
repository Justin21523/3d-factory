#!/usr/bin/env bash
# Safely mirror local large 3D assets (e.g., artifacts/) to /mnt/backup6tb/3d_factory_archive/
# Never writes to the local root filesystem if /mnt/backup6tb is not mounted.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

MOUNT_POINT="/mnt/backup6tb"
DEFAULT_SRC="${REPO_ROOT}/artifacts"
DEFAULT_DEST="${MOUNT_POINT}/3d_factory_archive"

SRC_DIR="${DEFAULT_SRC}"
SRC_EXPLICIT=0
DEST_DIR="${DEFAULT_DEST}"
DRY_RUN=0
DELETE_FLAG=0

usage() {
  cat <<EOF
Usage: $(basename "$0") [OPTIONS]

Safely rsync local large 3D assets to the 6TB archive drive (${DEFAULT_DEST}).

Options:
  -n, --dry-run       Perform a trial run with no changes made
  -s, --src DIR       Source directory to archive (default: ${DEFAULT_SRC})
  -d, --dest DIR      Destination directory under ${MOUNT_POINT} (default: ${DEFAULT_DEST})
      --delete        Delete extraneous files from destination (use with caution)
  -h, --help          Show this help message and exit
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    -n|--dry-run)
      DRY_RUN=1
      shift
      ;;
    -s|--src)
      [[ $# -ge 2 ]] || { echo "ERROR: --src requires a directory path" >&2; exit 2; }
      SRC_DIR="$2"
      SRC_EXPLICIT=1
      shift 2
      ;;
    -d|--dest)
      [[ $# -ge 2 ]] || { echo "ERROR: --dest requires a directory path" >&2; exit 2; }
      DEST_DIR="$2"
      shift 2
      ;;
    --delete)
      DELETE_FLAG=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "ERROR: Unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

# 1. Verify rsync is available
if ! command -v rsync >/dev/null 2>&1; then
  echo "ERROR: rsync is not installed." >&2
  exit 1
fi

# 2. Strict mountpoint check: NEVER write to root disk if 6TB drive is unmounted
if ! mountpoint -q "${MOUNT_POINT}"; then
  echo "ERROR: ${MOUNT_POINT} is NOT mounted! Aborting to prevent writing to the root filesystem." >&2
  exit 1
fi

# 3. Verify destination stays inside the mounted 6TB volume
case "${DEST_DIR}" in
  "${MOUNT_POINT}"|"${MOUNT_POINT}/"*)
    ;;
  *)
    echo "ERROR: Destination (${DEST_DIR}) must be inside ${MOUNT_POINT}." >&2
    exit 1
    ;;
esac

# 4. Verify source directory
if [[ ! -d "${SRC_DIR}" ]]; then
  if [[ "${SRC_EXPLICIT}" -eq 1 ]]; then
    echo "ERROR: Source directory does not exist: ${SRC_DIR}" >&2
    exit 1
  else
    echo "INFO: Mountpoint ${MOUNT_POINT} verified OK."
    echo "INFO: Default source directory (${SRC_DIR}) does not exist yet; nothing to archive."
    exit 0
  fi
fi

# 5. Ensure destination directory exists (skip mkdir in dry-run if missing)
if [[ ! -d "${DEST_DIR}" ]]; then
  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "INFO: [dry-run] Would create destination directory: ${DEST_DIR}"
  else
    mkdir -p "${DEST_DIR}"
  fi
fi

# 6. Build rsync command
RSYNC_ARGS=(
  -avh
  --human-readable
  --partial
  --stats
  --exclude='.git/'
  --exclude='.venv/'
  --exclude='__pycache__/'
  --exclude='*.tmp'
)

if [[ "${DRY_RUN}" -eq 1 ]]; then
  RSYNC_ARGS+=(--dry-run)
  echo "INFO: Running in DRY-RUN mode (no files will be written)."
fi

if [[ "${DELETE_FLAG}" -eq 1 ]]; then
  RSYNC_ARGS+=(--delete)
fi

echo "INFO: Mountpoint ${MOUNT_POINT} verified OK."
echo "INFO: Source      -> ${SRC_DIR}/"
echo "INFO: Destination -> ${DEST_DIR}/"

rsync "${RSYNC_ARGS[@]}" "${SRC_DIR}/" "${DEST_DIR}/"

echo "INFO: Archive sync completed successfully."
