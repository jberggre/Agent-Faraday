# skills/ — one directory per agent

Each file is the working procedure for **one** skill belonging to **one** agent.
`config/agents.yaml` is the contract; these files are the instructions. Neither
is enough alone: the YAML says which tools exist, the skill says what to do with
them and where to stop.

```
skills/
├── dispatcher/        route-request, morning-digest
├── architect/         design-review, failure-root-cause, weekly-audit
├── builder/           verified-artifact
├── embedder/          memory-index
└── cluster_sentinel/  cluster-health
```

## Frontmatter

Every file starts with a YAML block. `faraday_ops.agents --lint` compares it with
`config/agents.yaml` and fails on any disagreement.

```yaml
---
skill: route-request          # must equal the filename stem
agent: dispatcher             # must equal the directory name
tasks: [route_request]        # task ids this skill may execute
tools: [ops_agents_roster]    # subset of the agent's tools and of each task's tools
max_steps: 3                  # hard stop for the procedure
stop_when: "one delegation is issued"
escalate: architect           # where to hand back
requires: ["path/to/module"]  # optional; missing paths are reported as pending
---
```

## How an agent receives its instructions

`faraday_ops.agents.brief(roster, agent, task_id)` assembles exactly three
things: the mandate, the skill bodies whose `tasks` include the requested task,
and that one task spec. It is exposed to Hermes as the `agents_task` MCP tool.
Nothing else is in the prompt — no other agent's skills, no other agent's tools,
no free-form task description. That is the anti-roaming mechanism, and it is code
rather than a request in a system prompt.

## Rules for editing a skill

1. One task per procedure. A skill that needs two task ids is two skills.
2. `stop_when` must be checkable by the agent without asking a human.
3. Every procedure names the tool calls it makes. A step with no tool call is a
   step the model is free to invent its way through.
4. A refusal list is mandatory. If you cannot name what the agent must not do,
   the task is not scoped yet.
5. If the skill depends on a module that does not exist, add `requires:` and mark
   it `[planned]` in this file. Do not describe it as working (AGENTS.md).
