from __future__ import annotations

from pathlib import Path

from faraday_ops.workbench import claims


def test_a_file_the_answer_says_it_wrote_but_that_is_missing_is_reported(tmp_path: Path) -> None:
    text = "I have prepared the final report in `NIGHT-REPORT.md` and updated `src/app.py`."
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")

    assert claims.missing_claimed_files(text, tmp_path) == ["NIGHT-REPORT.md"]


def test_files_that_exist_or_are_only_mentioned_are_not_reported(tmp_path: Path) -> None:
    (tmp_path / "REPORT.md").write_text("ok\n", encoding="utf-8")
    text = "Created REPORT.md. The old `legacy.py` is unrelated and untouched."

    assert claims.missing_claimed_files(text, tmp_path) == []


def test_paths_outside_the_workspace_are_never_probed(tmp_path: Path) -> None:
    text = "I wrote `/etc/passwd` and `../secret.txt`."

    assert claims.missing_claimed_files(text, tmp_path) == []


def test_the_warning_names_each_missing_file_once(tmp_path: Path) -> None:
    text = "Saved `a.md`. Wrote `a.md` again and created `b.md`."

    assert claims.missing_claimed_files(text, tmp_path) == ["a.md", "b.md"]
    note = claims.warning(["a.md", "b.md"])
    assert "a.md" in note and "b.md" in note and note.count("a.md") == 1
