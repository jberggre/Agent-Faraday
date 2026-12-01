"""The owner can read every lesson and delete any of them."""
from __future__ import annotations

import json
import shutil

import pytest

from faraday_ops import cli
from faraday_ops.improve import lessons
from tests.test_improve_lessons import PLAN, result
from tests.test_workbench_runtime_http import request, start


@pytest.fixture
def data(tmp_path, monkeypatch):
    folder = tmp_path / "data"
    folder.mkdir()
    (tmp_path / "shop").mkdir()
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(cli.config_mod, "data_dir", lambda _cfg: folder)
    monkeypatch.setattr(cli.config_mod, "load", lambda *_a, **_k: {})
    return folder


def remember(data, project="shop"):
    item = {
        "id": "o1", "project": str(data.parent / project), "kind": "failing_check", "cause": "c", "local_only": False,
    }
    return lessons.LessonStore(data / "improve-lessons.db").record(
        item, {**PLAN, "chosen": f"way for {project}"}, result("a check regressed")
    )


def test_the_cli_lists_and_forgets(data, capsys):
    one, two = remember(data), remember(data, "other")
    assert cli.main(["improve", "lessons", "--json"]) == 0
    assert {row["id"] for row in json.loads(capsys.readouterr().out)["lessons"]} == {one, two}
    assert cli.main(["improve", "lessons", "--project", str(data.parent / "shop")]) == 0
    said = capsys.readouterr().out
    assert len(said.splitlines()) == 1
    assert said.startswith(f"{one} - [2") and "tried: way for shop | files: notes.txt | result: hurt" in said
    assert cli.main(["improve", "lessons"]) == 0
    assert sorted(line.split()[0] for line in capsys.readouterr().out.splitlines()) == sorted([one, two])
    assert cli.main(["improve", "forget", one]) == 0
    assert capsys.readouterr().out == f"Forgot {one}.\n"
    assert cli.main(["improve", "forget", one]) == 1
    assert cli.main(["improve", "forget"]) == 2
    capsys.readouterr()
    assert cli.main(["improve", "lessons", "--json"]) == 0
    assert [row["id"] for row in json.loads(capsys.readouterr().out)["lessons"]] == [two]


def test_reading_makes_no_file_and_says_so(data, capsys):
    assert cli.main(["improve", "lessons"]) == 0
    assert "No lessons yet." in capsys.readouterr().out
    assert cli.main(["improve", "forget", "x"]) == 1
    assert not (data / "improve-lessons.db").exists()


def test_a_damaged_file_is_said_plainly(data, capsys):
    (data / "improve-lessons.db").write_bytes(b"not a database" * 100)
    assert cli.main(["improve", "lessons"]) == 1
    said = capsys.readouterr()
    assert said.out == "" and said.err.count("\n") == 1 and "Traceback" not in said.err
    assert cli.main(["improve", "forget", "x"]) == 1
    assert capsys.readouterr().err.count("\n") == 1
    assert (data / "improve.db").exists() is False


def test_the_server_is_owner_only_and_forgets(data, tmp_path):
    one = remember(data)
    server, sock, token, thread, _workspace, _rt = start(tmp_path, [])
    route, forget = "/v1/improve/lessons", "/v1/improve/lessons/forget"
    try:
        assert request(sock, route, "wrong")[0] in (401, 403)
        code, raw = request(sock, route, token)
        assert code == 200 and [row["id"] for row in json.loads(raw)["lessons"]] == [one]
        assert request(sock, forget, "wrong", "POST", {"id": one})[0] in (401, 403)
        assert request(sock, forget, token, "POST", {"id": "nope"})[0] == 404
        assert request(sock, forget, token, "POST", {})[0] == 404
        assert request(sock, forget, token, "POST", {"id": ["x"]})[0] == 404
        assert request(sock, forget, token, "POST", {"id": one})[0] == 200
        assert json.loads(request(sock, route, token)[1])["lessons"] == []
        assert request(sock, forget, token, "POST", {"id": one})[0] == 404
        shutil.rmtree(data)
        data.mkdir()
        assert json.loads(request(sock, route, token)[1])["lessons"] == []
        (data / "improve-lessons.db").write_bytes(b"not a database" * 100)
        assert request(sock, route, token)[0] == 500
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()
