# Sandbox & Approvals

## Bubblewrap Sandbox (`faraday_ops/workbench/sandbox.py`)

Shell commands executed by Faraday run inside `bwrap` (bubblewrap) when available:
- **Filesystem**: Only the active workspace (or worktree) is writable; system directories are mounted read-only; `.git` hooks, virtualenvs, and `.pth` files are protected from writes.
- **Network**: Disabled by default (`--unshare-net`).
- **Egress Proxy (`egress_proxy.py`, `egress_keys.py`)**: When a command needs network access to a named site, the proxy restricts connections to the approved hostnames and injects lent credentials on the host side so secrets never enter the sandbox.

## Approval Gates

- **Write / Shell / Network calls** in manual or smart mode pause and present a preview (target file, unified diff, exact command, or URL) in the App before executing.
- Runs started from the App wait for your answer without failing or holding the GPU lease idle.
- **Private runs**: Disable all network tools (`web_search`, `web_fetch`, `mcp_call`, `delegate`) and keep execution strictly local.
