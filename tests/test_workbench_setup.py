from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from faraday_ops import budget as budget_mod
from faraday_ops import offload
from faraday_ops.control import server as control_server
from faraday_ops.workbench import WorkbenchStore
from faraday_ops.workbench.conversations import ConversationIndex
from faraday_ops.workbench.service import WorkbenchService
from faraday_ops.workbench.workspaces import WorkspaceService
from test_workbench_projects import request


@pytest.fixture
def service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "root"
    root.mkdir()
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    store = WorkbenchStore(tmp_path / "setup.db")
    store.migrate()
    providers = {
        "copilot": SimpleNamespace(
            name="copilot",
            binary="copilot",
            install=("npm", "install", "-g", "@github/copilot"),
            login_hint="Open a terminal and run copilot, then follow the sign-in steps.",
        ),
        "manual": SimpleNamespace(
            name="manual",
            binary="manual",
            install=(),
            login_hint="",
        ),
    }
    monkeypatch.setattr(offload, "providers", lambda _cfg: providers)
    monkeypatch.setattr(offload, "provider_health", lambda _cfg: {})
    monkeypatch.setattr(budget_mod, "local_day", lambda _cfg: "2026-01-01")
    monkeypatch.setattr(budget_mod, "load_state", lambda _cfg: {})
    monkeypatch.setattr(budget_mod, "daily_cap", lambda _cfg: 90)
    monkeypatch.setattr(budget_mod, "spent_minutes", lambda _state, _day: 0)
    workbench = WorkbenchService(
        {},
        store=store,
        conversations=ConversationIndex(store, sessions),
        workspaces=WorkspaceService({}, roots=[str(root)], repo_root=tmp_path),
    )
    return workbench, store, root


def test_setup_returns_the_four_steps_for_an_empty_store(service, monkeypatch) -> None:
    workbench, _store, _root = service
    monkeypatch.setattr("faraday_ops.workbench.service.shutil.which", lambda _binary: None)

    payload = workbench.setup()

    assert payload["ok"] is True
    assert [step["id"] for step in payload["steps"]] == ["model", "project", "helper", "build"]
    assert [step["label"] for step in payload["steps"]] == [
        "Choose a model",
        "Add a project",
        "Connect an AI helper",
        "Ask for your first build",
    ]
    assert [step["done"] for step in payload["steps"]] == [False, False, False, False]
    assert payload["steps"][2]["hint"] == "Install one of: copilot"
    assert payload["needs"] == []


def test_project_and_build_steps_use_stored_rows(service, monkeypatch) -> None:
    workbench, store, root = service
    monkeypatch.setattr("faraday_ops.workbench.service.shutil.which", lambda _binary: None)
    folder = root / "example"
    folder.mkdir()

    workbench.add_project({"path": str(folder)})
    project_step = workbench.setup()["steps"][1]
    assert project_step["done"] is True
    assert project_step["label"] == "A project is added"
    assert workbench.setup()["steps"][3]["done"] is False

    store.create_run("first-run", workspace=str(folder), prompt="Build a page")
    assert workbench.setup()["steps"][3]["done"] is True


def test_helper_step_uses_installed_provider_and_login_health(service, monkeypatch) -> None:
    workbench, _store, _root = service
    monkeypatch.setattr(
        "faraday_ops.workbench.service.shutil.which",
        lambda binary: f"/bin/{binary}" if binary == "copilot" else None,
    )
    monkeypatch.setattr(
        offload,
        "provider_health",
        lambda _cfg: {"copilot": {"last_ok": "2026-01-01T00:00:00+00:00"}},
    )
    assert workbench.setup()["steps"][2]["done"] is True

    monkeypatch.setattr(
        offload,
        "provider_health",
        lambda _cfg: {"copilot": {"needs_login": True}},
    )
    assert workbench.setup()["steps"][2]["done"] is False


def test_an_installed_helper_that_never_ran_is_not_done_yet(service, monkeypatch) -> None:
    workbench, _store, _root = service
    monkeypatch.setattr(
        "faraday_ops.workbench.service.shutil.which",
        lambda binary: f"/bin/{binary}" if binary == "copilot" else None,
    )
    for health in ({}, {"copilot": {"failures": 0}}):
        monkeypatch.setattr(offload, "provider_health", lambda _cfg, health=health: health)
        step = workbench.setup()["steps"][2]
        assert step["done"] is False
        assert step["hint"] == "copilot is installed, not checked yet"


def test_a_helper_with_a_successful_run_on_record_is_done(service, monkeypatch) -> None:
    workbench, _store, _root = service
    monkeypatch.setattr(
        "faraday_ops.workbench.service.shutil.which",
        lambda binary: f"/bin/{binary}" if binary == "copilot" else None,
    )
    monkeypatch.setattr(
        offload, "provider_health", lambda _cfg: {"copilot": {"last_ok": "2026-01-01T00:00:00+00:00", "failures": 0}}
    )
    step = workbench.setup()["steps"][2]
    assert step["done"] is True and step["hint"] == ""
    # a helper that last failed to sign in is not done even with an old success
    monkeypatch.setattr(
        offload, "provider_health", lambda _cfg: {"copilot": {"last_ok": "2026-01-01T00:00:00+00:00", "needs_login": True}}
    )
    assert workbench.setup()["steps"][2]["done"] is False


