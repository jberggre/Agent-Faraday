"""Offload: a bounded subprocess, an allowlisted environment, and no blind trust.

The provider under test is `python -c ...`, so the suite proves the runner without
needing opencode, a network or an account. The real opencode invocation is pinned
by the shipped-config test instead.
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from faraday_ops import config as config_mod
from faraday_ops import offload

PY = sys.executable


def make_cfg(tmp_path: Path, **overrides) -> dict:
    node = {
        "enabled": True,
        "max_runs_per_day": 20,
        "cwd_roots": [str(tmp_path)],
        "providers": [
            {
                "name": "fake",
                "mode": "batch",
                "command": [PY, "-c", "import sys; print(sys.argv[1])", "{prompt}"],
                "timeout_s": 10,
            },
            {
                "name": "tui",
                "mode": "interactive",
                "command": ["faraday-test-tui-helper"],
                "notes": "interactive only: no headless flag",
            },
        ],
    }
    node.update(overrides)
    return {"offload": node}


def run(cfg: dict, tmp_path: Path, prompt: str = "hello", **kwargs):
    kwargs.setdefault("cwd", str(tmp_path))
    kwargs.setdefault("log_dir", tmp_path / "logs")
    return offload.run(cfg, kwargs.pop("provider", "fake"), prompt, **kwargs)


# -- configuration ---------------------------------------------------------
def test_shipped_config_runs_opencode_headless_and_freebuff_on_a_pty():
    cfg = config_mod.load()

    opencode = offload.providers(cfg)["opencode"]
    assert opencode.handoff == "brief"
    argv = offload.plan(cfg, "opencode", "fix the failing test")
    assert argv[:2] == ["opencode", "run"]
    assert "Read the file" in argv[-1]
    assert "fix the failing test" not in " ".join(argv), "the task belongs in the brief, not argv"
    briefed = offload.plan(cfg, "opencode", "fix it", brief="/tmp/run/brief.md")
    assert "/tmp/run/brief.md" in briefed[-1]
    freebuff = offload.providers(cfg)["freebuff"]
    assert freebuff.mode == "tty"
    assert freebuff.done_marker
    argv = offload.plan(cfg, "freebuff", "fix the failing test", cwd="/srv/faraday")
    assert argv[0] == "freebuff"
    assert "/srv/faraday" in argv
    assert not any("{cwd}" in part for part in argv)


def test_batch_command_without_a_prompt_placeholder_is_refused():
    cfg = {"offload": {"providers": [{"name": "x", "mode": "batch", "command": ["x"]}]}}
    with pytest.raises(offload.OffloadError, match="must contain"):
        offload.providers(cfg)


def test_unknown_provider_and_empty_prompt_are_refused(tmp_path: Path):
    cfg = make_cfg(tmp_path)
    with pytest.raises(offload.OffloadError, match="unknown offload provider"):
        offload.plan(cfg, "nope", "hello")
    with pytest.raises(offload.OffloadError, match="needs a prompt"):
        offload.plan(cfg, "fake", "   ")


def test_prompt_cap_is_enforced(tmp_path: Path):
    cfg = make_cfg(tmp_path, providers=[
        {"name": "fake", "mode": "batch", "command": [PY, "-c", "print(1)", "{prompt}"], "max_prompt_chars": 5}
    ])
    with pytest.raises(offload.OffloadError, match="cap is 5"):
        offload.plan(cfg, "fake", "much too long")


def test_disabled_offload_does_nothing(tmp_path: Path):
    result = run(make_cfg(tmp_path, enabled=False), tmp_path)
    assert result["ok"] is False
    assert result["reason"] == "offload_disabled"
    assert result["ran"] is False


# -- bounds ----------------------------------------------------------------
def test_cwd_outside_the_allowed_roots_is_refused(tmp_path: Path):
    result = run(make_cfg(tmp_path), tmp_path, cwd="/")
    assert result["ok"] is False
    assert "outside the allowed offload roots" in result["reason"]


def test_default_cwd_is_the_repo_which_the_test_roots_exclude(tmp_path: Path):
    cfg = make_cfg(tmp_path)
    with pytest.raises(offload.OffloadError, match="outside"):
        offload.resolve_cwd(cfg)


def test_env_is_allowlisted_so_secrets_never_reach_the_child(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FARADAY_TELEGRAM_TOKEN", "super-secret")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_live_nope")
    cfg = make_cfg(tmp_path, providers=[
        {
            "name": "fake",
            "mode": "batch",
            "command": [
                PY,
                "-c",
                "import os; print(os.environ.get('FARADAY_TELEGRAM_TOKEN'), os.environ.get('STRIPE_SECRET_KEY'), bool(os.environ.get('PATH')))",
                "{prompt}",
            ],
        }
    ])

    result = run(cfg, tmp_path)

    assert result["ok"] is True
    assert result["stdout"].strip() == "None None True"


def test_provider_can_extend_the_allowlist_explicitly(tmp_path: Path):
    cfg = make_cfg(tmp_path, providers=[
        {
            "name": "fake",
            "mode": "batch",
            "command": [PY, "-c", "import os; print(os.environ.get('OFFLOAD_TOKEN'))", "{prompt}"],
            "env_allow": ["OFFLOAD_TOKEN"],
        }
    ])
    result = offload.run(
        cfg, "fake", "hi", cwd=str(tmp_path), log_dir=tmp_path / "logs",
        env={**os.environ, "OFFLOAD_TOKEN": "granted"},
    )
    assert result["stdout"].strip() == "granted"


# -- execution -------------------------------------------------------------
def test_dry_run_builds_argv_and_executes_nothing(tmp_path: Path):
    result = run(make_cfg(tmp_path), tmp_path, prompt="hello", dry_run=True)

    assert result["ok"] is True
    assert result["ran"] is False
    assert result["argv"][-1] == "hello"
    assert not (tmp_path / "logs").exists()


def test_run_returns_output_and_logs_a_transcript(tmp_path: Path):
    result = run(make_cfg(tmp_path), tmp_path, prompt="write a test")

    assert result["ok"] is True
    assert "write a test" in result["stdout"]
    assert result["requires_verification"] is True
    assert result["verified"] is None
    transcript = Path(result["transcript"])
    assert transcript.parent == tmp_path / "logs"
    payload = json.loads(transcript.read_text(encoding="utf-8"))
    assert payload["prompt_sha256"] == result["prompt_sha256"]
    assert "prompt" not in payload, "prompts can hold customer text and are not stored by default"
    assert payload["ok"] is True


def test_store_prompt_is_opt_in(tmp_path: Path):
    cfg = make_cfg(tmp_path, store_prompt=True)
    result = run(cfg, tmp_path, prompt="customer asked for a duck dish")
    payload = json.loads(Path(result["transcript"]).read_text(encoding="utf-8"))
    assert payload["prompt"] == "customer asked for a duck dish"


def test_nonzero_exit_is_a_failed_offload(tmp_path: Path):
    cfg = make_cfg(tmp_path, providers=[
        {"name": "fake", "mode": "batch", "command": [PY, "-c", "import sys; sys.exit(3)", "{prompt}"]}
    ])
    result = run(cfg, tmp_path)
    assert result["ok"] is False
    assert result["exit_code"] == 3
    assert "exited 3" in result["reason"]


def test_silent_success_is_not_a_success(tmp_path: Path):
    cfg = make_cfg(tmp_path, providers=[
        {"name": "fake", "mode": "batch", "command": [PY, "-c", "pass", "{prompt}"]}
    ])
    result = run(cfg, tmp_path)
    assert result["ok"] is False
    assert "printed nothing" in result["reason"]


def test_timeout_kills_the_process(tmp_path: Path):
    cfg = make_cfg(tmp_path, providers=[
        {"name": "fake", "mode": "batch", "command": [PY, "-c", "import time; time.sleep(10)", "{prompt}"], "timeout_s": 0.5}
    ])
    result = run(cfg, tmp_path)
    assert result["ok"] is False
    assert result["timed_out"] is True
    assert "timeout" in result["reason"]


def test_missing_binary_is_reported_not_raised(tmp_path: Path):
    cfg = make_cfg(tmp_path, providers=[
        {"name": "ghost", "mode": "batch", "command": ["definitely-not-a-binary-xyz", "{prompt}"]}
    ])
    result = offload.run(cfg, "ghost", "hi", cwd=str(tmp_path), log_dir=tmp_path / "logs")
    assert result["ok"] is False
    assert "could not start" in result["reason"]


# -- the brief: a file instead of a pasted prompt -------------------------
BRIEF_ECHO = "import sys\nprint(open(sys.argv[1], encoding='utf-8').read())\n"


def brief_provider(tmp_path: Path) -> dict:
    script = tmp_path / "echo_brief.py"
    script.write_text(BRIEF_ECHO, encoding="utf-8")
    return {
        "name": "b",
        "mode": "batch",
        "handoff": "brief",
        "command": [PY, str(script), "{brief}"],
        "timeout_s": 10,
    }


def test_brief_carries_a_multi_line_task_and_is_deleted(tmp_path: Path):
    cfg = {
        "offload": {
            "enabled": True,
            "cwd_roots": [str(tmp_path)],
            "providers": [brief_provider(tmp_path)],
        }
    }
    task = "The ruff check fails on line 42.\nFix it without touching the site."

    result = offload.run(cfg, "b", task, cwd=str(tmp_path), log_dir=tmp_path / "logs")

    assert result["ok"] is True, result["reason"]
    assert result["handoff"] == "brief"
    assert "# Faraday offload brief" in result["stdout"]
    assert task in result["stdout"], "a multi-line task must survive intact"
    assert "BLOCKED: <one sentence" in result["stdout"]
    assert "Do not ask questions" in result["stdout"]
    brief_arg = next(part for part in result["argv"] if part.endswith(".md"))
    assert not Path(brief_arg).exists(), "a temp brief contains the prompt and is not kept"
    assert result["brief"] is None
    assert result["brief_kept"] is False


def test_kept_brief_is_archived_under_the_data_dir(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(offload.config_mod, "data_dir", lambda cfg: tmp_path / "data")
    cfg = {
        "offload": {
            "enabled": True,
            "cwd_roots": [str(tmp_path)],
            "brief": {"enabled": True, "keep": True},
            "providers": [brief_provider(tmp_path)],
        }
    }

    result = offload.run(cfg, "b", "archive me", cwd=str(tmp_path), log_dir=tmp_path / "logs")

    assert result["ok"] is True, result["reason"]
    kept = Path(result["brief"])
    assert kept.is_relative_to(tmp_path / "data")
    assert kept.exists()
    assert "archive me" in kept.read_text(encoding="utf-8")


def test_blocker_is_a_result_not_a_wait(tmp_path: Path):
    spec = {
        "name": "b",
        "mode": "batch",
        "handoff": "paste",
        "command": [
            PY,
            "-c",
            "print('looked at the model'); print('BLOCKED: need the customer SVG')",
            "{prompt}",
        ],
        "timeout_s": 10,
    }
    cfg = {"offload": {"enabled": True, "cwd_roots": [str(tmp_path)], "providers": [spec]}}

    result = offload.run(cfg, "b", "convert it", cwd=str(tmp_path), log_dir=tmp_path / "logs")

    assert result["ok"] is False
    assert result["blocked"] is True
    assert result["blocker"] == "need the customer SVG"
    assert result["reason"] == "blocked: need the customer SVG"
    assert "looked at the model" in result["stdout"]


def test_instruction_carries_the_path_and_never_the_task():
    cfg = {
        "offload": {
            "providers": [
                {"name": "b", "mode": "batch", "handoff": "brief", "command": ["b", "run", "{instruction}"]}
            ]
        }
    }

    argv = offload.plan(cfg, "b", "a task that must not be pasted " * 20, brief="/tmp/run/brief.md")

    assert argv[:2] == ["b", "run"]
    assert "/tmp/run/brief.md" in argv[2]
    assert "must not be pasted" not in argv[2]
    assert "BLOCKED" in argv[2]


def test_instruction_with_the_brief_disabled_is_refused():
    cfg = {
        "offload": {
            "brief": {"enabled": False},
            "providers": [
                {"name": "b", "mode": "batch", "handoff": "brief", "command": ["b", "{instruction}"]}
            ],
        }
    }

    with pytest.raises(offload.OffloadError, match="brief.enabled is false"):
        offload.plan(cfg, "b", "hi")


# -- the chain: many free agents, one attempt that lands ----------------
OK_SPEC = {
    "name": "ok",
    "mode": "batch",
    "command": [PY, "-c", "print('second provider answered')", "{prompt}"],
    "timeout_s": 10,
}
FAIL_SPEC = {
    "name": "broken",
    "mode": "batch",
    "command": [PY, "-c", "import sys; sys.exit(3)", "{prompt}"],
    "timeout_s": 10,
}


def chain_cfg(tmp_path: Path, specs: list[dict], chain: list[str] | None = None) -> dict:
    node = {
        "enabled": True,
        "max_runs_per_day": 20,
        "cwd_roots": [str(tmp_path)],
        "providers": specs,
    }
    if chain is not None:
        node["chain"] = chain
    return {"offload": node}


def test_chain_falls_through_to_the_next_provider(tmp_path: Path):
    cfg = chain_cfg(tmp_path, [FAIL_SPEC, OK_SPEC])

    result = offload.run_chain(cfg, "hi", cwd=str(tmp_path), log_dir=tmp_path / "logs")

    assert result["ok"] is True
    assert result["provider"] == "ok"
    assert [entry["provider"] for entry in result["attempts"]] == ["broken", "ok"]
    assert result["attempts"][0]["ok"] is False
    assert "second provider answered" in result["stdout"]
    assert result["verified"] is None


def test_chain_skips_a_provider_that_is_not_installed(tmp_path: Path):
    ghost = {"name": "ghost", "mode": "batch", "command": ["faraday-no-such-cli", "{prompt}"]}
    cfg = chain_cfg(tmp_path, [ghost, OK_SPEC])

    result = offload.run_chain(cfg, "hi", cwd=str(tmp_path), log_dir=tmp_path / "logs")

    assert result["ok"] is True
    assert result["attempts"][0] == {
        "provider": "ghost",
        "ok": False,
        "skipped": "not installed",
    }


def test_chain_refuses_an_unknown_name(tmp_path: Path):
    cfg = chain_cfg(tmp_path, [OK_SPEC], chain=["ok", "nope"])

    with pytest.raises(offload.OffloadError, match="unknown providers: nope"):
        offload.resolve_chain(cfg)
    result = offload.run_chain(cfg, "hi", cwd=str(tmp_path), log_dir=tmp_path / "logs")
    assert result["ok"] is False
    assert "unknown providers" in result["reason"]


def test_auto_provider_walks_the_chain(tmp_path: Path):
    cfg = chain_cfg(tmp_path, [FAIL_SPEC, OK_SPEC])

    result = offload.run(cfg, "auto", "hi", cwd=str(tmp_path), log_dir=tmp_path / "logs")

    assert result["ok"] is True
    assert result["provider"] == "ok"
    assert len(result["attempts"]) == 2


def test_chain_dry_run_shows_the_first_installed_argv(tmp_path: Path):
    cfg = chain_cfg(tmp_path, [FAIL_SPEC, OK_SPEC])

    result = offload.run(cfg, "auto", "hi", cwd=str(tmp_path), dry_run=True)

    assert result["ran"] is False
    assert result["provider"] == "broken"
    assert result["argv"][-1] == "hi"
    assert result["attempts"][-1]["reason"] == "dry_run"


def test_install_missing_runs_the_configured_command(tmp_path: Path):
    spec = {
        "name": "ghost",
        "mode": "batch",
        "command": ["faraday-no-such-cli", "{prompt}"],
        "install": [PY, "-c", "print('would install')"],
    }

    report = offload.install_missing({"offload": {"providers": [spec]}})

    assert report[0]["ran"] is True
    assert report[0]["ok"] is True
    assert report[0]["installed"] is False, "nothing was actually installed on PATH"


def test_scoreboard_summarises_the_week(tmp_path: Path):
    logs = tmp_path / "logs"
    logs.mkdir()
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    payloads = [
        ("gemini", {"ok": True, "ran": True, "duration_ms": 1000, "reason": "completed"}),
        (
            "gemini",
            {
                "ok": False,
                "ran": True,
                "duration_ms": 3000,
                "blocked": True,
                "reason": "blocked: need the SVG",
            },
        ),
        ("freebuff", {"ok": True, "ran": True, "duration_ms": 60_000, "reason": "done"}),
    ]
    for index, (provider, payload) in enumerate(payloads):
        path = logs / f"{stamp}{index:02d}-{provider}-deadbeef.json"
        path.write_text(json.dumps({"provider": provider, **payload}), encoding="utf-8")
    cfg = {
        "offload": {
            "providers": [{"name": "gemini", "mode": "batch", "command": ["g", "{prompt}"]}]
        }
    }

    board = offload.scoreboard(cfg, days=7, log_dir=logs)

    assert board["total"] == {"runs": 3, "ok": 2, "blocked": 1}
    assert board["providers"]["gemini"]["runs"] == 2
    assert board["providers"]["gemini"]["median_ms"] == 2000
    assert board["providers"]["freebuff"]["ok"] == 1
    assert board["chain"] == ["gemini"]


def test_shipped_chain_is_complete_and_safe():
    cfg = config_mod.load()
    report = offload.doctor(cfg)

    assert report["chain"] == [
        "opencode-zen",
        "opencode-mimo",
        "copilot",
        "antigravity",
        "qwen",
        "antigravity-hydrogen",
        "opencode",
        "faraday-moe",
    ]
    entries = {entry["name"]: entry for entry in report["providers"]}
    assert set(report["chain"]) <= set(entries)
    for name in report["chain"]:
        assert entries[name]["in_chain"] is True, name
        assert entries[name]["install"], f"{name} has no install hint"
    for retired in ("gemini", "gemini-alt"):
        assert entries[retired]["usable"] is False
        assert entries[retired]["in_chain"] is False
        assert "discontinued" in entries[retired]["reason"].lower()
    # Opt-in providers ship too, and say so: they must never be raced by default.
    assert entries["opencode-tui"]["in_chain"] is False
    assert entries["opencode-tui"]["install"]
    # The free read-only clients may not approve their own tool calls: the gate
    # is the approver. The two writing clients are selective, never --yolo.
    read_only_argv = " ".join(
        part
        for name in ("copilot-review", "qwen")
        for part in offload.plan(cfg, name, "x")
    )
    for banned in ("--yolo", "-y", "--auto", "dangerously"):
        assert banned not in read_only_argv
    for name in ("copilot", "antigravity"):
        argv = " ".join(offload.plan(cfg, name, "x"))
        for banned in ("--allow-all", "--yolo", "dangerously"):
            assert banned not in argv, (name, banned)
    assert "--deny-tool" in " ".join(offload.plan(cfg, "copilot", "x"))
    assert "accept-edits" in " ".join(offload.plan(cfg, "antigravity", "x"))


# -- tty mode (an interactive TUI, driven and watched) --------------------
TUI_OK = '''
import re, sys, time
sys.stdout.write("\\x1b[2J\\x1b[1mFARADAY FAKE TUI\\x1b[0m\\r\\n")
sys.stdout.flush()
line = sys.stdin.readline()
sys.stdout.write("\\x1b[32mthinking\\x1b[0m about: " + line.strip() + "\\r\\n")
sys.stdout.flush()
time.sleep(0.1)
marker = re.search(r"FARADAY_DONE_[0-9a-f]{6}", line)
sys.stdout.write((marker.group(0) if marker else "FARADAY_DONE") + "\\r\\n")
sys.stdout.flush()
time.sleep(3)
'''

TUI_STALLED = '''
import sys, time
sys.stdout.write("waiting for approval\\r\\n")
sys.stdout.flush()
time.sleep(30)
'''


def fake_tui(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "fake_tui.py"
    path.write_text(body, encoding="utf-8")
    return path


def tty_cfg(tmp_path: Path, script: Path, handoff: str = "paste", **overrides) -> dict:
    node = {
        "enabled": True,
        "max_runs_per_day": 20,
        "cwd_roots": [str(tmp_path)],
        "providers": [
            {
                "name": "tui",
                "mode": "tty",
                "handoff": handoff,
                "command": [PY, str(script)],
                "startup_s": 0.3,
                "idle_s": 2,
                "timeout_s": 10,
            }
        ],
    }
    node.update(overrides)
    return {"offload": node}


@pytest.mark.skipif(os.name == "nt", reason="ptys are POSIX-only")
def test_tty_drives_an_interactive_client_to_its_marker(tmp_path: Path):
    cfg = tty_cfg(tmp_path, fake_tui(tmp_path, TUI_OK))

    result = offload.run(
        cfg, "tui", "fix the manifold", cwd=str(tmp_path), log_dir=tmp_path / "logs"
    )

    assert result["ok"] is True, result["reason"]
    assert result["done_marker_found"] is True
    assert "thinking about: fix the manifold" in result["stdout"]
    assert "\x1b" not in result["stdout"], "ANSI escapes must not reach the transcript"
    assert result["requires_verification"] is True
    assert Path(result["transcript"]).exists()


@pytest.mark.skipif(os.name == "nt", reason="ptys are POSIX-only")
def test_tty_does_not_mistake_the_echoed_prompt_for_completion(tmp_path: Path):
    """The marker appears in the echoed prompt; only the agent's own line counts."""
    cfg = tty_cfg(tmp_path, fake_tui(tmp_path, TUI_OK))
    result = offload.run(
        cfg, "tui", "fix it", cwd=str(tmp_path), log_dir=tmp_path / "logs"
    )
    assert result["stdout"].count("thinking") == 1, result["stdout"]
    assert "FARADAY_DONE" in result["stdout"]


