# Plan: the next round (2026-12-14)

Drafted after the first green CI run on `Agent-Faraday` (commit `6084762`, then `4cc963a`).
Order is what a reader of the last changelog would ask for next, not what is easiest.
Each item says how it is measured; nothing here counts as done until that measurement exists.

## Already measured, so it stays done

- The shared verification gate is green again: `requirements-dev.txt` names the `app_wrapper` extra,
  `tests/conftest_app_wrapper.py` turns a missing extra into a skip, and
  `tests/box/test_ocr_images.py::test_no_sandbox` no longer depends on the runner having poppler.
  A clean venv built from the requirements alone ran 9172 passed, 30 skipped.
- Generated images are captured: `_is_decoded` in `app_wrapper/drivers/_web_common.py` passed an
  argument through `arguments[0]`, which Playwright rejects, so every picture counted as unready.
  The live Gemini smoke test now passes 3/3 twice in a row on this machine.

## 1. Pin the CI skip, not only the happy path — done

`tests/test_optional_extra_skip.py` runs pytest in a child process with a guard patched to name a
package no machine has, and fails when `unavailable()` is made a no-op. The same failure reached
CI from the other side (run 49427548957: a file named directly on the command line imported the
dispatcher inside its test), so `tests/test_optional_extra_guard.py` now also reads the guard's
table: with a module's entry dropped, that file fails one test and passes the other.

## 1a. The original text

`tests/conftest_app_wrapper.py` is the reason a missing package can no longer abort collection,
and nothing tests it. Add a test that runs pytest in a child process with a stub module file whose
import fails and asserts the run reports zero tests instead of a collection error, so a future
pytest change (pytest 9 still ignores `collect_ignore` for a file named directly on the command
line) cannot quietly bring the old failure back. Measure: that child run, plus the suite it guards.

## 2. A screenshot or nothing — done

`faraday probe --images` sends one `/img` request to each connected web helper and reports
picture count, bytes and failure code. Measured here on 2026-12-15: `gemini_web` 1 PNG, 10,494
bytes, 31.98 s; `copilot_web` 1 PNG, 11,258 bytes, 27.66 s (`docs/MODEL-ROSTER.md`). The report
went to the `--out` directory of that run rather than the configured runs directory, and the doc
says so.

## 2a. The original text

The image path is proven, but `faraday probe` still does not exercise image generation, so a
driver change can break it without any gate noticing beyond the live smoke test. Extend
`faraday probe --model ...` (or add `probe --images` behind an explicit flag) to send one image
request to each connected web helper and report PNG count and size. Measure: the probe output on
this machine, recorded in `docs/OPERATIONS.md`. (Recorded in `docs/MODEL-ROSTER.md` instead, beside
the other probe measurements.)

## 3. The app_wrapper extra, honestly labelled

Decided: the extra stays optional, like the `macos` extra beside it. The packages do not move into
the default dependency list, and `requirements-dev.txt` does not grow a browser it never opens.
What is left is honesty: the README says which features need `pip install .[app_wrapper]`, and
`tests/conftest_app_wrapper.py` names each optional package with the modules that need it, held
there by `tests/test_optional_extra_guard.py`. Measure: the `fresh-install` job, which installs the
requirements as written and must stay green without the extra.

## 4. Roadmap items from the handoff

- `ops/FARADAY_HANDOFF.md` item 3 (a Tasks page at `#/dashboard/tasks`) already exists in the App; the
  page and its API routes are there. Re-read the item against the code before doing any of it, then
  strike what is done in the handoff so the next reader is not sent to finished work.
- Item 4 (main page redesign) is the same kind of check: the hero and composer markup changed
  since the text was written.
- The private `project-faraday` remote is retired from here; archiving it on GitHub stays an owner
  action in two weeks and is not part of this plan.

## 5. Re-drive the three experience tiers — done

Driven against `fd42c74` on 2026-12-15 at 432×788, each level set through the control socket and
the page reloaded on one fresh link. All three tiers differ where the level is meant to show:
four starter cards each, wording lifted for `never_coded` ("Explain what's in this project in
plain English"), the "Auto" route picker hidden only for `never_coded`, and in every tier the
starter grid ends at 508 px, the composer begins at 548 px, and `scrollHeight == clientHeight ==
788`. The screenshots are not committed: a stored screenshot goes stale, and the measurement
above is what the claim rests on.

Still unverified, and worth knowing before the changelog line is written: on the landing page (no
project open) the composer offers "Send to …" instead of an approval control at every tier,
including `never_coded`, so no tier states its terminal default until a project is open. The hint
card ("Tell me more / Got it / Pause hints") also does not appear in any capture: its element is
hidden at layout time and something shows it later, so neither `tutorEnabled: false` in
`localStorage` nor clicking Pause changes what a screenshot sees.

## 5a. The original text

## Rules that apply to every item

- A test that fails before and passes after, run twice; `git status` clean afterwards.
- No AI attribution in commits; no marketing language; claims measured or marked `[planned]`.
- Public export gate: `tools/public_export.sh` and `tools/public_scan.py` must stay at `hits: 0`.
