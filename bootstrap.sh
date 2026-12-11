#!/usr/bin/env bash
# Install Faraday from this checkout.
#
# It creates .venv in this directory, installs the pinned Python dependencies into it,
# links `faraday` into ~/.local/bin, and runs `faraday models suggest` and
# `faraday doctor`. It does NOT use sudo, install system packages, download models or
# touch anything else: the optional steps are printed at the end for you to run.
#
#   ./bootstrap.sh            install
#   ./bootstrap.sh --dev      also install the test and lint tools
#   ./bootstrap.sh --dry-run  print what it would do and change nothing
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
DEV=0
DRY=0
for arg in "$@"; do
  case "$arg" in
    --dev) DEV=1 ;;
    --dry-run) DRY=1 ;;
    -h|--help) sed -n '2,12p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $arg (try --help)" >&2; exit 2 ;;
  esac
done

run() {
  if [ "$DRY" -eq 1 ]; then echo "[dry-run] $*"; else "$@"; fi
}

if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 is required (3.12 or newer)." >&2
  exit 1
fi
if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)'; then
  echo "Python 3.12 or newer is required; found $(python3 --version 2>&1)." >&2
  exit 1
fi

echo "Faraday: installing from ${ROOT}"
[ -d "${ROOT}/.venv" ] || run python3 -m venv "${ROOT}/.venv"
REQ="requirements.txt"
[ "$DEV" -eq 1 ] && REQ="requirements-dev.txt"
run "${ROOT}/.venv/bin/python" -m pip install --quiet -r "${ROOT}/${REQ}"

# Enable the commit-msg hook when this is a git checkout.
if [ -e "${ROOT}/.git" ]; then
  if [ "$DEV" -eq 1 ]; then
    run git -C "${ROOT}" config core.hooksPath .githooks
  fi
fi

run mkdir -p "${HOME}/.local/bin" "${HOME}/.faraday/data"
run ln -sf "${ROOT}/bin/faraday" "${HOME}/.local/bin/faraday"

if [ "$DRY" -eq 0 ]; then
  echo
  echo "Checking this machine (reads hardware only; nothing is downloaded):"
  (cd "${ROOT}" && "${ROOT}/.venv/bin/python" -m faraday_ops models suggest) || true
  echo
  (cd "${ROOT}" && "${ROOT}/.venv/bin/python" -m faraday_ops doctor) || true
fi

echo
echo "Done. Optional next steps, none of which this script ran:"
echo "  - First-run setup (engine, optional key and spend cap, sandbox check): faraday init"
echo "  - Local models need Ollama: https://ollama.com/download"
echo "    then pull what 'faraday models suggest' recommended, for example: ollama pull <model>"
echo "  - Build runs on Linux need bubblewrap (Faraday refuses to start one without it); install it"
echo "    with your distribution's package manager (for example: sudo apt-get install bubblewrap)."
echo "    On Ubuntu 24.04 or later bubblewrap can be installed yet blocked by AppArmor (builds are then"
echo "    refused with a message saying so). One command fixes it: bash tools/fix_sandbox.sh"
echo "  - Faraday keeps its data in ~/.faraday/data. Nothing here needs sudo."
echo "  - Make sure ~/.local/bin is on your PATH, then run: faraday"
