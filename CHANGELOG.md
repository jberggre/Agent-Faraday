# Changelog

All notable changes are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- A code review can go to Claude Code or agy in a review state with no edits and no shell, used only after
  `faraday offload --prove-review <name>` passes on this machine; **not run** (no review state has been proved live yet).

- A built-in usage monitor (`faraday_ops/usage_monitor/`) replaces the separate CodeMode widget. It starts with
  Faraday, reads each connected provider's usage page from that provider's own CLI sign-in (a read spends no tokens),
  checks once on startup, and while helpers run checks again only if one looks stalled or low, at most once an hour
  by default. Timer checks stay off by default. A new *Use all paid usage* setting (off by default) paces paid cloud
  helpers so their 5-hour and weekly allowances get used before they reset: behind the weekly pace, or near a
  5-hour reset with allowance left, they move up the order; ahead of the pace they move down. Settings are under
  *Usage monitor*, and the App's Usage view shows the last check, the pacing verdicts and a Check now button.
  Unit-tested with fake readers; not run against live providers.
- A roster of helpers by job: `faraday roster` and *Helpers by job* in the Dashboard's Team section switch each
  helper on or off for each kind of job and put them in order, saved in `routing.json` (schema 2). A job you never
  change routes as before. Every delegation preview says which helper takes it and why the others were skipped,
  and a position's helper list in the Team view now limits its delegations for each kind of job (writing or
  read-only) the list has a helper for; a kind it has no helper for keeps Faraday's default, and the preview says so.
  Unit-tested against fake helpers; not run against live helpers.
- The companion is named Sparky again, and `buddy` still works as a setting value.
- A copy of the project for each conversation (`worktree_per_conversation`, off by default), with a panel that shows
  its work and brings it into the project.
- `faraday run --until COMMAND`, and the same in the App: keep going until a command passes.
- Word, Excel, PDF, notebook and SQLite files are read as text, and unresolved merge conflicts are pointed out.
- A run's report names details on a page that nobody gave it, such as prices and phone numbers.
- Connections can be shared with Hermes Agent.
- Add-ons are set up one step at a time, with a folder picker, a real test and a plain reason when it fails.
- Search in Claude's, Copilot's and Gemini's add-on directories, and add the parts of one that every tool understands.
- Rules for certain files, Faraday's own and those written for Claude Code, Cursor and Copilot, in trusted folders.
- `faraday review`, and *What happened* in the App: what a run did, from its own record.
- A run you start goes first on the GPU; background runs wait for it and then go on.
- A live screen (`/faraday/live.html`): an animated ASCII face with three characters and colour palettes
  that follows run events, local speech in and out, optional Gemini voices (`voice.google`, off by default,
  refused for private runs) and pictures you confirm before they are attached.
- Context for a conversation: attach files, mention project files, add notes and links. Files named like
  secrets are refused and PDFs are read in a sandbox.
- Notes to a running build and questions it can ask you (`ask_owner`), in the App, the console and over HTTP.
- `faraday acp` (server) and `faraday acp --ask` (client), `faraday market` for skills, owner slash commands,
  connector sharing with more assistants, and a search over earlier conversations in the same project.
- `faraday accounts`: calendar, tasks and unread mail headers from Google, Microsoft, IMAP, calendar links and
  CalDAV, read-only, and "Brief my day" on the live screen.
- An outbox: `mail_draft` lets a run write mail that only the owner can send (`faraday outbox`, SMTP over TLS).
- Connectors of your own (`faraday connectors add`), and `enable`, which makes a connector work: installing one
  used to write a file that nothing read.
- `faraday improve cycle`, `cards`, `apply`, `undo` and `recover`: find a problem, try a change in a sandbox with a
  measure before and after, and apply or undo it with one press. Off until `improve.enabled`.
- Guarded use of one window in a private run (X11, experimental): controls are chosen from the accessibility list and
  every click and key asks first.
- `faraday improve`: a queue of repeated failures found in your own run history.
- `google-flash-lite`, an opt-in chat provider; Gemini's thought signatures are returned so a run continues
  past its first tool call.
- `faraday learn --runs` proposes facts about how you prompt from Faraday's own run history: how short
  your prompts are, how often a follow-up corrected the last result, and which approval kinds you denied.
  Local and deterministic, counts only (no prompt text is stored), and you approve each fact;
  `faraday learn --forget faraday-runs` removes them. Reading other assistants' chat histories is
  **not built**.
