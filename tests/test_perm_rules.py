"""Session rules: `--allow`/`--deny` and `/allow`/`/deny` around the tiers.

A rule may narrow a tier or relax its ask. Neither may widen what the harness
forbids, which is why deny is evaluated first and plan mode stays absolute.
"""
from __future__ import annotations

import io
import json
from types import SimpleNamespace

import pytest

from faraday_ops import cli, offload, repl, session

CFG = {"models": {"roster": {}}, "offload": {"providers": []}, "daemon": {}}


@pytest.mark.parametrize("tier", session.PERMISSIONS)
def test_a_deny_rule_beats_every_tier(tier: str) -> None:
    active = session.Session(perms=tier, deny=["shell:pytest"])
    decision = active.check("shell", "pytest -q tests")
    assert decision.allowed is False
    assert decision.rule == "deny.session:shell:pytest"
    assert "session rule" in decision.reason


def test_an_allow_rule_answers_the_ask_a_tier_would_make() -> None:
    active = session.Session(perms="manual", allow=["shell:git status"])
    quiet = active.check("shell", "git status")
    assert (quiet.allowed, quiet.ask) == (True, False)
    assert quiet.rule == "allow.session:shell:git status"
    assert active.check("shell", "make install").ask is True


def test_a_bare_rule_matches_the_target_and_not_the_kind() -> None:
    active = session.Session(deny=["notes.txt"])
    assert active.check("write", "docs/notes.txt").allowed is False
    assert active.check("write", "docs/other.txt").allowed is True


def test_a_kind_rule_does_not_reach_another_kind() -> None:
    active = session.Session(perms="manual", allow=["write:docs/"])
    assert active.check("write", "docs/a.md").ask is False
    assert active.check("shell", "docs/tool").ask is True


def test_no_rule_overrides_plan_mode_or_the_code_deny_list() -> None:
    planned = session.Session(mode="plan", allow=["shell:rm", "write:docs/"])
    refused = planned.check("shell", "rm -rf /")
    assert refused.allowed is False
    assert refused.rule == "deny:rm -rf /"
    assert planned.check("shell", "make").rule == "mode.plan"
    assert planned.check("write", "docs/a.md").rule == "mode.plan"


def test_rules_are_normalized_deduped_and_a_typo_is_refused() -> None:
    active = session.Session(allow=["Shell:Git", "shell:git"])
    assert active.allow == ["shell:git"]
    assert session.normalize_rule("docs:notes.md") == "docs:notes.md"
    with pytest.raises(session.SessionError):
        session.normalize_rule("shell:")
    with pytest.raises(session.SessionError):
        session.normalize_rule("   ")


def test_the_console_adds_lists_clears_and_refuses_a_typo() -> None:
    state = repl.ReplState(cfg=CFG, session=session.Session(perms="manual"))
    assert repl.handle(state, "/deny shell:pytest")["ok"] is True
    assert state.session.deny == ["shell:pytest"]
    allowed = repl.handle(state, "/allow write:docs/")
    assert allowed["ok"] is True
    assert allowed.get("policy") is None, "a session rule is not a file write"
    assert state.session.check("write", "docs/a.md").ask is False

    listed = json.loads(repl.handle(state, "/allow")["output"])
    assert listed["allow"] == ["write:docs/"]
    assert listed["deny"] == ["shell:pytest"]
    assert "usage" in listed

    assert repl.handle(state, "/deny shell:")["ok"] is False
    assert repl.handle(state, "/deny --clear extra")["ok"] is False
    assert repl.handle(state, "/deny --clear")["ok"] is True
    assert state.session.deny == []


def test_rules_are_saved_with_the_session_and_survive_a_resume() -> None:
    state = repl.ReplState(cfg=CFG, session=session.Session(deny=["shell:rm -rf"]))
    repl.handle(state, "/allow shell:git")
    resumed = repl.load_state(CFG, state.session_id)
    assert resumed.session.allow == ["shell:git"]
    assert resumed.session.deny == ["shell:rm -rf"]
    assert resumed.session.check("shell", "git status").ask is False


def test_the_flags_reach_the_session_and_a_bad_rule_exits_two() -> None:
    parser = cli.build_parser()
    args = parser.parse_args(
        ["repl", "-p", "hi", "--allow", "shell:git", "--deny", "write:/etc"]
    )
    assert args.allow == ["shell:git"]
    assert args.deny == ["write:/etc"]

    stream = io.StringIO()
    code = repl.run(
        CFG,
        exec_line="/session",
        exec_format="json",
        no_tui=True,
        stream=stream,
        allow=["shell:git"],
        deny=["write:/etc"],
    )
    assert code == 0
    payload = json.loads(stream.getvalue())
    reported = json.loads(payload["output"])
    assert reported["rules"] == {"allow": ["shell:git"], "deny": ["write:/etc"]}

    broken = io.StringIO()
    assert (
        repl.run(
            CFG,
            exec_line="/session",
            no_tui=True,
            stream=broken,
            allow=["shell:"],
        )
        == 2
    )


def test_a_delegate_carries_the_rules_it_inherited(monkeypatch) -> None:
    seen: dict = {}

    def fake_run(argv, **kwargs):
        seen["argv"] = argv
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(session.shutil, "which", lambda name: "/usr/bin/systemd-run")
    monkeypatch.setattr(offload, "providers", lambda cfg: {})
    monkeypatch.setattr(session.subprocess, "run", fake_run)
    result = session.delegate(
        CFG, "alpha", "summarize", allow=["shell:git"], deny=["write:/etc"]
    )
    assert result["ok"] is True
    argv = seen["argv"]
    assert argv[argv.index("--allow") + 1] == "shell:git"
    assert argv[argv.index("--deny") + 1] == "write:/etc"
