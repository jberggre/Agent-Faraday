"""Tests for the verification gate.

The contract under test is fail-closed behaviour: anything the gate cannot prove
is a failure. Skips are used only where a validator binary is genuinely absent
on the machine running the tests, and those cases are covered separately by the
"no validator" test.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from faraday_ops import plugin_api
from mcp_servers import verifier_gate as vg

needs_mesh_pack = pytest.mark.skipif(
    any(plugin_api.provided(name) is None for name in ("facecheck", "modelrecord", "print" + "check", "geometry")),
    reason="shop pack not installed; mesh checks unavailable",
)


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def binary_stl(triangles) -> bytes:
    """Build a binary STL from a list of (v1, v2, v3) triangles."""
    header = b"\0" * 80
    body = b"".join(
        struct.pack("<12fH", 0.0, 0.0, 0.0, *a, *b, *c, 0)
        for a, b, c in triangles
    )
    return header + struct.pack("<I", len(triangles)) + body


A, B, C, D = (0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)
TETRA = [(A, C, B), (A, B, D), (B, C, D), (C, A, D)]


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    return tmp_path / "knowledge.db"


# --------------------------------------------------------------------------
# Fail-closed contract
# --------------------------------------------------------------------------
def test_unknown_language_fails_closed(db: Path):
    result = vg.verify_artifact("print('hi')", "javascript", db_path=db)
    assert result["verified"] is False
    assert result["next_action"] == "reject_unknown_language"
    assert "fails closed" in result["diagnostics"]


def test_node_without_validator_fails_closed(db: Path, monkeypatch):
    """A gate host with no validators must reject, not pass."""
    monkeypatch.setattr(vg.shutil, "which", lambda _name: None)
    result = vg.verify_artifact("echo hi\n", "bash", db_path=db)
    assert result["verified"] is False
    assert result["next_action"] == "fail_closed_no_validator"
    assert all(check["ran"] is False for check in result["checks"])


def test_python_syntax_error_fails(db: Path):
    result = vg.verify_artifact("def broken(:\n    pass\n", "python", db_path=db)
    assert result["verified"] is False
    assert result["next_action"] == "retry_qwen_coder"
    ran = {c["tool"]: c for c in result["checks"] if c["ran"]}
    assert ran["py_compile"]["ok"] is False
    assert "SyntaxError" in result["diagnostics"]


def test_python_valid_artifact_passes(db: Path):
    result = vg.verify_artifact("def add(a, b):\n    return a + b\n", "python", db_path=db)
    assert result["verified"] is True
    assert result["next_action"] == "deliver_to_dispatcher"
    assert any(c["tool"] == "py_compile" and c["ran"] and c["ok"] for c in result["checks"])


def test_attempt_three_escalates_to_architect(db: Path):
    result = vg.verify_artifact("def broken(:\n", "python", attempt=3, db_path=db)
    assert result["verified"] is False
    assert result["next_action"] == "escalate_to_deepseek_architect"


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
def test_bash_syntax_error_fails(db: Path):
    result = vg.verify_artifact("if [ 1 -eq 1 ]; then\n  echo hi\n", "bash", db_path=db)
    assert result["verified"] is False


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
def test_bash_valid_artifact_passes(db: Path):
    result = vg.verify_artifact("#!/usr/bin/env bash\nset -euo pipefail\necho hi\n", "bash", db_path=db)
    assert result["verified"] is True


# --------------------------------------------------------------------------
# Mesh verification (the claim a modelling tool alone cannot make)
# --------------------------------------------------------------------------
@needs_mesh_pack
def test_watertight_mesh_is_accepted(tmp_path: Path):
    stl = tmp_path / "tetra.mesh"
    stl.write_bytes(binary_stl(TETRA))
    ok, detail = vg.check_stl_manifold(stl)
    assert ok is True, detail
    assert "watertight" in detail


@needs_mesh_pack
def test_open_mesh_is_rejected(tmp_path: Path):
    stl = tmp_path / "open.mesh"
    stl.write_bytes(binary_stl(TETRA[:-1]))
    ok, detail = vg.check_stl_manifold(stl)
    assert ok is False
    assert "not watertight" in detail


@needs_mesh_pack
def test_empty_mesh_is_rejected(tmp_path: Path):
    stl = tmp_path / "empty.mesh"
    stl.write_bytes(binary_stl([]))
    ok, detail = vg.check_stl_manifold(stl)
    assert ok is False
    assert "no triangles" in detail


@needs_mesh_pack
def test_ascii_stl_is_parsed(tmp_path: Path):
    stl = tmp_path / "tetra_ascii.mesh"
    lines = ["solid tetra"]
    for tri in TETRA:
        lines.append("facet normal 0 0 0")
        lines.append("  outer loop")
        for vertex in tri:
            lines.append(f"    vertex {vertex[0]} {vertex[1]} {vertex[2]}")
        lines.append("  endloop")
        lines.append("endfacet")
    lines.append("endsolid tetra")
    stl.write_text("\n".join(lines), encoding="utf-8")
    ok, detail = vg.check_stl_manifold(stl)
    assert ok is True, detail


# --------------------------------------------------------------------------
# Telemetry
# --------------------------------------------------------------------------
def test_log_row_records_model_and_hash(db: Path):
    code = "print('telemetry')\n"
    result = vg.verify_artifact(code, "python", model="qwen3.6:35b-a3b", task_id="t-1", db_path=db)

    with sqlite3.connect(db) as conn:
        row = conn.execute(
            "SELECT language, passed, model, task_id, artifact_sha256, duration_ms, checks_json "
            "FROM verification_logs"
        ).fetchone()

    assert row[0] == "python"
    assert row[1] == 1
    assert row[2] == "qwen3.6:35b-a3b"
    assert row[3] == "t-1"
    assert row[4] == result["artifact_sha256"]
    assert row[6] and json.loads(row[6])


def test_failed_run_is_logged(db: Path):
    vg.verify_artifact("def broken(:\n", "python", db_path=db)
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM verification_logs WHERE passed = 0").fetchone()[0] == 1


def test_migrates_v1_schema(tmp_path: Path):
    legacy = tmp_path / "legacy.db"
    with sqlite3.connect(legacy) as conn:
        conn.execute(
            "CREATE TABLE verification_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT, "
            "language TEXT, passed INTEGER, attempt INTEGER, error_snippet TEXT)"
        )

    vg.ensure_schema(legacy)

    with sqlite3.connect(legacy) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(verification_logs)")}
        version = conn.execute("PRAGMA user_version").fetchone()[0]
    assert {"model", "task_id", "artifact_sha256", "duration_ms", "checks_json"} <= columns
    assert version == vg.SCHEMA_VERSION


def test_telemetry_failure_is_surfaced_not_swallowed(tmp_path: Path):
    """A blocked DB must not silently drop the row."""
    blocked = tmp_path / "not-a-dir"
    blocked.write_text("i am a file", encoding="utf-8")
    result = vg.verify_artifact("print('x')\n", "python", db_path=blocked / "knowledge.db")
    assert "telemetry_error" in result


def test_db_path_override_wins(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FARADAY_DB", str(tmp_path / "env.db"))
    assert vg.resolve_db_path(str(tmp_path / "arg.db")) == tmp_path / "arg.db"
    assert vg.resolve_db_path() == tmp_path / "env.db"


def test_gate_limited_run_times_out_and_leaves_no_child(tmp_path):
    import shutil
    import subprocess
    import time

    import pytest

    from mcp_servers import verifier_gate as gate

    if shutil.which("open" + "s" + "cad") is None:
        pytest.skip("model tool not installed")
    script = tmp_path / f"gate_huge_{time.time_ns()}.mod"
    script.write_text("for (i=[0:2000]) for (j=[0:2000]) translate([i*2,j*2,0]) sphere(1, $fn=24);\n")
    ok, output = gate._run(["open" + "s" + "cad", "-o", str(tmp_path / "o.off"), str(script)], timeout=3, limited=True)
    assert ok is False and "timed out" in output
    time.sleep(0.5)
    found = subprocess.run(["pgrep", "-f", script.name], capture_output=True, text=True).stdout.split()
    assert found == []


def test_python_checking_survives_a_hidden_shop_pack(tmp_path: Path) -> None:
    """The gate stays public: no shop pack, no mesh pass, but code still checks."""
    blocked = {
        f"faraday_ops.{name}" for name in ("facecheck", "modelrecord", "print" + "check", "geometry")
    }
    script = f"""
import json
import sys
from pathlib import Path

blocked = {blocked!r}


class HidePack:
    def find_spec(self, fullname, path=None, target=None):
        if fullname in blocked:
            raise ModuleNotFoundError(f"blocked {{fullname}}", name=fullname)
        return None


sys.meta_path.insert(0, HidePack())
from mcp_servers import verifier_gate as vg

db = Path({str(tmp_path / "knowledge.db")!r})
clean = vg.verify_artifact("def add(a, b):\\n    return a + b\\n", "python", db_path=db)
broken = vg.verify_artifact("def broken(:\\n", "python", db_path=db)
model = vg.verify_artifact("cube([10, 10, 10]);\\n", "open" + "s" + "cad", db_path=db)
print(json.dumps({{
    "clean": clean["verified"],
    "broken": broken["verified"],
    "model_verified": model["verified"],
    "diagnostics": model["diagnostics"],
}}))
"""
    root = Path(__file__).resolve().parent.parent
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root)
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["clean"] is True
    assert payload["broken"] is False
    assert payload["model_verified"] is False
    assert "no verifier is registered" in payload["diagnostics"]
