"""Learning how the owner talks from Faraday's own run history (local, counts only)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from faraday_ops import learn_runs

SCHEMA = """
CREATE TABLE runs (id TEXT PRIMARY KEY, session_id TEXT, prompt TEXT, status TEXT,
                   reason TEXT, created_at TEXT);
CREATE TABLE approvals (id TEXT PRIMARY KEY, run_id TEXT, kind TEXT, status TEXT);
"""


def _db(tmp_path: Path, runs: list[tuple], approvals: list[tuple] = ()) -> Path:
    path = tmp_path / "workbench.db"
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    con.executemany("INSERT INTO runs VALUES (?,?,?,?,?,?)", runs)
    con.executemany("INSERT INTO approvals VALUES (?,?,?,?)", approvals)
    con.commit()
    con.close()
    return path


def _runs(prompts: list[str], session: str = "s1") -> list[tuple]:
    return [
        (f"r{i}", session, p, "succeeded", "", f"2026-11-30T00:{i:02d}:00")
        for i, p in enumerate(prompts)
    ]


def test_too_little_evidence_proposes_nothing(tmp_path):
    db = _db(tmp_path, _runs(["fix it", "do the thing"]))
    assert learn_runs.propose(db) == []


def test_machine_written_prompts_are_not_the_owners_voice(tmp_path):
    long_brief = "# Faraday validation campaign\n" + "word " * 2000
    db = _db(tmp_path, _runs([long_brief] * 10))
    assert learn_runs.propose(db) == []


def test_short_prompts_become_a_style_fact_with_the_count(tmp_path):
    db = _db(tmp_path, _runs(["fix the login page bug now"] * 6))
    facts = learn_runs.propose(db)
    texts = [f.text for f in facts]
    assert any("short" in t and "6" in t for t in texts)
    assert all(f.sources == ("faraday-runs",) for f in facts)
    assert all(f.category in {"style", "avoid", "workflow"} for f in facts)


def test_a_correction_after_a_run_is_counted_per_session(tmp_path):
    prompts = ["add a flag", "no, that is not what I meant", "add the flag to cli.py",
               "actually it should print json", "ok", "wrong file, use app.py"]
    db = _db(tmp_path, _runs(prompts))
    facts = learn_runs.propose(db)
    assert any("corrected" in f.text and "3" in f.text for f in facts)


def test_denied_approvals_by_kind_become_an_avoid_fact(tmp_path):
    runs = _runs(["write the report"] * 3)
    approvals = [("a1", "r0", "shell", "denied"), ("a2", "r1", "shell", "denied"),
                 ("a3", "r2", "network", "denied"), ("a4", "r0", "write", "approved")]
    facts = learn_runs.propose(_db(tmp_path, runs, approvals))
    avoid = [f for f in facts if f.category == "avoid"]
    assert len(avoid) == 1 and "shell" in avoid[0].text and "2" in avoid[0].text


def test_no_prompt_text_or_secret_reaches_a_fact(tmp_path):
    secret = "my key is " + "sk-" + "abcdefghijklmnopqrstuvwxyz123456"
    db = _db(tmp_path, _runs([secret + " fix it"] * 6))
    for fact in learn_runs.propose(db):
        assert "sk-" not in fact.text and "key" not in fact.text


def test_a_missing_database_proposes_nothing(tmp_path):
    assert learn_runs.propose(tmp_path / "absent.db") == []
