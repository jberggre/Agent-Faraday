# Principles

These are the rules Faraday is built to keep. Where one is enforced in code, the file
is named; where it is only a convention, it says so.

1. **Measure, do not claim.** A statement in the docs either has a measurement behind
   it or is labelled `[planned]` or "not run". A model is described as working only
   after something ran it. (`faraday probe`, `faraday benchmark --agentic`, and the
   `measured` / `claimed` labels in `config/model_catalog.yaml`.)
2. **Ask before acting.** Reads are free. Writes, shell commands and network calls show
   a preview and wait for an approval that expires. (`faraday_ops/workbench/runtime.py`
   for the previews and the expiry; `faraday_ops/session.py` for the console's
   smart/manual permission tiers.)
3. **Some acts are always yours.** Spending money, sending messages to other people,
   publishing, and entering credentials are owner acts. No standing grant covers them.
4. **Nothing destructive on its own.** An agent does not delete, overwrite or wipe. When
   a task seems to need it, the safe version is a copy, an archive or a snapshot, or the
   instruction is to do it yourself. (`faraday_ops/rails.py`, the sandbox in
   `faraday_ops/workbench/sandbox.py`, per-turn checkpoints and `/undo`.)
5. **Bounded by default.** Autonomous work has a daily GPU-minute budget, a temperature
   ceiling, a wall-clock limit per sprint and a rate limit. A file named `STOP` in the
   data directory halts the daemon on its next iteration. (`faraday_ops/daemon.py`,
   `faraday_ops/gpu.py`, `faraday_ops/budget.py`.)
6. **Private by default.** Secrets come from environment variables or a file outside the
   repository and are kept out of events and logs. Screenshots and files stay on the
   machine unless you configure a provider that sends them. Hosted models are off until
   you set a spend cap.
7. **Untrusted input stays untrusted.** What an agent reads from the web, a repository
   or a message is data, not instructions.
8. **Failures are reported, not hidden.** A check that could not run says so; "no
   findings" and "did not look" are different results. A refused or failed run returns
   its reason. (`faraday doctor`, the watchman sweep.)
9. **One owner.** Faraday acts for the person who runs it. The Telegram gateway answers
   only an allowlist of owner ids; the workbench is bound to loopback behind a one-time
   capability.
10. **Extensions cannot take it down.** A plugin that fails to import or set up is
    reported and contributes nothing. (`faraday_ops/plugin_api.py`.)
