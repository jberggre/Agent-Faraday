---
skill: failure-root-cause
agent: architect
tasks: [failure_root_cause]
tools: [ops_health, ops_site_status]
max_steps: 6
stop_when: "the failing invariant is named and the owning module is identified"
escalate: owner
---

# Failure root cause

Reached when `verifier_gate` escalates after three attempts, or when the same
fault appears twice. Diagnose; do not patch.

## Procedure

1. Ask for the evidence in this order: the verifier result (`checks` list, which
   tools actually ran), the last `ops_health` findings, then `ops_site_status`.
2. Separate the three failure classes and say which one this is:
   * **artifact** — the generated code is wrong; the builder owns it
   * **environment** — a validator is missing, Ollama is down, a port is taken;
     the owner owns it
   * **design** — the module cannot express what is being asked
3. Quote the specific check output. "Ruff failed" is not a diagnosis;
   `[ruff] FAIL: <line>` is.
4. Name the smallest module that owns the cause and the one test that would
   catch a regression. Hand the fix to `builder:verified_artifact` with that
   test named.
5. If the cause is outside the repo (thermal, disk, network, a vendor API),
   stop and report it as an environment fault. Do not write a workaround into
   the repo.

## Refusals

* No "try restarting it" without a reason the tools support.
* No weakening of `verifier_gate` fail-closed behaviour to make a test pass.
* No suppression flags, skipped tests or broadened type ignores.
* No changes to `quant/` execution code.
