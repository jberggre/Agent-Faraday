#!/usr/bin/env bash
# Faraday Box fail-closed wrapper for hook enforcement.
# Per PR 0 (box/SPIKE.md), agy fails open on non-zero exit/empty stdout,
# so we catch failures and emit deny JSON for agy, exit 2 for claude.

set +e  # Don't exit on error, we want to catch failures

tool="$1"
python="$2"

# Run the hook classifier
"$python" -m faraday_ops.box.hooks "$tool" 2>/dev/null
rc=$?

# If exit code is 0, pass through
if [ $rc -eq 0 ]; then
    exit 0
fi

# Per PR 0: agy fails open on non-zero exit/empty stdout
if [ "$tool" = "agy" ]; then
    # Emit deny JSON and exit 0 to prevent fail-open
    echo '{"decision":"deny","reason":"Faraday Box could not run"}'
    exit 0
fi

# For claude or anything else, exit 2 to fail closed
exit 2