- `faraday nightshift report` prints the morning handoff: local branches with finished work waiting for
  your approval (read-only, nothing is applied to main) and the open blockers split into ones that need
  you and ones Faraday can retry. The nightshift service does not write it automatically yet.

### Fixed
- Claude Code and Antigravity (`agy`) showed as not installed, and were hidden as optional helpers, when Faraday ran
  as a service or from a launcher: that PATH leaves out `~/.local/bin`, where both installers put their launcher.
  Faraday now appends the usual install folders that exist (`~/.local/bin`, npm's global folder, nvm's node versions, newest first,
  pnpm, Volta, Bun, `/usr/local/bin`) to PATH at start, after what is already there, so a helper it shows as
  installed also starts. `FARADAY_KEEP_PATH=1` turns this off. Unit-tested with fake launchers; not run on the hub.
- The App's own settings (theme, sidebar, mascot and tutor, the model picked per project, the Live face) were
  lost every time Faraday started again: the browser keeps them per origin, and the App's host picks a new port on
  each launch. The host now keeps a copy in `state/app-ui-state.json` and hands it back on the next launch.
  Unit-tested across two host launches; not run in a real browser.
- Opening the App without its link shows a page that says how to get one, instead of JSON.
- The Logs page asked for a service that does not exist on computers without services.
- The App showed a streamed answer without what the finished report added, such as a file that was claimed and not written.
- The App's diff ran plain git in a project; it now goes through the same protections as every other git call.
- A write tool call with no `path`, or one aimed at a directory, now says so and points at `fs_patch`, instead of failing with a raw `IsADirectoryError` that a local model repeated unchanged.
- A finished answer that says it wrote a file which is not in the workspace now carries a check note naming the file.
- The validation campaign loop pauses for an hour after three sessions in a row end in under 90 seconds (a step waiting on the owner), instead of repeating the same refusal every five minutes.
- The `sqlite_memory` server is no longer marked `share: true`: it also exposes write tools that other tools could call.

### Added
- Cross-surface owner-memory export (`faraday memory --export`, `--check`, `learn_store` auto-refresh) and shared MCP connector projection (`faraday connect`, per-server `share: true` flag, env-name-only projection for Claude Code, Copilot, and OpenCode, plus opt-in `offload.share_connectors` worktree injection).
- Native Dashboard view in the App (`Overview | Add-ons | Settings`), replacing the nested `/faraday/` iframe, plus write-only connector secret entry (`POST /v1/workbench/connectors/secret`).
- Experience & autonomy level (`never_coded`, `know_a_little`, `developer`) in the App Setup checklist and `faraday init`, persisted in preferences and auto-injected with bounded `USER.md` / `MEMORY.md` context into agent and delegated prompts.
- Clickable unified diffs in the App `Changes` panel (`GET /v1/workbench/diff`), image/screenshot upload and clipboard paste in the App composer (`POST /v1/workbench/projects/attach`), and confirmation before removing a project.
- `faraday init` onboarding wizard (`faraday_ops/init_wizard.py`) and preview-by-default `install.sh` (`--dry-run` / `--yes`).
- SQLite commitments/reminders ledger (`faraday_ops/commitments.py`) with `commitment_add` and `commitment_list` workbench tools.
- Telegram inline approval buttons (`Allow` / `Not now` callback queries) and graceful `voice` / `photo` handling in `faraday_ops/gateway.py`.
- `faraday doctor` now names an actionable `fix` for every failing or warning check.
- Inline SVG icons in `web/workbench/ui.js`, removing the external FontAwesome CDN request from `web/workbench/index.html`.
- The App has its own stylesheet: a project sidebar, a centred conversation, a rounded composer and a changes and preview panel. Finished answers render fenced code (with a Copy button), inline code and bold; everything is escaped first.
- Revert this turn: a finished run's files are put back through the existing checkpoints, after a confirmation and a second one before any file changed since is overwritten (`GET` and `POST /v1/workbench/runs/<id>/rollback`).
- A Preview tab: the project's static page with its local files inlined, shown in a script-only sandboxed frame that cannot reach the App; nothing outside the project is read (`GET /v1/workbench/preview`).
- Starter templates for new projects: website, web app and Python automation.
- A read-only `/v1/workbench/quotas` route and a header strip showing measured computer time, hosted spend and helper pools.
- A Telegram build request is offered back to the owner and only an explicit yes starts it, sandboxed, in a separate git worktree on its own branch; nothing is committed, merged or pushed.
- A route selector in the Build chat (Auto, Deep think, Fast, Private) backed by a `seats:` config block. Private runs use a loopback model only, lose the network and delegate tools, and lock their session. Each reply shows which model answered.
- Quota (429) and gateway (502 to 504) errors move on to the next model; other client errors do not.
- Reasoning (`<think>`) blocks are stripped from saved transcripts, streamed text and cross-provider history; Anthropic history merges adjacent same-role messages.
- A setup panel in the App: a Get started checklist and a card for helpers that need you to sign in.

