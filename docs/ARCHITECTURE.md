# Faraday Architecture

Faraday separates the **Control Plane** (local-first policy, approvals, sandboxing, and GPU leasing) from **Model Backends** (local Ollama models and opt-in external CLIs/APIs).

## Core Layers

1. **Entry & CLI (`faraday_ops/cli.py`, `faraday_ops/entry.py`)**:
   Single `faraday` command dispatching to the browser App (`faraday`), Textual dashboard (`faraday dashboard --textual`), daemon (`faraday daemon`), benchmarks (`faraday benchmark`), and diagnostics (`faraday doctor`).
2. **Workbench Runtime (`faraday_ops/workbench/runtime.py`)**:
   Executes bounded agent runs in an isolated git worktree or project workspace, enforces approval gates before writes/shell/network calls, and emits SSE events to the UI.
3. **Tools & Sandbox (`faraday_ops/workbench/tools.py`, `sandbox.py`, `egress_proxy.py`)**:
   Runs shell commands inside `bwrap` (bubblewrap) with read-only or workspace-write mounts, network disabled by default, and an optional host-side egress proxy that injects lent keys without exposing them inside the sandbox.
4. **Control API & Web UI (`faraday_ops/control/server.py`, `web/workbench/`)**:
   No-build vanilla JS/CSS App (`Build`, `Dashboard`, `Live`, `Add-ons`) served on loopback.
5. **Quota & Offload Router (`faraday_ops/offload.py`, `faraday_ops/quota_pools.py`)**:
   Routes tasks across local Ollama seats and free/paid external CLIs (`opencode`, `gemini`, `copilot`, `freebuff`, `qwen`) while respecting pool limits and keeping private turns local-only.
6. **Self-Improvement (`faraday_ops/improve/`)**:
   Discovers opportunities, proposes up to three candidate fixes, measures each against frozen tests (`trial`), and keeps the best verified improvement.
