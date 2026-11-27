# Faraday — goals

This file is yours. Faraday reads it; it never writes to it. Edit it whenever you
like: the daemon notices a change within a minute and re-ranks its work.

Format: one `##` heading per goal, with bullets underneath.

* `metric` — the number to move. It has to be something this machine can count.
* `target` — where the number should be.
* `horizon` — the date by which it should get there (`YYYY-MM-DD`).
* `source` — where the number comes from: `margins`, `revenue`,
  `gate`, `sites`, `bench`, `release`, or `sidejobs`.
* `weight` — how much this goal matters relative to the others (default 1).
* `note` — anything else you want Faraday to keep in mind.

A goal without `metric` and `source` is still read and reported — it just cannot
be scored, and it is never quietly counted as zero. Prose between headings is a
note. A typo is reported by `python -m faraday_ops goals --check`, not acted on.

Nothing in this file is a permission. Faraday cannot spend money, send a message
or publish anything, whatever a goal asks for; those stay owner decisions.

---

## Engineering — gate pass rate stays above 80%

- metric: gate_pass_rate
- target: 0.8
- horizon: 2027-03-31
- source: gate
- weight: 5
- note: measure the fraction of runs that pass all checks on the first attempt

## Engineering — open release items drop to zero

- metric: open_release_items
- target: 0
- horizon: 2027-06-30
- source: release
- weight: 4
- note: every item on your release checklist must be closed or explicitly deferred
