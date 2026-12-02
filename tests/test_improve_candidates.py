"""Tests for faraday_ops.improve.candidates — four pure functions, no module yet."""
from __future__ import annotations

# The module does not exist yet; these tests must fail on import.
from faraday_ops.improve import candidates
from faraday_ops.improve.trial import TrialResult


class TestWanted:
    """wanted(cfg) returns improve.candidates clamped to 1..3, default 1."""

    def test_default_no_key(self):
        assert candidates.wanted({}) == 1

    def test_default_none_value(self):
        assert candidates.wanted({"improve": {}}) == 1

    def test_valid_one(self):
        assert candidates.wanted({"improve": {"candidates": 1}}) == 1

    def test_valid_two(self):
        assert candidates.wanted({"improve": {"candidates": 2}}) == 2

    def test_valid_three(self):
        assert candidates.wanted({"improve": {"candidates": 3}}) == 3

    def test_below_one_clamps_to_one(self):
        assert candidates.wanted({"improve": {"candidates": 0}}) == 1
        assert candidates.wanted({"improve": {"candidates": -1}}) == 1
        assert candidates.wanted({"improve": {"candidates": -100}}) == 1

    def test_above_three_clamps_to_three(self):
        assert candidates.wanted({"improve": {"candidates": 4}}) == 3
        assert candidates.wanted({"improve": {"candidates": 10}}) == 3

    def test_bool_is_invalid(self):
        # bool is a subclass of int; treat True/False as non-whole-number → 1
        assert candidates.wanted({"improve": {"candidates": True}}) == 1
        assert candidates.wanted({"improve": {"candidates": False}}) == 1

    def test_float_is_invalid(self):
        # anything not a whole number → 1
        assert candidates.wanted({"improve": {"candidates": 1.5}}) == 1
        assert candidates.wanted({"improve": {"candidates": 2.0}}) == 1
        assert candidates.wanted({"improve": {"candidates": -0.5}}) == 1

    def test_string_is_invalid(self):
        assert candidates.wanted({"improve": {"candidates": "2"}}) == 1
        assert candidates.wanted({"improve": {"candidates": "three"}}) == 1
        assert candidates.wanted({"improve": {"candidates": ""}}) == 1


class TestNewFailures:
    """new_failures(result) counts checks that did not pass after and were not failing before."""

    def _trial_result(self, checks):
        return TrialResult(
            ok=True,
            reason="measured improvement",
            before=1.0,
            after=0.8,
            test="shop.py",
            failed_before=False,
            passed_after=True,
            checks=tuple(checks),
            files=("shop.py",),
            seconds=2.5,
        )

    def test_no_checks(self):
        result = self._trial_result(())
        assert candidates.new_failures(result) == 0

    def test_all_passed_after(self):
        checks = [
            {"failed_before": False, "passed_after": True},
            {"failed_before": False, "passed_after": True},
        ]
        result = self._trial_result(checks)
        assert candidates.new_failures(result) == 0

    def test_one_new_failure(self):
        checks = [
            {"failed_before": False, "passed_after": True},
            {"failed_before": False, "passed_after": False},
        ]
        result = self._trial_result(checks)
        assert candidates.new_failures(result) == 1

    def test_one_old_failure_that_still_fails_is_not_new(self):
        checks = [
            {"failed_before": True, "passed_after": False},
        ]
        result = self._trial_result(checks)
        assert candidates.new_failures(result) == 0

    def test_old_failure_that_now_passes_is_not_new(self):
        checks = [
            {"failed_before": True, "passed_after": True},
        ]
        result = self._trial_result(checks)
        assert candidates.new_failures(result) == 0

    def test_mixed(self):
        checks = [
            {"failed_before": False, "passed_after": True},   # ok
            {"failed_before": False, "passed_after": False},   # new failure
            {"failed_before": True, "passed_after": False},    # old failure
            {"failed_before": True, "passed_after": True},     # fixed
            {"failed_before": False, "passed_after": False},   # new failure
        ]
        result = self._trial_result(checks)
        assert candidates.new_failures(result) == 2


class TestSize:
    """size(diff) counts lines starting with '+' or '-' but not '+++' or '---'."""

    def test_empty_diff(self):
        assert candidates.size("") == 0

    def test_only_additions(self):
        diff = "+line1\n+line2\n+line3\n"
        assert candidates.size(diff) == 3

    def test_only_deletions(self):
        diff = "-line1\n-line2\n"
        assert candidates.size(diff) == 2

    def test_mixed(self):
        diff = "+a\n-b\n+c\n-d\ne\n"
        assert candidates.size(diff) == 4

    def test_header_lines_not_counted(self):
        diff = "--- a/file.py\n+++ b/file.py\n@@ -1,0 +1,3 @@\n+a\n+b\n+c\n"
        assert candidates.size(diff) == 3

    def test_context_lines_not_counted(self):
        diff = " context\n+added\n-removed\n"
        assert candidates.size(diff) == 2

    def test_plus_in_content_not_double_plus(self):
        # A line like "+x+y" starts with "+" but is not "+++"
        diff = "+x+y\n"
        assert candidates.size(diff) == 1

    def test_changed_lines_that_look_like_headers_are_counted_inside_a_hunk(self):
        # A removed SQL comment is "--- note" and an added "++ x" is "+++ x" once the marker is on: both are changes.
        diff = "diff --git a/q.sql b/q.sql\n--- a/q.sql\n+++ b/q.sql\n@@ -1,2 +1,2 @@\n--- note\n+++ x\n"
        assert candidates.size(diff) == 2

    def test_a_second_file_header_is_not_counted(self):
        diff = (
            "diff --git a/a b/a\n--- a/a\n+++ b/a\n@@ -1 +1 @@\n-x\n+y\n"
            "diff --git a/b b/b\n--- a/b\n+++ b/b\n@@ -1 +1 @@\n-p\n+q\n"
        )
        assert candidates.size(diff) == 4

    def test_minus_in_content_not_double_minus(self):
        diff = "-a-b\n"
        assert candidates.size(diff) == 1


