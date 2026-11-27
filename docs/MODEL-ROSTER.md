# Model roster — what was measured on this card

Every number here came from a run on the hub on 2026-11-25, not from a model
card. The instrument is `faraday probe` (`faraday_ops/probe.py`); the scoring
rules it applies are covered by `tests/test_probe.py`, which needs no GPU.

* Card: RTX 4070 Ti SUPER, **16,376 MiB**, idle baseline **~950 MiB**, 33 °C.
* Ollama **0.40.16**, `OLLAMA_MAX_LOADED_MODELS=1` (read back from
  `systemctl show ollama`), `OLLAMA_CONTEXT_LENGTH=65536`.
* Nothing else was loaded: the daemon was running its loop with no sprint live
  (`faraday daemon status`: `run.live: false`, `run.status: needs_owner`).

## What each measurement means

| Field | How it is taken |
|---|---|
| cold request | model unloaded first, then one request; **includes the load** |
| warm request | the second identical request, same context |
| VRAM the card lost | `nvidia-smi` used after the load **minus** used on an empty card |
| Ollama's own report | `size` / `size_vram` from `/api/ps` |
| JSON | two fixed schemas (`route`, `extract`), parsed and validated, N trials |
| tools | one declared function (`lookup_count`), name and arguments checked |

`ollama ps` under-reports what the card is holding — it reported 2.0 GB resident
for a `gemma4:12b` the card showed had taken 10.9 GB. The card's own counter is
the one that decides what fits, so the table below uses it.

## Results

| model | ctx | thinking | cold | warm | VRAM lost | JSON | tools |
|---|---|---|---|---|---|---|---|
| `gemma4:12b` | 32768 | off | 7.81 s | 0.06 s | 10,862 MiB | **5/10** | **5/5** |
| `gemma4:12b` | 32768 | on (default) | 4.43 s | 0.32 s | 10,889 MiB | **7/10** | **5/5** |
| `gemma4:12b` | 65536 | off | 7.01 s | 0.06 s | 11,385 MiB | 1/2 (1 trial) | 1/1 (1 trial) |
| `gpt-oss:20b` | 32768 | on (template default) | 12.03 s | 0.34 s | 13,861 MiB | **6/6** | **3/3** |
| `gemma4:26b-a4b` | 32768 | off | 24.55 s | 0.09 s | **14,587 MiB** | **10/10** | **5/5** |

At 65536 the card sat at **12,373 / 16,376 MiB**; the earlier claim of "12.3 GB
of 16.4 GB" for the dispatcher therefore holds.

`gpt-oss:20b` at 32768 reported 91% GPU (12,061 of 13,222 MiB resident) and the
card at **14,849 / 16,376 MiB** — it fits, with about 1.5 GB left and 9% of the
weights on the CPU. A 65536 context was not measured for it: 32k already puts
the card at 91%, so a 64k load is a spill, not a test worth three minutes.

`gemma4:26b-a4b` (25.2B Q4_K_M, **18 GB on disk**, vision + tools + thinking)
at 32768 put the card at **15,574 / 16,376 MiB** and reported 82% GPU / 18% CPU:
the 18 GB of weights cannot fit in 16,376 MiB, so about 3.6 GB of layers stay in
system RAM. Warm turns are still fast (0.09 s to first token) because the active
path is a 4B slice of the experts, but the cold load is **24.55 s** against the
12b's 7.81 s. It is the only model measured that took all ten schema trials and
all five tool calls.

### Where the JSON failures are

They are not parse failures. `gemma4:12b` answers the routing schema with a
fenced object, but picks the wrong owner:

```
route, thinking off, 0/5 accepted:
  {"agent": "vision", "task": "morning_digest"}      # right task, wrong agent
```

`morning_digest` belongs to the dispatcher. The extraction schema (customer, grams,
date) passed **5/5** in both thinking modes, and the tool call passed **5/5**, so
the failure is routing judgement, not JSON shape. Thinking bought two of five
routing decisions and cost 30× the latency on that turn (0.16 s → 4.94 s).

## `gpt-oss-20b-heretic`: the import that failed

The plan's intended resident model does not work on this host in this Ollama,
and that is a measurement rather than an opinion.

The community tag `hf.co/bartowski/p-e-w_gpt-oss-20b-heretic-GGUF:MXFP4_MOE`
(MXFP4_MOE, 12 GB, 20.9B parameters) ships a **corrupt chat template**:

```
… {{ end }}{{ if .Prompt }}tart|>user<|message|>{{ .Prompt }}<|end|>{{ end }}
                               ^ missing "<|s"
```

and its stops include `<|channel|>`, `<|message|>`, `<|start|>` and `<|end|>`, so
the assistant's own channel marker ends generation before a token of answer.

Measured behaviour, three ways:

