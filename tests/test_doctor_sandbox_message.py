"""`faraday doctor` must say that build runs refuse without a sandbox on Linux."""
from __future__ import annotations

import sys

import faraday_ops.doctor as doctor
import faraday_ops.workbench.sandbox as sandbox


def test_linux_without_sandbox_says_builds_refuse(monkeypatch) -> None:
    monkeypatch.setattr(sandbox, "available", lambda: False)
    monkeypatch.setattr(sandbox, "diagnose", lambda: (False, "bwrap not found"))
    monkeypatch.setattr(sys, "platform", "linux")

    ok, message = doctor.check_sandbox({})

    assert ok is False
    assert "bwrap not found" in message
    assert "Build runs refuse to start" in message
    assert "tools/fix_sandbox.sh" in message


def test_other_platforms_keep_the_short_message(monkeypatch) -> None:
    monkeypatch.setattr(sandbox, "available", lambda: False)
    monkeypatch.setattr(sandbox, "diagnose", lambda: (False, "bwrap not found"))
    monkeypatch.setattr(sys, "platform", "darwin")

    ok, message = doctor.check_sandbox({})

    assert ok is False
    assert message == "no usable sandbox: bwrap not found"


def test_a_usable_sandbox_is_unchanged(monkeypatch) -> None:
    monkeypatch.setattr(sandbox, "available", lambda: True)

    ok, message = doctor.check_sandbox({})

    assert ok is True
    assert message == "bubblewrap sandbox usable"


def test_macos_doctor_fix_has_no_apt(monkeypatch) -> None:
    monkeypatch.setattr(sandbox, "available", lambda: False)
    monkeypatch.setattr(sandbox, "diagnose", lambda: (False, "bwrap not found"))
    monkeypatch.setattr(sys, "platform", "darwin")

    result = doctor.run_doctor({}, probes={"sandbox": lambda: (False, "bwrap not found")})
    sandbox_entry = next(c for c in result["checks"] if c["name"] == "sandbox")

    assert "sandbox-exec" in sandbox_entry["fix"]
    assert "apt" not in sandbox_entry["fix"]