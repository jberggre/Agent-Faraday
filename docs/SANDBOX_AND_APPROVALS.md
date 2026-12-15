# Sandbox & Approvals

## Bubblewrap Sandbox (`faraday_ops/workbench/sandbox.py`)

Shell commands executed by Faraday run inside `bwrap` (bubblewrap) when available:
- **Filesystem**: Only the active workspace (or worktree) is writable; system directories are mounted read-only; `.git` hooks, virtualenvs, and `.pth` files are protected from writes.
- **Network**: Disabled by default (`--unshare-net`).
- **Egress Proxy (`egress_proxy.py`, `egress_keys.py`)**: off unless `workbench.egress.enabled` is true. Then, when a command needs network access to a named site, the proxy restricts connections to the approved hostnames and injects lent credentials on the host side so secrets never enter the sandbox.

## Approval Gates

- **Write / Shell / Network calls** pause and present a preview (target file, unified diff, exact command, or URL) in the App before executing. How often you are asked is one selector in the App: *Ask for approval* (every command and file change), *Auto* (Faraday decides for routine actions and asks for the rest; the default), or *Full access* (nothing is asked; it stays off until you type `I allow full access`).
- **Every experience level starts on *Auto*.** The lander is `permsDefault` in `web/workbench/app-main.js` ("Civilian default" comment): a per-project choice overrides it, then the stored default, then `"smart"`. Nothing reads the experience level when it decides this, so a newcomer is asked no more often than a developer until they move the selector themselves. Measured in the browser on the landing page at `never_coded`, `know_a_little` and `developer`: the selector is not drawn there at all (the composer offers "Send to …" until a project is open), so the tiers differ on the route picker and the starter cards, not on approvals.
- Runs started from the App wait for your answer (up to `workbench.runtime.owner_wait_s`, 4 hours by default) and give the GPU back while they wait. Screen approvals still expire after 120 s.
- **Private runs**: Disable all network tools (`web_search`, `web_fetch`, `mcp_call`, `delegate`) and keep execution strictly local.
