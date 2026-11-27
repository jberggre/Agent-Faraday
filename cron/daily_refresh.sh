#!/usr/bin/env bash
# Project Faraday - daily refresh (build spec section 7).
#
# The work lives in `faraday_ops.refresh` so it is testable; this file is only the
# cron/systemd entry point. It runs at 02:30 Etc/GMT+7 from
# `deploy/systemd/faraday-daily-refresh.timer`,
# not at 06:00 as the spec's section 7 says: the numbers must move before the
# 06:00 morning digest reads them ( a recorded decision).

set -euo pipefail

FARADAY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${FARADAY_DIR}/.venv/bin/python"
if [ ! -x "${PYTHON}" ]; then
  PYTHON="$(command -v python3)"
fi

"${PYTHON}" -m faraday_ops refresh "$@"

# Blockers are decisions: deliver any that are still un-notified. A Telegram
# outage must not fail the refresh, so this stays non-fatal.
"${PYTHON}" -m faraday_ops needs-owner --notify || true