| Build | Request | Result |
|---|---|---|
| as shipped | `/api/chat` at every `think` level | `content: ""`, `eval_count: 6`, `done_reason: stop` |
| as shipped | `/api/generate` | `response: ""`, `eval_count: 3` |
| rebuilt: hand-repaired template, stop `<|return|>` | `/api/chat` | `content: ""`, `eval_count: 6` |
| rebuilt: official `gpt-oss:20b` template verbatim | `/api/chat` | `content: ""`, `eval_count: 1` |
| **control** `gpt-oss:20b` | same harness, same prompt | `content: '{"ok": true}'`, 52 tokens |

The control is the point: the harness, the card and the template are fine, and
the same request against the official weights answers. With the official template
the heretic weights stop after **one** token. This quant ends before it writes.

Consequence: **not adopted.** The `gpt-oss-heretic:20b` alias was removed so no
config can point at it; the original community blob is still in Ollama's store
(12 GB) and can be deleted with `ollama rm
hf.co/bartowski/p-e-w_gpt-oss-20b-heretic-GGUF:MXFP4_MOE` when the owner wants the
space back.

What would reopen it: a different quant of the same model, or a re-download of
this one. The acceptance test is this probe, not a model card — it has to answer
at all, then match the incumbent's **5/10 JSON** and **5/5 tools** at the
configured context before it can hold a role.

## The Buddy row: `gemma4:26b-a4b` fits, so it is the vision model

The plan said: attempt the 26b, and keep the 12b only if it genuinely does not
fit 16 GB. The registry does serve that tag — `gemma4:26b-a4b`, Ollama shows
25.2B parameters, Q4_K_M, 262,144 context, capabilities `completion, vision,
tools, thinking` (thinking default **on**) — and it is 18 GB on disk.

At the vision role's configured 32,768 context, with nothing else resident:

| | `gemma4:26b-a4b` | `gemma4:12b` |
|---|---|---|
| VRAM the card lost | **14,587 MiB** | 10,862 MiB |
| card after load | 15,574 / 16,376 MiB (802 MiB left) | 11,857 / 16,376 MiB |
| GPU / CPU split | 82% / 18% | 100% / 0% |
| cold request (load included) | 24.55 s | 7.81 s |
| warm request | 0.09 s | 0.06 s |
| JSON schema | **10/10** | 5/10 |
| tool call | **5/5** | 5/5 |

**Decision: adopt the 26b for `vision`.** It fits at 32k (802 MiB spare, one
model resident by `OLLAMA_MAX_LOADED_MODELS=1`), it is the only candidate that
answered every schema trial, and its warm latency is as good as the 12b's. It
was measured with `think: false` and it did not spend a token on analysis (2
tokens in the load turn). That matters because a thinking model spends its
completion budget on analysis before it writes: the 12b answered *nothing* in
the first smoke run for exactly that reason.

The cost is honest: 24.55 s of cold load per photo on a cold card, 18% of the
weights on the CPU, and 802 MiB of card headroom. The plan's fallback stays
written down: `gemma4:12b` at 10,862 MiB and 5/10 JSON takes the role back if a
future context, a second resident model, or a driver change stops 15.5 GB from
fitting.

## Per-agent smoke

One real turn per agent, through `runner.run_agent` (so the roster contract, the
brief and the verifier gate all apply), on 2026-11-25 with `vision` on the 26b
and the builder's thinking off:

| agent | model | answered | contract gate | time | tokens |
|---|---|---|---|---|---|
| `dispatcher` | `gemma4:12b` | yes | **no** — a routing turn returns no artifact for the verifier | 9.8 s | 1,156 |
| `vision` | `gemma4:26b-a4b` | yes | **yes** | 16.2 s | 809 |
| `architect` | `deepseek-r1:14b` | yes | yes | 20.5 s | 1,131 |
| `builder` | `qwen3.6:35b-a3b` | **yes** | **yes** (2 attempts) | 25.3 s | 3,361 |
| `embedder` | `nomic-embed-text` | n/a — utility agent, no model turn | — | — | — |
| `edge_sentinel` | none | n/a — deterministic | — | — | — |
| `cluster_sentinel` | none | n/a — deterministic | — | — | — |

The dispatcher's `no` is the contract working as written, not a dead model:
`route_request` may call `verifier_gate.verify_artifact`, so `runner` treats the
task as gated and a smoke sentence has no artifact to verify. The first smoke run
before the settings below had `vision` **answering nothing** — 1,809 tokens of
analysis channel and no content, because thinking consumed the token budget.
Setting `think: false` and `max_tokens: 512` on that role is what turned it into
798 tokens and a passed turn.

### The builder's empty answer, and the two remedies that were measured

Before this pass the builder returned an empty answer in two consecutive smoke
runs (51 s, 7,281 tokens). Reproduced first: with a task-shaped request it wrote
an artifact only on its **third** attempt (46 s, 7,832 tokens), and the meta
prompt of the smoke never got one at all. The cause is the analysis channel:
`qwen3.6:35b-a3b` thinks by default, the builder inherits
`DEFAULT_MAX_TOKENS = 1024`, and the thinking consumes the whole budget before a
token of answer exists.