### Changed
- On Linux a build run refuses to start without bubblewrap and says how to install it. It used to run unsandboxed with only a note.
- An unattended run delegates only to helpers you have allowed in that project. A yes in the app is remembered for that project, and Antigravity asks every time.
- A hosted OpenAI-compatible provider (OpenRouter and similar) now needs `spend.monthly_cap_usd` and a price, like the Anthropic one.
- A machine with no GPU driver can run Faraday; it is told that nothing can pause a model for heat. A driver that is installed but silent still refuses.
- The unattended build commands (`self-build`, `mission`, `drive`) are not part of this build.
- The app offers an Add time button when a run is refused because the day's computer time is used up.

### Added
- A `delegate` tool: a run can hand a bounded task to another command-line assistant you have
  installed (read-only providers for questions, write-capable ones for self-contained edits),
  falling back through up to three. It needs approval because the prompt leaves the machine;
  an unattended `faraday run --approve sandboxed` grants only answer-only delegations unless
  `workbench.delegate.auto_approve` says otherwise. Plan mode refuses it.
- `faraday rollback list|restore`: undo a run's file writes from its snapshots, refusing files
  you edited since unless `--force`.
- The control API serves `GET /v1/gpu` and an owner-only `POST /v1/gpu/extend`, and a run refused
  at the start because the day's GPU allowance is spent now says how to extend it.
- `faraday offload --doctor`, the router and the delegate tool skip a provider that is not signed
  in (a short, bare authentication failure flags it); the flag lapses after 30 minutes or on the
  next success.

- `faraday app`: a builder window (projects, chat, changes) separate from the dashboard, with a
  Dashboard tab inside it. Projects can be added and removed from the page.
- `faraday retention [--apply]`: prunes Faraday's own run events, resolved approvals, offload
  transcripts, rotated logs and journals to per-category windows (30 days for most; sessions and the
  knowledge store are never touched). Dry-run by default; skips files written in the last ten minutes.
  Measured: the module's tests pass; it has not yet run unattended on a schedule.
- Providers can declare `strengths` and `weak_at` task kinds, and the router and `delegate` tool take
  an optional `task` that puts the right provider first without removing any other.
- Claude Code is a provider (`claude -p`), outside the default chain so it is only used for
  review or integration tasks or when named. Not run: it needs a one-time sign-in.
- A `{venv_bin}` token in provider commands, so Antigravity's and Copilot's allow-lists can name this
  project's `python`, `pytest` and `ruff` without a path in config. Measured: Antigravity ran the
  project's tests through it.
- `faraday_ops/active_agents.py`: a record of which agent runs are in flight, reaped when a process
  dies. Nothing displays it yet.

- The App's Build tab is usable without typing a path: a "Create project" box (makes a git-initialised
  folder under `~/Faraday Projects`), a button that finds projects in your common folders (Desktop,
  Documents, Projects, code and similar) and adds one with a click, and a chat bound to the project's folder
  with streamed answers, plain-word steps, inline Allow / Not now cards and a list of changed files. A
  reload re-attaches to a run that is still going. Checked by hand in a browser against a sandbox; there is
  no automated browser test.
- New animated ASCII faces for the eye (nebula, buddy, Vesper), now the default. Eight phases map from the
  eye's nine moods and ease over about a second; one satellite per project or open worktree and a
  communing effect when two or more agent runs are live (`faraday_ops/active_agents.py`) are drawn over the
  face. `ui.face` (or `FARADAY_FACE`) picks the face; `helix` keeps the old one. Measured: about 5 ms to
  draw a 120x40 frame; pixel backends (X11, kitty, macOS, Windows) are only given glyphs they can draw. Not
  run: the macOS and Windows backends against a real display.
- `GET /v1/workbench/runs?workspace=&limit=` lists a project's runs newest first through an index.
- A provider CLI that dies on a transient network error (TLS handshake, connection reset) is retried
  up to twice with a note that partial work may exist.

- The thermal watchdog has a separate CPU pause threshold (`thermal.cpu_pause_at_c`, default 95, `null` to turn off) and
  keeps a GPU pause going while the GPU cannot be read instead of letting it lapse.
