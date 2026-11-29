# Faraday — goals

This file is yours. Faraday reads it; it never writes to it. Edit it whenever you
like: the daemon notices a change within a minute and re-ranks its work.

Format: one `##` heading per goal, with bullets underneath.

* `metric` — the number to move. It has to be something this machine can count.
* `target` — where the number should be.
* `horizon` — the date by which it should get there (`YYYY-MM-DD`).
* `source` — where the number comes from: `margins`, `revenue`,
  `gate`, `sites`, `bench`, `release`, or `sidejobs`.
* `direction` — `up` (higher is better) or `down` (lower is better; default).
* `weight` — how much this goal matters relative to the others (default 1).
* `note` — anything else you want Faraday to keep in mind.

A goal without `metric` and `source` is still read and reported — it just cannot
be scored, and it is never quietly counted as zero. Prose between headings is a
note. A typo is reported by `faraday goals --check`, not acted on.

Nothing in this file is a permission. Faraday cannot spend money, send a message
or publish anything, whatever a goal asks for; those stay owner decisions.

---

## Engineering — OpenSCAD gate pass rate stays above 80%

- metric: complex_model_success_rate
- target: > 80
- direction: up
- horizon: 2027-03-31
- source: gate
- weight: 5
- note: percentage of OpenSCAD models passing the verifier gate over the last 90 days

## Engineering — open release items drop to zero

- metric: release_items_open
- target: 0
- direction: down
- horizon: 2027-06-30
- source: release
- weight: 4
- note: every item on your release checklist must be closed or explicitly deferred
