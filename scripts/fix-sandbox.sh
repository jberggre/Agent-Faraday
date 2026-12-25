#!/usr/bin/env bash
# Lets bubblewrap, Faraday's sandbox, work on Ubuntu 24.04 and later.
#
#   bash scripts/fix-sandbox.sh          add the AppArmor profile and test it
#   bash scripts/fix-sandbox.sh --undo   take it out again
#
# Ubuntu blocks user namespaces for programs without an AppArmor profile. This adds one for /usr/bin/bwrap that
# allows them. Every program that starts bwrap gets that, not only Faraday. It asks for your password.
set -euo pipefail

profile=/etc/apparmor.d/faraday-bwrap

if [ "${1:-}" = "--undo" ]; then
  [ -f "$profile" ] || { echo "It is not installed."; exit 0; }
  sudo apparmor_parser -R "$profile" || true
  sudo rm -f "$profile"
  echo "Removed."
  exit 0
fi

works() { /usr/bin/bwrap --ro-bind / / --unshare-net --unshare-pid -- true 2>/dev/null; }

[ -x /usr/bin/bwrap ] || { echo "bubblewrap is not installed. Run: sudo apt install bubblewrap"; exit 1; }
if works; then echo "bubblewrap already works. Nothing was changed."; exit 0; fi
command -v apparmor_parser >/dev/null || { echo "This computer does not use AppArmor, so this script can't help."; exit 1; }
if grep -qsE '^[^#]*profile.*/usr/bin/bwrap' /etc/apparmor.d/* && [ ! -f "$profile" ]; then
  echo "Another AppArmor profile for bubblewrap is already installed. Look in /etc/apparmor.d. Nothing was changed."
  exit 1
fi

echo "This adds $profile, which lets /usr/bin/bwrap create user namespaces."
read -r -p "Press Enter to go on, or Ctrl+C to stop. " _
sudo tee "$profile" >/dev/null <<'PROFILE'
abi <abi/4.0>,
include <tunables/global>

profile faraday-bwrap /usr/bin/bwrap flags=(unconfined) {
  userns,

  include if exists <local/faraday-bwrap>
}
PROFILE
sudo apparmor_parser -r "$profile"
if works; then
  echo "bubblewrap works now. Open Faraday's setup again, or restart Faraday."
else
  echo "bubblewrap still does not work. Undo with: bash scripts/fix-sandbox.sh --undo"
  exit 1
fi
