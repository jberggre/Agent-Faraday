"""Local-model offloads and reflection take the GPU lease (review D7)."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from faraday_ops import budget, offload, reflect, sprint

PY = sys.executable


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    # No real nvidia-smi from a test: the budget reading is unmeasured.
    monkeypatch.setattr(budget, "sample_gpu", lambda *a, **k: budget.GpuSample(detail="test"))


def make_cfg(tmp_path: Path) -> dict:
    marker = tmp_path / "spawned"
    return {
        "daemon": {"lease_file": str(tmp_path / "gpu.lease")},
        "offload": {
            "enabled": True,
            "max_runs_per_day": 20,
            "cwd_roots": [str(tmp_path)],
            "providers": [
                {
                    "name": "local-moe",
                    "mode": "batch",
                    "family": "local",
                    "command": [
                        PY,
                        "-c",
                        f"import sys; open({str(marker)!r}, 'w').write('x'); print(sys.argv[1])",
                        "{prompt}",
                    ],
                    "timeout_s": 10,
                },
                {
                    "name": "cloud",
                    "mode": "batch",
                    "family": "google",
                    "command": [PY, "-c", "import sys; print(sys.argv[1])", "{prompt}"],
                    "timeout_s": 10,
                },
            ],
        },
    }


def hold_interactive(cfg: dict) -> None:
    taken = sprint.acquire(
        sprint.lease_path(cfg), sprint.INTERACTIVE, ttl_s=600, pid=os.getpid() + 100000, interactive=True
    )
    assert taken["ok"]


def test_a_local_provider_refuses_while_an_interactive_lease_is_held(tmp_path):
    cfg = make_cfg(tmp_path)
    hold_interactive(cfg)

    result = offload.run(cfg, "local-moe", "hello", cwd=str(tmp_path), log_dir=tmp_path / "logs")

    assert result["ok"] is False
    assert result["ran"] is False
    assert "gpu lease" in result["reason"]
    assert not (tmp_path / "spawned").exists()


def test_a_cloud_provider_does_not_need_the_lease(tmp_path):
    cfg = make_cfg(tmp_path)
    hold_interactive(cfg)

    result = offload.run(cfg, "cloud", "hello", cwd=str(tmp_path), log_dir=tmp_path / "logs")

    assert result["ok"] is True, result


def test_a_local_run_holds_the_lease_then_releases_and_records_its_cost(tmp_path):
    cfg = make_cfg(tmp_path)
    seen: dict = {}
    real_plan = offload.plan

    def spy_plan(*args, **kwargs):
        seen["lease"] = sprint.read_lease(sprint.lease_path(cfg))
        return real_plan(*args, **kwargs)

    offload.plan = spy_plan
    try:
        result = offload.run(cfg, "local-moe", "hello", cwd=str(tmp_path), log_dir=tmp_path / "logs")
    finally:
        offload.plan = real_plan

    assert result["ok"] is True, result
    assert str(seen["lease"]["owner"]).startswith("offload:local-moe")
    assert sprint.read_lease(sprint.lease_path(cfg)) is None
    costs = budget.job_costs(cfg)
    assert "offload:local-moe" in costs


def test_a_sprint_in_this_process_may_use_a_local_model(tmp_path):
    cfg = make_cfg(tmp_path)
    taken = sprint.acquire(sprint.lease_path(cfg), "sprint:run", ttl_s=600)
    assert taken["ok"]

    result = offload.run(cfg, "local-moe", "hello", cwd=str(tmp_path), log_dir=tmp_path / "logs")

    assert result["ok"] is True, result
    assert json.loads(sprint.lease_path(cfg).read_text())["owner"] == "sprint:run"


def test_reflection_refuses_while_an_interactive_lease_is_held(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    hold_interactive(cfg)
    calls: list = []

    class Fake:
        def __init__(self, model, host):
            pass

        def generate(self, prompt):
            calls.append(prompt)
            return "[]"

    monkeypatch.setattr(reflect, "OllamaClient", Fake)
    monkeypatch.setattr(reflect, "collect_failures", lambda *a, **k: [{"id": 1, "error": "x"}])
    monkeypatch.setattr(reflect, "build_prompt", lambda failures, model: "prompt")

    result = reflect.run(cfg, db_path=tmp_path / "knowledge.db")

    assert result["ok"] is False
    assert "gpu lease" in result["reason"]
    assert calls == []
