"""`faraday benchmark --agentic --list` names the agentic tasks and digest."""

from __future__ import annotations

import json

from faraday_ops import agent_bench, cli


def test_agentic_list_prints_ids_and_digest(capsys):
    code = cli.main(["benchmark", "--agentic", "--list"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0
    tasks = agent_bench.load_tasks()
    assert out["digest"] == agent_bench.digest(tasks)
    assert out["tasks"] == [t["id"] for t in tasks["tasks"]]


def test_agentic_run_without_a_sandbox_is_a_named_refusal(monkeypatch, capsys):
    from faraday_ops.workbench import sandbox

    monkeypatch.setattr(sandbox, "available", lambda: False)
    code = cli.main(["benchmark", "--agentic", "--run"])
    assert code == 1
    assert "bubblewrap" in capsys.readouterr().err
