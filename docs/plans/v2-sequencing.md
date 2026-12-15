# Plan: Faraday v2, sequenced for a single owner while learning

Drafted 2026-12-15 against commit `1fc177d` (clean tree; 9,191 tests passed in 18 min 12 s; every gate green).
It answers the v2 architecture blueprint by reordering it, correcting it where it is wrong, and adding the
phase it omits. Nothing here is a rewrite of the blueprint's goals; the goals stand. What changes is the order,
and what must be true before each step is allowed to start.

This file is the plan. Each item names its own measurement, because a plan whose items cannot be checked is
the reason this repository has twelve "not run" caveats in its README.

## The judgement in one paragraph

v2 is directionally right and sequenced wrong. Six phases that each open with "build the X subsystem" is how a
consolidation stalls while the old tree keeps running beside it. What this project needs first is the two things
that make every later step safe: a security boundary that is proven rather than designed, and a per-module
keep/cut/extract table. After that it needs proof, not code. The suite is fast, the features are many, and almost
nothing has been run against a live provider.

## What is measured, and what the blueprint gets wrong

| Claim | Blueprint | Measured at `1fc177d` |
| :---- | :---- | :---- |
| Tracked files | 1,558 | 1,558 |
| `faraday_ops/` files | 469 | 469 |
| `config/config.example.yaml` | 1,250 lines | 1,249 |
| `web/workbench/` lines | 59,380 | 63,275 |
| Sequential tool loop | yes | yes: `workbench/runtime_worker.py:489` runs each call in order |
| Sub-agent cap | 15 steps | yes: `SUBAGENT_STEPS = 15` |
| Module paths cited | 67 | 60 exist; 5 are under `workbench/`; `plan_gates_docs.py` and `sandbox_macos.py` do not exist |
| Workbench language | vanilla JS | vanilla JS; the only 8 TypeScript files are under `art/nebula/` |
| Full Python suite | not stated | 9,191 passed, 26 skipped, 18 min 12 s |
| Browser suite | not stated | 1,045 assertions, 4.5 s |
| Cold `faraday version` | not stated | 367 ms |

The blueprint's size figures mostly round, which is to its credit. The five misattributed paths are the real
defect: "consolidate `convtree.py`" is unactionable until you know which tree you are moving from.

## Definitions used below

- **Measured**: a number in this tree, reproducible by a command written next to it.
- **`[planned]`**: designed, not built. This plan uses the repository's own convention; do not promote an item
  without its measurement.
- **Door**: the point where a phase is allowed to start. A phase that fails its door does not begin; the previous
  phase continues or the plan stops.

---

## Phase 0: clean up what the plan would step on

**Cost:** about a day. **Door:** none; this is safe to start today.

### 0.1 Correct the blueprint's module paths

- `runtime_tooling.py`, `tools_assist.py`, `convtree.py`, `store.py`, `anthropic_model.py` all live under
  `faraday_ops/workbench/`.
- `plan_gates_docs.py` does not exist. `sandbox_macos.py` is `faraday_ops/workbench/sandbox_macos.py`
  (its launcher is `sandbox_macos_launch.py`).
- **Measurement:** `git grep` finds no path in the blueprint that this tree does not track.

### 0.2 Stop the two leftover browser processes

Measured today: 14 `faraday-chrome-profile` processes are alive and holding port 9222, plus 2 `faraday-chromium`.
Handoff item 1 requires none of these after a live smoke test. Killing them is safe; finding what relaunches
them is the diagnosis. If it was a smoke test, the test should close the browser it opens.
- **Measurement:** `pgrep -c faraday-chrome-profile` is 0 and port 9222 is free, after a fresh checkout with
  no manual kill in the preceding hour.

### 0.3 Re-point the handoff at the one remote

`ops/FARADAY_HANDOFF.md` still says `git push public main` and "ahead of `public/main`"; there is no `public`
remote named `origin`, which is the public Agent-Faraday repository.
- **Measurement:** `git grep -n 'public main\|public/main' ops/` returns nothing.

---

## Phase 1: make the trust layer provable before touching it

**Cost:** about a week. **Door:** Phase 0 complete. **Why first:** this is the only part of v2 that can fail
silently. A rewrite of the approval and sandbox path that is wrong looks exactly like one that is right until
something escapes.

### 1.1 Write the adversary test that fails today

