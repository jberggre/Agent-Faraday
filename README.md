# Faraday-Agent

Faraday-Agent is a local-first agent harness: a terminal console, a browser workbench and a
headless runner that drive an AI coding agent on your own machine, with writes, shell
commands and network calls gated by approvals that show the diff or the exact command.
It runs local models through [Ollama](https://ollama.com), can use hosted models when
you choose to configure them, and tells you which local models your hardware can
actually run.

**Name:** the repository is `Agent-Faraday`; the project is Faraday-Agent. The command, the
Python package and the configuration paths keep the shorter name `faraday`, so every command in
these docs is still written `faraday ...`.

**Status:** early software. It is developed and tested on Linux (x86-64, NVIDIA GPU).
macOS and Windows code paths exist and are unit-tested against fakes; they have not
been run on real machines. Anything marked `[planned]` is a design target, not code.

**Looking for `project-faraday`?** That repository is the earlier private archive of this
project. Development continues here, in `Agent-Faraday`; nothing new lands there.

## Quick start

```bash
git clone <this repository> faraday && cd faraday
./bootstrap.sh                  # creates .venv, installs pinned dependencies, links `faraday`
faraday init                     # first-run setup: engine, optional key and spend cap, sandbox check
faraday doctor                   # what this machine has and lacks, and why
faraday models suggest           # which local models fit this machine (downloads nothing)
faraday                          # the App in your browser (ui.default in config/config.example.yaml; set it to console for the terminal)
faraday dashboard                # the browser workbench, bound to loopback
faraday run "fix the failing test" --workspace .   # one agent run, no UI
```

### On a Mac

Get Python 3.12+ from https://www.python.org/downloads/macos/, get git with `xcode-select --install`, then the same `git clone` and `./bootstrap.sh`. Add this line to your `~/.zprofile` to put `~/.local/bin` on your PATH:

```bash
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zprofile
```

Measured on 2026-12-12 on a 2016 Intel MacBook Pro with macOS 12.7.6 and python.org Python 3.12.10: a cold install took 25 s and made a 164 MB `.venv`.

Apple Silicon and macOS 15 are installed on every push by the `fresh-install-macos` CI job.

Intel Macs get cryptography 48.0.1, the last release built for them. It receives no more fixes.

The units in `deploy/systemd/` are optional — they keep services running on a
machine that should stay alive 24/7. A laptop or a dev box does not need them.

`bootstrap.sh` finishes by running `faraday models suggest`. Nothing is downloaded until
you run an `ollama pull` command yourself.

## What it does

- **Agent loop with approvals.** Reads are free; in the console and the workbench,
  writes, shell commands and network calls show a preview (a diff or the exact command)
  and wait for you, and approvals expire. `faraday run` defaults to
  `--approve sandboxed`, which grants non-network approvals inside the sandbox without
  a prompt; `--approve none` waits and then cancels, `--approve readonly` declines
  everything, and `--mode plan` gives a run that can read and answer but never change
  anything.
- **Sandbox.** Agent shell commands run in a bubblewrap sandbox where it is available;
  `faraday doctor` says whether it is. Without it, commands are refused or unsandboxed
  depending on the mode, and the run header says so.
- **Hardware and model advice.** `faraday models suggest` reads your GPU and VRAM,
  RAM, CPU and disk, recommends one local model per role (worker, router, reasoner,
  vision, embedder) and says which roles need a hosted model and what login or API key
  that takes. Catalog entries are labelled `measured` (run on a named card) or
  `claimed` (from a model card, not run by us); verify any claim with `faraday probe`.
- **Providers.** Ollama locally; an OpenAI-compatible endpoint and an Anthropic adapter
  with prompt caching and a monthly spend cap you set. The OpenAI-compatible adapter was run live
  once, against Gemini's free tier (parallel tool calls and an answer); the Anthropic adapter and
  the spend cap are unit-tested against fakes and **not run** against a live endpoint here. Hosted fallbacks are off until you
  enable them and set a cap. An offload router hands a stuck task to a command-line
  agent you have signed in to.
- **Tools.** File read, search, patch and multi-edit with a read-before-write rule,
  a git subset, tests, web fetch and search, background processes, image viewing for
  vision models, persistent memory notes, MCP servers, and named read-only sub-agents.
- **Learn from your other assistants.** `faraday learn` asks the command-line assistants you
  have installed what they know about how you work, shows the cleaned answers (instruction-like
  lines and anything that looks like a secret are removed and listed) and saves only the facts
  you tick. Nothing is sent without your approval, and an assistant that cannot be locked down
  needs a second one. Unit-tested against fake assistants; **not run** against real ones.
- **Delegation.** A run can hand a bounded task to another command-line assistant you have
  installed through the `delegate` tool, with approval because the prompt leaves your machine.
  Exercised live once, against Gemini; the other providers are unit-tested against fakes and
  **not run** by us. `faraday rollback` undoes a run's file writes from the snapshots taken
  before each approved write. `faraday roster`, and *Helpers by job* in the Dashboard's Team
  section, switch each helper on or off for each kind of job and set the order Faraday tries
  them in; a position's own helper list in the Team view now limits who it can hand work to, for
  each kind of job (writing or read-only) the list has a helper for. A code review can go to Claude
  Code or agy in a review state with no edits and no shell, used only after
  `faraday offload --prove-review <name>` passes on this machine; **not run** (no review state has
  been proved live yet).
  Unit-tested against fake helpers; **not run** against live helpers.
- **The App.** A focused builder surface: projects you create or find on your computer, a chat
  that builds in the chosen project, the files it changed, an Add time button when the day's
  local-model minutes run out, and a three-step Get started guide that shows which helpers need
  you to sign in. Run `faraday app` (opens your browser, or a standalone app window when Chrome or Chromium is available). Opened and exercised in a browser on one Linux machine, with
  browser-side unit tests; **not run** on macOS or Windows.
- **Ask before data leaves.** An unattended run delegates only to helpers you have allowed in that
  project; hosted OpenAI-compatible and Anthropic models need a spend cap and a price; a build run
  on Linux refuses to start without a working bubblewrap. On Ubuntu 24.04 and later bubblewrap is blocked by AppArmor until a small profile is installed: `bash tools/fix_sandbox.sh` does it, tests it and can undo it (found by running Faraday under a service, not from a shell). Unit-tested; the spend path has not been run
  against a real hosted provider.
- **Routing by seat.** The Build chat has an Auto / Deep think / Fast / Private selector. Each
  picks a configured chat model (the `seats:` block in `config/config.example.yaml`); command-line helpers
  are reached only through `delegate`. Private runs use a loopback model only, drop the network and
  delegate tools, and keep the whole session private once it has had a private turn. A quota or
  gateway error moves on to the next model; think blocks are stripped when a thread changes
  provider. Unit-tested only: **not run** against real hosted models or paid APIs, and a model's
  tool calling must be measured (`faraday probe`) before a seat offers it for Build turns.
- **A face and a voice.** `/faraday/live.html` in the App shows an animated ASCII face that follows
  real run events: thinking, waiting for you, handing work over, done, in trouble. Speech and
  recognition run on your computer in a sandbox with no network, once you install them yourself
  (they are not part of this package); without them you get captions. `voice.google: true` offers
  Gemini's voices, which sends what is spoken to Google, and only for runs recorded as not private.
  Clicked through in one browser on Linux; microphone and camera input are **not run**.
- **Talk while it works.** Send a note to a running build, and answer its questions with a button.
  Add files, project files, notes and links to a conversation.
- **Other AI tools.** `faraday connect` shares your connectors with the assistants you have;
  `faraday acp` serves runs to an editor over the Agent Client Protocol and `faraday acp --ask`
  sends one prompt to another tool and refuses every permission it asks for. `faraday market` finds,
  scans and enables skills already on your computer, and can share them with a tool whose format is
  known. Your own slash commands are Markdown files in `commands/`.
- **Your day, read-only.** `faraday accounts` reads calendars, tasks and unread senders from Google,
  Microsoft, any mail server, a private calendar address or CalDAV, several at once, with no model.
  Tested against stand-in servers; **not run** against a real account.
- **Mail you send yourself.** A run can write a draft; only you can send it, by pressing Send on exactly
  what is shown. SMTP over TLS. Tested with a real TLS conversation against a local mail server; **not
  run** against a real mail account.
- **Any other service.** `faraday connectors add` declares a connector; `enable` starts it and offers
  its tools to runs that are not private, each call shown and approved first. Its program runs on your
  computer outside the sandbox: add only ones you trust. Exercised with a real local MCP program;
  **not run** against an outside service.
- **What to improve.** `faraday improve` groups repeated failures and failing checks. With
  `improve.enabled` a cycle plans and writes a change, tries it in a sandbox with a measure before and
  after, and offers it as a card you can apply and undo. It never pushes. Tried once with a local model
  on a toy project; a night or a week on real projects is **not run**.
- **Sites and operations.** Scaffold a site, sweep it for health and security, back up and drill a restore, supervise processes and get alerts. Publishing is still a manual step. Each command and what has been run is in [docs/OPERATIONS.md](docs/OPERATIONS.md).
- **Plugins.** `faraday plugins` lists what loaded and what failed; a plugin that fails
  to import or set up is reported and never takes the console, daemon or workbench down.
- **Two front ends and a headless one.** A Textual console, a browser workbench with
  an owner-only capability URL, and `faraday run`.
- **A daemon** that schedules bounded work against goals you write, with GPU-minute
  and thermal limits, and a Telegram gateway restricted to an allowlist of owner ids.
- **Desktop driving (X11 only).** Screen, pointer and keyboard behind a grant that you
  create, that expires and that you can revoke. Typing into password prompts is
  refused. The full grant-to-keystroke path has had a self-test but no soak: treat it
  as experimental.

### Desktop control on a Mac or Windows PC

macOS and Windows backends exist and are unit-tested against fakes; they have not been run on real machines. The same grant, lock and password guards apply on every platform. Setting `FARADAY_NO_REAL_DESKTOP=1` forbids real screen, pointer and keyboard access in that process and the processes it starts; the test suite sets it.

**macOS:**

1. **Accessibility** — System Preferences > Security & Privacy > Privacy (Monterey) or System Settings > Privacy & Security (Ventura and later). Add your terminal or Faraday to the Accessibility list.
2. **Screen Recording** — the same pane. Without it, screenshots are refused.
3. **A GUI session** — the process must run in the logged-in user's session, not over SSH or outside the desktop. A locked screen refuses input.

**Windows:**

1. **An interactive desktop** — the process must run in a session with a desktop, not as a service.
2. **Elevated windows** — input cannot reach an administrator window. Run Faraday as a normal user, not elevated.
3. **Per-monitor DPI awareness** — the backend sets this once; coordinates are screenshot pixels and are converted to physical pixels internally.

**All platforms:**

- Coordinates are screenshot pixels. A backend converts them to the OS's own units (points on a Retina Mac, physical pixels on Windows with per-monitor DPI awareness).
- Negative coordinates pass through unchanged for a second monitor to the left of or above the main one.
- A password field whose window title doesn't say "password" is still refused when the OS-level secure-input signal is True.
- Screenshots never leave the disk. No backend uploads anything.
- No new dependencies. Pillow 13.0.0 is already pinned. `python-xlib` stays Linux-only.

## Safety model

Deny by default. Approvals are previews, not blanket permissions. Secrets come from
environment variables or a file outside the repository and are kept out of events and
logs. Anything an agent reads from the web or a repository is untrusted input. Plugins
run in the Faraday process and can read its environment: install only plugins you
trust. See [SECURITY.md](SECURITY.md) to report a vulnerability.

Faraday's own agent (dashboard, `faraday run`, ACP) checks every tool call against
refusals, protected paths, the outbound guard and an independent local check. When a
console turn is handed to an external agent CLI (Claude Code, Antigravity, OpenCode),
that CLI runs its own tools under its own permission settings; Faraday's gate does not
see them.

## Faraday Box

Faraday Box is a sandboxed file review and policy enforcement system for protecting sensitive content from cloud AI tools. It classifies paths and text against policy rules, enforces boundaries via external agent CLI hooks, and provides deterministic local classification with a closed reason vocabulary.

### Limits and Coverage Gaps

Before using Faraday Box, understand what it does and does not cover:

**What Box Covers (Rungs 1–3):**
- Path classification against globs, protected paths, private projects, and keywords
- Text classification for secrets and private keywords
- Hook enforcement on Claude Code 2.1.341 and Antigravity CLI (agy) 1.5.30
- Deterministic local classification with closed reason vocabulary (max 40 chars per reason)

**What Box Does NOT Cover:**
1. **Antigravity IDE/Desktop hooks**: Not measured in the spike; remains at Rung 1 (asked)
2. **Hook timeout on agy**: Timeout failures fail open; `wrap.sh` is mandatory to catch non-zero exits
3. **PostToolUse output replacement**: Claude Code does not replace Bash output via `updatedToolOutput`; rely on `PreToolUse` for enforcement
4. **@file expansion in client context**: Marked unmeasured; OAuth token rotation prevented follow-up testing
5. **PermissionDenied events**: Do not fire on `PreToolUse` deny; trigger eager review inside `PreToolUse` instead
6. **Hook enforcement on other AI tools**: Only Claude Code and agy measured; other tools untested

**Rung 4 deferred**: Full sandbox isolation for all tool calls is a design target, not implemented.

### Implemented Commands

- `faraday box check` — classify paths or stdin text against box policy
- `faraday box explain` — explain which rule applies to a path
- `faraday box status` — show current box configuration state
- `faraday box scan` — scan workspace for boxed files
- `faraday box snapshot` — generate policy.json snapshot for shim
- `faraday box hook` — run hook handler for claude or agy
- `faraday box show` — show receipt and local answer for a review
- `faraday box snippet` — render tool integration snippet
- `faraday box install` — install Box hooks, MCP, and skills
- `faraday box uninstall` — remove Box hooks, MCP, and skills
- `faraday box doctor` — check Box readiness and trust rungs
- `faraday box profile` — show or set Box profile
- `faraday box prove` — run canary proof harness for claude or agy

### Canary Proof Harness

The `faraday box prove` command mechanically proves canary blocking, transcript absence, receipt creation, hook latency, and 0/20 benign false positives on `claude` and `agy` before graduating documentation to Release 1 wording.

```bash
# Prove claude hooks (simulated mode)
faraday box prove claude

# Prove agy hooks with latency measurement
faraday box prove agy --latency

# Live mode (requires actual CLI installed)
faraday box prove claude --live

# JSON output
faraday box prove claude --json --out /tmp/proofs
```

The proof harness creates synthetic canaries (text file with secret token, minimal PDF with canary string, PNG image with EXIF GPS), runs them through the real Box hook pipeline, and verifies:
- Canary strings are absent from output and transcripts
- Receipts are created correctly
- Hook latency meets Launch Gate 4 thresholds (warm_p50 ≤ 60ms, warm_p95 ≤ 150ms, cold_p95 ≤ 300ms)
- Zero benign false positives across 20 test prompts/paths

Proof records are written as dated markdown files (`PROOF-<tool>.md`) and status metadata is saved to `<faraday_home>/box/proofs.json` for staleness detection.

See [box/README.md](box/README.md) and [docs/FARADAY-BOX.md](docs/FARADAY-BOX.md) for full details.

## Configuration

`config/config.example.yaml` is the shipped configuration and the file Faraday reads when the
machine has none of its own. Your own settings go in `~/.faraday/config.yaml`, which is laid
over the shipped file section by section and is never written back into the checkout; keep it
there rather than editing the example, so a clone stays reproducible. `faraday doctor` reports
an unreadable config as a failed check. Add your own models in `~/.faraday/model_catalog.yaml`.

## Development

```bash
pip install -r requirements-dev.txt
ruff check mcp_servers faraday_ops tests
python -m pytest tests -q
node --test web/workbench/test/*.test.mjs
```

The requirements above are enough for that gate. Two features install as extras and are not in
it: `pip install .[app_wrapper]` adds `playwright`, `httpx` and `pydantic`, which the web-helper
bridge (Gemini, Copilot, the gateway routing) and the live CDP smoke test need, and
`pip install .[macos]` adds the PyObjC underlay that `faraday eye` draws through. Without an extra,
the tests that import it skip instead of failing collection, so a plain `pip install -r
requirements-dev.txt` runs the whole suite minus those modules.

### Plan runs check their own work

`faraday plan run` builds a plan one step at a time. After the model says a step is done and the
step's check passes, `faraday_ops/plan_gates.py` runs six gates before anything is committed. A
failed gate counts as a failed try, and its findings go into the next try's prompt.

- **Red on base:** the step's new or changed tests must fail on the code from before the step.
  If they pass there, the defect was already fixed or the test cannot fail.
- **Test integrity:** no test removed, no assertion dropped, no skip added, unless the step names
  the tests it replaces on a `Replaces:` line.
- **Regressions:** the full suite runs before and after the step. A test that newly fails or
  errors is run once more, without the rest of the suite, and blocks the step only if it fails
  again. The "before"
  result is cached per commit.
- **Lint and size:** ruff on the changed files, and no growth in a Python file already over 2,000
  lines.
- **Node:** when the step changes JavaScript, the Node tests run.
- **Scope:** a step with a `Files:` line changes only those files, and no step leaves scratch
  files.

A step whose check already passes before the model starts is reported as "already passes". A
commit the model makes during a step is undone, so only work that passed the check and the gates
is committed, under the step's title.

Measured on 2026-12-08:
- The full suite takes about 140 s under the sandbox with 16 workers.
- A gated step costs about one suite run once the base result is cached: 147 s measured, against
  308 s for the same step with no cache.

Measured on 2026-12-10 with `tools/harness_replay.py`, which replays 17 past steps from this
project's history through the gates:
- 8 bad steps: all 8 were stopped by the gate expected to stop them (regressions 4, test
  integrity 2, red on base 2).
- 9 good steps: all 9 passed every gate, so there were no false alarms.
- Two of the steps first labelled good turned out to be regressions a hand review had missed. One
  broke a safety-refusal test; the other let a command write to a workspace `.venv` inside the
  sandbox. They are counted with the 8 bad steps.
- Before failed tests were re-run, 3 of the 9 good steps were rejected by tests that failed once
  and passed when run again.
- The replay took 85 minutes, while two other builds were running on the same machine.
- Re-run the same day on the gates as of commit `b99c2dd`, after the red gate learned to count a
  fix in `conftest.py` and to accept a written waiver: the same 17 verdicts.

Measured on 2026-12-10 with `tools/plan_report.py` over every PLAN-RESULTS.md file of this
project's own plan runs, counting each step's final result: 47 steps ran under the gates. 37
passed on the first try, 7 after one or two retries, and 3 failed. A later hand audit still
changed 3 of the 11 gated steps run that evening, so passing the gates is not the same as being
right.

17 steps from one project is a small sample. The good and bad labels come from a hand review,
which the replay itself corrected twice.

See [CONTRIBUTING.md](CONTRIBUTING.md). Releases are listed in [CHANGELOG.md](CHANGELOG.md).

## License

MIT. See [LICENSE](LICENSE).
