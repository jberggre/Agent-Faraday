"""A helper whose account has run dry says so, rests, and lets its siblings rest with it."""
from __future__ import annotations

import subprocess
import sys
from datetime import UTC, datetime, timedelta

import pytest

from faraday_ops import authwatch, helper_state, offload, router, state_view
from tests.test_offload_login import _run

PY = sys.executable
NOW = datetime(2026, 12, 1, 20, 0, tzinfo=UTC)
AGY = (
    "error: Your AI credits balance is too low to continue.\n"
    'AGY_ERROR: {"short_error":"RESOURCE_EXHAUSTED (code 429): Resource has been exhausted (e.g. check quota).",'
    '"status":"RESOURCE_EXHAUSTED","error_code":429,"retryable":false,"error_id":"27a7b7ec"}'
)
COPILOT = "You have exceeded your monthly quota (Request ID: 77b6393d-7349-4be1)"


def _cfg(tmp_path, names=("a", "a-two", "b")):
    return {
        "offload": {
            "enabled": True,
            "cwd_roots": [str(tmp_path)],
            "chain": list(names),
            "pools": {"acct": {"providers": ["a", "a-two"]}},
            "providers": [
                {
                    "name": name,
                    "mode": "batch",
                    "command": [PY, "-c", "print(1)", "{prompt}"],
                    "family": name,
                    "capabilities": ["code"],
                    "read_only": True,
                }
                for name in names
            ],
        }
    }


def _fail(name, stderr="", stdout="", **more):
    return {"provider": name, "ok": False, "reason": f"{name} exited 1", "exit_code": 1,
            "stderr": stderr, "stdout": stdout, **more}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    return tmp_path


@pytest.mark.parametrize(
    ("said", "words"),
    [(AGY, "Your AI credits balance is too low to continue."), (COPILOT, "You have exceeded your monthly quota")],
)
def test_the_reason_says_out_of_quota_in_its_own_words(tmp_path, monkeypatch, said, words):
    script = f"import sys; print({said!r}, file=sys.stderr); sys.exit(3)"
    result, _ = _run(tmp_path, monkeypatch, script)
    assert result["reason"] == f"fake is out of quota: {words}"
    assert result["exit_code"] == 3
    assert result["out_of_quota"] is True


def test_a_failure_that_only_talks_about_quotas_is_not_one(tmp_path, monkeypatch):
    script = (
        "import sys; print('I wrote the monthly quota page; a credits balance is too low test fails');"
        "print('AssertionError: 1', file=sys.stderr); sys.exit(1)"
    )
    result, _ = _run(tmp_path, monkeypatch, script)
    assert result["reason"] == "fake exited 1"


def test_a_helper_that_is_dry_rests_for_hours_and_so_does_its_account(home):
    cfg = _cfg(home)
    offload.record_outcome(cfg, _fail("a", AGY), now=NOW)
    health = offload.provider_health(cfg, now=NOW)
    assert health["a"]["cooldown_s"] == 43200
    assert health["a-two"]["cooldown_s"] == 43200
    assert "b" not in health
    assert health["a-two"]["failures"] == 0
    assert router.plan(cfg, now=NOW)["order"] == ["b"]


def test_a_quick_rate_limit_rests_only_the_one_that_said_it_and_only_briefly(home):
    cfg = _cfg(home)
    offload.record_outcome(cfg, _fail("a", "429 rate limit, retry in 30s"), now=NOW)
    health = offload.provider_health(cfg, now=NOW)
    assert health["a"]["cooldown_s"] == 30
    assert "a-two" not in health


def test_words_in_a_reply_never_rest_a_helper_for_half_a_day(home):
    cfg = _cfg(home)
    offload.record_outcome(
        cfg, _fail("a", "AssertionError: 1", "We discussed the monthly quota.\nThen the test failed."), now=NOW
    )
    assert offload.provider_health(cfg, now=NOW)["a"]["cooldown_s"] <= 300


def test_one_sibling_that_answers_ends_the_shared_rest(home):
    cfg = _cfg(home)
    offload.record_outcome(cfg, _fail("a", AGY), now=NOW)
    offload.record_outcome(cfg, {"provider": "a-two", "ok": True, "reason": "completed"}, now=NOW)
    health = offload.provider_health(cfg, now=NOW)
    assert health["a-two"]["cooldown_s"] == 0
    assert health["a"]["cooldown_s"] == 0


