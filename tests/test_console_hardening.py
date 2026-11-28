"""Console, session and CLI review fixes (C4, C5, C9-C14 and the suggestions)."""
from __future__ import annotations

import subprocess
import threading
import time
from types import SimpleNamespace
from typing import Any

from faraday_ops import compact, offload, repl, session

import pytest

# These tests exercise the default data directory, so the suite-wide per-test one is not applied.
pytestmark = pytest.mark.uses_default_data_dir

# --------------------------------------------------------------------------
# C4: compaction never ships the transcript to cloud or a writer by default
# --------------------------------------------------------------------------
SUMMARY_CFG: dict[str, Any] = {
    "offload": {
        "providers": [
            {
                "name": "cloudy",
                "mode": "batch",
                "command": ["true", "{prompt}"],
                "family": "openrouter",
                "read_only": True,
            },
            {
                "name": "writer",
                "mode": "batch",
                "command": ["true", "{prompt}"],
                "family": "editor",
                "read_only": False,
            },
            {
                "name": "ollama-local",
                "mode": "batch",
                "command": ["true", "{prompt}"],
                "family": "local",
                "read_only": True,
            },
        ],
        "chain": ["cloudy", "writer", "ollama-local"],
    },
}


def _chosen(cfg: dict[str, Any], monkeypatch) -> list[str]:
    called: list[str] = []

    def fake_run(cfg_arg, name, prompt, **kwargs):
        called.append(name)
        return {"ok": True, "stdout": "summary"}

    monkeypatch.setattr(offload, "run", fake_run)
    compact.summarise_with(cfg)([{"role": "user", "content": "secret middle"}])
    return called


def test_compaction_summarises_on_a_local_provider_by_default(monkeypatch) -> None:
    assert _chosen(SUMMARY_CFG, monkeypatch) == ["ollama-local"]


def test_compaction_never_picks_a_writer_even_when_cloud_is_allowed(monkeypatch) -> None:
    cfg = {**SUMMARY_CFG, "compaction": {"allow_cloud": True}}
    assert _chosen(cfg, monkeypatch) == ["cloudy"]
    only_writer = {
        "offload": {
            "providers": [SUMMARY_CFG["offload"]["providers"][1]],
            "chain": ["writer"],
        },
        "compaction": {"allow_cloud": True},
    }
    assert _chosen(only_writer, monkeypatch) == []


def test_compaction_without_a_local_provider_sends_nothing(monkeypatch) -> None:
    cfg = {
        "offload": {
            "providers": SUMMARY_CFG["offload"]["providers"][:2],
            "chain": ["cloudy", "writer"],
        }
    }
    assert _chosen(cfg, monkeypatch) == []


# --------------------------------------------------------------------------
# C5: cancel reaches the provider process
# --------------------------------------------------------------------------
def test_a_cancel_reaches_the_provider_and_the_turn_returns(tmp_path, monkeypatch) -> None:
    seen: dict[str, Any] = {}

    def blocking_run(cfg, name, prompt, **kwargs):
        cancel = kwargs.get("cancel")
        seen["cancel"] = cancel
        if cancel is None:
            time.sleep(3.0)
            return {"ok": True, "stdout": "finished anyway"}
        cancel.wait(10.0)
        return {"ok": False, "cancelled": True, "reason": "cancelled", "stdout": ""}

    monkeypatch.setattr(offload, "run", blocking_run)
    monkeypatch.setattr(session, "checkpoint", lambda *a, **k: {"ok": True, "id": "x"})
    monkeypatch.setattr(session, "journal", lambda cfg, record: tmp_path / "j")
    state = repl.ReplState(cfg={"offload": {"providers": [], "chain": []}}, cwd=str(tmp_path))
    state.session.provider = "alpha"
    threading.Timer(0.2, state.cancel.set).start()

    started = time.monotonic()
    outcome = repl.turn(state, "write the thing", summarise=lambda messages: "")
    elapsed = time.monotonic() - started

    assert seen["cancel"] is state.cancel
    assert elapsed < 2.0
    assert outcome["ok"] is False
    assert "cancelled" in outcome["reason"]


