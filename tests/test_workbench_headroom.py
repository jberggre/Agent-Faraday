"""The prompt must leave the model room to think and write; a truncated reply recovers."""

from __future__ import annotations

from pathlib import Path

from faraday_ops import compact as compact_mod
from faraday_ops.workbench import runtime as runtime_mod
from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from test_workbench_runtime import make_runtime, wait_for


def _window_announced(tmp_path: Path, cfg: dict | None = None) -> tuple[int, int]:
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path, [ModelReply(text="ok")], cfg=cfg or {}
    )
    request = RunRequest("hello", str(workspace))
    started = runtime.start(request)
    payload = wait_for(runtime, started["run_id"], {"succeeded"})
    context = next(e for e in payload["events"] if e["kind"] == "run.context")
    return int(context["data"]["window_tokens"]), compact_mod.budget_for(runtime.cfg, request.agent)


def test_by_default_the_prompt_fills_at_most_sixty_percent_of_the_window(tmp_path: Path) -> None:
    window, budget = _window_announced(tmp_path)
    assert window == int(budget * 0.6)


def test_the_fraction_is_configurable_and_clamped(tmp_path: Path) -> None:
    window, budget = _window_announced(
        tmp_path / "a", {"workbench": {"runtime": {"window_fraction": 0.5}}}
    )
    assert window == int(budget * 0.5)
    window, budget = _window_announced(
        tmp_path / "b", {"workbench": {"runtime": {"window_fraction": 5}}}
    )
    assert window == int(budget * 0.9), "a nonsense fraction is clamped, not trusted"


def test_a_truncated_empty_reply_shrinks_the_window_and_asks_for_smaller_pieces(
    tmp_path: Path, monkeypatch
) -> None:
    seen: list[int] = []
    real_fit = runtime_mod.context_mod.fit

    def spy(messages, window, **kwargs):
        seen.append(window)
        return real_fit(messages, window, **kwargs)

    monkeypatch.setattr(runtime_mod.context_mod, "fit", spy)
    runtime, fake, workspace, _store, _bus = make_runtime(
        tmp_path, [ModelReply(truncated=True), ModelReply(text="recovered")]
    )
    started = runtime.start(RunRequest("big write", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded"})
    assert seen[1] < seen[0], seen
    nudge = [m for m in fake.calls[1]["messages"] if m["role"] == "user"][-1]["content"]
    assert "ran out of room" in nudge and "120 lines" in nudge


def test_a_reply_that_is_not_truncated_does_not_shrink_the_window(
    tmp_path: Path, monkeypatch
) -> None:
    seen: list[int] = []
    real_fit = runtime_mod.context_mod.fit
    monkeypatch.setattr(
        runtime_mod.context_mod, "fit", lambda m, w, **k: (seen.append(w), real_fit(m, w, **k))[1]
    )
    runtime, _fake, workspace, _store, _bus = make_runtime(
        tmp_path, [ModelReply(), ModelReply(text="ok")]
    )
    started = runtime.start(RunRequest("x", str(workspace)))
    wait_for(runtime, started["run_id"], {"succeeded"})
    assert seen[0] == seen[1]