def test_a_shared_rest_never_shortens_a_longer_one(home):
    cfg = _cfg(home)
    offload.record_outcome(cfg, _fail("a-two", AGY), now=NOW + timedelta(hours=1))
    offload.record_outcome(cfg, _fail("a", AGY), now=NOW)
    assert offload.provider_health(cfg, now=NOW)["a-two"]["cooldown_s"] == 13 * 3600


def test_every_place_that_lists_helpers_says_when_it_is_back(home, monkeypatch):
    cfg = _cfg(home)
    offload.record_outcome(cfg, _fail("a", AGY))
    monkeypatch.setattr(offload.shutil, "which", lambda name: "/usr/bin/true")
    monkeypatch.setattr(offload, "_probe", lambda provider: "1")
    rows = {row["name"]: row for row in offload.doctor(cfg)["providers"]}
    for name in ("a", "a-two"):
        assert rows[name]["reason"].startswith("out of quota, resting until ")
    assert rows["b"]["reason"] == "ready"
    skipped = {row["name"]: row["reason"] for row in router.plan(cfg)["skipped"]}
    assert skipped["a"].startswith("out of quota, resting until ")
    states = {row.name: row for row in state_view._providers(cfg)}
    assert states["a"].reason.startswith("out of quota, resting until ")
    watched = {row["name"]: row for row in authwatch.probe_all(cfg)}
    assert watched["a"]["reason"].startswith("out of quota, resting until ")


def _repo(path):
    path.mkdir()
    for args in (["init", "-q"], ["config", "user.name", "t"], ["config", "user.email", "t@localhost"]):
        subprocess.run(["git", *args], cwd=path, check=True)
    (path / "old.txt").write_text("one\n")
    (path / "mine.txt").write_text("one\n")
    subprocess.run(["git", "add", "."], cwd=path, check=True)
    subprocess.run(["git", "commit", "-qm", "start"], cwd=path, check=True)
    (path / "mine.txt").write_text("changed by the owner before\n")
    return path


def _writer(tmp_path, script, read_only=False):
    cfg = _cfg(tmp_path, ("a",))
    row = cfg["offload"]["providers"][0]
    row["command"] = [PY, "-c", script, "{prompt}"]
    row["read_only"] = read_only
    return cfg


HALF = "import sys; open('old.txt','a').write('two'); open('new.txt','w').write('x');"


def test_a_helper_that_dies_part_way_says_which_files_it_changed(home):
    repo = _repo(home / "repo")
    cfg = _writer(home, HALF + f"print({AGY!r}, file=sys.stderr); sys.exit(3)")
    result = offload.run(cfg, "a", "do it", cwd=str(repo), log_dir=home / "logs")
    assert result["left_changed"] == ["new.txt", "old.txt"]
    assert result["reason"].endswith("It stopped part way and left changes in: new.txt, old.txt")


def test_a_helper_that_commits_before_dying_is_reported_too(home):
    repo = _repo(home / "repo")
    cfg = _writer(
        home,
        "import subprocess,sys; open('old.txt','a').write('two');"
        "subprocess.run(['git','add','old.txt']); subprocess.run(['git','commit','-qm','half']); sys.exit(1)",
    )
    result = offload.run(cfg, "a", "do it", cwd=str(repo), log_dir=home / "logs")
    assert result["left_changed"] == ["old.txt"]


def test_a_file_the_owner_had_changed_is_named_only_if_touched_again(home):
    repo = _repo(home / "repo")
    cfg = _writer(home, "import sys; open('mine.txt','a').write('and more'); sys.exit(1)")
    assert offload.run(cfg, "a", "do it", cwd=str(repo), log_dir=home / "logs")["left_changed"] == ["mine.txt"]
    cfg = _writer(home, "import sys; sys.exit(1)")
    result = offload.run(cfg, "a", "do it", cwd=str(repo), log_dir=home / "logs")
    assert result["left_changed"] == []
    assert result["reason"] == "a exited 1"


def test_a_helper_that_finishes_or_only_reads_is_not_checked(home):
    repo = _repo(home / "repo")
    done = offload.run(_writer(home, HALF + "print('done')"), "a", "do it", cwd=str(repo), log_dir=home / "logs")
    assert done["ok"] and "left_changed" not in done
    read = offload.run(
        _writer(home, "import sys; sys.exit(1)", read_only=True), "a", "do it", cwd=str(repo), log_dir=home / "logs"
    )
    assert "left_changed" not in read


def test_a_folder_without_git_fails_as_before(home):
    plain = home / "plain"
    plain.mkdir()
    result = offload.run(
        _writer(home, "import sys; sys.exit(1)"), "a", "do it", cwd=str(plain), log_dir=home / "logs"
    )
    assert result["reason"] == "a exited 1"


