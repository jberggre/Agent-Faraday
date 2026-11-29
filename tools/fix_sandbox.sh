#!/usr/bin/env bash
# Fix "bubblewrap is installed but cannot create namespaces" on Ubuntu 24.04 and later.
#
#   bash tools/fix_sandbox.sh          # install the profile, check it, restart the services
#   bash tools/fix_sandbox.sh --undo   # remove it again
#
# Why: Ubuntu's AppArmor blocks user namespaces for programs without a profile, so Faraday's
# command sandbox (bubblewrap) fails in services and ordinary terminals, and build runs are
# refused. This installs a small profile that allows user namespaces for /usr/bin/bwrap only.
set -eu

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$HERE/deploy/apparmor/faraday-bwrap"
DEST="/etc/apparmor.d/faraday-bwrap"

if [ "${1:-}" = "--undo" ]; then
  echo "Removing $DEST (asks for your password)."
  sudo apparmor_parser -R "$DEST" 2>/dev/null || true
  sudo rm -f "$DEST"
  echo "Removed. Build runs will be refused again until the sandbox works."
  exit 0
fi

[ -f "$SRC" ] || { echo "missing $SRC" >&2; exit 2; }
command -v apparmor_parser >/dev/null || { echo "apparmor_parser not found: this system does not use AppArmor, so this is not your problem." >&2; exit 2; }

echo "This will:"
echo "  1. copy deploy/apparmor/faraday-bwrap to $DEST"
echo "  2. load it with apparmor_parser (it lets /usr/bin/bwrap create user namespaces, nothing else)"
echo "  3. test bubblewrap the way a service runs it"
echo "  4. restart faraday-control and faraday-daemon so they pick it up"
echo "It asks for your password once. Undo any time with: bash tools/fix_sandbox.sh --undo"
read -r -p "Press Enter to continue, or Ctrl-C to cancel. " _

sudo install -m 0644 "$SRC" "$DEST"
sudo apparmor_parser -r "$DEST"

echo "Testing bubblewrap from a service context..."
if systemd-run --user --wait --pipe --quiet -- /usr/bin/bwrap --ro-bind / / --unshare-all -- true; then
  echo "OK: bubblewrap works in a service context."
else
  echo "STILL FAILING. Undo with: bash tools/fix_sandbox.sh --undo" >&2
  exit 1
fi

systemctl --user restart faraday-control.service faraday-daemon.service
echo "Done. Now run: faraday ok"
