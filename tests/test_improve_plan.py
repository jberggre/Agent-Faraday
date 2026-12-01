from __future__ import annotations

import json
from faraday_ops.improve import plan_stage


def _project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "pyproject.toml").write_text(
        "[tool.pytest.ini_options]\ntestpaths = ['tests']\n", encoding="utf-8"
    )
    (root / "tests").mkdir()
    (root / "tests" / "test_sample.py").write_text("def test_sample(): pass\n", encoding="utf-8")
    (root / "app.py").write_text("", encoding="utf-8")
    return root


def _plan(path, *, measure=("python3", "-m", "pytest", "-q")):
    return {
        "limit": "Repeated timeouts in the evidence",
        "cause": "timeout",
        "options": ["Increase the time limit", "Reduce the slow operation"],
        "chosen": "Reduce the slow operation",
        "risk": "The operation may be less thorough",
        "wrong_if": "The timeout rate does not fall",
        "files": [path],
        "measure": {"argv": list(measure), "direction": "lower"},
        "checks": [["python3", "-m", "pytest", "-q"]],
    }


def test_plan_uses_selected_seat_and_validates_command_and_project_paths(tmp_path, monkeypatch):
    root = _project(tmp_path)
    prompt_context = {}
    monkeypatch.setattr(
        plan_stage.seats_mod,
        "resolve",
        lambda cfg, **kwargs: prompt_context.setdefault("resolution", type(
            "Resolution", (), {"seat": "builder-seat", "private": False, "chat_spec": {}})()),
    )

    def ask(cfg, prompt, **kwargs):
        prompt_context.update(prompt=prompt, **kwargs)
        return json.dumps(_plan("app.py"))

    monkeypatch.setattr(plan_stage.research_stage, "_default_ask", ask)
    result = plan_stage.plan(
        {},
        {
            "project": str(root),
            "kind": "failed_run",
            "cause": "timeout",
            "local_only": False,
            "evidence": {"count": 3, "reasons": ["timeout"]},
        },
    )

    assert result["ok"] is True
    assert result["seat"] == "builder-seat"
    assert result["plan"]["files"] == ["app.py"]
    assert prompt_context["private"] is False
    assert prompt_context["seat"] == "builder-seat"
    assert "count" in prompt_context["prompt"] and "3" in prompt_context["prompt"]


def test_plan_rejects_nonexistent_frozen_or_escaping_paths(tmp_path):
    root = _project(tmp_path)
    opportunity = {
        "project": str(root),
        "kind": "gap",
        "cause": "timeout",
        "evidence": {"count": 1, "reasons": ["timeout"]},
    }

    for path in ("missing.py", "../outside.py", "config/policy.yaml"):
        result = plan_stage.plan(
            {},
            opportunity,
            ask=lambda *args, **kwargs: json.dumps(_plan(path)),
        )
        assert result["ok"] is False
        assert "path" in result["reason"].lower() or "frozen" in result["reason"].lower()


def test_plan_rejects_unrecognized_commands_and_malformed_schema(tmp_path):
    root = _project(tmp_path)
    opportunity = {
        "project": str(root),
        "kind": "gap",
        "cause": "timeout",
        "evidence": {"count": 1, "reasons": ["timeout"]},
    }
    unsafe = plan_stage.plan(
        {},
        opportunity,
        ask=lambda *args, **kwargs: json.dumps(
            _plan("tests/test_sample.py", measure=("bash", "-c", "touch /tmp/bad"))
        ),
    )
    malformed = plan_stage.plan(
        {},
        opportunity,
        ask=lambda *args, **kwargs: '{"limit":"missing the required schema"}',
    )

    assert unsafe["ok"] is False
    assert "command" in unsafe["reason"].lower() or "argv" in unsafe["reason"].lower()
    assert malformed["ok"] is False


def test_the_planner_seat_also_reaches_an_ask_that_was_passed_in(tmp_path):
    """The cycle passes its own ask, to count what is spent: the builder must still do the planning."""
    seen = {}

    def ask(_cfg, _prompt, **kwargs):
        seen.update(kwargs)
        return json.dumps(_plan("app.py"))

    item = {"project": str(_project(tmp_path)), "kind": "failed_run", "local_only": True}
    made = plan_stage.plan({"seats": {"seats": {"builder": {"chat": []}}}}, item, ask=ask)
    assert seen["seat"] == made["seat"] == "builder"