OPENCODE = (
    "timestamp=2026-12-01T20:51:10.058Z level=ERROR run=0f message=\"stream error\" providerID=opencode small=false "
    "agent=build error.error=\"AI_APICallError: Free usage limit reached. Free models work in OpenCode\""
)


def _hanging(tmp_path, line, **more):
    cfg = _cfg(tmp_path, ("a",))
    row = cfg["offload"]["providers"][0]
    script = f"import sys,time; print({line!r}, file=sys.stderr, flush=True); time.sleep(30)"
    row.update({"command": [PY, "-c", script, "{prompt}"], "give_up_on": offload.providers(
        __import__("faraday_ops.config", fromlist=["load"]).load())["opencode"].give_up_on, **more})
    return cfg


@pytest.mark.parametrize("watching", [False, True])
def test_a_helper_that_says_it_is_dry_and_then_hangs_is_stopped_at_once(home, watching):
    import time

    started = time.monotonic()
    extra = {"on_delta": lambda _t: None} if watching else {}
    result = offload.run(_hanging(home, OPENCODE), "a", "do it", cwd=str(home), log_dir=home / "logs", **extra)
    assert time.monotonic() - started < 10
    assert result["reason"] == (
        "a is out of quota: AI_APICallError: Free usage limit reached. Free models work in OpenCode"
    )
    assert result["timed_out"] is False and result["ok"] is False
    assert 0 < offload.provider_health(_hanging(home, ""), log_dir=home / "logs")["a"]["cooldown_s"] <= 3600


def test_text_that_only_shows_such_a_line_does_not_stop_a_helper(home):
    line = "| 12 " + OPENCODE
    cfg = _hanging(home, line)
    command = cfg["offload"]["providers"][0]["command"]
    command[2] = command[2].replace("time.sleep(30)", "print('done')")
    assert offload.run(cfg, "a", "do it", cwd=str(home), log_dir=home / "logs")["ok"] is True


def test_the_shipped_opencode_shows_its_errors_so_they_can_be_seen():
    from faraday_ops import config

    argv = offload.plan(config.load(), "opencode", "x", brief="/tmp/b.md")
    assert argv[:5] == ["opencode", "run", "--print-logs", "--log-level", "ERROR"]


def test_stopping_the_command_stops_the_helper_too(home, tmp_path):
    import os
    import signal
    import time

    mark = tmp_path / "pid"
    script = f"import os,time; open({str(mark)!r},'w').write(str(os.getpid())); time.sleep(60)"
    import json

    config_file = tmp_path / "c.yaml"
    config_file.write_text(json.dumps(_writer(tmp_path, script)))
    env = {**os.environ, "FARADAY_DATA_DIR": str(tmp_path / "data"), "FARADAY_HOME": str(tmp_path / "home")}
    process = subprocess.Popen(
        [PY, "-m", "faraday_ops.cli", "--config", str(config_file), "offload", "--provider", "a",
         "--prompt", "x", "--cwd", str(tmp_path)],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline and not (mark.exists() and mark.read_text()):
        time.sleep(0.05)
    pid = int(mark.read_text())
    process.send_signal(signal.SIGTERM)
    process.communicate(timeout=20)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    os.kill(pid, signal.SIGKILL)
    raise AssertionError("the helper kept running")


GEMINI_MINUTE = (
    "An unexpected critical error occurred: You exceeded your current quota, please check your plan and billing details.\n"
    "* Quota exceeded for metric: generativelanguage.googleapis.com/generate_content_free_tier_requests, limit: 5, "
    "model: gemini-3-flash, description: Generate content requests per minute limit exceeded on Free Tier.\n"
    "Please retry in 38.952570686s.\nSuggested retry after 38s. (Status: 429)"
)


def test_a_per_minute_limit_is_a_short_wait_not_an_empty_account(home):
    cfg = _cfg(home)
    assert helper_state.out_of_quota_line(_fail("a", GEMINI_MINUTE)) is None
    offload.record_outcome(cfg, _fail("a", GEMINI_MINUTE), now=NOW)
    health = offload.provider_health(cfg, now=NOW)
    assert health["a"]["cooldown_s"] == 38 and not health["a"]["out_of_quota"]
    assert "a-two" not in health


@pytest.mark.parametrize("hint", ["Please retry in 3600s.", "retryDelayMs: 7200000", ""])
def test_a_long_or_missing_wait_on_an_empty_account_still_rests(home, hint):
    said = "error: You exceeded your current quota, please check your plan and billing details.\n" + hint
    assert helper_state.out_of_quota_line(_fail("a", said)) is not None