# --------------------------------------------------------------------------
# C12: journals rotate, are private, and are read as a bounded tail
# --------------------------------------------------------------------------
def test_a_journal_rotates_past_its_cap_and_is_private(tmp_path, monkeypatch) -> None:
    import json
    import stat

    from faraday_ops import journal

    monkeypatch.setattr(journal, "JOURNAL_MAX_BYTES", 2_000)
    target = tmp_path / "autonomy.jsonl"
    for index in range(60):
        journal.write(target, {"kind": "tick", "n": index, "pad": "x" * 40})
    rotated = tmp_path / "autonomy.jsonl.1"
    assert rotated.is_file()
    assert target.stat().st_size <= 2_000
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert stat.S_IMODE(rotated.stat().st_mode) == 0o600
    last = json.loads(target.read_text(encoding="utf-8").splitlines()[-1])
    assert last["n"] == 59


def test_an_existing_loose_journal_is_tightened(tmp_path) -> None:
    import os
    import stat

    from faraday_ops import journal

    target = tmp_path / "autonomy.jsonl"
    target.write_text("", encoding="utf-8")
    os.chmod(target, 0o664)
    journal.write(target, {"kind": "tick"})
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_the_conductor_and_compaction_logs_rotate(tmp_path, monkeypatch) -> None:
    from faraday_ops import conductor, journal, paths

    monkeypatch.setattr(journal, "JOURNAL_MAX_BYTES", 500)
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    for index in range(20):
        conductor._journal({}, {"event": "turn_end", "n": index, "pad": "y" * 40})
    assert (tmp_path / "data" / "logs" / "conductor.jsonl.1").is_file()

    monkeypatch.setattr(compact.knowledge_mod, "Knowledge", None)  # no db in a test
    for _ in range(20):
        compact.lineage({}, {"tokens_before": 1, "tokens_after": 1, "summary": "s" * 60})
    assert (paths.subdir("logs") / (compact.LINEAGE_LOG + ".1")).is_file()


def test_gaps_reads_only_a_bounded_tail(tmp_path, monkeypatch) -> None:
    import json

    from faraday_ops import gaps, journal

    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(journal, "TAIL_BYTES", 4_000)
    with (tmp_path / "autonomy.jsonl").open("w", encoding="utf-8") as handle:
        for index in range(2_000):
            handle.write(json.dumps({"kind": "tick", "ok": True, "n": index}) + "\n")
    lines = journal.tail_lines(tmp_path / "autonomy.jsonl")
    assert 0 < len(lines) < 200
    assert json.loads(lines[-1])["n"] == 1999
    json.loads(lines[0])  # never a torn first line
    summary = gaps.autonomy_summary({})
    assert summary["measured"] is True
    assert summary["lines"] == len(lines)


# --------------------------------------------------------------------------
# C13: private atomic writes with unique temp names; bounded memory reads
# --------------------------------------------------------------------------
def test_a_memory_file_is_written_0600_through_a_unique_temp(tmp_path) -> None:
    import stat
    from pathlib import Path

    from faraday_ops import memoryfiles

    target = Path(memoryfiles.path_for("USER.md", home=tmp_path))
    target.parent.mkdir(parents=True, exist_ok=True)
    (target.parent / "USER.md.tmp").mkdir()  # the old fixed temp name is taken
    assert memoryfiles.write("USER.md", "prefers metric", home=tmp_path)["ok"] is True
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert memoryfiles.read("USER.md", home=tmp_path) == "prefers metric\n"
    assert sorted(p.name for p in target.parent.iterdir()) == ["USER.md", "USER.md.tmp"]


def test_a_saved_session_uses_a_unique_temp_and_is_0600(tmp_path) -> None:
    import stat

    record = {"id": "fs-0123456789ab", "transcript": []}
    (tmp_path / "fs-0123456789ab.json.tmp").mkdir()
    saved = session.save_session(record, directory=tmp_path)
    target = tmp_path / "fs-0123456789ab.json"
    assert saved["ok"] is True
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert session.load_session("fs-0123456789ab", directory=tmp_path)["id"] == record["id"]
    leftovers = [p.name for p in tmp_path.iterdir() if p.name not in (target.name, "fs-0123456789ab.json.tmp")]
    assert leftovers == []


def test_a_hand_edited_oversized_memory_is_capped_when_read(tmp_path) -> None:
    from pathlib import Path

    from faraday_ops import memoryfiles

    target = Path(memoryfiles.path_for("MEMORY.md", home=tmp_path))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("fact. " * 10_000, encoding="utf-8")
    text = memoryfiles.read("MEMORY.md", home=tmp_path)
    assert compact.estimate_tokens(text) <= memoryfiles.TOKEN_LIMIT
    assert "truncated" in text
    status = memoryfiles.status(home=tmp_path)["files"]["MEMORY.md"]
    assert status["tokens"] > memoryfiles.TOKEN_LIMIT  # status reports the real size
    refused = memoryfiles.append("MEMORY.md", "one more", home=tmp_path)
    assert refused["ok"] is False  # never silently rewritten from the capped read


