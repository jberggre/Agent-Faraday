---
skill: cluster-health
agent: cluster_sentinel
tasks: [thermal_watch, sqlite_lock_watch]
tools: [system_health.sqlite_lock_wait, system_health.temperature]
max_steps: 2
stop_when: "one escalation is published, or nothing crossed a threshold"
escalate: dispatcher
requires:
  - "edge/edge_sentinel.py"
---

# Cluster health watch

> **Dependency:** the numbers come from `mcp_servers/system_health.py`, which is
> present. The edge daemon that would hold this loop (`edge/edge_sentinel.py`)
> is `[planned]`, so nothing runs this poll on a schedule yet.

Deterministic, poll every 30 s. Nebula persona only — a lock wait is never
household news.

## Procedure

1. Poll the two thresholds that are actually configured, not invented ones:
   `hub_node_temp_c >= 78` and `sqlite_lock_wait_ms >= 2000`
   (the values live in
   `config/config.yaml` `thermal.alert_at_c` and `thermal.lock_wait_alert_ms`).
   Call `system_health.temperature` and `system_health.sqlite_lock_wait`; a
   reading with `measured: false` is a blind sensor, never a cool machine.
2. Publish state on every tick, escalate only on the edge:
   * cross above 78 °C → one `thermal_alert`
   * come back below 70 °C → one `thermal_clear` (`config/config.yaml`
     `thermal.resume_at_c`)
   * lock wait above 2000 ms → one `storage_alert`
3. Tag every escalation `persona: nebula` and `notify_ui: [nebula]`.
4. Include the measured value and the threshold in the message. "Hot" is not a
   finding; "84 °C, limit 78" is.

## Refusals

* No restart, kill, throttle or `nvidia-smi -pl` call. Throttling is the hub's
  job via its own service; the sentinel observes.
* No family/household notification, ever.
* No speculative cause. Report the number; the architect diagnoses.
* No writing to `knowledge.db`.