def test_setup_lists_installed_providers_that_need_sign_in(service, monkeypatch) -> None:
    workbench, _store, _root = service
    monkeypatch.setattr(
        "faraday_ops.workbench.service.shutil.which",
        lambda binary: f"/bin/{binary}" if binary in {"copilot", "manual"} else None,
    )
    monkeypatch.setattr(
        offload,
        "provider_health",
        lambda _cfg: {
            "copilot": {"needs_login": True},
            "manual": {"needs_login": True},
        },
    )

    needs = workbench.setup()["needs"]

    assert needs == [
        {
            "id": "signin:copilot",
            "kind": "signin",
            "label": "Copilot needs you to sign in",
            "how": "Open a terminal and run copilot, then follow the sign-in steps.",
        },
        {
            "id": "signin:manual",
            "kind": "signin",
            "label": "Manual needs you to sign in",
            "how": "Open a terminal, run manual once and follow the sign-in steps.",
        },
    ]

    monkeypatch.setattr(offload, "provider_health", lambda _cfg: {})
    assert workbench.setup()["needs"] == []


def test_setup_shows_a_budget_need_below_ten_minutes(service, monkeypatch) -> None:
    workbench, _store, _root = service
    monkeypatch.setattr("faraday_ops.workbench.service.shutil.which", lambda _binary: None)
    monkeypatch.setattr(budget_mod, "daily_cap", lambda _cfg: 9)

    assert {
        "id": "budget",
        "kind": "budget",
        "label": "Computer time is nearly used up",
        "how": "Add more time from the Dashboard.",
    } in workbench.setup()["needs"]


def test_provider_login_hint_is_optional_and_capped() -> None:
    cfg = {
        "offload": {
            "providers": [
                {
                    "name": "sample",
                    "mode": "batch",
                    "command": ["sample", "{prompt}"],
                    "login_hint": "x" * 250,
                },
                {
                    "name": "plain",
                    "mode": "batch",
                    "command": ["plain", "{prompt}"],
                },
            ]
        }
    }

    parsed = offload.providers(cfg)

    assert parsed["sample"].login_hint == "x" * 200
    assert parsed["plain"].login_hint == ""


def test_setup_route_is_owner_only_and_returns_the_payload(service, tmp_path: Path) -> None:
    workbench, _store, _root = service
    socket_path = tmp_path / "control.sock"
    token_path = tmp_path / "control.token"
    server = control_server.make_server(
        {},
        socket_path=socket_path,
        token_path=token_path,
        snapshot_fn=lambda _cfg: {"ok": True},
        workbench=workbench,
    )
    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.05},
        daemon=True,
    )
    thread.start()
    try:
        token = token_path.read_text(encoding="utf-8").strip()
        assert request(socket_path, "/v1/workbench/setup", "")[0] == 401
        status, payload = request(socket_path, "/v1/workbench/setup", token)
        assert status == 200
        assert set(payload) == {"ok", "steps", "needs", "experience_level", "helpers", "local_models"}
        assert payload["experience_level"] == "know_a_little"
        assert payload["ok"] is True
        assert all(
            set(step) == {"id", "label", "done", "hint"} for step in payload["steps"]
        )
        assert [step["id"] for step in payload["steps"]] == [
            "model",
            "project",
            "helper",
            "build",
        ]
        assert isinstance(payload["needs"], list)
        assert all(
            set(need) == {"id", "kind", "label", "how"} for need in payload["needs"]
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_a_blocked_provider_is_never_suggested_or_asked_to_sign_in(service, monkeypatch) -> None:
    workbench, _store, _root = service
    providers = offload.providers({})
    providers["freebuff"] = SimpleNamespace(
        name="freebuff",
        binary="freebuff",
        install=("npm", "install", "-g", "freebuff"),
        login_hint="",
        blocked_reason="terms",
    )
    monkeypatch.setattr(
        "faraday_ops.workbench.service.shutil.which",
        lambda binary: f"/bin/{binary}" if binary == "freebuff" else None,
    )
    monkeypatch.setattr(offload, "provider_health", lambda _cfg: {"freebuff": {"needs_login": True}})

    result = workbench.setup()

    assert result["needs"] == []
    helper = next(step for step in result["steps"] if step["id"] == "helper")
    assert "freebuff" not in helper["hint"]


def test_build_step_stays_incomplete_when_runs_exist_without_projects(service, monkeypatch) -> None:
    workbench, store, _root = service
    monkeypatch.setattr("faraday_ops.workbench.service.shutil.which", lambda _binary: None)

    store.create_run("orphan-run", workspace="/tmp/unregistered", prompt="Build something")
    build = next(step for step in workbench.setup()["steps"] if step["id"] == "build")

    assert build["done"] is False
    assert "Add a project first" in build["hint"]


def test_setup_reports_each_helper_state_and_local_models(service, monkeypatch) -> None:
    workbench, _store, _root = service
    from faraday_ops.workbench import catalogue

    monkeypatch.setattr(offload.shutil, "which", lambda binary: "/bin/x" if binary == "copilot" else None)
    monkeypatch.setattr(
        offload, "provider_health", lambda _cfg, **kw: {"copilot": {"cooldown_s": 600, "out_of_quota": True}}
    )
    monkeypatch.setattr(catalogue, "local_tags", lambda _cfg, *a, **kw: ["gemma4:12b", "qwen3.6:35b-a3b"])

    payload = workbench.setup()

    states = {row["name"]: row["state"] for row in payload["helpers"]}
    assert states == {"copilot": "resting", "manual": "not_installed"}
    assert payload["local_models"] == 2