Not a unit test with a fake. An assertion against real kernel behaviour: a command that must be denied and is
not, or a path that must be read-only and is not. The repository already proves Landlock ABI 6 plus seccomp
with a 0.1 KB canary on every push (see `.github/workflows/`); this extends the same habit across the whole
policy surface (`safety/gate.py`, `hooks.py`, `box/`, `egress_*.py`, `workbench/sandbox.py`).
- **Measurement:** the new test fails before the fix and passes after, run twice, writing only under `tmp_path`.
- **Why it comes before any `policy/` work:** the blueprint proposes one `PolicyVerdict` pipeline for local
  tools, MCP calls and wrapped CLIs. That rewrite must be written *against* a test like this or it is
  unverifiable.

### 1.2 Record `faraday box prove` on this machine

The handoff and the blueprint both call OS-enforced sandboxing of *other agents* the differentiator no
competitor has. The tree has the rungs; a recorded transcript is what makes the claim measured.
- **Measurement:** one run's output saved in the changelog, naming the kernel and the Landlock ABI it reported.

### 1.3 Only then merge the policy surfaces

One decision point (`allow` / `prompt` / `deny`) evaluated identically for local tools, MCP calls and wrapped
CLIs, preserving Rung 1 to 3 rather than replacing them.
- **Measurement:** 1.1 and 1.2 still pass, and no test in `tests/` that touches approvals or the sandbox was
  weakened to get there (diff review of every changed assertion).

---

## Phase 2: decide what dies

**Cost:** about a week, most of it thinking. **Door:** Phase 1 complete.

152,254 lines to 15,000 is ten to one. The blueprint says *where modules move* and never *what is deleted*.
Nobody can execute a ten-to-one shrink without that column.

### 2.1 The per-module disposition table

Produce `docs/plans/v2-disposition.md`: one row per module in `faraday_ops/`, today's line count, and one of
**keep**, **move**, **extract** (to a plugin), **delete**. Rows must sum to near the 15k target, and the
arithmetic is shown in the file.

### 2.2 Extract the storefront first, as the worked example

Measured: 13 of the 89 terminal commands belong to a *local* plugin and are absent from this public tree:
`sync-orders`, `ledger`, `stripe-event`, `margins`, `experiment`, `print-job`, `quote`, `filament`,
`marketplace`, `listing`, `revenue`, `leads`, `catalogue`. They are the clearest win and the least defensible
reason to keep a storefront inside a coding harness. Extracting them proves the plugin story end to end
before it is applied to anything that matters.

### 2.3 If the table does not sum, say so

The honest outcome of a shrink with no delete list is 15k of new names over the same behaviour. Writing that
down in September costs a paragraph; discovering it in Phase 5 costs a quarter.

- **Measurement:** every module in `faraday_ops/` has a disposition, the arithmetic is in the file, and
  `faraday plugins` still lists the extracted plugin while its absence cannot break the CLI.

---

## Phase 3: ship what a user can see

**Cost:** two to three weeks. **Door:** Phase 0 complete (Phases 1 and 2 may run in parallel with this).

This phase is absent from the blueprint and it is the one that keeps the project alive. Without it the next
eight weeks produce a document and a table.

### 3.1 Decide and build the approval selector where a newcomer actually is

Measured by driving the three tiers on one fresh link at 432×788: **no tier draws the approval selector on the
landing page** (the composer offers "Send to …" until a project is open), and `permsDefault` in
`web/workbench/app-main.js` never reads the experience level, so every tier silently starts on *Auto* while
`docs/SANDBOX_AND_APPROVALS.md` describes *Auto* as a deliberate choice.
- Decide: selector on the landing page, defaulting to *Ask* for `never_coded` and `know_a_little`.
- **Measurement:** the same tier drive as item 5 of `docs/plans/next-round.md`: the selector is present and
  reads *Ask* at both non-developer tiers, the layout is unchanged (grid ends 508 px, composer begins 548 px,
  `scrollHeight == clientHeight`), and the browser suite still passes.

### 3.2 The two live review proofs

`faraday offload --prove-review claude` and `faraday offload --prove-review agy`, on this machine.
- **Measurement:** both transcripts in the changelog, or a written note that this machine's signed-in state
  does not permit it and the item stays `[planned]`.

### 3.3 One `faraday learn` transcript against a real installed CLI

With the six scrubber stages visible in the output (`malformed` → `instruction` → `secret` → `too_long` →
`duplicate` → `over_limit`).
- **Measurement:** the transcript, plus the count of lines dropped at each stage.

### 3.4 One paragraph per round at the top of `CHANGELOG.md`

89 commands means the *Added* section is unreadable by a stranger. A one-paragraph round summary above the
list fixes the reader side without touching the entries.
- **Measurement:** the newest round has its paragraph and the entries below it are unchanged.

---

## Phase 4: the local-model harness, on its own

**Cost:** three to four weeks. **Door:** Phase 3 complete, and a benchmark recorded before any change.

