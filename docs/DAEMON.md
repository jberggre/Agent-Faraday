# The daemon

`faraday daemon` is the scheduler. It runs one loop, holds one lock, keeps one journal
and one GPU budget. It does bounded, leased work against goals you write, and stops
when you say so.

```bash
faraday daemon status        # is it running, what is it doing, what is paused
faraday daemon doctor        # why it is or is not running work
faraday daemon pause --duration 2h
faraday daemon resume
faraday daemon run           # the loop; normally started by faraday-daemon.service
faraday daemon run --iterations 3   # run N loops then exit (a test, not a service)
```

## Stopping it

- `faraday daemon pause` stops new work for a duration.
- A file named `STOP` in the data directory halts the daemon on its next iteration.
  The pause and the `STOP` file are checked every loop, so the kill switch works even
  while a sprint is waiting.

## What limits it

All limits are in the `daemon:` section of `config/config.example.yaml` (lay your own over it in
`~/.faraday/config.yaml`):

| Setting | Meaning |
|---|---|
| `gpu_start_below_c` | autonomous work does not start above this temperature |
| `gpu_abort_c` | a sprint stops if the GPU reaches this |
| `gpu_minutes_per_day` | measured GPU minutes allowed per day |
| `sprint.max_wall_minutes` | wall-clock limit for one sprint |
| `lease_file`, `lease_ttl_s` | one holder of the GPU at a time; a crashed holder blocks for at most the TTL |
| `idle_min_s` | the machine counts as in use below this idle time |
| `autonomy.cadence_s`, `backoff_s`, `max_consecutive` | how often it plans, and how it backs off |
| `sprints_enabled`, `planning_enabled` | the master switches for goal work and planning |

## Goals

`faraday goals` checks your goals file (`FARADAY-GOALS.md` in the checkout, yours; the
daemon never writes it). A job must name a goal it serves. `faraday queue` shows what
is ranked next; `faraday autonomy` shows what the worker did; `faraday needs-owner`
lists decisions waiting for you.

## Running it

`~/.faraday/daemons.json` is the declaration; `faraday units` renders it into
`~/.faraday/units/`, and `apply` links the rendered units into the user manager.
`deploy/systemd/` ships reference units for the daemon, the watchdogs, backups and the
weekly pass, and drift compares against them. The units are declarations, not installed
by default.
