"""`/cost`: tokens per turn and per route, carried forward, priced only if told.

The numbers here come from a fake provider report or from the labelled estimate,
never from a real vendor, so a passing test says nothing about any vendor's bill.
"""
from __future__ import annotations

import io
import json

from faraday_ops import costing, repl, session
from faraday_ops.tui.completion import COMMANDS, complete_value

CFG = {"models": {"roster": {}}, "offload": {"providers": []}, "daemon": {}}


def _turn(monkeypatch, state, *, answer="an answer", usage=None):
    def fake(cfg, name, prompt, **kwargs):
        result = {"ok": True, "stdout": answer}
        if usage is not None:
            result["usage"] = usage
        return result

    monkeypatch.setattr(repl.offload_mod, "run", fake)
    return repl.turn(state, "say something")


def _state(provider: str = "alpha") -> repl.ReplState:
    return repl.ReplState(cfg=CFG, session=session.Session(provider=provider))


def test_a_turn_without_reported_usage_is_labelled_as_an_estimate(monkeypatch) -> None:
    state = _state()
    outcome = _turn(monkeypatch, state)
    assert outcome["ok"] is True
    entry = state.usage["turns"][-1]
    assert entry["source"] == "estimated"
    assert entry["prompt_tokens"] > 0
    assert entry["completion_tokens"] > 0
    assert entry["total_tokens"] == entry["prompt_tokens"] + entry["completion_tokens"]
    assert state.usage["counts"] == {"estimated": 1}