The blueprint puts this in Phase 1 beside live-proof retirement. They are unrelated, and this one depends on a
live model, which makes it the slowest feedback loop in the document. It gets its own phase and its own
baseline.

### 4.1 Record the baseline first

`faraday benchmark` exists. Record TTFT and tool-call pass rate on this machine (RTX 4070 Ti Super, the
installed models: `qwen4:35b-a3b`, `gemma4:26b-a4b`, `gemma4:12b`, `gpt-oss:20b`, `deepseek-r1:14b`).

### 4.2 Inference settings, measured one at a time

`--jinja`, KV-slot pinning (`--slot-save-path`), prompt-lookup decoding. `llama_swap.yaml` already carries
`-fa on`, `-np 1`, `q8_0` caches and `single_gpu`; none of those may regress.

### 4.3 Parallel read and network dispatch

Confirmed sequential. Parallelise reads first; writes stay sequential until worktree isolation is proven.

### 4.4 Cache-stable prompt prefixes

Remove `pace.time_note` and `pace.read_note` from the prompt prefix; they are why cache hits are lost every
turn.

- **Measurement:** the benchmark shows tool-call pass rate up and TTFT down against 4.1, the numbers are in
  `docs/MODEL-ROSTER.md`, and nothing in the sandbox path changed.

---

## Phase 5: the kernel, the bridge, and the UI

**Cost:** the rest of the quarter. **Door:** Phase 2's table still sums and Phase 4's benchmark improved.
Entered one item at a time.

1. **`kernel/`**: async loop, worktree write subagents, canonical event bus. Exit gate: three parallel sub-agent
   worktrees complete with zero merge conflicts.
2. **`bridge/` and `fleet/`**: Tier 1 (MCP/ACP), Tier 2 conformance adapters, Tier 3 desktop plugin;
   quota-pool routing with thermal hysteresis. Exit gate: all conformance scenarios pass per adapter, and the
   dry-run router prefers an expiring 5-hour pool.
3. **`code_intel/`**: Tree-sitter and LSP, with the current Python-AST path kept as the fallback so non-Linux
   hosts stay honest. This adds the project's first build dependency; say so in the changelog.
4. **The 4-file config and 6-group CLI**, with `faraday config migrate` and one year of aliases for every
   renamed command. `faraday_ops.learn` → `faraday_core.memory` is a contributor-visible break and is
   written down as one.

**TypeScript stays `[planned, no decision]`** until a Vite build still passes `node --test
web/workbench/test/*.test.mjs`. That loop is 1,045 assertions in 4.5 s; losing it to a bundler is the worst
trade on this page.

---

## Owner decisions, by phase

| Phase | Decision | Why it is the owner's |
| :---- | :---- | :---- |
| 1 | Is the policy merge this quarter? | It is the riskiest change on the page. If not, Phase 1 shrinks to 1.1 and 1.2 and everything else moves up. |
| 2 | Does the 15k target survive the table? | The table is where a cosmetic shrink and a real one stop being the same document. |
| 3 | Default permissions for the two non-developer tiers | Safety policy, not a technical choice. The plan's proposal: *Ask* on the landing page. |
| 4 | Is the GPU available for benchmarks? | A live benchmark needs the machine quiet; that is the owner's call. |
| 5 | 4-file config now or after the kernel? | It breaks contributor-visible commands and deserves a deliberate yes. |

## The image route after Phase 4

A third unverified area the blueprint does not touch: generating pictures through the connected web helpers.
Measured once on 2026-12-15 by `faraday probe --images`: `gemini_web` returned one PNG (10,494 B, 31.98 s) and
`copilot_web` one PNG (11,258 B, 27.66 s); the report landed under `--out`, not the configured runs directory.
It proves the route works on request and nothing more. Wiring it into a scheduled check so a driver regression
is caught without a live smoke test is `[planned]`.

---

## What is deliberately not in this plan

- The seven first-party plugin extractions (desktop GUI, outbox, nightshift, faces, voice, remote, Hermes
  skills). They follow Phase 2's table; naming them here would be a guess about what that table says.
- Any date. Durations are costs, not promises; the one date in this file is the state it was measured at.
- New claims about competitors. The blueprint's matrix is plausible and unverified here, and this plan does
  not repeat what it could not check.

## The rule that applies to every phase

Measurement or silence. A test that fails before and passes after, run twice; `git status` clean; a live
transcript; or a number in the changelog. Anything that cannot be measured yet stays `[planned]`, including
most of the blueprint.

If only one thing from this plan is done, do **1.1**. Everything else in v2 is safe to defer exactly as long
as the approval and sandbox boundary is unproven, and unsafe to defer the moment anyone starts refactoring it.