@pytest.mark.skipif(os.name == "nt", reason="ptys are POSIX-only")
def test_tty_stall_is_reported_as_partial(tmp_path: Path):
    cfg = tty_cfg(tmp_path, fake_tui(tmp_path, TUI_STALLED))

    result = offload.run(cfg, "tui", "do the thing", cwd=str(tmp_path), log_dir=tmp_path / "logs")

    assert result["ok"] is False
    assert result["done_marker_found"] is False
    assert "without the completion marker" in result["reason"]
    assert "waiting for approval" in result["stdout"]


@pytest.mark.skipif(os.name == "nt", reason="ptys are POSIX-only")
def test_tty_prompt_is_one_line(tmp_path: Path):
    cfg = tty_cfg(tmp_path, fake_tui(tmp_path, TUI_OK))
    result = offload.run(
        cfg, "tui", "line one\nline two", cwd=str(tmp_path), log_dir=tmp_path / "logs"
    )
    assert "line one line two" in result["stdout"]


@pytest.mark.skipif(os.name == "nt", reason="ptys are POSIX-only")
@pytest.mark.skipif(os.name == "nt", reason="ptys are POSIX-only")
def test_tty_types_the_brief_path_not_the_task(tmp_path: Path):
    cfg = tty_cfg(tmp_path, fake_tui(tmp_path, TUI_OK), handoff="brief")

    result = offload.run(
        cfg, "tui", "replace the manifold generator", cwd=str(tmp_path), log_dir=tmp_path / "logs"
    )

    assert result["ok"] is True, result["reason"]
    assert "Read the file" in result["stdout"]
    assert "brief-" in result["stdout"]
    assert "replace the manifold generator" not in result["stdout"]


