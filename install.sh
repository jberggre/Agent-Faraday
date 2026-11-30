#!/usr/bin/env bash
# Faraday installer: a short, safe first-run check.
#
# By default this is a preview: it prints the commands it would run and changes
# nothing. Re-run with --yes to make the changes. --dry-run is explicit and
# behaves the same as the default.
set -euo pipefail

DRY_RUN=1
ASSUME_YES=0

usage() {
  cat <<'EOF'
Usage: ./install.sh [--dry-run] [--yes]

  --dry-run   Print what would happen and exit (the default).
  --yes       Actually check and install the missing pieces.
  -h, --help  Show this help.
EOF
}

for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --yes|-y) ASSUME_YES=1; DRY_RUN=0 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "install.sh: unknown argument: $arg" >&2; usage >&2; exit 2 ;;
  esac
done

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

cat <<'EOF'
Faraday installer

This will check or install:
  * uv             - a fast Python package manager
  * Python 3.12+   - the language Faraday runs on
  * bubblewrap     - the sandbox that keeps agent commands contained
  * node           - optional, for the web UI and helper tools
  * Faraday itself - runs ./bootstrap.sh --dev

It does not pipe a download into a shell. Every command is shown first.
EOF

run() {
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '  would run: %s\n' "$*"
  else
    printf '  running: %s\n' "$*"
    "$@"
  fi
}

check_uv() {
  if command -v uv >/dev/null 2>&1; then
    echo "uv: found ($(uv --version 2>/dev/null || echo 'version unknown'))"
    return
  fi
  echo "uv: missing"
  run python3 -m pip install --user uv
}

check_python() {
  if command -v python3 >/dev/null 2>&1 &&
    python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)'; then
    echo "Python: $(python3 --version) (3.12 or newer)"
    return
  fi
  echo "Python: 3.12 or newer is missing"
  run uv python install 3.12
}

check_bubblewrap() {
  if command -v bwrap >/dev/null 2>&1; then
    echo "bubblewrap: found"
    return
  fi
  echo "bubblewrap: missing"
  if command -v apt-get >/dev/null 2>&1; then
    run sudo apt-get install -y bubblewrap ||
      echo "  could not install bubblewrap; use your system package manager"
  else
    echo "  install bubblewrap with your system package manager"
  fi
}

check_node() {
  if command -v node >/dev/null 2>&1; then
    echo "node: found ($(node --version 2>/dev/null || echo 'version unknown'))"
    return
  fi
  echo "node: missing (optional)"
  if command -v apt-get >/dev/null 2>&1; then
    run sudo apt-get install -y nodejs ||
      echo "  could not install node; get it from https://nodejs.org/"
  else
    echo "  install node from https://nodejs.org/ if you want the web UI"
  fi
}

check_faraday() {
  if [ ! -f ./bootstrap.sh ]; then
    echo "bootstrap.sh: missing; run install.sh from the repository root" >&2
    exit 2
  fi
  echo "Faraday: will run ./bootstrap.sh --dev"
  run ./bootstrap.sh --dev
}

check_uv
check_python
check_bubblewrap
check_node
check_faraday

if [ "$DRY_RUN" -eq 1 ]; then
  echo
  echo "Dry run complete: nothing was changed. Re-run with --yes to apply."
  exit 0
fi

if [ "$ASSUME_YES" -eq 0 ]; then
  printf 'Proceed? [y/N] '
  read -r answer
  case "$answer" in
    y|Y|yes|YES) ;;
    *) echo "Cancelled."; exit 0 ;;
  esac
fi

echo "Faraday setup complete."
