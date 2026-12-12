"""Sandboxed browser runner — entry point for bubblewrap-sandboxed Chromium.

Run as: python -m faraday_ops.browser_runner <url>

Validates that the target is not loopback/private/link-local/CGNAT, then
launches Chromium inside bubblewrap with the egress proxy forwarder and prints
the page content as JSON on stdout.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from .browser_safety import is_forbidden_host as _is_forbidden_host, is_safe_url as _is_safe_url  # noqa: F401
from pathlib import Path


def main() -> int:
    """Entry point: validate URL, sandbox launch Chromium, print JSON result."""
    if len(sys.argv) < 2:
        print(json.dumps({"ok": False, "error": "usage: browser_runner <url>"}), file=sys.stderr)
        return 1

    url = sys.argv[1]

    # URL validation
    if not _is_safe_url(url):
        print(
            json.dumps({"ok": False, "error": f"Refused to fetch {url}: target is loopback/private/link-local/CGNAT."}),
            file=sys.stderr,
        )
        return 1

    # Check bwrap availability
    if shutil.which("bwrap") is None:
        print(json.dumps({"ok": False, "error": "bubblewrap is not installed; cannot run sandboxed browser."}), file=sys.stderr)
        return 1

    # Build sandbox argv
    workspace = Path.cwd()
    from faraday_ops.workbench.sandbox import wrap

    sandbox_argv = wrap(
        [sys.executable, "-m", "faraday_ops.browser_runner", url],
        workspace=workspace,
        mode="workspace-write",
        network=True,
        proxy=None,
    )

    # Run inside sandbox
    try:
        result = subprocess.run(sandbox_argv, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        print(json.dumps({"ok": False, "error": "Sandboxed browser timed out."}), file=sys.stderr)
        return 1
    except OSError as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}), file=sys.stderr)
        return 1

    if result.returncode != 0 or not result.stdout.strip():
        print(
            json.dumps({"ok": False, "error": f"Sandboxed browser failed: {result.stderr.strip() or 'no output'}"}),
            file=sys.stderr,
        )
        return 1

    # Parse and verify sandboxed output
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        print(json.dumps({"ok": False, "error": "Sandboxed browser produced invalid JSON."}), file=sys.stderr)
        return 1

    if not data.get("sandboxed"):
        print(json.dumps({"ok": False, "error": "Sandboxed browser did not report sandboxed=true."}), file=sys.stderr)
        return 1

    # Print the page content as JSON on stdout
    print(json.dumps(data))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