# --------------------------------------------------------------------------
# C14: /diff reads a bounded amount of git output
# --------------------------------------------------------------------------
def _diff_repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    for args in (
        ["init", "-q"],
        ["config", "user.email", "t@e"],
        ["config", "user.name", "T"],
    ):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
    (root / "big.txt").write_text("head\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(root), "commit", "-qm", "s"], check=True, capture_output=True)
    return root


def test_diff_reads_no_more_than_its_byte_cap(tmp_path, monkeypatch) -> None:
    from faraday_ops import diffview

    root = _diff_repo(tmp_path)
    (root / "big.txt").write_text("line of text\n" * 400_000, encoding="utf-8")  # ~5 MB
    text, cut = diffview._git_capped(root, ["diff", "--no-color"], max_bytes=10_000)
    assert cut is True
    assert len(text.encode("utf-8")) <= 10_000

    monkeypatch.setattr(diffview, "READ_CAP_BYTES", 50_000)
    result = diffview.review(root)
    assert result["ok"] is True
    assert result["truncated"] is True
    assert result["files"] == 1
    assert len(result["output"]) < 25_000


def test_a_hung_rev_parse_is_a_clear_timeout(tmp_path, monkeypatch) -> None:
    from faraday_ops import diffview

    def hang(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="git", timeout=diffview.TIMEOUT_S)

    monkeypatch.setattr(diffview.subprocess, "run", hang)
    result = diffview.review(tmp_path)
    assert result["ok"] is False
    assert "exceeded" in result["output"]


# --------------------------------------------------------------------------
# C10: a slow workbench never blocks the console's event loop
# --------------------------------------------------------------------------
class _SlowClient:
    delay = 0.8

    def __init__(self) -> None:
        self.calls: list[str] = []

    def get(self, path):
        self.calls.append(path)
        time.sleep(self.delay)
        if path.endswith("/preferences"):
            return {"ok": True, "preferences": {"wallpaper": "off"}}
        if path.endswith("/bootstrap"):
            return {"ok": True, "recent_runs": [{"id": "r1", "status": "done"}]}
        return {"ok": True, "rows": [{"id": "ws-1", "label": "tmp", "status": "clean"}]}

    def post(self, path, body):
        self.calls.append(path)
        time.sleep(self.delay)
        return {"ok": True}


async def _until(pilot, predicate, tries: int = 300) -> None:
    for _ in range(tries):
        if predicate():
            return
        await pilot.pause(0.02)
    raise AssertionError("condition never became true")


def test_view_inspector_and_preference_calls_run_off_the_event_loop() -> None:
    import asyncio

    from faraday_ops.tui import app as console_app
    from faraday_ops.tui.app import InspectorOverlay

    client = _SlowClient()
    app = console_app.FaradayConsole(
        repl.ReplState(cfg={"models": {"roster": {}}, "offload": {"providers": []}, "daemon": {}}),
        client=client,
        workbench_chat=False,
    )

    async def exercise():
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            started = time.monotonic()
            app._set_view("work")
            assert time.monotonic() - started < 0.3, "the view fetch ran on the loop"
            await _until(pilot, lambda: "/v1/workbench/workspaces" in client.calls)

            started = time.monotonic()
            app._apply_wallpaper("nebula")
            assert time.monotonic() - started < 0.3, "the preference save ran on the loop"

            started = time.monotonic()
            app.action_toggle_inspector()
            assert time.monotonic() - started < 0.3, "the inspector fetch ran on the loop"
            await _until(pilot, lambda: isinstance(app.screen, InspectorOverlay))

    asyncio.run(exercise())


def test_mention_completion_is_capped_in_a_huge_directory(tmp_path, monkeypatch) -> None:
    from faraday_ops.tui import completion

    monkeypatch.setattr(completion, "MENTION_LIMIT", 20)
    for index in range(300):
        (tmp_path / f"file{index:04d}.txt").write_text("", encoding="utf-8")
    (tmp_path / "file_dir").mkdir()
    entries = completion._mention_entries(tmp_path, "file")
    assert len(entries) <= 20
    assert completion.complete_value("see @fil", tmp_path).startswith("see @file")


# --------------------------------------------------------------------------
# Suggestions: an apostrophe in a free-text command; data_dir when installed
# --------------------------------------------------------------------------
def test_an_apostrophe_in_a_memory_line_is_text_not_a_quote_error() -> None:
    from faraday_ops import memoryfiles

    state = repl.ReplState(cfg={"models": {"roster": {}}, "offload": {"providers": []}})
    result = repl.handle(state, "/memory set MEMORY.md don't run the GPU at night")
    assert "No closing quotation" not in result["output"]
    assert memoryfiles.read("MEMORY.md") == "don't run the GPU at night\n"


def test_data_dir_falls_back_to_the_harness_home_when_installed(tmp_path, monkeypatch) -> None:
    from pathlib import Path

    from faraday_ops import config

    site = tmp_path / "site-packages"
    site.mkdir()
    monkeypatch.setattr(config, "REPO_ROOT", site)  # no pyproject.toml beside it
    assert config.data_dir({}) == Path(tmp_path / "faraday-home" / "data")


# --------------------------------------------------------------------------
# C9: hydrated secrets stay out of helper children
# --------------------------------------------------------------------------
PROBE_CFG: dict[str, Any] = {
    "offload": {
        "providers": [
            {"name": "alpha", "mode": "batch", "command": ["true", "{prompt}"], "family": "one"}
        ],
        "chain": ["alpha"],
    }
}


def test_the_router_probe_gets_the_provider_allowlist_not_every_secret(monkeypatch) -> None:
    from faraday_ops import router

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-not-for-alpha")
    monkeypatch.setenv("FARADAY_TELEGRAM_TOKEN", "tg-secret")
    seen: dict[str, Any] = {}

    def fake_run(argv, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, stdout="v1\n", stderr="")

    monkeypatch.setattr(router.subprocess, "run", fake_run)
    report = router.probe(PROBE_CFG, "alpha")
    assert report["ok"] is True
    env = seen["env"]
    assert "OPENROUTER_API_KEY" not in env
    assert "FARADAY_TELEGRAM_TOKEN" not in env
    assert env.get("PATH")


def test_the_eye_child_gets_a_scrubbed_environment(monkeypatch) -> None:
    from faraday_ops import childenv
    from faraday_ops.eye import launch
    from faraday_ops.eye import run as eye_run
    from faraday_ops.eye.cells import CellsBackend

    monkeypatch.setattr(eye_run, "factory_for", lambda name: CellsBackend)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-secret")
    monkeypatch.setenv("FARADAY_TELEGRAM_TOKEN", "tg-secret")
    monkeypatch.setenv("SOME_HYDRATED", "from-the-file")
    monkeypatch.setattr(childenv, "HYDRATED", {"SOME_HYDRATED"})
    seen: dict[str, Any] = {}

    class Probes:
        def x11_terminal_window(self):
            return 0x42

        def kitty_graphics(self):
            return False

        def __getattr__(self, name):
            return lambda *a, **k: None

    def popen(command, **kwargs):
        seen.update(kwargs)
        return SimpleNamespace(terminate=lambda: None, wait=lambda timeout=None: 0)

    handle = launch.start(
        {"eye": {"enabled": True, "backend": "auto"}},
        env={"DISPLAY": ":0"},
        platform="linux",
        probes=Probes(),
        popen=popen,
    )
    handle.proc = None
    env = seen["env"]
    assert env["DISPLAY"] == ":0"
    assert "FARADAY_HOME" in env
    for secret in ("OPENROUTER_API_KEY", "FARADAY_TELEGRAM_TOKEN", "SOME_HYDRATED"):
        assert secret not in env


def test_a_hook_does_not_inherit_provider_keys(tmp_path, monkeypatch) -> None:
    from faraday_ops import hooks

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-secret")
    out = tmp_path / "env.txt"
    cfg = {"hooks": {"post_turn": [{"command": ["/bin/sh", "-c", f"env > {out}"]}]}}
    hooks.run(cfg, "post_turn", {}, cwd=tmp_path)
    text = out.read_text(encoding="utf-8")
    assert "OPENROUTER_API_KEY" not in text
    assert "FARADAY_HOOK_EVENT=post_turn" in text
    assert "PATH=" in text


def test_hydration_records_the_names_it_added(tmp_path) -> None:
    from faraday_ops import childenv, entry

    secrets = tmp_path / "secrets.env"
    secrets.write_text("NEW_ONE=x\n", encoding="utf-8")
    environ: dict[str, str] = {}
    try:
        assert entry.hydrate(secrets, environ=environ) == ["NEW_ONE"]
        assert "NEW_ONE" in childenv.HYDRATED
    finally:
        childenv.HYDRATED.discard("NEW_ONE")