def test_tty_provider_without_a_prompt_token_is_accepted(tmp_path: Path):
    script = fake_tui(tmp_path, TUI_OK)
    provider = offload.providers(tty_cfg(tmp_path, script))["tui"]
    assert provider.mode == "tty"
    assert offload.plan(tty_cfg(tmp_path, script), "tui", "hi") == [PY, str(script)]


def test_tty_provider_is_not_usable_on_windows(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(offload, "_is_windows", lambda: True)
    report = offload.doctor(tty_cfg(tmp_path, tmp_path / "x.py"))
    entry = report["providers"][0]
    assert entry["usable"] is False
    assert "POSIX pty" in entry["reason"]


# -- quota and reporting ---------------------------------------------------
def test_daily_cap_stops_the_second_run(tmp_path: Path):
    cfg = make_cfg(tmp_path, max_runs_per_day=1)

    first = run(cfg, tmp_path, prompt="one")
    second = run(cfg, tmp_path, prompt="two")

    assert first["ok"] is True
    assert second["ok"] is False
    assert "daily_cap_reached" in second["reason"]


def test_usage_counts_transcripts_for_today(tmp_path: Path):
    cfg = make_cfg(tmp_path)
    run(cfg, tmp_path, prompt="one")
    run(cfg, tmp_path, prompt="two")

    spend = offload.usage(cfg, log_dir=tmp_path / "logs")

    assert spend["runs"] == 2
    assert spend["by_provider"] == {"fake": 2}
    assert spend["failed"] == 0
    assert spend["daily_cap"] == 20


def local_cfg(tmp_path: Path, **overrides) -> dict:
    return make_cfg(
        tmp_path,
        providers=[
            {
                "name": "cloud",
                "mode": "batch",
                "command": [PY, "-c", "print('cloud')", "{prompt}"],
                "timeout_s": 10,
            },
            {
                "name": "local",
                "mode": "batch",
                "command": [PY, "-c", "print('local')", "{prompt}"],
                "timeout_s": 10,
                "counts_against_cap": False,
            },
        ],
        **overrides,
    )


def test_a_local_provider_runs_when_the_cloud_cap_is_spent(tmp_path: Path):
    cfg = local_cfg(tmp_path, max_runs_per_day=1)

    first = run(cfg, tmp_path, provider="cloud", prompt="one")
    blocked = run(cfg, tmp_path, provider="cloud", prompt="two")
    local = run(cfg, tmp_path, provider="local", prompt="three")

    assert first["ok"] is True
    assert blocked["ok"] is False
    assert "daily_cap_reached" in blocked["reason"]
    assert local["ok"] is True

    spend = offload.usage(cfg, log_dir=tmp_path / "logs")
    assert spend["runs"] == 1, "the local run must not spend a cloud slot"
    assert spend["total_runs"] == 2
    assert spend["by_provider"] == {"cloud": 1, "local": 1}


def test_the_chain_reaches_a_local_provider_after_the_cap(tmp_path: Path):
    cfg = local_cfg(
        tmp_path, max_runs_per_day=1, chain=["cloud", "local"]
    )
    run(cfg, tmp_path, provider="cloud", prompt="one")

    result = offload.run(
        cfg, "auto", "hello", cwd=str(tmp_path), log_dir=tmp_path / "logs"
    )

    assert result["ok"] is True
    assert result["provider"] == "local"


def test_parallel_still_runs_a_local_provider_at_the_cap(tmp_path: Path):
    cfg = parallel_cfg(
        tmp_path,
        chain=["cloud", "local"],
        max_runs_per_day=1,
        providers=[
            {
                "name": "cloud",
                "mode": "batch",
                "command": [PY, "-c", "print('cloud')", "{prompt}"],
                "timeout_s": 10,
            },
            {
                "name": "local",
                "mode": "batch",
                "command": [PY, "-c", "print('local')", "{prompt}"],
                "timeout_s": 10,
                "counts_against_cap": False,
            },
        ],
    )
    run(cfg, tmp_path, provider="cloud", prompt="one")

    result = fan(cfg, tmp_path)

    assert result["winner"] == "local"
    assert "not_run" not in result or "cloud" in result["not_run"]


def test_shipped_config_has_uncapped_local_fallbacks():
    cfg = config_mod.load()
    providers = offload.providers(cfg)

    moe = providers["faraday-moe"]
    assert moe.counts_against_cap is False
    assert moe.read_only is True
    assert "qwen4:35b-a3b" in moe.command
    assert "--think=false" in moe.command
    assert "--nowordwrap" in moe.command

    gemma = providers["faraday-gemma"]
    assert gemma.counts_against_cap is False
    assert gemma.family != moe.family

    settings = config_mod.get(cfg, "self_build")
    assert "faraday-moe" in settings["proposers"]
    assert settings["reviewers"][-1] == "faraday-moe"


def test_doctor_separates_installed_from_scriptable(tmp_path: Path):
    report = offload.doctor(make_cfg(tmp_path))
    by_name = {entry["name"]: entry for entry in report["providers"]}

    assert by_name["fake"]["installed"] is True
    assert by_name["fake"]["usable"] is True
    assert by_name["tui"]["usable"] is False
    assert "interactive only" in by_name["tui"]["reason"]
    assert by_name["tui"]["mode"] == "interactive"


def test_shipped_doctor_describes_freebuff_as_a_pty_provider():
    report = offload.doctor(config_mod.load())
    by_name = {entry["name"]: entry for entry in report["providers"]}
    assert by_name["opencode"]["mode"] == "batch"
    freebuff = by_name["freebuff"]
    assert freebuff["mode"] == "tty"
    # Its terms allow only a person at a terminal, so Faraday never launches it.
    assert freebuff["usable"] is False
    assert freebuff["reason"].startswith("blocked:")


# -- parallel dispatch ---------------------------------------------
def parallel_cfg(tmp_path: Path, **overrides) -> dict:
    node = {
        "enabled": True,
        "max_runs_per_day": 20,
        "cwd_roots": [str(tmp_path)],
        "parallel": {"enabled": True, "strategy": "race", "max_parallel": 3},
        "providers": [
            {
                "name": "fast",
                "mode": "batch",
                "command": [PY, "-c", "import sys; print('fast:' + sys.argv[1])", "{prompt}"],
                "timeout_s": 20,
            },
            {
                "name": "slow",
                "mode": "batch",
                "command": [
                    PY,
                    "-c",
                    "import sys, time; time.sleep(1); print('slow:' + sys.argv[1])",
                    "{prompt}",
                ],
                "timeout_s": 20,
            },
            {
                "name": "fails",
                "mode": "batch",
                "command": [PY, "-c", "import sys; sys.exit(3)", "{prompt}"],
                "timeout_s": 20,
            },
        ],
    }
    node.update(overrides)
    return {"offload": node}


def fan(cfg: dict, tmp_path: Path, **kwargs):
    kwargs.setdefault("cwd", str(tmp_path))
    kwargs.setdefault("log_dir", tmp_path / "logs")
    return offload.run_parallel(cfg, kwargs.pop("prompt", "hello"), **kwargs)


def test_parallel_race_reports_the_first_reply_and_still_runs_both(tmp_path: Path):
    result = fan(parallel_cfg(tmp_path, chain=["fast", "slow"]), tmp_path)

    assert result["ok"] is True
    assert result["strategy"] == "race"
    assert result["winner"] == "fast"
    assert {entry["provider"] for entry in result["outcomes"]} == {"fast", "slow"}
    # One transcript per run, so the weekly scoreboard still sees both.
    assert len(list((tmp_path / "logs").glob("*.json"))) == 2


def test_parallel_gather_is_partial_when_one_agent_fails(tmp_path: Path):
    result = fan(parallel_cfg(tmp_path, chain=["fast", "fails"]), tmp_path, strategy="gather")

    assert result["strategy"] == "gather"
    assert result["ok"] is False
    assert "gather was partial" in result["reason"]
    assert any(entry["ok"] for entry in result["outcomes"])


def test_parallel_respects_max_parallel_and_says_what_it_did_not_run(tmp_path: Path):
    cfg = parallel_cfg(
        tmp_path,
        chain=["fast", "slow"],
        parallel={"enabled": True, "strategy": "race", "max_parallel": 1},
    )
    result = fan(cfg, tmp_path)

    assert len(result["outcomes"]) == 1
    assert result["not_run"] == ["slow"]
    assert "not launched" in result["reason"]


def test_parallel_reserves_one_cap_slot_per_agent(tmp_path: Path):
    result = fan(parallel_cfg(tmp_path, chain=["fast", "slow"], max_runs_per_day=1), tmp_path)

    assert len(result["outcomes"]) == 1
    assert result["not_run"] == ["slow"]


def test_parallel_skips_a_missing_binary_instead_of_failing(tmp_path: Path):
    cfg = parallel_cfg(
        tmp_path,
        chain=["ghost", "fast"],
        providers=[
            {
                "name": "ghost",
                "mode": "batch",
                "command": ["definitely-not-installed-faraday", "{prompt}"],
            },
            {
                "name": "fast",
                "mode": "batch",
                "command": [PY, "-c", "import sys; print(sys.argv[1])", "{prompt}"],
            },
        ],
    )
    result = fan(cfg, tmp_path)

    assert [entry["provider"] for entry in result["skipped"]] == ["ghost"]
    assert result["winner"] == "fast"


def test_parallel_is_off_when_the_parallel_block_says_so(tmp_path: Path):
    result = fan(parallel_cfg(tmp_path, parallel={"enabled": False}), tmp_path)

    assert result["ok"] is False
    assert "offload.parallel.enabled is false" in result["reason"]


def test_shipped_config_enables_parallel_with_a_spend_bound():
    settings = offload.parallel_settings(config_mod.load())

    assert settings["strategy"] == "race"
    assert 1 <= settings["max_parallel"] <= 4
    assert settings["cancel_losers"] in offload.CANCEL_MODES


# -- credentials ---------------------------------------------------
def secrets_cfg(tmp_path: Path, body: str, providers: list[dict], **overrides) -> dict:
    path = tmp_path / "secrets.env"
    path.write_text(body, encoding="utf-8")
    return make_cfg(tmp_path, secrets_file=str(path), providers=providers, **overrides)


def test_secrets_file_supplies_only_the_names_a_provider_allows(tmp_path: Path):
    cfg = secrets_cfg(
        tmp_path,
        "# a comment\nFARADAY_TEST_TOKEN=from-file\nFARADAY_TEST_OTHER=nope\n",
        providers=[
            {
                "name": "fake",
                "mode": "batch",
                "command": [
                    PY,
                    "-c",
                    "import os; print(os.environ.get('FARADAY_TEST_TOKEN'), os.environ.get('FARADAY_TEST_OTHER'))",
                    "{prompt}",
                ],
                "env_allow": ["FARADAY_TEST_TOKEN"],
            }
        ],
    )
    result = offload.run(
        cfg, "fake", "hi", cwd=str(tmp_path), log_dir=tmp_path / "logs", env={}
    )

    assert result["ok"] is True
    assert result["stdout"].strip() == "from-file None"


def test_env_from_renames_a_second_key_onto_the_name_the_cli_accepts(tmp_path: Path):
    cfg = secrets_cfg(
        tmp_path,
        "FARADAY_TEST_KEY_ALT=second-account\n",
        providers=[
            {
                "name": "fake",
                "mode": "batch",
                "command": [
                    PY,
                    "-c",
                    "import os; print(os.environ.get('FARADAY_TEST_KEY'))",
                    "{prompt}",
                ],
                "env_from": {"FARADAY_TEST_KEY": "FARADAY_TEST_KEY_ALT"},
            }
        ],
    )
    result = offload.run(
        cfg, "fake", "hi", cwd=str(tmp_path), log_dir=tmp_path / "logs", env={}
    )

    assert result["stdout"].strip() == "second-account"


def test_a_missing_secrets_file_is_read_as_empty_not_fatal(tmp_path: Path):
    cfg = make_cfg(
        tmp_path,
        secrets_file=str(tmp_path / "absent.env"),
        providers=[
            {
                "name": "fake",
                "mode": "batch",
                "command": [PY, "-c", "print(1)", "{prompt}"],
            }
        ],
    )
    result = offload.run(
        cfg, "fake", "hi", cwd=str(tmp_path), log_dir=tmp_path / "logs", env={}
    )

    assert result["ok"] is True
    assert offload.read_secrets(cfg) == {}


def test_read_secrets_skips_comments_blanks_and_quotes(tmp_path: Path):
    cfg = make_cfg(tmp_path, secrets_file=str(tmp_path / "s.env"))
    (tmp_path / "s.env").write_text(
        "# note\n\nA=1\nB='two'\nnot-a-pair\n", encoding="utf-8"
    )

    assert offload.read_secrets(cfg) == {"A": "1", "B": "two"}


def test_missing_env_names_the_variable_not_just_the_binary(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("FARADAY_TEST_ABSENT", raising=False)
    monkeypatch.delenv("FARADAY_TEST_KEY", raising=False)
    provider = offload.Provider(
        name="p",
        mode="batch",
        command=("x",),
        env_allow=("FARADAY_TEST_ABSENT",),
        env_from=(("FARADAY_TEST_KEY", "FARADAY_TEST_KEY_ALT"),),
    )

    assert offload.missing_env(provider, {}) == [
        "FARADAY_TEST_ABSENT",
        "FARADAY_TEST_KEY_ALT",
    ]
    assert offload.missing_env(
        provider, {"FARADAY_TEST_ABSENT": "x", "FARADAY_TEST_KEY_ALT": "y"}
    ) == []


def test_shipped_config_retires_gemini_cli_and_routes_through_antigravity():
    cfg = config_mod.load()
    known = offload.providers(cfg)

    for retired in ("gemini", "gemini-alt"):
        assert known[retired].blocked_reason
        assert "discontinued" in known[retired].blocked_reason.lower()
    assert known["gemini"].env_allow == ("GEMINI_API_KEY",)
    assert known["gemini-alt"].env_from == (
        ("GEMINI_API_KEY", "GEMINI_API_KEY_ALT"),
    )
    chain = offload.resolve_chain(cfg)
    assert "gemini" not in chain
    assert "gemini-alt" not in chain
    assert "antigravity" in chain
    assert "antigravity-hydrogen" in chain

    qwen = known["qwen"]
    # plan mode denies read_file headless, so this one is handed the prompt itself.
    assert qwen.handoff == "paste"
    assert "--auth-type" in qwen.command and "openai" in qwen.command
    assert qwen.env_allow == ("OPENAI_API_KEY", "OPENAI_BASE_URL")
    assert offload.secrets_path(cfg) == Path(
        "~/.config/faraday/secrets.env"
    ).expanduser()


# -- policy, adjudication and cancellation --------------------------
TWO_FACES = [
    {"name": "first", "mode": "batch", "command": [PY, "-c", "print('ok')", "{prompt}"]},
    {"name": "second", "mode": "batch", "command": [PY, "-c", "print('ok')", "{prompt}"]},
]


def test_quota_retry_hint_is_read_from_the_providers_own_words():
    assert offload.quota_retry_after_s("Please retry in 46.128s.") == 46.0
    assert offload.quota_retry_after_s("retryDelayMs: 51000,") == 51.0
    assert offload.quota_retry_after_s("everything is fine") is None


def test_a_rate_limit_becomes_a_cooldown_and_reorders_the_chain(tmp_path: Path):
    cfg = make_cfg(tmp_path, chain=["first", "second"], providers=TWO_FACES)
    offload.record_outcome(
        cfg,
        {
            "provider": "first",
            "ok": False,
            "reason": "first exited 1",
            "stderr": "429 quota exceeded, please retry in 30s",
            "duration_ms": 1200,
        },
        log_dir=tmp_path / "logs",
    )

    ordered, notes = offload.apply_policy(cfg, ["first", "second"], log_dir=tmp_path / "logs")

    assert ordered == ["second", "first"]
    assert "cooldown" in notes["first"]
    health = offload.provider_health(cfg, log_dir=tmp_path / "logs")
    assert health["first"]["cooldown_s"] > 0
    assert health["first"]["quota"] == 1


def test_policy_keeps_config_order_when_everything_is_unhealthy(tmp_path: Path):
    cfg = make_cfg(tmp_path, providers=TWO_FACES)
    for name in ("first", "second"):
        offload.record_outcome(
            cfg,
            {"provider": name, "ok": False, "reason": "429 quota", "stderr": "429"},
            log_dir=tmp_path / "logs",
        )

    ordered, notes = offload.apply_policy(cfg, ["first", "second"], log_dir=tmp_path / "logs")

    assert ordered == ["first", "second"]
    assert notes == {}


def test_a_success_clears_the_cooldown(tmp_path: Path):
    cfg = make_cfg(tmp_path, providers=TWO_FACES)
    offload.record_outcome(
        cfg,
        {"provider": "first", "ok": False, "reason": "429", "stderr": "429 quota"},
        log_dir=tmp_path / "logs",
    )
    offload.record_outcome(
        cfg, {"provider": "first", "ok": True, "reason": "completed"}, log_dir=tmp_path / "logs"
    )

    assert offload.provider_health(cfg, log_dir=tmp_path / "logs")["first"]["cooldown_s"] == 0


def test_preflight_refuses_a_provider_whose_key_is_absent(tmp_path: Path):
    cfg = make_cfg(
        tmp_path,
        secrets_file=str(tmp_path / "none.env"),
        providers=[
            {
                "name": "fake",
                "mode": "batch",
                "command": [PY, "-c", "print('ran')", "{prompt}"],
                "env_allow": ["FARADAY_TEST_ABSENT_KEY"],
            }
        ],
    )

    result = offload.run(
        cfg, "fake", "hi", cwd=str(tmp_path), log_dir=tmp_path / "logs", env={}
    )

    assert result["ok"] is False
    assert result["ran"] is False
    assert "missing_env" in result["reason"]


def test_family_cap_keeps_one_provider_per_vendor(tmp_path: Path):
    cfg = parallel_cfg(
        tmp_path,
        chain=["google-a", "google-b", "other"],
        providers=[
            {
                "name": "google-a",
                "mode": "batch",
                "family": "google",
                "command": [PY, "-c", "print('a')", "{prompt}"],
            },
            {
                "name": "google-b",
                "mode": "batch",
                "family": "google",
                "command": [PY, "-c", "print('b')", "{prompt}"],
            },
            {
                "name": "other",
                "mode": "batch",
                "family": "other",
                "command": [PY, "-c", "print('c')", "{prompt}"],
            },
        ],
    )

    result = fan(cfg, tmp_path)

    assert result["peers"] == ["google-a", "other"]
    assert {
        "provider": "google-b",
        "reason": "family 'google' already in this fan-out",
    } in result["skipped"]


def test_gather_names_a_winner_only_when_the_replies_agree(tmp_path: Path):
    agreed = parallel_cfg(
        tmp_path,
        chain=["one", "two"],
        providers=[
            {
                "name": name,
                "mode": "batch",
                "command": [PY, "-c", "print('return 1')", "{prompt}"],
            }
            for name in ("one", "two")
        ],
    )
    result = fan(agreed, tmp_path, strategy="gather")

    assert result["agreement"] == "identical"
    # Identical text makes the name arbitrary: either provider answered correctly,
    # so the report names one and `compared` lists both.
    assert result["winner"] in {"one", "two"}

    disagreed = parallel_cfg(
        tmp_path,
        chain=["one", "two"],
        providers=[
            {"name": "one", "mode": "batch", "command": [PY, "-c", "print('alpha')", "{prompt}"]},
            {"name": "two", "mode": "batch", "command": [PY, "-c", "print('omega')", "{prompt}"]},
        ],
    )
    report = fan(disagreed, tmp_path, strategy="gather")

    assert report["agreement"] == "divergent"
    assert report["winner"] is None
    assert "alpha" in report["diff"] and "omega" in report["diff"]


def test_a_read_only_loser_is_cancelled_once_a_peer_answers(tmp_path: Path):
    cfg = parallel_cfg(
        tmp_path,
        chain=["fast", "ro"],
        parallel={"enabled": True, "strategy": "race", "max_parallel": 2},
        providers=[
            {
                "name": "fast",
                "mode": "batch",
                "command": [PY, "-c", "print('fast')", "{prompt}"],
                "timeout_s": 20,
            },
            {
                "name": "ro",
                "mode": "batch",
                "read_only": True,
                "command": [
                    PY,
                    "-c",
                    "import time; time.sleep(30); print('ro')",
                    "{prompt}",
                ],
                "timeout_s": 40,
            },
        ],
    )

    result = fan(cfg, tmp_path)

    assert result["winner"] == "fast"
    assert result["cancelled"] == ["ro"]
    assert result["duration_ms"] < 10_000


def test_an_unknown_cancel_losers_value_is_rejected_before_any_provider_runs(tmp_path: Path):
    cfg = parallel_cfg(
        tmp_path,
        chain=["fast"],
        parallel={
            "enabled": True,
            "strategy": "race",
            "max_parallel": 1,
            "cancel_losers": "all",
        },
    )

    result = fan(cfg, tmp_path)

    assert result["ok"] is False
    assert result["ran"] is False
    assert result["outcomes"] == []
    assert "cancel_losers must be one of never, read_only" in result["reason"]


def test_cancel_losers_never_leaves_a_read_only_loser_running(tmp_path: Path):
    cfg = parallel_cfg(
        tmp_path,
        chain=["fast", "ro"],
        parallel={
            "enabled": True,
            "strategy": "race",
            "max_parallel": 2,
            "cancel_losers": "never",
        },
        providers=[
            {
                "name": "fast",
                "mode": "batch",
                "command": [PY, "-c", "print('fast')", "{prompt}"],
                "timeout_s": 20,
            },
            {
                "name": "ro",
                "mode": "batch",
                "read_only": True,
                "command": [PY, "-c", "import time; time.sleep(1.2); print('ro')", "{prompt}"],
                "timeout_s": 20,
            },
        ],
    )

    result = fan(cfg, tmp_path)

    assert result["winner"] == "fast"
    assert result["cancelled"] == []
    ro = next(entry for entry in result["outcomes"] if entry["provider"] == "ro")
    assert ro["ok"] is True
    assert ro["cancelled"] is False


def test_cancel_losers_read_only_never_cancels_a_writer(tmp_path: Path):
    cfg = parallel_cfg(
        tmp_path,
        chain=["fast", "writer"],
        parallel={
            "enabled": True,
            "strategy": "race",
            "max_parallel": 2,
            "cancel_losers": "read_only",
        },
        providers=[
            {
                "name": "fast",
                "mode": "batch",
                "command": [PY, "-c", "print('fast')", "{prompt}"],
                "timeout_s": 20,
            },
            {
                "name": "writer",
                "mode": "batch",
                "read_only": False,
                "command": [PY, "-c", "import time; time.sleep(1.2); print('writer')", "{prompt}"],
                "timeout_s": 20,
            },
        ],
    )

    result = fan(cfg, tmp_path)

    assert result["winner"] == "fast"
    assert result["cancelled"] == []
    writer = next(entry for entry in result["outcomes"] if entry["provider"] == "writer")
    assert writer["ok"] is True
    assert writer["cancelled"] is False


def test_briefs_live_inside_the_workspace_when_configured(tmp_path: Path):
    cfg = make_cfg(
        tmp_path,
        brief={"enabled": True, "keep": False, "dir": ".faraday/briefs"},
        providers=[
            {
                "name": "fake",
                "mode": "batch",
                "handoff": "brief",
                "command": [PY, "-c", "import sys; print(open(sys.argv[1]).read()[:13])", "{brief}"],
            }
        ],
    )

    result = run(cfg, tmp_path, prompt="hello")

    assert result["ok"] is True, result["reason"]
    assert "# Faraday off" in result["stdout"]
    assert not (tmp_path / ".faraday").exists()


def test_a_cancelled_loser_is_not_counted_against_the_provider(tmp_path: Path):
    cfg = make_cfg(tmp_path, providers=TWO_FACES)

    offload.record_outcome(
        cfg,
        {
            "provider": "first",
            "ok": False,
            "cancelled": True,
            "reason": "cancelled: another agent answered first (read-only run)",
        },
        log_dir=tmp_path / "logs",
    )

    assert offload.provider_health(cfg, log_dir=tmp_path / "logs") == {}


# -- streaming -------------------------------------------------------------
STREAM_SCRIPT = (
    "import sys, time\n"
    "for part in ('ALPHA', 'BETA', 'GAMMA'):\n"
    "    print(part, flush=True)\n"
    "    time.sleep(0.2)\n"
)


def streaming_cfg(tmp_path: Path, script: str, **provider) -> dict:
    node = {
        "name": "streamer",
        "mode": "batch",
        "command": [PY, "-c", script, "{prompt}"],
        "timeout_s": 20,
        "counts_against_cap": False,
    }
    node.update(provider)
    return {
        "offload": {
            "enabled": True,
            "cwd_roots": [str(tmp_path)],
            "providers": [node],
            "chain": ["streamer"],
        }
    }


def test_a_batch_provider_streams_each_chunk_while_it_is_still_running(tmp_path: Path):
    cfg = streaming_cfg(tmp_path, STREAM_SCRIPT)
    seen: list[tuple[float, str]] = []

    def on_delta(text: str) -> None:
        seen.append((time.monotonic(), text))

    result = offload.run(
        cfg,
        "streamer",
        "hello",
        cwd=str(tmp_path),
        log_dir=tmp_path / "logs",
        on_delta=on_delta,
    )

    assert result["ok"] is True, result["reason"]
    assert result["streaming"] is True
    assert result["streamed"] is True
    # The provider pauses between parts, so a buffered runner that only reports at
    # the end would deliver every chunk within a few milliseconds of the others.
    assert len(seen) >= 3
    assert seen[-1][0] - seen[0][0] >= 0.3
    assert "ALPHA" in "".join(text for _, text in seen)
    # The view saw the same bytes the report carries; nothing is duplicated.
    assert "".join(text for _, text in seen).strip() == result["stdout"].strip()


def test_without_a_delta_hook_the_report_is_the_buffered_one(tmp_path: Path):
    cfg = streaming_cfg(tmp_path, "print('ONLY-LINE', flush=True)")
    streamed: list[str] = []
    with_hook = offload.run(
        cfg,
        "streamer",
        "hello",
        cwd=str(tmp_path),
        log_dir=tmp_path / "logs",
        on_delta=streamed.append,
    )
    buffered = offload.run(
        cfg,
        "streamer",
        "hello",
        cwd=str(tmp_path),
        log_dir=tmp_path / "logs",
    )

    assert buffered["ok"] is True
    assert buffered["streaming"] is False
    assert buffered["streamed"] is False
    assert buffered["stdout"] == with_hook["stdout"]
    assert "".join(streamed).strip() == buffered["stdout"].strip()


def test_a_tty_provider_degrades_to_buffered_and_never_claims_to_stream(tmp_path: Path):
    # A tty client is told a per-run marker in the submitted line; print that one.
    script = (
        "import sys, time\n"
        "print('TTY-READY', flush=True)\n"
        "line = sys.stdin.readline()\n"
        "marker = line.split('print exactly ')[1].split(' on its own line')[0]\n"
        "print(marker, flush=True)\n"
        # Stay alive briefly so the pty reader sees the marker line instead of EOF.
        "time.sleep(0.5)\n"
    )
    cfg = streaming_cfg(
        tmp_path,
        script,
        mode="tty",
        command=[PY, "-c", script],
        done_marker="TTY-DONE",
        startup_s=0.05,
        idle_s=2.0,
    )
    deltas: list[str] = []
    result = offload.run(
        cfg,
        "streamer",
        "hello",
        cwd=str(tmp_path),
        log_dir=tmp_path / "logs",
        on_delta=deltas.append,
    )

    assert result["ok"] is True, result["reason"]
    assert result["done_marker_found"] is True
    assert result["streamed"] is False
    assert result["streaming"] is False
    assert deltas == []
    assert "TTY-DONE" in result["stdout"]


def test_venv_bin_token_names_the_running_interpreters_directory():
    import sys

    cfg = {
        "offload": {
            "providers": [
                {
                    "name": "tokened",
                    "mode": "batch",
                    "command": ["tool", "-p", "{prompt}", "--allow=shell({venv_bin}/pytest:*)"],
                }
            ]
        }
    }
    argv = offload.plan(cfg, "tokened", "run {venv_bin} please")
    assert argv[-1] == f"--allow=shell({Path(sys.executable).parent}/pytest:*)"
    assert argv[2] == "run {venv_bin} please", "a prompt must not be re-read as a token"


def test_shipped_copilot_may_run_the_projects_own_python_pytest_and_ruff():
    import sys

    argv = offload.plan(config_mod.load(), "copilot", "fix it")
    allow = next(part for part in argv if part.startswith("--allow-tool="))
    bin_dir = str(Path(sys.executable).parent)
    for tool in ("python", "pytest", "ruff"):
        assert f"shell({bin_dir}/{tool}:*)" in allow
    assert "{venv_bin}" not in " ".join(argv)


def test_shipped_antigravity_may_run_the_projects_python_pytest_and_ruff_only():
    import json
    import sys

    argv = offload.plan(config_mod.load(), "antigravity", "review it")
    settings = json.loads(argv[argv.index("--settings") + 1])
    bin_dir = Path(sys.executable).parent
    assert settings["permissions"]["allow"] == [
        f"command({bin_dir}/python)",
        f"command({bin_dir}/pytest)",
        f"command({bin_dir}/ruff)",
    ]
    assert "--dangerously-skip-permissions" not in argv


def test_helper_states_say_ready_resting_sign_in_blocked_and_missing(tmp_path: Path, monkeypatch):
    cfg = make_cfg(tmp_path)
    cfg["offload"]["providers"] += [
        {"name": "tired", "mode": "batch", "command": [PY, "-c", "pass", "{prompt}"]},
        {"name": "locked", "mode": "batch", "command": [PY, "-c", "pass", "{prompt}"]},
        {"name": "gone", "mode": "batch", "command": ["no-such-helper-binary-xyz", "{prompt}"]},
        {"name": "banned", "mode": "batch", "command": [PY, "{prompt}"], "blocked_reason": "terms forbid it"},
    ]
    monkeypatch.setattr(
        offload,
        "provider_health",
        lambda cfg, **kw: {
            "tired": {"cooldown_s": 3600, "out_of_quota": True},
            "locked": {"needs_login": True},
        },
    )
    probed: list[str] = []
    monkeypatch.setattr(offload, "_probe", lambda provider: probed.append(provider.name))

    states = {row["name"]: row for row in offload.helper_states(cfg)}

    assert states["fake"]["state"] == "ready"
    assert states["tui"]["state"] == "not_scriptable"
    assert states["tired"]["state"] == "resting"
    assert states["tired"]["reason"].startswith("out of quota, resting until")
    assert states["locked"]["state"] == "needs_sign_in"
    assert states["gone"]["state"] == "not_installed"
    assert states["banned"]["state"] == "blocked"
    assert probed == []  # the App asks often; no helper is started to read its version