Two remedies, each measured twice on the same request plus the smoke prompt
(`py-clamp` through `runner.run_agent`, so the gate scores it):

| remedy | task result | mean wall | mean tokens | attempts | smoke |
|---|---|---|---|---|---|
| A: thinking on, cap **4096** | 2/2 verified | 19.8 s | 2,762 | 1, 1 | **empty after 3 attempts**, 13,461 tokens, 113.3 s |
| B: **thinking off**, cap 1024 | 2/2 verified | **1.9 s** | **1,746** | 1, 1 | answered, 3,364 tokens, 2.6 s |

**Decision: B.** Raising the cap does not fix the defect — the thinking simply
runs longer (13,461 tokens over three attempts) and the smoke still returns
nothing. Turning thinking off makes the role answer, passes the gate on the
first attempt for both task trials, and is **10× faster** (19.8 s → 1.9 s) and
1.6× cheaper in tokens than remedy A on the same work. The cap stays at the
inherited 1,024 because B answered inside it; raising it is only worth revisiting
if a real artifact ever comes back truncated.

## What the roster is set to

| Role | Model | Settings | Why |
|---|---|---|---|
| dispatcher | `gemma4:12b` | resident, 65,536 ctx, `think: false`, keep 24 h | 0.16 s routing turns; measured 11.4 GB |
| vision | `gemma4:26b-a4b` | cold, 32,768 ctx, `think: false`, 512 tokens, keep 5 m | 10/10 JSON, 5/5 tools, 14.6 GB of the card; 12b is the fallback |
| architect | `deepseek-r1:14b` | cold, 16,384 ctx, keep 5 m | 16k keeps it on the card (measured 15 GB at 16k) |
| builder | `qwen3.6:35b-a3b` | cold, 65,536 ctx, `think: false`, keep 5 m | thinking off made it answer: 1.9 s, 1,746 tokens, gate on the first attempt; benchmark baseline 7/10 |
| embedder | `nomic-embed-text` | batch | unchanged |

`OLLAMA_MAX_LOADED_MODELS=1` was already set in the service environment and was
read back, not assumed. One model resident at a time is what makes these numbers
add up.

## The benchmark baseline (first run, 2026-11-25)

`faraday benchmark --run` scored the frozen 10-task set through `runner.run_agent`
with this roster. It had never been run before, so this is the number any future
prompt or context change has to beat — same digest (`e10ffba9dac66318`, version
1), or `--compare` refuses.

**7/10 passed.** First run saved at
`/var/lib/faraday/benchmark/run-20261125T150400-e10ffb.json`.

| task | language | result |
|---|---|---|
| `py-clamp` | python | pass |
| `py-atomic-write` | python | pass |
| `py-parse-duration` | python | pass |
| `py-csv-sum` | python | pass |
| `sh-backup` | bash | pass |
| `sh-wait-port` | bash | pass |
| `sh-stale-files` | bash | pass |

The owner chose to waive only the **absence** of a record: an unclaimed model is
judged by the live mesh checks, while malformed, stale, forged, or rejected
records still fail. The second run, same digest (`e10ffba9dac66318`), is saved at
`/var/lib/faraday/benchmark/run-20261125T232753-e10ffb.json`; it also scored
**7/10**, and the OpenSCAD result changed:

| task | language | result |
|---|---|---|
| `scad-cup` | openscad | **pass** — the unclaimed model cleared the live mesh checks |
| `scad-bracket` | openscad | fail — the answer carried no fenced OpenSCAD artifact |
| `scad-vent` | openscad | fail — `verifier_gate` rejected the OpenSCAD artifact at compile |

The provenance rejection is gone: `scad-cup` is the same hand-written part that
used to fail only on the missing record. The remaining two are model-output
problems, not a record-policy problem, so the OpenSCAD third is no longer
structurally unpassable. The first run's three failures were all provenance;
the second run proves the waiver without weakening a claimed record.

Cap was ruled out as the cause of the first run: running `scad-cup` and
`scad-vent` at `max_tokens` 1024, 2048 and 4096 produced a closed fence every
time (2 fences, answer ending in ` ``` `), so nothing was truncated there. The
fence was not that run's issue; the provenance rule was. The second run's
`scad-bracket` failure is different: the model returned no fence at all.

The gate still refuses a claimed record that is malformed, stale, forged, or
rejected; the waiver is only for a file that never claimed one. The next
quality step is the builder's output for `scad-bracket` and `scad-vent`, not a
provenance change.

## Open decision (owner)

`gpt-oss:20b` is installed, answers every schema (6/6 JSON, 3/3 tools) and is
strictly better at routing than the incumbent — but it is 13.9 GB of a 16.4 GB
card, 1.2 s per routing turn, and it is the **unaltered** model, not the
abliterated one the plan named. Swapping the dispatcher to it changes the
model's alignment posture, which is the owner's call, so the roster stays on
`gemma4:12b` until that call is made.
