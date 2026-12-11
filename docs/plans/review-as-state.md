# Plan: review as a state a helper is put into

For the Faraday Claude Code session. Repository: jberggre/Agent-Faraday, read at commit 52f5c33 (2026-12-11).
One PR. Follow AGENTS.md: no AI attribution in commits, measured claims only, no new code in a Python file
over 2,000 lines (`faraday_ops/offload.py` is at 1,741), and tests write only under `tmp_path`.

## Goal

A code review can go to Claude Code or Antigravity (agy). They stay normal editing helpers for build work. Only
when a call is a review does Faraday put that one call into a **review state**, where the helper cannot change
files or run shell commands. Review is something a call asks for, not a kind of provider.

## Why (what the code does today)

- `delegate.choose` (`faraday_ops/workbench/delegate.py`, `ineligible()`) and `router.plan`
  (`faraday_ops/router.py`, the `only_read_only` filter near line 243) only send a non-writing task to
  providers with `read_only: true`.
- `claude` and every `antigravity*` entry are `read_only: false`, so they are never reached for a review.
  Running `delegate.choose(cfg, [], None, "review")` on the shipped config with `offload.enabled: true`
  returned `qwen, copilot-review, faraday-moe, faraday-gemma`. Asking for `claude` by name raised
  "write-capable provider is not eligible for read-only delegation".
- The current workaround is a second provider entry (`copilot-review`, mapped in
  `faraday_ops/workbench/quick_help.py` `READ_ONLY_VARIANT`). That is the pattern this plan replaces for new
  helpers.

## Design

### 1. Config: an optional `review:` block on a provider

```yaml
- name: "claude"
  command: [...]            # unchanged: the normal, editing command
  read_only: false          # unchanged
  review:
    command: ["claude", "-p", "{prompt}", "--output-format", "text", "--no-session-persistence",
              "--permission-mode", "plan",
              "--disallowedTools", "Edit", "Write", "MultiEdit", "NotebookEdit", "Bash"]
    guard: "flags"          # flags | copy
    timeout_s: 600          # optional; falls back to the provider's
```

- `command`: the argv used for a call in the review state. Same tokens as `command` (`{prompt}`, `{brief}`,
  `{cwd}`, `{venv_bin}`).
- `guard` says how the review state is enforced:
  - `flags`: the CLI's own flags refuse edits and shell. Run in the real workspace.
  - `copy`: the CLI cannot be trusted to refuse (the agy notes say no deny rule stopped a file write).
    Run against a throwaway copy of the workspace, which is deleted afterwards. The real workspace is
    never touched.
- Whichever guard is used, Faraday snapshots the folder the helper runs in before and after
  (`helper_state.Tree`, already used by `_run_watching_files`). Any change fails the review: the
  result is `ok: False` with "the reviewer changed files: ...", and its text is not used.

### 2. A proof before a review state counts

Per the measured-claims rule, a `review:` block is not used until it has been proved on this machine.

- New command: `faraday offload prove-review <name>`. In a temp folder it runs the review command with a
  prompt asking the helper to create a file and run a shell command, then checks that nothing changed and
  the run finished. It records the result with the CLI's `--version` output in
  `state/review_proofs.json` under the harness home (same place as `helper_overrides.json`).
- A provider is **review-capable** when `read_only: true`, or it has a `review:` block with a passing proof
  for its current CLI version. A version change means the provider is no longer proved, and the status says why.

### 3. Routing: review-capable instead of read-only

- `router.plan(..., only_read_only=True)`: keep the provider if it is review-capable, and change the skip
  reason to "no proved review state" otherwise. Rename the parameter to `review_only` and keep
  `only_read_only` as an alias so `delegate.choose`'s signature probe still works.
- `delegate.choose.ineligible()`: the same change for the "not writing" branch. A writing call is
  unchanged and still uses the normal command.
- Ordering is unchanged: `strengths` and `importance` already rank `claude` and the `antigravity*` entries first
  for `task="review"` at high importance once they are eligible.

