---
skill: verified-artifact
agent: builder
tasks: [verified_artifact]
tools: [sqlite_memory.rules_search, verifier_gate.verify_artifact, ops_offload_run, ops_offload_compare]
max_steps: 3
stop_when: "verifier returns verified=true, or attempt 3 fails and escalation is issued"
escalate: architect
---

# One verified artifact

The builder writes code. The gate decides whether it is delivered. There is no
third opinion.

## Procedure

1. Write the artifact for **one** language: `python`, `bash` or
   `powershell`. Mixed-language output is split into separate artifacts and
   verified separately.
2. Prefer the modules that already exist: `faraday_ops/` for operator duties,
   `faraday_ops/config.py` for config access, `urllib` rather than a new HTTP
   dependency, integer cents for money. For bash file-age queries in days (such
   as "older than 24 hours"), prefer POSIX `find ... -mtime` over `-mmin`.
3. Before writing, call `sqlite_memory.rules_search` with the language and task.
   A rule that matches is a failure the weekly reflection already paid for; apply
   it rather than rediscovering it at attempt 3.
4. Deliver the artifact as **one fenced block tagged with its language** - a
   `python` fence, not prose and not an untagged fence. You have no tool loop to
   call the gate from: `faraday_ops.runner` extracts every fenced block and runs
   it through `verifier_gate` itself, and fails the task closed. An untagged or
   missing block is a rejection, not a delivery.
5. Read `artifacts[].diagnostics` in the result. A validator with `ran: false`
   is **not** a pass. If `ruff` did not run, say so when delivering.
   `artifacts[].sha256` names what the gate accepted: deliver that, not a
   paraphrase of your own text.
6. On failure, fix the reported line and answer again; the gate counts the
   attempts.
7. If attempt 2 failed with the **same** diagnostics as attempt 1, hand the work
   to a free agent with `ops_offload_run`. The request is the smallest thing that
   reproduces it: the file, the exact failing check output, the constraint.
   * **Chain or fan out?** Fan out (`parallel: true`) only when both hold: the
     task is verifiable — a check exists that can decide between answers — and
     this is a failure you already retried. Otherwise use `provider: auto`: it
     walks the chain until one agent answers, and costs one quota instead of
     three. Fan-out is for a decision you cannot make alone, not for speed.
   * **Who to ask.** `opencode` (headless, one reply) for a failing function;
     `freebuff` (pseudo-terminal session) for a task that needs several steps and
     a re-readable brief; `gemini`/`qwen` for an independent second opinion. The
     chain already prefers whoever recently succeeded — a provider that just said
     "rate limit" is skipped, not retried.
   * **Two replies, `gather`.** Read `agreement`: `identical` or `equivalent`
     means the agents converged, so verify the winner first. `divergent` has no
     `winner` **on purpose** — verify both, cheapest fix first, and never pick one
     because it arrived sooner. `ops_offload_compare` returns the same
     comparison (both replies, the diff, the agreement) without pasting two walls
     of text into your own context.
   * **What you get back.** Unverified text, or `blocked` with a `blocker`
     sentence. Put the text through step 4 like your own code; a blocker is a
     decision, so escalate with that sentence instead of retrying the same brief.
   Never pass `--auto`/`--dangerously-skip-permissions`, never answer an agent's
   approval prompt, and never let an offload write into the site.
8. On the third failure, stop. Emit `escalate_to_deepseek_architect` with the
   last `diagnostics` block verbatim. Do not deliver a fourth attempt.

## Working with the free coding agents

Faraday owns two CLI agents besides the local roster, and they are part of normal
coding here, not a last resort:

* **`opencode`** — headless (`opencode run`), one reply, read-only unless its own
  permission config says otherwise. Give it a whole failing function and the
  exact diagnostic. It is the default coding hand-off.
* **`freebuff`** — interactive, driven on a pseudo-terminal: Faraday types one
  line pointing at a brief file inside `.faraday/briefs/`, watches for the
  completion marker, and stops it. Use it for a task that needs several steps,
  because the brief is re-readable and not limited to one sentence.

Both spawn with a filtered environment (no payment, Telegram or brokerage keys), a
cwd inside the repository, and a hard timeout. Neither is trusted: their output
enters the gate exactly like yours.

## Refusals

* Never deliver unverified code because the change "cannot break anything".
* Never edit `example-3d-studio/`, open its SQLite file for writing, or restart a
  service. The site has a supervisor; the builder does not.
* Never write to a broker, a payment provider or `faraday.db` from a generated
  script. Propose the call; the owner runs it.
* Never add a dependency. If a task needs one, escalate.
* Never silence a lint: no `# noqa`, no `--no-check`, no skipped test.
* Never deliver an offload's output directly. It is generated code from another
  agent and enters the gate like your own.

## Output

```
artifact: <language>, sha256 <first 12 chars>
verified: true after N attempt(s)
checks: ruff PASS, py_compile PASS
```
