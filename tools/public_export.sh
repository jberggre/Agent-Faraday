#!/usr/bin/env bash
# Build a public export from this checkout: the files a stranger may have, nothing of the
# owner's. It copies (never moves) what git tracks, then refuses to finish if anything
# owner-only is still there.
#
# Usage: tools/public_export.sh [DEST]
#   DEST defaults to /tmp/faraday-public-export.
#
# The export is a directory, not a git history. Run the public scan over it before publishing:
#   .venv/bin/python tools/public_scan.py DEST
set -euo pipefail

ROOT="$(git rev-parse --show-toplevel)"
DEST="${1:-/tmp/faraday-public-export}"

case "${DEST}" in
  ""|"/"|"${HOME}"|"${ROOT}") echo "refusing to export over ${DEST}" >&2; exit 2 ;;
esac

if [ -e "${DEST}" ]; then
  echo "removing the previous export at ${DEST}" >&2
  rm -rf "${DEST}"
fi
mkdir -p "${DEST}"

# Tracked files only: data/, state/, .faraday/, .worktrees/, *.db, .venv, egg-info and the
# machine's own config are already ignored, and this never copies an untracked file.
git -C "${ROOT}" ls-files -z | tar -C "${ROOT}" --null -T - -cf - | tar -C "${DEST}" -xf -

# Paths that are tracked but still belong to one machine or one owner.
rm -rf "${DEST}/ops"
rm -f "${DEST}/docs/FARADAY_HANDOFF.md"
rm -f "${DEST}/FARADAY-GOALS.md" "${DEST}"/FARADAY-GOALS.original-*.md

leftovers=""
for forbidden in ops data state .faraday .worktrees faraday.egg-info docs/FARADAY_HANDOFF.md config/config.yaml; do
  if [ -e "${DEST}/${forbidden}" ]; then leftovers="${leftovers} ${forbidden}"; fi
done
if [ -n "${leftovers}" ]; then
  echo "export still contains owner-only paths:${leftovers}" >&2
  exit 1
fi

files=$(find "${DEST}" -type f | wc -l)
echo "exported ${files} files to ${DEST}" >&2
