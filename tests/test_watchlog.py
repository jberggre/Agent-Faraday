"""The live watch log: private, atomic, sanitized and redacted."""
from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from faraday_ops import offload, watchlog


def _cfg(tmp_path: Path, **node) -> dict:
    root = {
        "enabled": True,
        "cwd_roots": [str(tmp_path)],
        "providers": [
            {
                "name": "fake",
                "mode": "batch",
                "command": ["python", "-c", "print(1)", "{prompt}"],
            }
        ],
    }
    root.update(node)
    return {"data_dir": str(tmp_path / "data"), "offload": root}


def test_config_defaults_unknown_values_and_explicit_settings() -> None:
    assert watchlog.mode({}) == "off"
    assert watchlog.mode({"offload": {"watch": "log"}}) == "log"
    assert watchlog.mode({"offload": {"watch": "window"}}) == "window"
    assert watchlog.mode({"offload": {"watch": "tmux"}}) == "off"
    assert watchlog.linger_s({}) == 20
    assert watchlog.linger_s({"offload": {"watch_linger_s": 3}}) == 3
    assert watchlog.linger_s({"offload": {"watch_linger_s": "junk"}}) == 20
    assert watchlog.max_windows({}) == 4
    assert watchlog.max_windows({"offload": {"watch_max_windows": 2}}) == 2
    assert watchlog.max_windows({"offload": {"watch_max_windows": "junk"}}) == 4


def test_create_is_atomic_private_and_names_the_provider(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    seen: list[int] = []
    real_open = os.open

    def spy(path, flags, *args, **kwargs):
        seen.append(flags)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(watchlog.os, "open", spy)

    log = watchlog.create(_cfg(tmp_path, watch="log"), "fake", "Fix the failing test")

    assert log.path.parent == tmp_path / "data" / "watch"
    assert "-fake-" in log.path.name and log.path.name.endswith(".log")
    assert stat.S_IMODE(log.path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(log.path.stat().st_mode) == 0o600
    assert seen and all(
        flag & os.O_EXCL and flag & os.O_CREAT and flag & os.O_NOFOLLOW for flag in seen
    )
    header = log.path.read_text(encoding="utf-8")
    assert "fake" in header and "Fix the failing test" in header
    assert "started=" in header


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_symlinked_directory_and_file_are_refused(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "watch").symlink_to(outside, target_is_directory=True)
    with pytest.raises(watchlog.WatchLogError, match="symlink"):
        watchlog.create(_cfg(tmp_path, watch="log"), "fake", "hello")

    (tmp_path / "data" / "watch").unlink()
    target = tmp_path / "target.log"
    target.write_text("keep", encoding="utf-8")
    link = tmp_path / "data" / "watch" / "linked.log"
    link.parent.mkdir()
    link.symlink_to(target)
    with pytest.raises(watchlog.WatchLogError, match="symlink"):
        watchlog.create_at(link, _cfg(tmp_path), "fake", "hello")
    assert target.read_text(encoding="utf-8") == "keep"


def test_sanitizer_removes_osc_ansi_and_controls_and_clamps_the_title() -> None:
    assert watchlog.sanitize("\x1b]0;borrowed-shell\x07Fix the \x1b[31mthing\x1b[0m") == (
        "Fix the thing"
    )
    assert watchlog.sanitize("a\x00\x01\x7f\x85b") == "ab"
    assert watchlog.sanitize("one\r\ntwo\tthree") == "one two three"
    assert len(watchlog.sanitize("x" * 10_000)) == 60
    assert "\n" not in watchlog.clean_line("a\nb\x1b[2Jc")


def test_redaction_imports_the_offload_secret_list(tmp_path: Path, monkeypatch) -> None:
    secrets = tmp_path / "secrets.env"
    secrets.write_text("FAKE_API_KEY=sk_live_fake_123\n", encoding="utf-8")
    cfg = _cfg(tmp_path, secrets_file=str(secrets))
    line = "using sk_live_fake_123 and customer-question"

    redacted = watchlog.redact(line, cfg, prompt="customer-question", env={})

    assert "sk_live_fake_123" not in redacted
    assert "customer-question" not in redacted
    assert "[redacted]" in redacted

    monkeypatch.setattr(offload, "sensitive_values", lambda *a, **k: ["SPYSECRET"])
    assert watchlog.redact("SPYSECRET", cfg, prompt="x", env={}) == "[redacted]"


def test_store_prompt_false_never_writes_the_body(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "data"))
    cfg = _cfg(tmp_path, watch="log", store_prompt=False)
    body = "Fix the failing test. " + ("detail " * 30) + "CUSTOMER-SECRET-PHRASE"
    log = watchlog.create(cfg, "fake", body, prompt=body)
    log.append("helper output\n")
    log.finish({"exit_code": 0, "duration_ms": 1200})

    text = log.path.read_text(encoding="utf-8")
    assert "CUSTOMER-SECRET-PHRASE" not in text
    assert "helper output" in text
    assert text.rstrip().endswith("[faraday: exit=0 duration=1.20]")
