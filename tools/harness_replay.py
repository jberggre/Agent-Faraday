#!/usr/bin/env python3
"""Replay saved failures and known-good commits through the plan gates.

The README says the gates' catch rate and false-alarm rate are not measured.
This tool measures them: every case in the YAML corpus is prepared in a fresh
clone (commit checkout or patch apply) and run through the gates, then the
verdict is compared with what the case expects.

    python tools/harness_replay.py --cases cases.yaml --work /tmp/replay

Exit code is 0 when every case's verdict matches its expectation, 1 otherwise.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import yaml

GATE_NAMES = ("red", "integrity", "regressions", "lint", "node")


def load_cases(path: Path) -> list[dict]:
    """Read and validate a YAML case file. Raises ValueError naming the bad case."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"{path}: not valid YAML: {exc}") from exc
    if not isinstance(data, list):
        raise ValueError(f"{path}: expected a list of cases, got {type(data).__name__}")
    cases: list[dict] = []
    for i, case in enumerate(data):
        if not isinstance(case, dict):
            raise ValueError(f"{path}: case {i} is not a mapping")
        cid = case.get("id")
        if not cid or not isinstance(cid, str):
            raise ValueError(f"{path}: case {i} has no string id")
        for key in ("repo", "base", "expect"):
            if key not in case:
                raise ValueError(f"{path}: case '{cid}' is missing '{key}'")
        has_commit = "commit" in case
        has_patch = "patch" in case
        if has_commit and has_patch:
            raise ValueError(f"{path}: case '{cid}' has both commit and patch; exactly one is required")
        if not has_commit and not has_patch:
            raise ValueError(f"{path}: case '{cid}' has neither commit nor patch; exactly one is required")
        if not isinstance(case["repo"], str) or not isinstance(case["base"], str):
            raise ValueError(f"{path}: case '{cid}' has non-string repo or base")
        if not isinstance(case["expect"], str):
            raise ValueError(f"{path}: case '{cid}' has non-string expect")
        cases.append(case)
    return cases


def prepare(case: dict, work: Path) -> Path:
    """Clone the case's repo and check out the commit or apply the patch.

    Returns the clone path. Raises on any git failure.
    """
    cid = case["id"]
    clone = work / cid
    if clone.exists():
        shutil.rmtree(clone)
    subprocess.run(
        ["git", "clone", "-q", "--shared", case["repo"], str(clone)],
        check=True, capture_output=True, text=True,
    )
    if "commit" in case:
        subprocess.run(
            ["git", "-C", str(clone), "checkout", "-q", "--detach", case["commit"]],
            check=True, capture_output=True, text=True,
        )
    else:
        subprocess.run(
            ["git", "-C", str(clone), "checkout", "-q", "--detach", case["base"]],
            check=True, capture_output=True, text=True,
        )
        patch_path = Path(case["patch"])
        if not patch_path.is_absolute():
            patch_path = REPO_ROOT / patch_path
        subprocess.run(
            ["git", "-C", str(clone), "apply", str(patch_path)],
            check=True, capture_output=True, text=True,
        )
    return clone


def replay(
    case: dict,
    work: Path,
    *,
    python: str,
    gates=None,
    cache_dir: Path | None = None,
) -> dict:
    """Prepare the case, run the gates, return the verdict dict. Never raises."""
    from faraday_ops.plan_gates import run_gates as default_gates

    if gates is None:
        gates = default_gates

    cid = case["id"]
    expect = case["expect"]
    task_text = ""
    if "task" in case:
        task_path = Path(case["task"])
        if not task_path.is_absolute():
            task_path = REPO_ROOT / task_path
        if task_path.exists():
            task_text = task_path.read_text(encoding="utf-8")

    try:
        clone = prepare(case, work)
    except subprocess.CalledProcessError as exc:
        return {
            "id": cid,
            "expect": expect,
            "failed": [],
            "outcomes": {},
            "verdict": "error",
            "message": f"prepare failed: {exc.stderr.strip() if exc.stderr else str(exc)}",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "id": cid,
            "expect": expect,
            "failed": [],
            "outcomes": {},
            "verdict": "error",
            "message": f"prepare failed: {exc}",
        }

    try:
        results = gates(clone, case["base"], task_text, python=python, cache_dir=cache_dir)
    except Exception as exc:  # noqa: BLE001
        return {
            "id": cid,
            "expect": expect,
            "failed": [],
            "outcomes": {},
            "verdict": "error",
            "message": f"gates raised: {exc}",
        }
    finally:
        shutil.rmtree(clone, ignore_errors=True)

    failed = [r.name for r in results if not r.ok]
    outcomes = {r.name: r.outcome for r in results}
    details = {r.name: r.detail for r in results if not r.ok}

    if expect == "pass":
        verdict = "clean" if not failed else "false-alarm"
    else:
        if expect in failed:
            verdict = "caught"
        elif failed:
            verdict = "caught-by-other"
        else:
            verdict = "missed"

    return {
        "id": cid,
        "expect": expect,
        "failed": failed,
        "outcomes": outcomes,
        "details": details,
        "verdict": verdict,
    }


