"""D10: Make tab editable outputs (briefs, drafts, documents, dashboards) with revision history and safe previews."""
from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops.workbench.make_outputs import (
    create_output,
    get_output,
    list_outputs,
    list_revisions,
    render_output_preview,
    update_output,
)


def test_make_outputs_crud_revisions_and_xss_safe_preview(tmp_path: Path):
    cfg = {"paths": {"data_dir": str(tmp_path)}}

    out = create_output(
        cfg,
        kind="brief",
        title="Weekly Ops Brief",
        content="# Weekly Summary\n- All checks green\n",
        source_job_id="job-1",
    )
    assert out["id"]
    assert out["kind"] == "brief"
    assert out["version"] == 1

    # Update saves revision 1 in history and increments version
    updated = update_output(
        cfg,
        out["id"],
        content="# Weekly Summary\n- Updated with <script>alert(1)</script> note\n",
        title="Weekly Ops Brief v2",
    )
    assert updated["version"] == 2
    assert updated["title"] == "Weekly Ops Brief v2"

    revs = list_revisions(cfg, out["id"])
    assert len(revs) == 1
    assert revs[0]["version"] == 1
    assert "All checks green" in revs[0]["content"]

    fetched = get_output(cfg, out["id"])
    assert fetched is not None and fetched["version"] == 2

    # Preview escapes untrusted HTML/script tags safely
    preview = render_output_preview(fetched)
    assert "<script>" not in preview["html"]
    assert "&lt;script&gt;" in preview["html"]
    assert "Weekly Summary" in preview["html"]

    # Invalid kind is rejected
    with pytest.raises(ValueError, match="kind"):
        create_output(cfg, kind="executable", title="Bad", content="rm -rf")

    # List filters by kind
    create_output(cfg, kind="dashboard", title="KPI Board", content='{"metrics": [{"label": "Tasks", "value": 4}]}')
    assert len(list_outputs(cfg)) == 2
    assert len(list_outputs(cfg, kind="dashboard")) == 1
