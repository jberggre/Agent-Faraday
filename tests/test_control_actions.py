from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from faraday_ops.control import actions


def test_preview_and_execute_require_the_exact_phrase(tmp_path: Path) -> None:
    calls: list[str] = []

    def runner(spec: actions.ActionSpec) -> dict[str, object]:
        calls.append(spec.id)
        return {"ok": True, "returncode": 0, "output": "restarted"}

    manager = actions.ActionManager(
        {},
        runner=runner,
        audit_path=tmp_path / "control-audit.jsonl",
    )
    preview = manager.preview({"action": "tunnel.restart"})

    assert preview["confirm"] == "RESTART TUNNEL"
    with pytest.raises(actions.ActionError) as caught:
        manager.execute({"preview_id": preview["preview_id"], "confirm": "restart tunnel"})
    assert caught.value.status == 403
    assert calls == []

    preview = manager.preview({"action": "tunnel.restart"})
    result = manager.execute({"preview_id": preview["preview_id"], "confirm": "RESTART TUNNEL"})

    assert result["ok"] is True
    assert calls == ["tunnel.restart"]
    audit_lines = (tmp_path / "control-audit.jsonl").read_text(encoding="utf-8").splitlines()
    record = json.loads(audit_lines[-1])
    assert record["action"] == "tunnel.restart"
    assert record["status"] == "ok"
    assert record["preview_id"] == preview["preview_id"]


def test_a_preview_is_one_use_and_unknown_actions_are_refused(tmp_path: Path) -> None:
    manager = actions.ActionManager({}, runner=lambda _spec: {"ok": True}, audit_path=tmp_path / "a")
    preview = manager.preview({"action": "watchdog.run"})
    manager.execute({"preview_id": preview["preview_id"], "confirm": "RUN WATCHDOG"})

    with pytest.raises(actions.ActionError) as caught:
        manager.execute({"preview_id": preview["preview_id"], "confirm": "RUN WATCHDOG"})
    assert caught.value.status == 404
    with pytest.raises(actions.ActionError) as caught:
        manager.preview({"action": "shell.anything"})
    assert caught.value.status == 404


def test_site_restart_is_deferred_but_audited(tmp_path: Path) -> None:
    manager = actions.ActionManager({}, runner=lambda _spec: {"ok": True}, audit_path=tmp_path / "a")
    preview = manager.preview({"action": "site.restart"})
    result = manager.execute({"preview_id": preview["preview_id"], "confirm": "RESTART SITE"})

    assert result["ok"] is True
    assert result["deferred"] is True
    records = [
        json.loads(line)
        for line in (tmp_path / "a").read_text(encoding="utf-8").splitlines()
    ]
    assert records[-1]["status"] == "scheduled"


def test_an_existing_audit_file_is_tightened_to_private(tmp_path: Path) -> None:
    if os.name == "nt":
        pytest.skip("POSIX mode bits are required")
    audit = tmp_path / "audit.jsonl"
    audit.write_text("", encoding="utf-8")
    audit.chmod(0o644)
    manager = actions.ActionManager(
        {},
        runner=lambda _spec: {"ok": True},
        audit_path=audit,
    )
    manager.preview({"action": "tunnel.restart"})
    assert audit.stat().st_mode & 0o777 == 0o600


def test_an_unwritable_audit_refuses_the_preview_and_never_runs(
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    manager = actions.ActionManager(
        {},
        runner=lambda spec: calls.append(spec.id) or {"ok": True},
        audit_path=tmp_path / "audit-dir",
    )
    (tmp_path / "audit-dir").mkdir()

    with pytest.raises(actions.ActionError) as caught:
        manager.preview({"action": "tunnel.restart"})

    assert caught.value.status == 500
    assert manager._pending == {}
    assert calls == []