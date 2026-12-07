"""Human-first commands expose the same machine contract as the rest of the CLI."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ANSI = "\x1b["


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in ("PYTHONPATH", "FARADAY_HOME", "FARADAY_DATA_DIR", "NO_COLOR", "FORCE_COLOR")
    }
    env["PYTHONPATH"] = str(ROOT)
    env["FARADAY_HOME"] = str(tmp_path / "home")
    env["FARADAY_DATA_DIR"] = str(tmp_path / "data")
    env.update(extra)
    return env


def _run(
    *args: str, tmp_path: Path, env_extra: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "faraday_ops", *args],
        cwd=ROOT,
        env=_env(tmp_path, **(env_extra or {})),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _json(result: subprocess.CompletedProcess[str]) -> dict:
    assert ANSI not in result.stdout
    return json.loads(result.stdout)


def test_agents_json_is_the_roster_and_exits_zero(tmp_path):
    result = _run("agents", "--json", tmp_path=tmp_path)

    assert result.returncode == 0, result.stderr
    payload = _json(result)
    assert isinstance(payload["agents"], list) and payload["agents"]
    assert {"name", "kind", "model", "tasks"} <= set(payload["agents"][0])
    assert isinstance(payload["owner_only"], list)


def test_agents_lint_json_keeps_the_lint_exit_code(tmp_path):
    human = _run("agents", "--lint", tmp_path=tmp_path)
    result = _run("agents", "--lint", "--json", tmp_path=tmp_path)

    assert result.returncode == human.returncode
    payload = _json(result)
    assert isinstance(payload["problems"], list)
    assert payload["ok"] is (result.returncode == 0)


def _check_config(tmp_path: Path, with_db: bool) -> Path:
    from faraday_ops import config as config_mod, plugin_api

    site = tmp_path / "site"
    (site / "data").mkdir(parents=True)
    if with_db:
        (site / "data" / "shop.db").write_bytes(b"")
        prev = plugin_api.active()
        plugin_api.set_active(plugin_api.load_plugins({}))
        try:
            for spec in config_mod.health_specs({"operator": {"site": {"cwd": str(site)}}}):
                if spec.get("kind") == "file" and spec.get("path"):
                    target = Path(spec["path"])
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(b"")
        finally:
            plugin_api.set_active(prev)
    config = tmp_path / "config.yaml"
    config.write_text(f"operator:\n  site:\n    cwd: {site}\n", encoding="utf-8")
    return config


def test_check_json_reports_a_healthy_sweep(tmp_path):
    config = _check_config(tmp_path, with_db=True)
    result = _run("--config", str(config), "check", "--json", tmp_path=tmp_path)

    assert result.returncode == 0, result.stderr
    payload = _json(result)
    assert payload["ok"] is True
    assert payload["findings"]
    assert {"check", "severity", "detail"} <= set(payload["findings"][0])
    assert payload["alert"] != "sent", "a test must never deliver a real alert"


