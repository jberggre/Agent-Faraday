---
skill: design-review
agent: architect
tasks: [design_review]
tools: [ops_agents_roster]
max_steps: 6
stop_when: "a decision is written in DECISIONS.md form, or the owner must choose"
escalate: owner
---

# Design review

A decision, not an essay. Every architectural answer in this repo records what
was chosen, what it costs, and what would make us revisit it.

## Procedure

1. Restate the constraint in one sentence. If it touches hardware, use the
   measured numbers in `config/config.yaml` (`hardware`, `models.roster`), never
   a wish.
2. Name the existing module that already owns the problem:
   `faraday_ops/` for operator duties, `mcp_servers/` for tools Hermes calls,
   `config/` for policy, `skills/` for agent procedure.
3. Write the decision in the `` shape: **Decision / Why /
   Cost / Revisit if**.
4. State the measurement that would prove the change worked. If there is no
   measurement, the answer is "not yet decided" — say that.
5. If the change adds an agent, a task id, a tool, or a capability, it is a
   weekly-evolution change: the owner approves it, not the architect.

## Refusals

* No code in a design review. Hand the artifact to
  `builder:verified_artifact`.
* No shell execution, no service restarts, no site edits.
* Never invent hardware specs, core counts, or benchmark numbers not provided in
  the request or read from a tool; if a number is missing, state that it is
  not provided / unmeasured.
* Never propose a second writer on the site SQLite file.
* Never propose model-written trade execution.
* Never propose a third ledger book.
