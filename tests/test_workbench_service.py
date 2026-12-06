import pytest

from faraday_ops import budget, session
from faraday_ops.workbench import WorkbenchStore
from faraday_ops.workbench.conversations import ConversationIndex
from faraday_ops.workbench.runtime import AgentRuntime
from faraday_ops.workbench.service import WorkbenchError, WorkbenchService


def make_service(tmp_path):
    root = tmp_path / "sessions"
    root.mkdir()
    store = WorkbenchStore(tmp_path / "workbench.db")
    store.migrate()
    index = ConversationIndex(store, root)
    session.save_session(
        {
            "id": "fs-aaaaaaaaaaaa",
            "cwd": "/work/a",
            "transcript": [{"role": "user", "content": "hello"}],
        },
        directory=root,
    )
    index.rebuild()
    # Pin the daemon's start gate to a measured card and temp paths. Without
    # this the test read the host: a runner has no nvidia-smi, so the unmeasured
    # reading refused the run before the model was ever consulted and the
    # expected 503 never happened.
    runtime = AgentRuntime(
        {"daemon": {"lease_file": str(tmp_path / "gpu.lease")}},
        store=store,
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "daemon_budget.json",
    )
    return WorkbenchService({}, store=store, conversations=index, runtime=runtime)


def test_bootstrap_counts_and_flags(tmp_path):
    payload = make_service(tmp_path).bootstrap()
    assert payload["ok"] is True
    assert payload["counts"] == {
        "conversations": 1,
        "open_approvals": 0,
        "workspaces": 0,
        "runs": 0,
    }
    assert payload["recent_runs"] == []
    assert payload["features"]["runs"] is True
    assert payload["features"]["settings"] is True


def test_bootstrap_reports_recent_runs(tmp_path):
    service = make_service(tmp_path)
    service.store.create_run("run-1", workspace="/work/a", prompt="first")
    service.store.set_outcome(
        "run-1",
        "failed",
        reason="90 of 90 GPU minutes already spent today",
    )
    payload = service.bootstrap()
    assert payload["counts"]["runs"] == 1
    assert payload["recent_runs"][0]["id"] == "run-1"
    assert payload["recent_runs"][0]["prompt"] == "first"
    assert (
        payload["recent_runs"][0]["reason"]
        == "90 of 90 GPU minutes already spent today"
    )


def test_conversation_search_and_missing(tmp_path):
    service = make_service(tmp_path)
    assert service.conversations("hello")["rows"][0]["session_id"] == "fs-aaaaaaaaaaaa"
    assert service.conversation("fs-aaaaaaaaaaaa")["conversation"]["record"][
        "transcript"
    ]
    with pytest.raises(WorkbenchError) as error:
        service.conversation("fs-bbbbbbbbbbbb")
    assert error.value.status == 404


def test_preferences_save_and_reset(tmp_path):
    service = make_service(tmp_path)
    saved = service.save_preferences({"wallpaper": "sparky"})
    assert saved["preferences"]["wallpaper"] == "sparky"
    assert service.preferences()["preferences"]["wallpaper"] == "sparky"
    assert (
        service.save_preferences({"reset": True})["preferences"]["wallpaper"] == "off"
    )
    with pytest.raises(WorkbenchError) as error:
        service.save_preferences({"wallpaper": "video"})
    assert error.value.code == "invalid_preferences"


def test_reset_recovers_a_corrupt_preference_document(tmp_path):
    service = make_service(tmp_path)
    with service.store.transaction() as connection:
        connection.execute(
            "INSERT INTO preferences (id, data, updated_at) VALUES ('owner', '{bad', 'now') "
            "ON CONFLICT(id) DO UPDATE SET data = excluded.data, updated_at = excluded.updated_at"
        )
    with pytest.raises(WorkbenchError):
        service.preferences()
    reset = service.save_preferences({"reset": True})
    assert reset["preferences"]["wallpaper"] == "off"
    assert service.preferences()["preferences"]["wallpaper"] == "off"


def test_service_indexes_existing_sessions_at_startup(tmp_path):
    root = tmp_path / "sessions"
    root.mkdir()
    store = WorkbenchStore(tmp_path / "workbench.db")
    session.save_session(
        {
            "id": "fs-aaaaaaaaaaaa",
            "cwd": "/work/a",
            "transcript": [{"role": "user", "content": "old work"}],
        },
        directory=root,
    )
    service = WorkbenchService(
        {}, store=store, conversations=ConversationIndex(store, root)
    )
    payload = service.conversations("old work")
    assert payload["count"] == 1
    assert payload["rows"][0]["session_id"] == "fs-aaaaaaaaaaaa"


def test_runtime_route_requires_a_workspace(tmp_path):
    service = make_service(tmp_path)
    with pytest.raises(WorkbenchError) as error:
        service.start_run({"prompt": "x"})
    assert error.value.status == 400
    assert error.value.code == "invalid_workspace"


def test_unconfigured_model_is_a_clear_start_refusal(tmp_path):
    service = make_service(tmp_path)
    with pytest.raises(WorkbenchError) as error:
        service.start_run({"prompt": "x", "workspace": str(tmp_path)})
    assert error.value.status == 503
    assert error.value.code == "model_unavailable"
