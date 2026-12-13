"""Tests for atomic receipt lifecycle and the box review engine."""
from __future__ import annotations

import json
import os
from pathlib import Path


from faraday_ops.box.receipts import (
    list_receipts,
    local_answers_dir,
    new_receipt_id,
    prune_receipts,
    read_local_answer,
    read_receipt,
    receipts_dir,
    write_receipt,
)
from faraday_ops.box.review import run_box_review


# ------------------------------------------------------------------ helpers

def _box_cfg(**overrides):
    cfg = {
        "box": {
            "enabled": True,
            "max_items": 5,
            "max_file_bytes": 1024 * 1024,
            "allow_unsandboxed": True,
            "show_paths": True,
            "store_return": False,
            "return": "findings",
        }
    }
    cfg["box"].update(overrides)
    return cfg


def _write_file(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _valid_findings_raw():
    return json.dumps({
        "findings": [
            {"path": "src/app.py", "kind": "leak", "severity": "high", "description": "Hardcoded credential."}
        ],
        "truncated": False,
    })


# ------------------------------------------------------------------ receipt lifecycle

class TestReceiptLifecycle:
    def test_write_read_roundtrip(self, tmp_path):
        record = {
            "id": "fb-20250101-abc123",
            "ts": "2025-01-01T00:00:00Z",
            "tool": "cli",
            "tool_version": "1.0",
            "event": "review",
            "workspace": "/ws",
            "kind": "review",
            "question_redacted": "check this",
            "items": ["a.py"],
            "seat": "private",
            "provider": "ollama",
            "model": "llama3",
            "sandbox": True,
            "took_s": 1.5,
            "return": "findings",
            "scrub": "",
            "sent_back_sha256": "deadbeef",
            "sent_back_chars": 42,
        }
        path = write_receipt(record, home=tmp_path)
        assert path.is_file()
        mode = path.stat().st_mode & 0o777
        assert mode == 0o600, f"receipt file mode is {oct(mode)}, expected 0o600"

        loaded = read_receipt("fb-20250101-abc123", home=tmp_path)
        assert loaded["id"] == "fb-20250101-abc123"
        assert loaded["tool"] == "cli"
        assert loaded["question_redacted"] == "check this"

    def test_write_with_local_answer(self, tmp_path):
        record = {"id": "fb-20250101-def456", "ts": "2025-01-01T00:00:00Z"}
        answer = {"id": "fb-20250101-def456", "raw": "some prose output"}
        write_receipt(record, home=tmp_path, local_answer=answer)
        loaded = read_local_answer("fb-20250101-def456", home=tmp_path)
        assert loaded["raw"] == "some prose output"
        mode = (local_answers_dir(tmp_path) / "fb-20250101-def456.json").stat().st_mode & 0o777
        assert mode == 0o600

    def test_list_receipts(self, tmp_path):
        for i in range(3):
            write_receipt({"id": f"fb-2025010{i}-aaa", "ts": f"2025-01-0{i}T00:00:00Z"}, home=tmp_path)
        listed = list_receipts(home=tmp_path, limit=10)
        assert len(listed) == 3

    def test_prune_receipts(self, tmp_path):
        write_receipt({"id": "fb-old-000001", "ts": "2020-01-01T00:00:00Z"}, home=tmp_path)
        # Backdate the file so prune sees it as old.
        old_file = receipts_dir(tmp_path) / "2020-01" / "fb-old-000001.json"
        os.utime(old_file, (0, 0))
        removed = prune_receipts(days=90, home=tmp_path)
        assert removed == 1
        assert list_receipts(home=tmp_path) == []

    def test_new_receipt_id_format(self):
        rid = new_receipt_id()
        assert rid.startswith("fb-")
        parts = rid.split("-")
        assert len(parts) == 3
        assert len(parts[2]) == 6
        int(parts[2], 16)  # must be valid hex


# ------------------------------------------------------------------ review engine refusals

class TestReviewRefusals:
    def test_disabled(self, tmp_path):
        cfg = _box_cfg(enabled=False)
        result = run_box_review([], "test", workspace=tmp_path, cfg=cfg, home=tmp_path)
        assert not result.ok
        assert result.refusal == "disabled"

    def test_outside_workspace(self, tmp_path):
        ws = tmp_path / "ws"
        ws.mkdir()
        outside = tmp_path / "outside.txt"
        outside.write_text("secret")
        cfg = _box_cfg()
        result = run_box_review([str(outside)], "check", workspace=ws, cfg=cfg, home=tmp_path)
        assert not result.ok
        assert result.refusal == "outside_workspace"

    def test_too_many(self, tmp_path):
        ws = tmp_path / "ws"
        ws.mkdir()
        files = []
        for i in range(10):
            f = ws / f"file{i}.txt"
            f.write_text("x")
            files.append(str(f))
        cfg = _box_cfg(max_items=3)
        result = run_box_review(files, "check", workspace=ws, cfg=cfg, home=tmp_path)
        assert not result.ok
        assert result.refusal == "too_many"

    def test_too_large(self, tmp_path):
        ws = tmp_path / "ws"
        ws.mkdir()
        big = ws / "big.txt"
        big.write_text("x" * 2048)
        cfg = _box_cfg(max_file_bytes=1024)
        result = run_box_review([str(big)], "check", workspace=ws, cfg=cfg, home=tmp_path)
        assert not result.ok
        assert result.refusal == "too_large"

    def test_no_sandbox(self, tmp_path, monkeypatch):
        ws = tmp_path / "ws"
        ws.mkdir()
        f = ws / "a.txt"
        f.write_text("hello")
        cfg = _box_cfg(allow_unsandboxed=False)
        # Force sandbox unavailable.
        monkeypatch.setattr("faraday_ops.workbench.sandbox.available", lambda: False)
        result = run_box_review([str(f)], "check", workspace=ws, cfg=cfg, home=tmp_path)
        assert not result.ok
        assert result.refusal == "no_sandbox"

    def test_no_local_model(self, tmp_path):
        ws = tmp_path / "ws"
        ws.mkdir()
        f = ws / "a.txt"
        f.write_text("hello")
        cfg = _box_cfg()
        # No seats config -> no local model.
        result = run_box_review([str(f)], "check", workspace=ws, cfg=cfg, home=tmp_path)
        assert not result.ok
        assert result.refusal == "no_local_model"

    def test_non_loopback_base_url_rejected(self):
        from faraday_ops.box.review import is_local_model_host
        assert is_local_model_host("http://127.0.0.1:11434") is True
        assert is_local_model_host("http://localhost:11434") is True
        assert is_local_model_host(None) is True
        assert is_local_model_host("") is True
        assert is_local_model_host("http://192.168.1.5:11434") is False
        assert is_local_model_host("http://192.168.1.5:11434", ["192.168.1.5"]) is True
        assert is_local_model_host("http://evil.example.com") is False
        assert is_local_model_host("http://evil.example.com", ["evil.example.com"]) is True


# ------------------------------------------------------------------ 1-repair ladder

class TestRepairLadder:
    def test_succeeds_on_second_try(self, tmp_path):
        ws = tmp_path / "ws"
        ws.mkdir()
        f = ws / "code.py"
        f.write_text("import os\nprint('hi')\n")
        cfg = _box_cfg()
        calls = []

        def flaky_model(messages):
            calls.append(1)
            if len(calls) == 1:
                return '{"findings": "not a list"}'  # first call: JSON-shaped but invalid
            return _valid_findings_raw()  # second call: valid

        result = run_box_review([str(f)], "review", workspace=ws, cfg=cfg, home=tmp_path, model_fn=flaky_model)
        assert result.ok
        assert len(calls) == 2

    def test_fails_on_second_failure(self, tmp_path):
        ws = tmp_path / "ws"
        ws.mkdir()
        f = ws / "code.py"
        f.write_text("x = 1\n")
        cfg = _box_cfg()
        calls = []

        def bad_model(messages):
            calls.append(1)
            return '{"findings": "not a list"}'  # invalid JSON structure both times

        result = run_box_review([str(f)], "review", workspace=ws, cfg=cfg, home=tmp_path, model_fn=bad_model)
        assert not result.ok
        assert result.refusal == "model_failed"
        assert len(calls) == 2  # exactly 2 attempts, no more

    def test_prose_fails_without_repair(self, tmp_path):
        ws = tmp_path / "ws"
        ws.mkdir()
        f = ws / "code.py"
        f.write_text("x = 1\n")
        cfg = _box_cfg()
        calls = []

        def prose_model(messages):
            calls.append(1)
            return "This is just plain prose, not JSON."

        result = run_box_review([str(f)], "review", workspace=ws, cfg=cfg, home=tmp_path, model_fn=prose_model)
        assert not result.ok
        assert result.refusal == "model_failed"
        assert len(calls) == 1  # prose is never repaired

    def test_local_answer_persisted_on_failure(self, tmp_path):
        ws = tmp_path / "ws"
        ws.mkdir()
        f = ws / "code.py"
        f.write_text("x = 1\n")
        cfg = _box_cfg()

        def bad_model(messages):
            return "prose output"

        result = run_box_review([str(f)], "review", workspace=ws, cfg=cfg, home=tmp_path, model_fn=bad_model)
        assert not result.ok
        assert result.receipt_id is not None
        # Local answer should be stored.
        answer = read_local_answer(result.receipt_id, home=tmp_path)
        assert answer["raw"] == "prose output"


# ------------------------------------------------------------------ show_paths aliasing

class TestShowPaths:
    def test_show_paths_false_aliases(self, tmp_path):
        ws = tmp_path / "ws"
        ws.mkdir()
        f = ws / "app.py"
        f.write_text("secret = 1\n")
        cfg = _box_cfg(show_paths=False)

        def good_model(messages):
            # The model echoes the submitted path; the engine must alias it.
            return json.dumps({
                "findings": [
                    {"path": "app.py", "kind": "leak", "severity": "high", "description": "Hardcoded credential."}
                ],
                "truncated": False,
            })

        result = run_box_review([str(f)], "review", workspace=ws, cfg=cfg, home=tmp_path, model_fn=good_model)
        assert result.ok
        assert result.payload is not None
        findings = result.payload.get("findings", [])
        assert len(findings) == 1
        # The path should be aliased to box://item-1.
        assert findings[0]["path"] == "box://item-1"

    def test_show_paths_true_keeps_paths(self, tmp_path):
        ws = tmp_path / "ws"
        ws.mkdir()
        f = ws / "app.py"
        f.write_text("secret = 1\n")
        cfg = _box_cfg(show_paths=True)

        def good_model(messages):
            return _valid_findings_raw()

        result = run_box_review([str(f)], "review", workspace=ws, cfg=cfg, home=tmp_path, model_fn=good_model)
        assert result.ok
        findings = result.payload.get("findings", [])
        assert findings[0]["path"] == "src/app.py"  # original path kept