class TestChoose:
    """choose(rows) picks the best candidate row or None."""

    def _trial_result(self, ok, checks=()):
        return TrialResult(
            ok=ok,
            reason="measured improvement" if ok else "failed",
            before=1.0,
            after=0.8 if ok else None,
            test="shop.py",
            failed_before=False,
            passed_after=True,
            checks=tuple(checks),
            files=("shop.py",),
            seconds=2.5,
        )

    def _row(self, ok, checks=(), diff="+a\n"):
        return {"result": self._trial_result(ok, checks), "diff": diff}

    def test_none_qualify_returns_none(self):
        rows = [self._row(False), self._row(False)]
        assert candidates.choose(rows) is None

    def test_only_passing_no_new_failures_wins(self):
        row_a = self._row(True, [], "+a\n")
        row_b = self._row(True, [{"failed_before": False, "passed_after": False}], "+b\n+c\n")
        # row_a: ok=True, new_failures=0 → qualifies; size=1
        # row_b: ok=True, new_failures=1 → does not qualify (new failures > 0)
        assert candidates.choose([row_b, row_a]) == 1

    def test_smallest_diff_wins_among_qualifying(self):
        row_big = self._row(True, [], "+a\n+b\n+c\n")
        row_small = self._row(True, [], "+x\n")
        # both ok=True and new_failures=0; row_small has size 1 < 3
        assert candidates.choose([row_big, row_small]) == 1

    def test_ties_keep_first(self):
        row_a = self._row(True, [], "+a\n")
        row_b = self._row(True, [], "+b\n")
        # both ok=True, new_failures=0, size=1 → tie → first wins
        assert candidates.choose([row_a, row_b]) == 0

    def test_qualifying_first_over_nonqualifying(self):
        row_bad = self._row(True, [{"failed_before": False, "passed_after": False}], "+a\n+b\n")
        row_good = self._row(True, [], "+x\n")
        # row_bad: new_failures=1 → disqualified
        # row_good: qualifies with size 1
        assert candidates.choose([row_bad, row_good]) == 1

    def test_empty_list(self):
        assert candidates.choose([]) is None


class TestEntries:
    """entries(rows, best, wanted, notes) is the record kept for every candidate asked for."""

    def _row(self, n, ok, after, diff, checks=()):
        result = TrialResult(
            ok, "measured improvement" if ok else "not clearly better", 10.0, after, "m", False, ok,
            tuple(checks), ("a.py",), 1.5,
        )
        return {"n": n, "result": result, "diff": diff}

    def test_one_entry_per_candidate_asked_for_and_only_the_best_is_kept(self):
        rows = [self._row(1, True, 7.0, "+a\n+b\n"), self._row(2, True, 6.0, "+a\n")]
        got = candidates.entries(rows, 1, 3, {3: "not started: stop file present"})
        assert [e["n"] for e in got] == [1, 2, 3]
        assert [e["kept"] for e in got] == [False, True, False]
        assert got[0]["ok"] is True and got[0]["after"] == 7.0 and got[0]["changed_lines"] == 2
        assert got[1]["changed_lines"] == 1 and got[1]["files"] == ["a.py"] and got[1]["seconds"] == 1.5
        assert got[2] == {"n": 3, "kept": False, "ok": False, "reason": "not started: stop file present"}

    def test_nothing_is_kept_when_best_is_none(self):
        got = candidates.entries([self._row(1, False, None, "+a\n")], None, 1, {})
        assert got[0]["kept"] is False and got[0]["ok"] is False and got[0]["reason"] == "not clearly better"

    def test_new_failures_are_recorded(self):
        row = self._row(1, True, 7.0, "+a\n", [{"failed_before": False, "passed_after": False}])
        assert candidates.entries([row], None, 1, {})[0]["new_failures"] == 1

    def test_a_candidate_asked_for_but_missing_without_a_note_still_has_an_entry(self):
        got = candidates.entries([], None, 2, {})
        assert [e["n"] for e in got] == [1, 2]
        assert all(e["ok"] is False and e["kept"] is False and e["reason"] for e in got)


class TestAskedFixPrompt:
    """The only thing a later candidate is told is that it is one of several; it never sees another's fix."""

    def test_a_single_candidate_prompt_is_unchanged(self):
        from faraday_ops.improve import change

        plain = change.prompt({"limit": "x"}, {"a.py": "x = 1\n"}, None)
        assert "Candidate" not in plain
        assert change.prompt({"limit": "x"}, {"a.py": "x = 1\n"}, None, candidate=1, candidates=1) == plain

    def test_a_later_candidate_is_asked_for_its_own_independent_fix(self):
        from faraday_ops.improve import change

        text = change.prompt({"limit": "x"}, {"a.py": "x = 1\n"}, None, candidate=2, candidates=3)
        assert "Candidate 2 of 3: make your own, independent fix." in text
