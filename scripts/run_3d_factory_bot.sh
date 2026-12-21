#!/usr/bin/env bash
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${REPO_ROOT}/config/discord_bot.env"
if [[ -f "${ENV_FILE}" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "${ENV_FILE}"
  set +a
fi
# M18-W2-P2a: token comes from the systemd-creds credential when present (never from argv)
if [[ -n "${CREDENTIALS_DIRECTORY:-}" && -r "${CREDENTIALS_DIRECTORY}/factory_bot_token" ]]; then
  DISCORD_BOT_TOKEN="$(tr -d '\r\n' < "${CREDENTIALS_DIRECTORY}/factory_bot_token")"; export DISCORD_BOT_TOKEN
  unset CREDENTIALS_DIRECTORY
fi
PY_BIN="${REPO_ROOT}/.venv-bot/bin/python"
if [[ ! -x "${PY_BIN}" ]]; then
  PY_BIN="python3"
fi
exec "${PY_BIN}" "${REPO_ROOT}/src/discord_bot/bot.py"
