# Plan: the round after this one (2026-12-15)

Drafted once the previous round's items 1, 2 and 4 were measured and the three tiers were
re-driven.
Order is what a reader of the last changelog would ask for next. Each item says how it is
measured; nothing here counts as done until that measurement exists.

## Already measured, so it stays done

- The CI skip guard holds from both sides: a module with no entry, a file named directly on
  the command line, and a module that imports the extra at call time are all covered by
  `tests/test_optional_extra_guard.py` and `tests/test_optional_extra_skip.py`.
- Generated pictures are measured by `faraday probe --images` (one PNG per connected web
  helper on this machine, `docs/MODEL-ROSTER.md`).
- The three experience tiers were driven at 432×788 on one fresh link; what each one changes
  is written down in `docs/plans/next-round.md` item 5.

## 1. The approval selector where a newcomer actually is

Driving the tiers showed the approval selector is not drawn on the landing page at any level:
with no project open the composer offers "Send to …" instead. Every tier starts on *Auto*, so a
newcomer's first run executes routine actions without being asked, while the docs describe *Auto*
as the deliberate choice. Decide with the owner which is wanted (a per-level default, or the
selector on the landing page), then measure it the way item 5 did.

## 2. The hint card no screenshot can see

The tutor card sits over the hero early in a session; its root element is hidden at layout time
and something shows it later, so `tutorEnabled: false` and Pause both leave a screenshot
unchanged. Find what shows it, decide whether that is intended, and give the tests the same
visual check the tier drive used.

## 3. `ops/FARADAY_HANDOFF.md` is published

The private `project-faraday` remote shares no history with this tree (measured: zero common
commit), so the handoff is only tracked here, and `tools/public_export.sh` strips `ops/` from what
a stranger gets. The owner should delete it from this repository once its remaining items are
struck, so the two copies cannot drift.

## 4. The queue's margin jobs are a storefront

`faraday queue` ranks two margin hygiene jobs (`sku:dish` has no price, no measured grams) above
everything else, and nothing in the build path writes them. Either wire pricing into the build
verification or move those jobs out of the development queue, and say which in the changelog.

## Rules that apply to every item

- A test that fails before and passes after, run twice; `git status` clean afterwards.
- No AI attribution in commits; no marketing language; claims measured or marked `[planned]`.
- Public export gate: `tools/public_export.sh` then `tools/public_scan.py` over the export, `hits: 0`.
