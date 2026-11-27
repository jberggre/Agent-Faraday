#!/usr/bin/env bash
# Project Faraday - weekly deep reflection (build spec section 7).
#
# Reads last week's failed verification attempts, asks the architect model for
# generalised preventative rules and stores them in `system_rules`.
# Run `./cron/weekly_reflection.sh --dry-run` to print the prompt and write
# nothing; that is the only path that works on a node without Ollama.

set -euo pipefail

FARADAY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${FARADAY_DIR}/.venv/bin/python"
if [ ! -x "${PYTHON}" ]; then
  PYTHON="$(command -v python3)"
fi

exec "${PYTHON}" -m faraday_ops reflect "$@"
