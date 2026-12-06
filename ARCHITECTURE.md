# Architecture

Faraday is a Python package (`faraday_ops`) plus a static web app, run from a checkout.
Everything local runs through one machine: models via Ollama, state on disk, nothing
hosted unless configured.

## Layers

```
console (faraday_ops/tui)   workbench web app (web/workbench)   faraday run (headless.py)
          \                         |                                /
           +------------ control server (faraday_ops/control) ------+
                                    |
                       workbench runtime (faraday_ops/workbench)
        runtime.py  tools.py  sandbox.py  model.py  store.py  events.py  mcp.py
                                    |
                 models: Ollama, OpenAI-compatible, Anthropic (spend-capped)
```

- **`faraday_ops/workbench/`** is the agent loop. `runtime.py` runs a bounded loop of
  model call, tool call, approval; `tools.py` defines the tools and their approval
  previews; `sandbox.py` wraps commands in bubblewrap; `model.py` and
  `anthropic_model.py` are the providers; `store.py` and `events.py` persist runs and
  stream their events; `driver.py` answers approvals for unattended runs.
- **`faraday_ops/tui/`** is the Textual console and `web/workbench/` the browser app.
  Both prefer the control server over the same owner-only Unix socket, and the console
  falls back to an in-process service when no socket exists; the web app is served on
  loopback by `faraday dashboard`.
- **`faraday_ops/daemon.py`** schedules bounded, leased sprints against goals you write
  (see `docs/DAEMON.md`). `gpu.py` is the single owner of VRAM; `budget.py` counts GPU
  minutes; `thermal.py` is the temperature policy.
- **`faraday_ops/offload.py` and `router.py`** hand a stuck task to a command-line agent
  you have signed in to, in a configurable fallback order, with a scoreboard.
- **`faraday_ops/gateway.py`** is the inbound Telegram gateway (owner allowlist);
  investigation requests start a read-only run.
- **`faraday_ops/hardware.py` and `modelplan.py`** read the machine and recommend local
  models from `config/model_catalog.yaml`.
- **`faraday_ops/plugin_api.py`** loads plugins from the `faraday.plugins` entry-point
  group with failure isolation.
- **`faraday_ops/desktop.py`** drives screen, pointer and keyboard on X11 behind an
  owner-created, expiring grant.
- **`faraday_ops/eye/` and `ui/cli_hud/`** draw the Nebula, decoration only.
- **`mcp_servers/`** holds the code-verification gate, a SQLite memory server and a
  system-health server.
- **`config/`** holds `config.yaml`, `agents.yaml` (the agent roster), and the model
  catalog; `skills/` holds the procedure each agent reads before acting.

**Tool-call gate (`faraday_ops/safety/gate.py`).** Every tool call from Faraday's own
agent (dashboard, `faraday run`, ACP) passes through four stages: hard refusal,
protected-path check, outbound scan, and an outward-action check that holds the call for
the owner when it cannot confirm it. When a console turn is handed to an external agent
CLI (Claude Code, Antigravity, OpenCode), that CLI runs its own tools under its own
permission settings; Faraday's gate does not see them.

## State

Machine-local state lives under the data directory (`faraday_ops/paths.py`): the
workbench store, session files, journals, the GPU lease, and the `STOP` file. The
knowledge base is one SQLite file (`storage.sqlite_path`) with FTS5 search and optional
vector search.

## Not built yet `[planned]`

An image layer under the console, a verified Windows and macOS eye, and desktop
driving beyond X11.