def main(argv: list[str] | None = None, *, gates=None) -> int:
    parser = argparse.ArgumentParser(description="Replay saved cases through the plan gates")
    parser.add_argument("--cases", required=True, type=Path, help="YAML case file")
    parser.add_argument("--work", required=True, type=Path, help="working directory for clones")
    parser.add_argument("--python", default=sys.executable, help="Python interpreter for the gates")
    parser.add_argument("--out", type=Path, help="markdown report path (default <work>/REPLAY.md)")
    args = parser.parse_args(argv)

    cases = load_cases(args.cases)
    args.work.mkdir(parents=True, exist_ok=True)
    out_path = args.out or (args.work / "REPLAY.md")

    results: list[dict] = []
    for case in cases:
        result = replay(case, args.work, python=args.python, gates=gates, cache_dir=args.work / "cache")
        results.append(result)
        verdict = result["verdict"]
        failed_str = ", ".join(result["failed"]) if result["failed"] else "-"
        print(f"{result['id']:20} expect={result['expect']:12} failed={failed_str:40} verdict={verdict}")

    caught_expected = sum(1 for r in results if r["verdict"] == "caught")
    caught_any = sum(1 for r in results if r["verdict"] in ("caught", "caught-by-other"))
    missed = sum(1 for r in results if r["verdict"] == "missed")
    errors = sum(1 for r in results if r["verdict"] == "error")
    clean = sum(1 for r in results if r["verdict"] == "clean")
    false_alarm = sum(1 for r in results if r["verdict"] == "false-alarm")

    report_lines = [
        "# Harness Replay Report",
        "",
        "| id | expect | failed gates | verdict |",
        "|----|--------|--------------|---------|",
    ]
    for r in results:
        failed_str = ", ".join(r["failed"]) if r["failed"] else "-"
        report_lines.append(f"| {r['id']} | {r['expect']} | {failed_str} | {r['verdict']} |")
    report_lines.extend([
        "",
        "## Totals",
        "",
        f"- Bad cases caught by expected gate: {caught_expected}",
        f"- Bad cases caught by any gate: {caught_any}",
        f"- Bad cases missed: {missed}",
        f"- Errors: {errors}",
        f"- Good cases clean: {clean}",
        f"- Good cases false-alarm: {false_alarm}",
    ])

    report_lines.extend(["", "## Details", ""])
    any_details = False
    for r in results:
        if r["verdict"] == "error":
            report_lines.append(f"- {r['id']} / error: {r['message']}")
            any_details = True
        elif r["details"]:
            for gate_name, detail in r["details"].items():
                # Flatten to one line and truncate to 300 chars
                flat_detail = " ".join(detail.split())
                if len(flat_detail) > 300:
                    flat_detail = flat_detail[:300] + "..."
                report_lines.append(f"- {r['id']} / {gate_name}: {flat_detail}")
                any_details = True
    if not any_details:
        report_lines.append("- none")

    out_path.write_text("\n".join(report_lines), encoding="utf-8")
    print(f"\nReport written to {out_path}")

    return 0 if errors == 0 and missed == 0 and false_alarm == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