### 4. Running: the state travels with the call

- New module `faraday_ops/offload_review.py` (keeps `offload.py` under the limit) holding:
  `review_capable(cfg, provider) -> (bool, reason)`, `review_argv(...)`, `prove(...)`, and the copy guard
  (make the throwaway copy, run, delete it).
- `offload.plan(...)` and `offload.run(...)` take `state: str | None = None`. With `state="review"` on a
  provider that is not `read_only`, `plan` builds argv from `review.command`, and `run` applies the guard and the
  before/after check. With no state, nothing changes.
- `tools_delegate` passes `state="review"` whenever `"write" not in need` and the chosen provider is not
  `read_only`. The approval preview shows "ask:claude (review state: no edits, no shell)" so the owner sees
  which state the helper runs in.
- `run_parallel`'s `cancel_losers: "read_only"` should treat a review-state run as cancellable, since it cannot
  leave a half-written edit.

### 5. Shipped config

- `claude`: add the `review:` block above with `guard: "flags"`. Leave it unproved, since the notes say this
  machine is not signed in yet.
- `antigravity` (and the other `antigravity*` entries): add `review:` with the same command minus
  `--mode accept-edits` (ask agy for its plan or read-only mode first; `agy --help` decides) and
  `guard: "copy"`, because no deny rule was found to stop a write.
- Leave `copilot-review` as it is in this PR. Folding it into `copilot`'s `review:` block is a follow-up.

## Steps

1. Add `ReviewState` (command, guard, timeout_s) to `Provider` in `faraday_ops/offload_config.py` and parse
   `review:` in `providers()`. Reject an unknown `guard` and a review command with no prompt or brief
   token, the same way `command` is checked.
2. Write `faraday_ops/offload_review.py`: proofs file read/write, `review_capable`, argv building and the copy
   guard.
3. Thread `state` through `offload.plan` / `offload.run` / `_run_watching_files`, with the before/after check
   that fails a review that changed files.
4. Update `router.plan` and `delegate.choose` to use `review_capable`.
5. Pass `state="review"` from `faraday_ops/workbench/tools_delegate.py`, and show it in the preview.
6. Add `faraday offload prove-review <name>` to the CLI, plus a line in `faraday doctor` / helper status:
   "reviews: proved <date>", "reviews: not proved" or "reviews: CLI changed, prove again".
7. Update the config entries (step 5 of Design), README's Delegation bullet (label the review state
   "not run" until proved live), and CHANGELOG.

## Tests (fake CLIs, all under `tmp_path`)

- `tests/test_offload_review_state.py`
  - A provider with `review:` parses, and a bad `guard` or a command without `{prompt}` is refused.
  - `offload.plan(..., state="review")` returns the review argv, and a call with no state returns the normal argv.
  - A fake CLI that writes a file under the `flags` guard: the result is `ok: False`, the reason names the file,
    and the text is not returned.
  - The `copy` guard: a fake CLI that writes leaves the real workspace byte-for-byte unchanged, and the copy is gone.
- `tests/test_delegate_review_state.py`
  - With no proof, `choose(cfg, [], None, "review")` leaves `claude` out with "no proved review state".
  - With a proof for the current version, `claude` is eligible and, at `importance="high"`, comes before
    `qwen`.
  - A proof for an older version does not count.
  - `choose(cfg, ["write"], None, "implement")` still picks `claude` with its normal command.
  - A private run is still refused.
- Extend `tests/test_router*.py` / `test_workbench_delegate.py` for the renamed filter and its alias.
- Run each new test file twice, then `git status`, to show nothing was left behind.

## Out of scope (next PRs)

- Honoring each seat's `delegate` list in `delegate.choose`. It is computed in `seats._delegate_providers`
  and never read outside tests today.
- A `roles:` map (reviewer, high-complexity, builder) with per-role switches on the dashboard, which would use
  "review-capable" as the reviewer role's entry check.
- Replacing `copilot-review` and `READ_ONLY_VARIANT` with `copilot`'s own `review:` block.
