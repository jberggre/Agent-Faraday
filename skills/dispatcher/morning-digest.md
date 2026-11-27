---
skill: morning-digest
agent: dispatcher
tasks: [morning_digest]
tools: [ops_brief, ops_health, ops_orders_open]
max_steps: 4
stop_when: "one digest is produced, or a CRITICAL finding has been escalated"
escalate: architect
---

# Daily engineering digest (scheduled, local time)

The scheduled digest is deterministic: the same inputs produce the same lines.
It is not a creative writing task.

## Procedure

1. Call `ops_health`. If any finding is CRITICAL, stop and escalate to
   `architect:failure_root_cause` with the finding text. Do not compose a digest
   around a critical fault.
2. Call `ops_brief` with `persona="nebula"`. Send its text unchanged apart from
   whitespace. `faraday_ops.brief` already applies the persona rules; rewording
   it is how numbers become something else.
3. Deliver through the configured Telegram path (`faraday_ops check` /
   `brief --send`). The model does not call `ops_notify`; that tool is
   owner-only.

## Refusals

* Never skip a CRITICAL finding to keep the digest tidy.
