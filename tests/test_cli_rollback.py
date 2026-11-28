"""`faraday rollback`: list the snapshot store and undo a run's file writes."""
from __future__ import annotations

import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from faraday_ops import cli, paths
from faraday_ops.workbench.checkpoint import CheckpointStore


def _rollback(*argv: str) -> tuple[int, dict, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(["rollback", *argv])
    text = out.getvalue().strip()
    return code, (json.loads(text) if text.startswith("{") else {"text": text}), err.getvalue()


def _store() -> CheckpointStore:
    return CheckpointStore(paths.home() / "rollback")


def _write(path: Path, content: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode() if isinstance(content, str) else content)


def _step(store: CheckpointStore, run: str, ws: Path, writes: dict[str, str]) -> int:
    """begin -> apply the run's writes -> finish, as the workbench runtime does."""
    step = store.begin(run, ws, list(writes))
    for rel, content in writes.items():
        _write(ws / rel, content)
    store.finish(run, step, ws)
    return step


def test_list_with_no_runs(tmp_path: Path) -> None:
    code, payload, err = _rollback("list")
    assert code == 0 and not err
    assert payload == {"runs": []}


def test_list_shows_two_runs_newest_first(tmp_path: Path) -> None:
    store = _store()
    ws = tmp_path / "ws"
    _write(ws / "a.txt", "a1")
    _step(store, "run-old", ws, {"a.txt": "a2"})
    _step(store, "run-new", ws, {"a.txt": "a3"})
    for run, at in (
        ("run-old", "2026-01-01T00:00:00+00:00"),
        ("run-new", "2026-02-01T00:00:00+00:00"),
    ):
        manifest = paths.home() / "rollback" / run / "1" / "manifest.json"
        data = json.loads(manifest.read_text(encoding="utf-8"))
        data["at"] = at
        manifest.write_text(json.dumps(data), encoding="utf-8")

    code, payload, err = _rollback("list")
    assert code == 0 and not err
    assert payload == {
        "runs": [
            {"run_id": "run-new", "steps": 1, "newest": "2026-02-01T00:00:00+00:00"},
            {"run_id": "run-old", "steps": 1, "newest": "2026-01-01T00:00:00+00:00"},
        ]
    }


def test_list_run_id_shows_the_store_steps(tmp_path: Path) -> None:
    store = _store()
    ws = tmp_path / "ws"
    _write(ws / "a.txt", "a1")
    _step(store, "run-a", ws, {"a.txt": "a2"})
    _step(store, "run-a", ws, {"a.txt": "a3"})

    code, payload, err = _rollback("list", "run-a")
    assert code == 0 and not err
    assert payload == {"run_id": "run-a", "steps": store.steps("run-a")}
    assert [step["step"] for step in payload["steps"]] == [1, 2]


def test_restore_undoes_a_modified_file_and_deletes_a_created_one(tmp_path: Path) -> None:
    store = _store()
    ws = tmp_path / "ws"
    _write(ws / "tracked.txt", "before\n")
    _step(store, "run-a", ws, {"tracked.txt": "after\n", "created.txt": "from the run\n"})

    code, payload, err = _rollback("restore", "run-a", "--workspace", str(ws))
    assert code == 0 and not err
    assert payload["restored"] == ["tracked.txt", "created.txt"]
    assert payload["refused"] == [] and payload["skipped"] == []
    assert (ws / "tracked.txt").read_bytes() == b"before\n"
    assert not (ws / "created.txt").exists()


def test_restore_defaults_to_the_current_directory(tmp_path: Path, monkeypatch) -> None:
    store = _store()
    ws = tmp_path / "ws"
    _write(ws / "a.txt", "v1")
    _step(store, "run-a", ws, {"a.txt": "v2"})
    monkeypatch.chdir(ws)

    code, payload, err = _rollback("restore", "run-a")
    assert code == 0 and not err
    assert payload["restored"] == ["a.txt"]
    assert (ws / "a.txt").read_bytes() == b"v1"


def test_an_edited_file_is_refused_with_a_diff_until_forced(tmp_path: Path) -> None:
    store = _store()
    ws = tmp_path / "ws"
    target = ws / "edited.txt"
    _write(target, "original\n")
    _step(store, "run-a", ws, {"edited.txt": "from the run\n"})
    _write(target, "owner changed it\n")

    code, payload, err = _rollback("restore", "run-a", "--workspace", str(ws))
    assert code == 1
    assert payload["restored"] == []
    assert [item["path"] for item in payload["refused"]] == ["edited.txt"]
    refused = payload["refused"][0]
    assert "modified" in refused["reason"]
    assert "--- snapshot" in refused["diff"] and "+++ current" in refused["diff"]
    assert "--force" in err and "Traceback" not in err
    assert target.read_bytes() == b"owner changed it\n"

    code, payload, err = _rollback("restore", "run-a", "--workspace", str(ws), "--force")
    assert code == 0 and not err
    assert payload["restored"] == ["edited.txt"] and payload["refused"] == []
    assert target.read_bytes() == b"original\n"


def test_step_restores_only_the_later_steps(tmp_path: Path) -> None:
    store = _store()
    ws = tmp_path / "ws"
    _write(ws / "f.txt", "v1")
    _step(store, "run-a", ws, {"f.txt": "v2"})
    _write(ws / "g.txt", "g1")
    _step(store, "run-a", ws, {"g.txt": "g2"})

    code, payload, err = _rollback("restore", "run-a", "--step", "2", "--workspace", str(ws))
    assert code == 0 and not err
    assert payload["restored"] == ["g.txt"]
    assert (ws / "f.txt").read_bytes() == b"v2"
    assert (ws / "g.txt").read_bytes() == b"g1"


def test_unknown_run_id_exits_two(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    for argv in (("list", "not-there"), ("restore", "not-there", "--workspace", str(ws))):
        code, payload, err = _rollback(*argv)
        assert code == 2 and payload == {"text": ""}
        assert "not-there" in err and "Traceback" not in err


def test_missing_workspace_exits_two_and_restores_nothing(tmp_path: Path) -> None:
    store = _store()
    ws = tmp_path / "ws"
    _write(ws / "a.txt", "v1")
    _step(store, "run-a", ws, {"a.txt": "v2"})
    missing = tmp_path / "no-such-workspace"

    code, payload, err = _rollback("restore", "run-a", "--workspace", str(missing))
    assert code == 2 and payload == {"text": ""}
    assert "workspace" in err.lower() and "Traceback" not in err
    assert (ws / "a.txt").read_bytes() == b"v2"


def test_nested_python_source_round_trips_byte_for_byte(tmp_path: Path) -> None:
    store = _store()
    ws = tmp_path / "ws"
    rel = "src/app/main.py"
    original = b"python 3.12"
    _write(ws / rel, original)
    _step(store, "run-a", ws, {rel: "python 3.13\n"})

    code, payload, err = _rollback("restore", "run-a", "--workspace", str(ws))
    assert code == 0 and not err
    assert payload["restored"] == [rel]
    assert (ws / rel).read_bytes() == original


def test_restore_defaults_to_the_directory_the_run_was_in(tmp_path, monkeypatch) -> None:
    """A run's snapshots remember their workspace, so rollback works from anywhere."""
    import json as _json

    from faraday_ops import paths
    from faraday_ops.workbench.checkpoint import CheckpointStore

    ws = tmp_path / "project"
    ws.mkdir()
    (ws / "a.txt").write_text("v1\n")
    store = CheckpointStore(paths.home() / "rollback")
    step = store.begin("run-home", ws, ["a.txt"])
    (ws / "a.txt").write_text("v2\n")
    store.finish("run-home", step, ws)

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    import io
    from contextlib import redirect_stdout

    out = io.StringIO()
    with redirect_stdout(out):
        code = cli.main(["rollback", "restore", "run-home"])
    assert code == 0 and _json.loads(out.getvalue())["restored"] == ["a.txt"]
    assert (ws / "a.txt").read_text() == "v1\n"
