"""Docs gate claims — verify documentation matches actual code."""
from __future__ import annotations

from pathlib import Path



def _make_cfg(tmp_path: Path) -> dict:
    """Return a minimal cfg with safety.readonly_paths."""
    return {
        "safety": {
            "readonly_paths": [],
            "outbound_guard": {"enabled": True},
        },
        "models": {
            "local_ollama_host": "http://127.0.0.1:11434",
            "roster": {
                "dispatcher": {"model": "gemma4:12b"},
                "architect": {"model": "deepseek-r1:14b"},
                "builder": {"model": "qwen3.6:35b-a3b"},
            },
        },
    }


def test_docs_claim_four_stages_is_accurate():
    """Docs claim 4 stages; the code must have them."""
    gate_src = Path("faraday_ops/safety/gate.py").read_text(encoding="utf-8")
    # The four stage markers that docs reference
    for marker in ("D1", "G4", "D2", "D3"):
        assert marker in gate_src, f"Gate code missing stage marker: {marker}"


def test_docs_gate_result_fields_are_accurate():
    """GateResult dataclass has the fields docs claim."""
    from faraday_ops.safety.gate import GateResult

    # Inspect via dataclass fields
    field_names = {f.name for f in GateResult.__dataclass_fields__.values()}
    assert "allowed" in field_names
    assert "reason" in field_names
    assert "stage" in field_names
    assert "needs_approval" in field_names


def test_docs_stage_names_match_code(tmp_path: Path):
    """Verify that the code returns stage strings docs claim."""
    gate_src = Path("faraday_ops/safety/gate.py").read_text(encoding="utf-8")
    # The four stage string values that appear in GateResult constructions
    for stage_name in ("refusal", "protected_path", "outbound", "action_check"):
        assert stage_name in gate_src, f"Gate code missing stage name: {stage_name}"


def test_sandbox_and_approvals_doc_gate_claim(tmp_path: Path):
    """Sandbox & Approvals doc mentions Approval Gates and check_tool_call exists."""
    doc_path = Path("docs/SANDBOX_AND_APPROVALS.md")
    assert doc_path.exists(), "SANDBOX_AND_APPROVALS.md must exist"
    doc_text = doc_path.read_text(encoding="utf-8")
    assert "Approval Gates" in doc_text, "Doc must mention Approval Gates"

    # Verify check_tool_call is importable and callable
    from faraday_ops.safety.gate import check_tool_call
    assert callable(check_tool_call)

    # Run a quick gate call to prove it works end-to-end
    cfg = _make_cfg(tmp_path)
    res = check_tool_call(
        cfg,
        tool="fs_read",
        kind="read",
        arguments={"path": "README.md"},
    )
    assert res.allowed is True


def _readmes() -> list[Path]:
    """README.md always; the public README source only where it exists (the private repo)."""
    found = [Path("README.md")]
    source = Path("tools/public_docs/README.md")
    if source.exists():
        found.append(source)
    return found


def test_readme_says_the_systemd_units_are_optional():
    for readme in _readmes():
        text = readme.read_text(encoding="utf-8")
        assert "deploy/systemd" in text and "optional" in text, readme


def test_readme_names_what_the_gate_covers():
    """Both READMEs name the gate and its boundary with external agent CLIs."""
    for readme in _readmes():
        text = readme.read_text(encoding="utf-8")
        assert "gate" in text.lower(), f"{readme} must mention 'gate'"
        assert "external agent CLI" in text, f"{readme} must mention 'external agent CLI'"
        assert "own permission" in text, f"{readme} must mention 'own permission'"

    arch = Path("ARCHITECTURE.md").read_text(encoding="utf-8")
    assert "faraday_ops/safety/gate.py" in arch, "ARCHITECTURE.md must name faraday_ops/safety/gate.py"


def test_agents_md_has_the_2000_line_rule():
    assert "2,000 lines" in Path("AGENTS.md").read_text(encoding="utf-8")