def test_reported_usage_is_taken_verbatim(monkeypatch) -> None:
    state = _state()
    _turn(
        monkeypatch,
        state,
        usage={"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
    )
    entry = state.usage["turns"][-1]
    assert entry["source"] == "reported"
    assert (entry["prompt_tokens"], entry["completion_tokens"], entry["total_tokens"]) == (
        10,
        4,
        14,
    )
    assert state.usage["total"]["total_tokens"] == 14


def test_malformed_reported_usage_falls_back_to_the_estimate(monkeypatch) -> None:
    state = _state()
    _turn(monkeypatch, state, usage={"prompt_tokens": "many", "completion_tokens": None})
    assert state.usage["turns"][-1]["source"] == "estimated"
    assert state.usage["total"]["total_tokens"] > 0


def test_totals_accumulate_per_route_and_survive_a_resume(monkeypatch) -> None:
    state = _state()
    _turn(monkeypatch, state)
    repl.handle(state, "/session")
    first = dict(state.usage["total"])
    assert first["total_tokens"] > 0

    loaded = repl.load_state(CFG, state.session_id)
    assert loaded.usage["total"] == first

    loaded.session.provider = "beta"
    _turn(monkeypatch, loaded)
    second = loaded.usage["turns"][-1]["total_tokens"]
    assert loaded.usage["total"]["total_tokens"] == first["total_tokens"] + second
    assert set(loaded.usage["by_model"]) == {"alpha", "beta"}
    assert loaded.usage["by_model"]["alpha"]["turns"] == 1
    assert loaded.usage["by_model"]["beta"]["turns"] == 1


def test_a_fork_carries_the_totals_it_inherited(monkeypatch) -> None:
    state = _state()
    _turn(monkeypatch, state)
    repl.handle(state, "/session")
    forked = session.fork_session(state.session_id)
    copy = repl.load_state(CFG, forked["id"])
    assert copy.usage["total"] == state.usage["total"]
    assert copy.usage["by_model"] == state.usage["by_model"]


def test_cost_prints_tokens_and_says_pricing_is_not_configured(monkeypatch) -> None:
    state = _state()
    _turn(monkeypatch, state)
    text = repl.handle(state, "/cost")["output"]
    assert "tokens:" in text
    assert "by route:" in text
    assert "alpha" in text
    assert "estimated" in text
    assert "pricing: not configured" in text
    assert "cost_usd" not in text


def test_cost_shows_currency_only_when_a_price_is_configured() -> None:
    usage = {}
    for _ in range(2):
        usage = costing.record(
            usage,
            provider="alpha",
            prompt="x",
            answer="y",
            result={"usage": {"prompt_tokens": 1_000_000, "completion_tokens": 500_000}},
        )
    cfg = {
        **CFG,
        "pricing": {
            "providers": {"alpha": {"input_per_mtok": 2.0, "output_per_mtok": 8.0}}
        },
    }
    picture = costing.summary(usage, cfg)
    assert picture["pricing"]["configured"] is True
    assert picture["pricing"]["priced_usd"]["alpha"] == 12.0
    rendered = costing.text(usage, cfg)
    assert "cost_usd: alpha 12.000000" in rendered
    # A route with no price is named rather than silently priced at zero.
    unpriced = costing.summary(usage, {**CFG, "pricing": {"providers": {}}})
    assert unpriced["pricing"]["configured"] is False


def test_an_empty_or_older_session_record_is_not_a_crash() -> None:
    fresh = repl.ReplState(cfg=CFG)
    assert "no usage recorded" in repl.handle(fresh, "/cost")["output"]

    assert session.save_session({"id": "fs-aaaaaaaaaaaa", "transcript": []})["ok"] is True
    loaded = repl.load_state(CFG, "fs-aaaaaaaaaaaa")
    assert loaded.usage == {}
    assert "no usage recorded" in repl.handle(loaded, "/cost")["output"]


def test_the_scripted_payload_carries_usage_and_leaves_the_answer_alone(monkeypatch) -> None:
    monkeypatch.setattr(
        repl.offload_mod,
        "run",
        lambda cfg, name, prompt, **kwargs: {"ok": True, "stdout": "the answer"},
    )
    stream = io.StringIO()
    code = repl.run(
        CFG,
        exec_line="hi",
        exec_format="json",
        no_tui=True,
        stream=stream,
        provider="alpha",
    )
    assert code == 0
    payload = json.loads(stream.getvalue())
    assert payload["output"] == "(alpha) unverified\nthe answer"
    assert payload["usage"]["turns"] == 1
    assert payload["usage"]["total"]["total_tokens"] > 0
    assert payload["usage"]["pricing"]["configured"] is False
    assert payload["usage"]["sources"] == {"estimated": 1}


def test_cost_is_documented_and_completable() -> None:
    assert "/cost" in COMMANDS
    assert complete_value("/cos") == "/cost"


def test_a_local_route_turn_records_the_providers_reported_tokens(monkeypatch) -> None:
    from faraday_ops import runner

    monkeypatch.setattr(
        runner,
        "run_agent",
        lambda cfg, agent, task, prompt, **kwargs: {
            "ok": True,
            "text": "from the resident model",
            "reason": "completed; output is unverified",
            "tokens": {"prompt": 11, "completion": 7},
            "tokens_total": 18,
        },
    )
    state = _state(provider="local")
    outcome = repl.turn(state, "say something")
    assert outcome["ok"] is True
    entry = state.usage["turns"][-1]
    assert entry["provider"] == "local"
    assert entry["source"] == "reported"
    assert (entry["prompt_tokens"], entry["completion_tokens"], entry["total_tokens"]) == (
        11,
        7,
        18,
    )
    assert state.usage["counts"] == {"reported": 1}
    text = repl.handle(state, "/cost")["output"]
    assert "reported" in text
    assert "prompt 11" in text
    assert "completion 7" in text


def test_a_local_turn_without_a_count_keeps_the_estimate_label(monkeypatch) -> None:
    from faraday_ops import runner

    monkeypatch.setattr(
        runner,
        "run_agent",
        lambda cfg, agent, task, prompt, **kwargs: {
            "ok": True,
            "text": "a local answer",
            "tokens": {"prompt": 0, "completion": 0},
            "tokens_total": 0,
        },
    )
    state = _state(provider="local")
    repl.turn(state, "say something")
    entry = state.usage["turns"][-1]
    assert entry["source"] == "estimated"
    assert entry["total_tokens"] > 0
    assert state.usage["counts"] == {"estimated": 1}


def test_a_retry_turn_is_counted_in_the_session_totals(monkeypatch) -> None:
    state = _state()
    monkeypatch.setattr(
        session,
        "retry",
        lambda cfg, prompt, **kwargs: {
            "ok": True,
            "provider": "alpha",
            "result": {"ok": True, "stdout": "second try"},
        },
    )
    repl.handle(state, "/retry first try", approve=lambda decision, action: True)
    assert state.usage["counts"] == {"estimated": 1}
    assert state.usage["by_model"]["alpha"]["turns"] == 1
    assert state.usage["total"]["total_tokens"] > 0


def test_a_delegate_turn_folds_the_units_reported_usage(monkeypatch) -> None:
    state = _state()
    monkeypatch.setattr(
        session,
        "delegate",
        lambda *args, **kwargs: {
            "ok": True,
            "unit": "faraday-delegate-abcd1234",
            "usage": {
                "turns": 1,
                "total": {"prompt_tokens": 40, "completion_tokens": 60, "total_tokens": 100},
                "sources": {"reported": 1},
            },
        },
    )
    repl.handle(state, "/delegate alpha summarise", approve=lambda decision, action: True)
    entry = state.usage["turns"][-1]
    assert entry["via"] == "delegate"
    assert entry["source"] == "reported"
    assert state.usage["total"]["total_tokens"] == 100
    assert state.usage["by_model"]["alpha"]["total_tokens"] == 100


def test_a_delegated_unit_reports_its_own_usage(monkeypatch) -> None:
    from types import SimpleNamespace

    from faraday_ops import offload

    seen: dict = {}
    child = {
        "session_id": "fs-bbbbbbbbbbbb",
        "output": "(alpha) unverified\nok",
        "usage": {
            "turns": 1,
            "total": {"prompt_tokens": 40, "completion_tokens": 60, "total_tokens": 100},
            "sources": {"estimated": 1},
        },
    }

    def fake_run(argv, **kwargs):
        seen["argv"] = argv
        return SimpleNamespace(returncode=0, stdout=json.dumps(child), stderr="")

    monkeypatch.setattr(session.shutil, "which", lambda name: "/usr/bin/systemd-run")
    monkeypatch.setattr(offload, "providers", lambda cfg: {})
    monkeypatch.setattr(session.subprocess, "run", fake_run)
    result = session.delegate(CFG, "alpha", "summarise")
    assert result["ok"] is True
    assert result["usage"]["total"]["total_tokens"] == 100
    assert result["session_id"] == "fs-bbbbbbbbbbbb"
    assert "--format" in seen["argv"] and "json" in seen["argv"]


def test_a_retry_runs_in_the_session_repo(monkeypatch, tmp_path) -> None:
    from faraday_ops import offload, router

    seen: dict = {}
    monkeypatch.setattr(router, "plan", lambda cfg, need=(): {"order": ["alpha"], "skipped": []})
    monkeypatch.setattr(session, "checkpoint", lambda *args, **kwargs: {"ok": True, "id": "c"})

    def fake_run(cfg, name, prompt, **kwargs):
        seen["cwd"] = kwargs.get("cwd")
        return {"ok": True, "stdout": "ok"}

    monkeypatch.setattr(offload, "run", fake_run)
    result = session.retry(CFG, "again", root=str(tmp_path))
    assert result["ok"] is True
    assert seen["cwd"] == str(tmp_path)


def test_a_delegated_unit_can_import_the_package_it_belongs_to(monkeypatch) -> None:
    from pathlib import Path
    from types import SimpleNamespace

    from faraday_ops import offload

    seen: dict = {}

    def fake_run(argv, **kwargs):
        seen["argv"] = argv
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")

    monkeypatch.setattr(session.shutil, "which", lambda name: "/usr/bin/systemd-run")
    monkeypatch.setattr(offload, "providers", lambda cfg: {})
    monkeypatch.setattr(session.subprocess, "run", fake_run)
    session.delegate(CFG, "alpha", "summarise", cwd="/tmp/some/repo")
    argv = seen["argv"]
    expected = str(Path(session.__file__).resolve().parent.parent)
    assert f"--setenv=PYTHONPATH={expected}" in argv
    assert argv[argv.index("--cwd") + 1] == "/tmp/some/repo"
