# Architecture

One local process, the daemon, holds everything. The web page and the terminal both talk to it.

| Folder | What it is |
| --- | --- |
| `bin/faraday.mjs` | The launcher: starts or finds the daemon, opens the browser or the console |
| `apps/daemon` | HTTP API and event stream, on loopback only, with a token |
| `apps/web` | The page (React, built with Vite) |
| `apps/cli` | The commands and the terminal console |
| `apps/sys` | The edge to the operating system: running commands, and the bubblewrap sandbox with its proof |
| `packages/protocol` | Shared types |
| `packages/kernel` | Everything else: storage, policy, tools, models, runs, memory, jobs, helpers |
| `packages/nebula` | The animated eye, Sparky and Vesper, drawn in text characters |
| `fixtures/calc-demo` | The sample project for a first task |

Rules the code keeps:

- **One policy engine** (`packages/kernel/src/policy.ts`) decides on every action: allow, ask or refuse.
- **What a task may see** is in `packages/kernel/src/reach.ts`. Every model adapter calls `assertMaySend` right before it sends, so personal content can't go to an online model.
- **The sandbox must prove itself** on this computer before Faraday trusts it (`probeSandbox` in `apps/sys/src/index.ts`).
- **No unasked Demo answers.** A run without a real model fails with a message, unless the owner chose the Demo model.
- **The start of a request never changes within a run.** Otherwise a local model has to read everything again.

Data is one SQLite database plus a few settings files in `~/.local/share/faraday/v2`.
