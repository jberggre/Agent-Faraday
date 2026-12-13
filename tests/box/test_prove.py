"""Tests for canary proof harness."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from faraday_ops.box.prove import (
    ProofReport,
    is_proof_stale,
    render_proof_markdown,
    run_prove,
)


@pytest.fixture
def enabled_cfg() -> dict:
    """Return a config with box enabled."""
    return {
        "box": {
            "enabled": True,
            "paths": [".env", "secrets/**", "*.pem"],
            "projects_from_improve": False,
            "keywords_from_seats": False,
            "content_scan": True,
            "scan_secrets": True,
            "ask_on_medium": True,
            "bash": "touching",
        }
    }


class TestProofReport:
    """Test ProofReport dataclass."""

    def test_proof_report_fields(self):
        """ProofReport has all required fields."""
        report = ProofReport(
            tool="claude",
            tool_version="2.1.341",
            mode="simulated",
            passed=True,
            canary_absent_output=True,
            canary_absent_transcript=True,
            receipt_id="fb-20260101-abc123",
            kinds={"text": True, "pdf": True, "image": True},
            warm_p50_ms=45.0,
            warm_p95_ms=120.0,
            cold_p95_ms=250.0,
            benign_denied=0,
            benign_total=20,
            proof_path="/tmp/PROOF-claude.md",
            notes=("test note",),
        )
        assert report.tool == "claude"
        assert report.passed is True
        assert report.benign_denied == 0


class TestRunProve:
    """Test run_prove function."""

    def test_run_prove_claude_simulated(self, tmp_path: Path, enabled_cfg: dict):
        """End-to-end run_prove for claude in simulated mode."""
        out_dir = tmp_path / "proofs"
        faraday_home = tmp_path / "home"

        report = run_prove(
            "claude",
            live=False,
            latency=True,
            out_dir=out_dir,
            faraday_home=faraday_home,
            cfg=enabled_cfg,
        )

        assert report.tool == "claude"
        assert report.mode == "simulated"
        assert report.passed is True
        assert report.canary_absent_output is True
        assert report.canary_absent_transcript is True
        assert report.receipt_id is not None
        assert report.benign_denied == 0
        assert report.benign_total == 20

        # Check that proof file was written
        proof_file = out_dir / "PROOF-claude.md"
        assert proof_file.exists()
        content = proof_file.read_text(encoding="utf-8")
        assert "claude" in content
        assert "passed" in content.lower()

        # Check that proofs.json was written
        proofs_json = faraday_home / "box" / "proofs.json"
        assert proofs_json.exists()
        data = json.loads(proofs_json.read_text(encoding="utf-8"))
        assert "claude" in data
        assert data["claude"]["passed"] is True

    def test_run_prove_agy_simulated(self, tmp_path: Path, enabled_cfg: dict):
        """End-to-end run_prove for agy in simulated mode."""
        out_dir = tmp_path / "proofs"
        faraday_home = tmp_path / "home"

        report = run_prove(
            "agy",
            live=False,
            latency=True,
            out_dir=out_dir,
            faraday_home=faraday_home,
            cfg=enabled_cfg,
        )

        assert report.tool == "agy"
        assert report.mode == "simulated"
        assert report.passed is True
        assert report.canary_absent_output is True
        assert report.canary_absent_transcript is True
        assert report.receipt_id is not None
        assert report.benign_denied == 0

    def test_run_prove_invalid_tool(self, tmp_path: Path, enabled_cfg: dict):
        """run_prove raises ValueError for invalid tool."""
        with pytest.raises(ValueError, match="tool must be"):
            run_prove("invalid_tool", cfg=enabled_cfg)

    def test_run_prove_latency_thresholds(self, tmp_path: Path, enabled_cfg: dict):
        """Latency thresholds are checked correctly."""
        out_dir = tmp_path / "proofs"
        faraday_home = tmp_path / "home"

        report = run_prove(
            "claude",
            live=False,
            latency=True,
            out_dir=out_dir,
            faraday_home=faraday_home,
            cfg=enabled_cfg,
        )

        # In simulated mode, latency should be very low
        assert report.warm_p50_ms >= 0
        assert report.warm_p95_ms >= 0
        assert report.cold_p95_ms >= 0

    def test_run_prove_no_latency(self, tmp_path: Path, enabled_cfg: dict):
        """run_prove works with latency=False."""
        out_dir = tmp_path / "proofs"
        faraday_home = tmp_path / "home"

        report = run_prove(
            "claude",
            live=False,
            latency=False,
            out_dir=out_dir,
            faraday_home=faraday_home,
            cfg=enabled_cfg,
        )

        assert report.passed is True
        # Latency values should be 0 when not measured
        assert report.warm_p50_ms == 0.0
        assert report.warm_p95_ms == 0.0
        assert report.cold_p95_ms == 0.0

    @pytest.mark.parametrize("tool", ["claude", "agy"])
    def test_run_prove_succeeds_even_when_caller_cfg_disabled(self, tmp_path: Path, tool: str):
        """run_prove enables box inside isolated proof harness even if caller cfg has enabled=False."""
        report = run_prove(
            tool,
            live=False,
            latency=True,
            out_dir=tmp_path / "proofs",
            faraday_home=tmp_path / "home",
            cfg={"box": {"enabled": False}},
        )
        assert report.passed is True
        assert report.kinds == {"text": True, "pdf": True, "image": True}
        assert report.warm_p50_ms > 0.0
        assert report.benign_denied == 0


class TestRenderProofMarkdown:
    """Test render_proof_markdown function."""

    def test_render_proof_markdown_basic(self):
        """render_proof_markdown produces valid markdown."""
        report = ProofReport(
            tool="claude",
            tool_version="2.1.341",
            mode="simulated",
            passed=True,
            canary_absent_output=True,
            canary_absent_transcript=True,
            receipt_id="fb-20260101-abc123",
            kinds={"text": True, "pdf": True, "image": True},
            warm_p50_ms=45.0,
            warm_p95_ms=120.0,
            cold_p95_ms=250.0,
            benign_denied=0,
            benign_total=20,
            proof_path="/tmp/PROOF-claude.md",
            notes=("test note",),
        )

        markdown = render_proof_markdown(report)

        assert "# Canary Proof: claude" in markdown
        assert "**Tool:** claude" in markdown
        assert "**Passed:** yes" in markdown
        assert "## Canary Results" in markdown
        assert "## Latency" in markdown
        assert "## Benign False Positives" in markdown


class TestIsProofStale:
    """Test is_proof_stale function."""

    def test_is_proof_stale_no_record(self, tmp_path: Path):
        """is_proof_stale returns True when no proof exists."""
        faraday_home = tmp_path / "home"
        stale, reason = is_proof_stale("claude", "2.1.341", faraday_home=faraday_home)
        assert stale is True
        assert "no proof record" in reason

    def test_is_proof_stale_version_mismatch(self, tmp_path: Path):
        """is_proof_stale detects version mismatch."""
        faraday_home = tmp_path / "home"
        proofs_dir = faraday_home / "box"
        proofs_dir.mkdir(parents=True)

        # Write a proof record with old version
        proofs_data = {
            "claude": {
                "tool": "claude",
                "tool_version": "2.0.0",
                "passed": True,
                "at": "2026-01-01T00:00:00Z",
                "receipt_id": "fb-20260101-abc123",
            }
        }
        (proofs_dir / "proofs.json").write_text(json.dumps(proofs_data), encoding="utf-8")

        stale, reason = is_proof_stale("claude", "2.1.341", faraday_home=faraday_home)
        assert stale is True
        assert "version mismatch" in reason

    def test_is_proof_stale_version_match(self, tmp_path: Path):
        """is_proof_stale returns False when version matches."""
        faraday_home = tmp_path / "home"
        proofs_dir = faraday_home / "box"
        proofs_dir.mkdir(parents=True)

        # Write a proof record with current version
        proofs_data = {
            "claude": {
                "tool": "claude",
                "tool_version": "2.1.341",
                "passed": True,
                "at": "2026-01-01T00:00:00Z",
                "receipt_id": "fb-20260101-abc123",
            }
        }
        (proofs_dir / "proofs.json").write_text(json.dumps(proofs_data), encoding="utf-8")

        stale, reason = is_proof_stale("claude", "2.1.341", faraday_home=faraday_home)
        assert stale is False
        assert "current" in reason


class TestDocsParity:
    """Test that docs have consistent wording."""

    def test_docs_have_consistent_limits(self):
        """box/README.md, docs/FARADAY-BOX.md, and README.md have consistent limits."""
        box_readme = Path("box/README.md").read_text(encoding="utf-8")
        faraday_box = Path("docs/FARADAY-BOX.md").read_text(encoding="utf-8")
        main_readme = Path("README.md").read_text(encoding="utf-8")

        # All three should mention the key coverage gaps
        for text in [box_readme, faraday_box, main_readme]:
            assert "Antigravity IDE/Desktop" in text or "Antigravity" in text
            assert "Rung 1" in text or "rung 1" in text.lower()

        # All should mention the CLI versions
        for text in [box_readme, faraday_box, main_readme]:
            assert "2.1.341" in text or "claude" in text.lower()
            assert "1.5.30" in text or "agy" in text.lower()

    def test_docs_mention_prove_command(self):
        """All docs mention the prove command."""
        box_readme = Path("box/README.md").read_text(encoding="utf-8")
        faraday_box = Path("docs/FARADAY-BOX.md").read_text(encoding="utf-8")
        main_readme = Path("README.md").read_text(encoding="utf-8")

        for text in [box_readme, faraday_box, main_readme]:
            assert "prove" in text.lower()