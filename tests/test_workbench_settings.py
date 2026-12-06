from __future__ import annotations

import pytest

from faraday_ops.workbench.errors import WorkbenchError
from faraday_ops.workbench.settings import (
    CONFIRM_APPLY,
    CONFIRM_REVERT,
    SettingsService,
)
from faraday_ops.workbench.store import WorkbenchStore

CONFIG = """# a comment that must survive
models:
  local_ollama_host: "http://127.0.0.1:11434"
  roster:
    dispatcher:
      model: "gemma:12b"
      keep_alive: "24h"
      temperature: 0.3
      context_tokens: 65536
    architect:
      model: "deepseek:14b"
      keep_alive: "5m"
      temperature: 0.2
      context_tokens: 16384
    builder:
      model: "qwen:35b"
      keep_alive: "5m"
      temperature: 0.1
      context_tokens: 65536
    embedder:
      model: "nomic-embed-text"
offload:
  enabled: true
  max_runs_per_day: 20
  parallel:
    max_parallel: 3
  chain: ["gemini", "qwen"]
  providers:
    - name: "gemini"
    - name: "qwen"
  cwd_roots: ["."]
  secrets_file: "~/.config/faraday/secrets.env"
worker:
  interval: "15min"
  max_actions_per_tick: 3
  max_gpu_c: 78
harness:
  mode: "build"
  perms: "smart"
  max_steps: 25
  runtime_minutes: 40
personas:
  nebula:
    aesthetic:
      primary_color: "#FF6B1A"
      secondary_color: "#00A3FF"
  sparky:
    aesthetic:
      primary_color: "#FF6B1A"
      secondary_color: "#00A3FF"
hud_evolution:
  surfaces:
    workstation: "dual"
    kiosk: "portal"
    phone: "edge"
control:
  snapshot_interval_s: 3
  max_chat_sessions: 3
  chat_approval_timeout_s: 120
  rate_limit_per_min: 120
  max_body_bytes: 1048576
api_token: "do-not-leak-this-value"
"""


def service(tmp_path, **kwargs):
    path = tmp_path / "config.yaml"
    path.write_text(CONFIG, encoding="utf-8")
    return (
        SettingsService(
            path,
            store=WorkbenchStore(tmp_path / "workbench.db"),
            revisions_dir=tmp_path / "revisions",
            **kwargs,
        ),
        path,
    )


def test_schema_and_read_redact_secret_values(tmp_path):
    item, _ = service(tmp_path)
    schema = item.schema()
    assert {section["id"] for section in schema["sections"]} >= {
        "models",
        "routing",
        "daemons",
        "hud",
        "control",
        "workspaces",
    }
    read = item.read()
    rendered = repr(read)
    assert "do-not-leak-this-value" not in rendered
    assert "api_token" in read["secrets"]
    assert read["values"]["offload.max_runs_per_day"] == 20
    assert "<redacted>" in read["raw"]


def test_validate_accepts_nested_patch_and_refuses_unknown_or_invalid(tmp_path):
    item, _ = service(tmp_path)
    accepted = item.validate({"offload": {"max_runs_per_day": 5}})
    assert accepted["patch"] == {"offload.max_runs_per_day": 5}
    with pytest.raises(WorkbenchError) as exc:
        item.validate({"offload.max_runs_per_day": 5, "arbitrary": True})
    assert exc.value.code == "unknown_setting"
    with pytest.raises(WorkbenchError):
        item.validate({"offload.max_runs_per_day": -1})
    with pytest.raises(WorkbenchError):
        item.validate({"models.local_ollama_host": "file:///tmp/socket"})
    with pytest.raises(WorkbenchError):
        item.validate({"offload.chain": ["not-a-provider"]})


def test_a_missing_nested_setting_is_added_without_duplicating_its_parent(tmp_path):
    item, path = service(tmp_path)
    path.write_text(CONFIG.replace('    phone: "edge"\n', ""), encoding="utf-8")
    preview = item.preview({"hud_evolution.surfaces.phone": "edge"})
    assert "+    phone: edge" in preview["diff"]
    assert "+  surfaces:" not in preview["diff"]


