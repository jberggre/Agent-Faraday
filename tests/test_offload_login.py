from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from faraday_ops import offload, router


PY = sys.executable
AUTH_ERROR = "Authentication required. Please visit the URL to log in"


def _paths(tmp_path: Path, monkeypatch: Any) -> Path:
    data_dir = tmp_path / "faraday-data"
    monkeypatch.setenv("FARADAY_DATA_DIR", str(data_dir))
    return data_dir / "logs" / "offload"


def _cfg(tmp_path: Path, script: str) -> dict[str, Any]:
    return {
        "offload": {
            "enabled": True,
            "max_runs_per_day": 20,
            "cwd_roots": [str(tmp_path)],
            "chain": ["fake"],
            "providers": [
                {
                    "name": "fake",
                    "mode": "batch",
                    "command": [PY, "-c", script, "{prompt}"],
                    "probe": ["--version"],
                    "family": "fake",
                    "capabilities": ["code"],
                    "read_only": True,
                }
            ],
        }
    }


def _run(
    tmp_path: Path,
    monkeypatch: Any,
    script: str,
    *,
    prompt: str = "ordinary task",
    timeout_s: float | None = None,
) -> tuple[dict[str, Any], Path]:
    log_dir = _paths(tmp_path, monkeypatch)
    result = offload.run(
        _cfg(tmp_path, script),
        "fake",
        prompt,
        cwd=str(tmp_path),
        log_dir=log_dir,
        timeout_s=timeout_s,
    )
    return result, log_dir


def test_auth_failure_sets_login_flag_and_safe_reason(tmp_path: Path, monkeypatch: Any) -> None:
    prompt = "private customer prompt do not persist"
    script = (
        "import sys; print('ordinary output'); "
        f"print({AUTH_ERROR!r}, file=sys.stderr); sys.exit(1)"
    )
    result, log_dir = _run(tmp_path, monkeypatch, script, prompt=prompt)

    assert result["ok"] is False
    assert result["reason"] == f"needs sign-in: {AUTH_ERROR}"
    state_text = (log_dir.parent / "provider-state.json").read_text(encoding="utf-8")
    state = json.loads(state_text)
    assert state["providers"]["fake"]["needs_login"] is True
    assert prompt not in state_text


def test_auth_text_in_success_does_not_set_login_flag(tmp_path: Path, monkeypatch: Any) -> None:
    script = (
        "import sys; print('valid response'); "
        f"print({AUTH_ERROR!r}, file=sys.stderr)"
    )
    result, log_dir = _run(tmp_path, monkeypatch, script)

    assert result["ok"] is True
    assert offload.load_state(_cfg(tmp_path, script), log_dir)["providers"]["fake"].get(
        "needs_login", False
    ) is False


def test_ordinary_failure_does_not_set_login_flag(tmp_path: Path, monkeypatch: Any) -> None:
    script = "import sys; print('quota exhausted', file=sys.stderr); sys.exit(1)"
    result, log_dir = _run(tmp_path, monkeypatch, script)

    assert result["ok"] is False
    assert result["reason"] == "fake exited 1"
    assert offload.load_state(_cfg(tmp_path, script), log_dir)["providers"]["fake"].get(
        "needs_login", False
    ) is False


def test_timeout_with_auth_text_does_not_set_login_flag(tmp_path: Path, monkeypatch: Any) -> None:
    script = (
        "import time; "
        f"print({AUTH_ERROR!r}, flush=True); time.sleep(5)"
    )
    result, log_dir = _run(tmp_path, monkeypatch, script, timeout_s=1)

    assert result["timed_out"] is True
    assert result["reason"].startswith("timeout")
    assert offload.load_state(_cfg(tmp_path, script), log_dir)["providers"]["fake"].get(
        "needs_login", False
    ) is False


def test_doctor_and_router_exclude_flagged_provider(tmp_path: Path, monkeypatch: Any) -> None:
    script = f"import sys; print({AUTH_ERROR!r}, file=sys.stderr); sys.exit(1)"
    _, log_dir = _run(tmp_path, monkeypatch, script)
    cfg = _cfg(tmp_path, script)
    cfg["offload"]["providers"][0]["command"] = [PY, "-c", "print('ready')", "{prompt}"]

    row = next(item for item in offload.doctor(cfg)["providers"] if item["name"] == "fake")
    expected_reason = (
        "needs sign-in (fake); sign in, then run a task to clear this"
    )
    assert row["usable"] is False
    assert row["reason"] == expected_reason

    plan = router.plan(cfg, routing={"order": ["fake"], "disabled": []})
    assert plan["order"] == []
    assert {"name": "fake", "reason": expected_reason} in plan["skipped"]
    auto = offload.run_chain(
        cfg,
        "task",
        cwd=str(tmp_path),
        log_dir=log_dir,
    )
    assert auto["ran"] is False
    assert auto["attempts"] == [
        {"provider": "fake", "ok": False, "skipped": expected_reason}
    ]
    assert log_dir.exists()


def test_success_clears_flag_and_provider_is_routable_again(
    tmp_path: Path, monkeypatch: Any
) -> None:
    failed_script = f"import sys; print({AUTH_ERROR!r}, file=sys.stderr); sys.exit(1)"
    _, log_dir = _run(tmp_path, monkeypatch, failed_script)
    cfg = _cfg(tmp_path, "print('valid response')")
    result = offload.run(
        cfg,
        "fake",
        "later task",
        cwd=str(tmp_path),
        log_dir=log_dir,
    )

    assert result["ok"] is True
    state = offload.load_state(cfg, log_dir)
    assert state["providers"]["fake"].get("needs_login", False) is False
    assert router.plan(
        cfg, routing={"order": ["fake"], "disabled": []}
    )["order"] == ["fake"]


# -- defects found in review of the first version ------------------------------


def test_the_flag_expires_so_a_signed_in_provider_is_tried_again(tmp_path: Path, monkeypatch: Any) -> None:
    """Skipping a flagged provider everywhere would mean nothing ever notices the owner signed in."""
    from datetime import UTC, datetime, timedelta

    script = f"import sys; print({AUTH_ERROR!r}, file=sys.stderr); sys.exit(1)"
    _, log_dir = _run(tmp_path, monkeypatch, script)
    cfg = _cfg(tmp_path, script)
    routing = {"order": ["fake"], "disabled": []}

    assert router.plan(cfg, routing=routing)["order"] == []  # flagged right now
    later = datetime.now(UTC) + timedelta(seconds=offload.LOGIN_RETRY_S + 5)
    assert router.plan(cfg, routing=routing, now=later)["order"] == ["fake"]  # the window has passed: try it again
    assert offload.provider_health(cfg, log_dir=log_dir, now=later)["fake"]["needs_login"] is False


def test_a_long_failed_run_that_mentions_unauthorized_is_not_a_login_problem(tmp_path: Path, monkeypatch: Any) -> None:
    """A coding run's failing test output can say 'Unauthorized'; only a short, bare auth message counts."""
    script = "import sys; print('E   assert response.status == 401  # Unauthorized\\n' + 'x' * 4000); sys.exit(1)"
    result, log_dir = _run(tmp_path, monkeypatch, script)
    assert result["ok"] is False and not str(result["reason"]).startswith("needs sign-in")
    state = json.loads((log_dir.parent / "provider-state.json").read_text(encoding="utf-8"))
    assert not state["providers"]["fake"].get("needs_login")
