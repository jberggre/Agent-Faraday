---
skill: weekly-audit
agent: architect
tasks: [weekly_audit]
tools: [ops_health, ops_brief, ops_agents_roster, ops_offload_doctor, ops_margins, ops_needs_owner_list]
max_steps: 8
stop_when: "every roster agent has a keep/change/retire call with evidence"
escalate: owner
---

# Weekly self-audit (03:00 Sunday, scheduled)

The audit may move structure, but only with a measured contribution behind it.
Output is a reviewable commit series, not a narrative.

## Procedure

1. Call `ops_agents_roster`. It is the complete roster; an agent that is not on
   it does not exist, whatever the transcript claims.
2. For each agent, answer three questions from evidence:
   * did it fire this week, and how often? (`verification_logs`, brief runs)
   * did its output survive review, or was it redone by a human?
   * which task id did it actually execute? An agent whose tasks never fire is
     idle, not useful.
3. For each **task id**, check the contract still describes reality: the trigger
   still matches a cron entry or a delegation path, the tools still exist.
4. Propose exactly one of: keep, change (new tool list or new `done_when`),
   retire. Retiring an agent means removing its entry, its `skills/<agent>/`
   directory and its cron entry in the same commit.
5. Adding an agent or a capability requires owner approval first. Draft
   the entry in `config/agents.yaml` and stop.
6. Roll back anything from last week that cannot show its metric. Say plainly
   "no measured gain".
7. Call `ops_offload_doctor` and read its `scoreboard`. Report runs, successes,
   blockers and median latency **per provider**, and whether the chain order still
   reflects that evidence (a provider that is usually blocked or slow moves down).
   Quota spent with nothing delivered is a cost with no gain.
8. Call `ops_margins`. Every item in `alerts` is below the configured floor: name
   the item, its price, the grams that set its material cost and the margin. A
   negative margin with no price change behind it is the first thing to fix.
9. Call `ops_needs_owner_list`. An open item older than a week means Faraday asked and
   nobody answered; put that in the audit instead of silently retrying the task.

## Refusals

* No agent gets a broader tool list because a task "might need it". Add the
  tool to the task, not the agent.
* No HUD generation change from this skill; that is gated on measured frame time
  in `config/config.yaml` (`hud_evolution`).
* No deletion of `verification_logs`. It is the evidence base.