def test_invalid_preview_writes_nothing(tmp_path):
    item, path = service(tmp_path)
    before = path.read_bytes()
    with pytest.raises(WorkbenchError):
        item.preview({"harness.max_steps": 1000})
    assert path.read_bytes() == before


def test_preview_apply_requires_confirmation_and_writes_a_revision(tmp_path):
    item, path = service(tmp_path)
    preview = item.preview({"offload.max_runs_per_day": 7, "harness.max_steps": 30})
    assert preview["confirm"] == CONFIRM_APPLY
    assert "max_runs_per_day: 20" in preview["diff"]
    assert "max_runs_per_day: 7" in preview["diff"]
    assert "# a comment that must survive" in path.read_text()
    with pytest.raises(WorkbenchError) as exc:
        item.apply(preview["preview_id"], "wrong")
    assert exc.value.code == "confirmation_mismatch"
    # A mismatched confirmation consumes the single-use preview.
    with pytest.raises(WorkbenchError):
        item.apply(preview["preview_id"], CONFIRM_APPLY)

    second = item.preview({"offload.max_runs_per_day": 7, "harness.max_steps": 30})
    applied = item.apply(second["preview_id"], CONFIRM_APPLY)
    assert applied["values"]["offload.max_runs_per_day"] == 7
    assert applied["values"]["harness.max_steps"] == 30
    assert "# a comment that must survive" in path.read_text()
    assert item.read()["values"]["offload.max_runs_per_day"] == 7
    revisions = item.revisions()["revisions"]
    assert len(revisions) == 1
    assert revisions[0]["applied"] is True
    assert "max_runs_per_day: 20" in revisions[0]["diff"]


def test_revert_restores_the_previous_bytes(tmp_path):
    item, path = service(tmp_path)
    original = path.read_bytes()
    preview = item.preview({"worker.interval": "30min"})
    item.apply(preview["preview_id"], CONFIRM_APPLY)
    assert path.read_bytes() != original
    revision = item.revisions()["revisions"][0]
    with pytest.raises(WorkbenchError):
        item.revert(revision["id"], "wrong")
    restored = item.revert(revision["id"], CONFIRM_REVERT)
    assert path.read_bytes() == original
    assert restored["values"]["worker.interval"] == "15min"


def test_stale_preview_refuses_if_config_changed(tmp_path):
    item, path = service(tmp_path)
    preview = item.preview({"worker.max_gpu_c": 70})
    path.write_text(path.read_text() + "\n# external edit\n", encoding="utf-8")
    with pytest.raises(WorkbenchError) as exc:
        item.apply(preview["preview_id"], CONFIRM_APPLY)
    assert exc.value.code == "settings_changed"


def test_expired_preview_is_refused(tmp_path):
    now = [100.0]
    item, _ = service(tmp_path, ttl_s=10, clock=lambda: now[0])
    preview = item.preview({"worker.max_gpu_c": 70})
    now[0] += 11
    with pytest.raises(WorkbenchError) as exc:
        item.apply(preview["preview_id"], CONFIRM_APPLY)
    assert exc.value.code == "preview_expired"


def test_a_failed_write_leaves_the_config_byte_identical(tmp_path, monkeypatch):
    item, path = service(tmp_path)
    before = path.read_bytes()
    preview = item.preview({"worker.max_gpu_c": 70})
    monkeypatch.setattr(
        item,
        "_atomic_write",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("disk full")),
    )
    with pytest.raises(WorkbenchError) as exc:
        item.apply(preview["preview_id"], CONFIRM_APPLY)
    assert exc.value.code == "settings_write_failed"
    assert path.read_bytes() == before
    assert item.revisions()["revisions"] == []


def test_secret_value_is_absent_from_every_response_and_diff(tmp_path):
    item, _ = service(tmp_path)
    preview = item.preview({"control.rate_limit_per_min": 90})
    assert "do-not-leak-this-value" not in repr(preview)
    applied = item.apply(preview["preview_id"], CONFIRM_APPLY)
    assert "do-not-leak-this-value" not in repr(applied)
    assert "do-not-leak-this-value" not in repr(item.read())
    assert "do-not-leak-this-value" not in repr(item.revisions())