- A local model is refused when an NVIDIA driver is installed but does not answer.
- `faraday offload --install-missing` lists the installer commands and asks first; with no terminal it refuses unless
  `--yes` is given.

### Changed
- `faraday run --timeout` is now also the run's own runtime budget (it was fixed at 30 minutes).
- A quiet background process read (`proc_read`) waits up to 15 s and reports "still running" with the time.
- The agent's context fill is 60% of the model window by default (`workbench.runtime.window_fraction`),
  not 80%. At 80% a 64k model left too little room, the server truncated, and the reply came back empty.

### Fixed
- A `faraday run` that hit `--timeout` left its run recorded as "running"; it is now cancelled.
- A checkpoint restore could write or delete outside the project through a directory swapped for a symlink, or a name
  containing `..`; both are now refused and reported.
- One brief now counts as one run against `offload.max_runs_per_day` however many network retries it needed; retries are
  reported separately, and no retry is made if its note would push the prompt past the provider's size limit.
- The App's approval cards said "run a command" for GPU time, internet and delegation requests; they now say what is
  being asked, and the GPU card offers "Add time".
- The default face was almost black because its palette was dropped when parameters were copied; colour is
  now tested for every face and phase.
- `git -C <dir> push --force` and `git -c <key=value> push` were not recognised by the deny list that
  refuses a forced push; the subcommand is now found after git's global options.
- Local-model providers (`faraday-gemma`, `hermes`) now take the GPU lease and count against the GPU
  budget (a new `local_gpu` provider flag), and a local model is refused on a measured card that is too hot
  or after the day's GPU minutes are spent, with a hint to run `faraday gpu extend`.
- Checkpoint, restore and undo in `session.py` ran git with the open project's own config, so a hostile
  project could name a program (fsmonitor, a hook) for git to run; they now use the hardened git runner.
- Returning to a project in the App no longer replaces its multi-turn chat history with a single turn.
- The `learn` interview could not run a live provider because its scratch folder was outside the offload
  roots; that one folder is now allowed for that one call.
- A run no longer ends as succeeded while its own todo list is unfinished, nor fails on one empty model
  reply; an empty reply the server marks truncated shrinks the next window. A run that only reads for
  twelve steps in a row is told to write something or delegate.

## [0.1.0] - 2026-11-28

First tagged release. Early software: developed and tested on Linux (x86-64, NVIDIA
GPU). The OpenAI-compatible and Anthropic adapters, `faraday learn` against real
assistants, and the macOS and Windows paths are tested against fakes only and have
**not been run** against live services or machines.

### Added
- `faraday run`: one agent run with tools, a sandbox and approvals, text,
  JSON and JSONL output, and a read-only mode.
- Plugin API with failure-isolated loading, `faraday plugins`, and `faraday ext`.
  Plugins can register web tabs, console views and validated config sections; the
  registry, `faraday plugins` and `faraday doctor` report them. Rendering tabs and
  views in the workbench and console is not built yet.
- `faraday learn`: asks the command-line assistants you have installed what they know
  about how you work, shows the cleaned answers (instruction-like lines and anything
  that looks like a secret are removed and listed) and saves only the facts you tick.
  Nothing is sent without approval.
- `faraday doctor` and background process tools.
- A close-watch temperature tier (`thermal.watch_at_c`): from that point up the card is
  sampled every 5 seconds and logged, with no extra alert.
- `faraday gpu status|extend|reset`: today's GPU-minute allowance. When a run reaches it, the
  run now asks you to extend it (and says the cost is wear on the card) instead of failing;
  an unattended run never grants it and ends with a hint to run `faraday gpu extend`.
  A run that is refused before it starts does not yet offer the prompt.
- Each approved file write is snapshotted first (under `~/.faraday/rollback`, kept 14 days),
  recording what the run left so your later edits are not overwritten. The `faraday rollback`
  command is **not built yet**; the snapshots are there to be restored from by hand.
- A resumed session gets a short summary of the turns it would otherwise drop.

### Fixed
- Starting a second `faraday run`, the console or the dashboard marked another live
  process's runs as failed; runs are now failed only when their owner has exited.
- A single model timeout ended a long run; an unreachable model is now retried twice.
- The control server answered some rejected requests (401, 404, 405, 429) without reading the
  request body, so a client still sending got a broken pipe and a kept-alive connection could
  misread the leftover bytes as the next request.
- Stopping a background process could silently skip processes after one signal failed, and
  missed a command the sandbox starts in its own session.
- Streamed answers could disappear from the console transcript.
- A run that spent its step budget could return no result.
- Resumed long runs could drop the current goal from the model context.
