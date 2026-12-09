"""Shared jobs.json access for the workbench service and the scheduler."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from faraday_ops.jobs import runner
from faraday_ops.workbench.errors import WorkbenchError


def jobs_file(cfg: dict[str, Any]) -> Path:
    """Return the path to jobs.json, using the same logic as the scheduler."""
    return runner._data_dir(cfg) / "jobs.json"


def load(cfg: dict[str, Any], *, strict: bool = False) -> dict[str, Any]:
    """Load jobs.json as a dict with list values for side_jobs, day_jobs, gpu_exempt.

    When strict=True, raises WorkbenchError(409) if the file is corrupt.
    """
    try:
        doc = runner._load_jobs_doc(cfg, strict=strict)
    except runner.JobsFileCorrupt as exc:
        raise WorkbenchError(409, "jobs_file_corrupt", f"{exc.path} could not be read as JSON; fix or move it, then retry") from exc

    # Ensure the three standard keys are always present as lists.
    result: dict[str, Any] = dict(doc)
    for key in ("side_jobs", "day_jobs", "gpu_exempt"):
        if key not in result:
            result[key] = []
        elif not isinstance(result[key], list):
            result[key] = []
    return result


def save(cfg: dict[str, Any], doc: dict[str, Any]) -> None:
    """Atomically save doc to jobs.json."""
    runner._save_jobs_doc(cfg, doc)