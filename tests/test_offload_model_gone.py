"""A provider whose model was withdrawn says so, instead of only "exited 1"."""
from __future__ import annotations

import pytest

from tests.test_offload_login import _run

AGY = (
    'error: invalid model selection (--model "gemini-3.8-flash-high" --effort ""): model gemini-3.8-flash-high '
    "is not recognized as a known model or custom model in settings"
)


@pytest.mark.parametrize(
    ("line", "name"),
    [
        (AGY, "gemini-3.8-flash-high"),
        (AGY + "\nAvailable models:\n  Gemini 4 Hydrogen (High)\n  Gemini 4 Hydrogen (Low)\n", "gemini-3.8-flash-high"),
        ("ProviderModelNotFoundError: model opencode/old-free not found", "opencode/old-free"),
        ("Error: unknown model 'x-1'", "x-1"),
    ],
)
def test_the_reason_names_the_model_and_what_to_do(tmp_path, monkeypatch, line, name):
    result, _ = _run(tmp_path, monkeypatch, f"import sys; print({line!r}, file=sys.stderr); sys.exit(1)")
    assert result["ok"] is False
    assert result["reason"] == f"fake: the model {name} is no longer offered; choose another in config"


def test_a_failed_run_that_only_talks_about_models_is_not_blamed_on_one(tmp_path, monkeypatch):
    script = "import sys; print('the data model was not found to be useful', file=sys.stderr); sys.exit(1)"
    assert _run(tmp_path, monkeypatch, script)[0]["reason"] == "fake exited 1"


@pytest.mark.parametrize(
    "line",
    ["WARN unknown model 'x-1' falling back", "django model app-label not found in registry",
     "The model 3d-mesh not found in scene", "model src/x not found"],
)
def test_ordinary_log_lines_are_not_a_withdrawn_model(tmp_path, monkeypatch, line):
    script = f"import sys; print({line!r}, file=sys.stderr); print('AssertionError: 1', file=sys.stderr); sys.exit(1)"
    assert _run(tmp_path, monkeypatch, script)[0]["reason"] == "fake exited 1"


def test_a_reply_about_an_unknown_model_is_still_a_reply(tmp_path, monkeypatch):
    result, _ = _run(tmp_path, monkeypatch, f"print({AGY!r})")
    assert result["ok"] is True


def test_the_prompt_is_never_read_as_the_error(tmp_path, monkeypatch):
    script = "import sys; print(sys.argv[1]); sys.exit(1)"
    assert _run(tmp_path, monkeypatch, script, prompt="unknown model 'x-1'")[0]["reason"] == "fake exited 1"


def test_a_monthly_quota_is_left_alone_for_half_a_day():
    from faraday_ops import offload

    said = "You have exceeded your monthly quota (Request ID: bb98b9d9)"
    assert offload.looks_rate_limited({"ok": False, "stderr": said})
    assert offload.quota_retry_after_s(said) == 43200
