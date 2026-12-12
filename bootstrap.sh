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
#   ./bootstrap.sh --no-link  skip linking `faraday` into ~/.local/bin
#
# Set FARADAY_PYTHON=/path/to/python3 to use a particular Python 3.12+ interpreter.
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
DEV=0
DRY=0
NO_LINK=0
for arg in "$@"; do
  case "$arg" in
    --dev) DEV=1 ;;
    --dry-run) DRY=1 ;;
    --no-link) NO_LINK=1 ;;
    -h|--help) sed -n '2,14p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $arg (try --help)" >&2; exit 2 ;;
  esac
done

run() {
  if [ "$DRY" -eq 1 ]; then echo "[dry-run] $*"; else "$@"; fi
}

version_of() {
  "$1" -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])' 2>/dev/null
}

version_ok() {
  local major minor
  major="${1%%.*}"
  minor="${1#*.}"
  minor="${minor%%.*}"
  case "$major" in ''|*[!0-9]*) return 1 ;; esac
  case "$minor" in ''|*[!0-9]*) return 1 ;; esac
  if [ "$major" -gt 3 ]; then return 0; fi
  if [ "$major" -eq 3 ] && [ "$minor" -ge 12 ]; then return 0; fi
  return 1
}

SYSTEM="$(uname -s)"

if [ "$SYSTEM" = "Darwin" ]; then
  if ! xcode-select -p >/dev/null 2>&1; then
    echo "git comes with Apple's Command Line Tools, which are not installed yet." >&2
    echo "Run 'xcode-select --install', then run ./bootstrap.sh again." >&2
    exit 1
  fi
else
  if ! command -v git >/dev/null 2>&1; then
    echo "git is required. Install it with your distribution's package manager." >&2
    exit 1
  fi
fi

PYTHON=""
CHOSEN_VERSION=""
FOUND_VERSION=""
FOUND_PATH=""

if [ -n "${FARADAY_PYTHON:-}" ]; then
  cand="$FARADAY_PYTHON"
  ver="$(version_of "$cand" || true)"
  if [ -n "$ver" ] && version_ok "$ver"; then
    PYTHON="$cand"
    CHOSEN_VERSION="$ver"
  else
    echo "FARADAY_PYTHON=$cand is Python ${ver:-unknown}; Faraday needs Python 3.12 or newer." >&2
    exit 1
  fi
else
  for cand in python3.14 python3.13 python3.12 python3; do
    path="$(command -v "$cand" 2>/dev/null || true)"
    [ -n "$path" ] || continue
    ver="$(version_of "$path" || true)"
    [ -n "$ver" ] || continue
    if version_ok "$ver"; then
      PYTHON="$path"
      CHOSEN_VERSION="$ver"
      break
    fi
    FOUND_VERSION="$ver"
    FOUND_PATH="$path"
  done
fi

if [ -z "$PYTHON" ]; then
  if [ "$SYSTEM" = "Darwin" ]; then
    if [ -n "$FOUND_VERSION" ]; then
      echo "macOS ships Python ${FOUND_VERSION}, which is too old. Faraday needs Python 3.12 or newer." >&2
    else
      echo "No Python was found; macOS ships an older Python and Faraday needs Python 3.12 or newer." >&2
    fi
    echo "Install Python 3.12 or newer from https://www.python.org/downloads/macos/" >&2
    echo "then open a new Terminal window and run ./bootstrap.sh again." >&2
    echo "If you installed Python elsewhere, run FARADAY_PYTHON=/path/to/python3 ./bootstrap.sh." >&2
  else
    if [ -n "$FOUND_VERSION" ]; then
      echo "Python 3.12 or newer is required; found ${FOUND_VERSION} (${FOUND_PATH})." >&2
    else
      echo "Python 3.12 or newer is required; no Python was found." >&2
    fi
    echo "Install Python 3.12 with your distribution's package manager (for example: sudo apt-get install python3)." >&2
    echo "If you installed Python elsewhere, run FARADAY_PYTHON=/path/to/python3 ./bootstrap.sh." >&2
  fi
  exit 1
fi

echo "Faraday: installing from ${ROOT}"
echo "Using ${PYTHON} (Python ${CHOSEN_VERSION})"

if [ ! -d "${ROOT}/.venv" ]; then
  run "$PYTHON" -m venv "${ROOT}/.venv"
fi
REQ="requirements.txt"
[ "$DEV" -eq 1 ] && REQ="requirements-dev.txt"
run "${ROOT}/.venv/bin/python" -m pip install --quiet -r "${ROOT}/${REQ}"

# Enable the commit-msg hook when this is a git checkout.
if [ -e "${ROOT}/.git" ]; then
  if [ "$DEV" -eq 1 ]; then
    run git -C "${ROOT}" config core.hooksPath .githooks
  fi
fi

DATA_DIR="${FARADAY_HOME:-$HOME/.faraday}/data"
run mkdir -p "$DATA_DIR"

LINK="${HOME}/.local/bin/faraday"
LINKED=0
if [ "$NO_LINK" -eq 1 ]; then
  echo "Skipping the ~/.local/bin link (--no-link)."
  echo "Run Faraday as ${ROOT}/bin/faraday"
else
  run mkdir -p "${HOME}/.local/bin"
  if [ -L "$LINK" ]; then
    current="$(readlink "$LINK")"
    if [ "$current" != "${ROOT}/bin/faraday" ]; then
      echo "Replacing ~/.local/bin/faraday, which pointed to ${current}"
    fi
    run ln -sf "${ROOT}/bin/faraday" "$LINK"
    LINKED=1
  elif [ -e "$LINK" ]; then
    echo "~/.local/bin/faraday already exists as a regular file; left it alone."
    echo "Run Faraday as ${ROOT}/bin/faraday"
  else
    run ln -sf "${ROOT}/bin/faraday" "$LINK"
    LINKED=1
  fi
fi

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
if [ "$SYSTEM" = "Darwin" ]; then
  echo "  - Build runs on macOS use the sandbox built into macOS (sandbox-exec), so there is nothing to install."
else
  echo "  - Build runs on Linux need bubblewrap (Faraday refuses to start one without it); install it"
  echo "    with your distribution's package manager (for example: sudo apt-get install bubblewrap)."
  echo "    On Ubuntu 24.04 or later bubblewrap can be installed yet blocked by AppArmor (builds are then"
  echo "    refused with a message saying so). One command fixes it: bash tools/fix_sandbox.sh"
fi
echo "  - Faraday keeps its data in ${DATA_DIR}. Nothing here needs sudo."

if [ "$LINKED" -eq 1 ]; then
  on_path=0
  old_ifs="$IFS"
  IFS=:
  for dir in $PATH; do
    if [ "$dir" = "${HOME}/.local/bin" ]; then
      on_path=1
    fi
  done
  IFS="$old_ifs"

  if [ "$on_path" -eq 1 ]; then
    echo
    echo "Run: faraday"
  else
    RC="~/.profile"
    case "${SHELL:-}" in
      *zsh) RC="~/.zprofile" ;;
      *bash) if [ "$SYSTEM" = "Darwin" ]; then RC="~/.bash_profile"; fi ;;
    esac
    echo
    echo "~/.local/bin is not on your PATH. Add this line to ${RC}:"
    echo "  echo 'export PATH=\"\$HOME/.local/bin:\$PATH\"' >> ${RC}"
    echo "Then open a new terminal window."
  fi
fi
