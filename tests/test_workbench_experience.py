from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops import memoryfiles, session
from faraday_ops.workbench import delegate
from faraday_ops.workbench.runtime import _user_profile_context
from faraday_ops.workbench.service import WorkbenchService
from faraday_ops.workbench.store import StoreError, WorkbenchStore
from faraday_ops.workbench.tools import ToolContext, _delegate


def test_experience_preference_defaults_persists_and_rejects_unknown_values(
    tmp_path: Path,
) -> None:
    store = WorkbenchStore(tmp_path / "experience.db")
    store.migrate()

    assert store.preferences()["experience_level"] == "know_a_little"
    assert store.save_preferences({"experience_level": "developer"})[
        "experience_level"
    ] == "developer"
    assert store.preferences()["experience_level"] == "developer"
    with pytest.raises(StoreError, match="experience_level"):
        store.save_preferences({"experience_level": "expert"})


def test_setup_returns_the_saved_experience_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = WorkbenchStore(tmp_path / "setup.db")
    store.migrate()
    service = WorkbenchService.__new__(WorkbenchService)
    service.store = store
    service.cfg = {}
    service.preferences = lambda: {
        "preferences": {"experience_level": "developer"}
    }

    monkeypatch.setattr("faraday_ops.workbench.service.offload.providers", lambda _cfg: {})
    monkeypatch.setattr("faraday_ops.workbench.service.offload.provider_health", lambda _cfg: {})
    monkeypatch.setattr("faraday_ops.workbench.service.budget_mod.local_day", lambda _cfg: "today")
    monkeypatch.setattr("faraday_ops.workbench.service.budget_mod.load_state", lambda _cfg: {})
    monkeypatch.setattr("faraday_ops.workbench.service.budget_mod.daily_cap", lambda _cfg: 90)
    monkeypatch.setattr("faraday_ops.workbench.service.budget_mod.spent_minutes", lambda _state, _day: 0)

    assert service.setup()["experience_level"] == "developer"


def test_profile_context_includes_experience_and_bounded_owner_memory(monkeypatch) -> None:
    class Store:
        def preferences(self):
            return {"experience_level": "never_coded"}

    calls = []

    def read(name: str, *, max_chars: int) -> str:
        calls.append((name, max_chars))
        return "Owner preferences" if name == "USER.md" else ""

    monkeypatch.setattr("faraday_ops.context_glue.memoryfiles.read", read)
    profile = _user_profile_context(Store())

    assert "Experience level: never_coded" in profile
    assert "without jargon" in profile
    assert "do not ask the owner to use terminal steps" in profile
    assert "USER.md:\nOwner preferences" in profile
    assert calls == [("USER.md", 1200), ("MEMORY.md", 1200)]


def test_memory_read_enforces_maximum_character_bound(tmp_path: Path) -> None:
    target = Path(memoryfiles.path_for("USER.md", home=tmp_path))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("owner memory " * 500, encoding="utf-8")

    assert len(memoryfiles.read("USER.md", home=tmp_path, max_chars=1200)) == 1200


@pytest.mark.parametrize(
    ("store", "expected_prefix"),
    [
        (None, "Do the task"),
        (type("OwnerStore", (), {"preferences": lambda self: {"experience_level": "developer"}})(), "Owner experience level: developer."),
    ],
)
def test_delegate_prompt_includes_available_experience_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store, expected_prefix: str
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    ctx = ToolContext(
        workspace,
        session.Session(perms="manual"),
        cfg={"workbench": {"delegate": {"max_per_run": 1}}},
        store=store,
    )
    prompts = []
    monkeypatch.setattr(delegate, "choose", lambda **_kwargs: ["helper"])
    monkeypatch.setattr("faraday_ops.workbench.consent.granted", lambda *_args: True)
    monkeypatch.setattr(
        "faraday_ops.workbench.tools.offload_mod.run",
        lambda _cfg, _name, prompt, *, cwd, **_kw: (
            prompts.append((prompt, cwd)) or {"ok": True, "stdout": "done"}
        ),
    )

    result = _delegate(ctx, {"prompt": "Do the task"})

    assert result.ok
    assert prompts[0][0].startswith(expected_prefix)
