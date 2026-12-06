#!/usr/bin/env python3
"""
Project Faraday — Autonomous Code Verification Gate.

Validates PowerShell, Python, Bash/Termux and OpenSCAD artifacts before the
Dispatcher is allowed to deliver them. Exposed to Hermes as an MCP server:

    python mcp_servers/verifier_gate.py          # stdio MCP server

Three rules govern this module:

1. **Fail closed.** An unknown language, a node with no validator installed, or
   any check that cannot run is a FAIL, never a pass. SOUL.md forbids
   emitting unverified code, so silence is not consent.
2. **Report what was actually proven.** Every result carries a `checks` list of
   {tool, ran, ok, output}. A model claiming "verified" must be able to show
   which tools ran on which node.
3. **A measurement claim must be true; silence is not a claim.** A hand-written
   parametric part may carry no `faraday-model` record, so the live mesh checks
   decide it. An artifact that carries either record line is claiming the
   pipeline measured it, and a malformed, stale, forged, or rejected record
   fails. The record is followed by live checks of the mesh in front of us, so a
   forged record cannot carry a collapsed wall or a missing face either.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEV_DB = REPO_ROOT / "data" / "knowledge.db"
SYSTEM_DB = Path("/var/lib/faraday/knowledge.db")

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from faraday_ops.exports import GATE_SCRATCH_PREFIX, ensure_dirs
from faraday_ops import plugin_api

facecheck_mod = plugin_api.provided("facecheck")
modelrecord_mod = plugin_api.provided("modelrecord")
printcheck_mod = plugin_api.provided("printcheck")
geometry_mod = plugin_api.provided("geometry")

SCHEMA_VERSION = 2

# Temp artifacts are written under this prefix and removed after the run; the
# daily refresh prunes only names carrying it. A verified artifact is published
# to the exports share instead (build spec section 2).
CHECK_TIMEOUT = 15
BEHAVIOUR_TIMEOUT = 10
# Languages this node can actually execute in a sandbox. Anything else asked for
# a behavioural check is refused, not silently skipped (rule 1).
BEHAVIOURAL_LANGUAGES = ("python", "bash")
OPENSCAD_LIBRARIES = Path(__file__).resolve().parents[1] / "tools" / "openscad" / "libraries"
OPENSCAD_TIMEOUT = 90
OPENSCAD_THUMBNAIL_TIMEOUT = 40
OPENSCAD_CAMERA = "0,0,0,55,0,25,220"
# Checks that inform but do not decide: a missing preview does not make a
# watertight model unprintable.
INFORMATIONAL_CHECKS = frozenset({"openscad_thumbnail"})

SHOP_PACK_MODULES = ("facecheck", "modelrecord", "printcheck", "geometry")
MESH_PACK_MESSAGE = (
    "mesh checks need the shop pack (faraday_ops.facecheck, faraday_ops.modelrecord, "
    "faraday_ops.printcheck, faraday_ops.geometry); the model is not verified"
)


def _missing_mesh_pack() -> tuple[str, ...]:
    return tuple(
        name
        for name, module in zip(
            SHOP_PACK_MODULES, (facecheck_mod, modelrecord_mod, printcheck_mod, geometry_mod)
        )
        if module is None
    )


def _mesh_pack_check() -> Check:
    missing = ", ".join(f"faraday_ops.{name}" for name in _missing_mesh_pack())
    return Check("shop_pack", ran=True, ok=False, output=f"{MESH_PACK_MESSAGE}; missing: {missing}")


def _geometry_fn(name: str) -> Callable[..., Any] | None:
    """Fetch a geometry helper only when the shop pack supplied the module."""
    if geometry_mod is None:
        return None
    return getattr(geometry_mod, name, None)


# --------------------------------------------------------------------------
# Node configuration
# --------------------------------------------------------------------------
def resolve_db_path(override: str | os.PathLike[str] | None = None) -> Path:
    """FARADAY_DB wins; then the hub's system path; then a repo-local dev file.

    The old hardcoded /var/lib/faraday path made the gate unusable on the
    Windows workstation and inside a proot guest.
    """
    if override:
        return Path(override).expanduser()
    env = os.environ.get("FARADAY_DB")
    if env:
        return Path(env).expanduser()
    if os.name != "nt" and SYSTEM_DB.parent.is_dir():
        return SYSTEM_DB
    return DEV_DB


# --------------------------------------------------------------------------
# Result types
# --------------------------------------------------------------------------
@dataclass
class Check:
    tool: str
    ran: bool
    ok: bool
    output: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"tool": self.tool, "ran": self.ran, "ok": self.ok, "output": self.output}


def find_tool(name: str) -> str | None:
    """Locate a validator binary.

    PATH first, then the interpreter's own bin directory: an MCP host launches
    this server without activating the venv, so `pip install ruff` alone left the
    lint stage silently skipped on an otherwise correctly provisioned node.
    """
    found = shutil.which(name)
    if found:
        return found
    suffix = ".exe" if os.name == "nt" else ""
    candidate = Path(sys.executable).parent / f"{name}{suffix}"
    return str(candidate) if candidate.is_file() else None


def _run(
    cmd: list[str], timeout: int = CHECK_TIMEOUT, *, limited: bool = False
) -> tuple[bool | None, str]:
    """Run a validator. Returns (ok, output); ok is None when the binary is absent.

    `limited` runs it under `faraday_ops.proc.run_limited` (own process group,
    killed whole on timeout, memory and output caps): used for OpenSCAD, which
    compiles model-written source.
    """
    try:
        if limited:
            from faraday_ops.proc import run_limited

            res = run_limited(cmd, timeout=timeout)
        else:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return False, f"timed out after {timeout}s"
    except FileNotFoundError as exc:
        return None, f"validator not installed on this node: {exc}"
    except OSError as exc:
        return None, f"validator could not be started: {exc}"
    return res.returncode == 0, (res.stdout + res.stderr).strip()


def _check(
    tool: str, cmd: list[str], timeout: int = CHECK_TIMEOUT, *, limited: bool = False
) -> Check:
    ok, output = _run(cmd, timeout, limited=limited)
    if ok is None:
        return Check(tool, ran=False, ok=False, output=output)
    return Check(tool, ran=True, ok=ok, output=output)


# --------------------------------------------------------------------------
# Behavioural verification
#
# `ruff` and `py_compile` prove an artifact parses. They cannot tell you it
# works: a script that drops the ledger table is syntactically perfect.
#
# Containment, measured on the hub 2026-11-21: bwrap and `unshare` both fail
# ("setting up uid map: Permission denied"), so no user-namespace sandbox exists
# here. A user-scope systemd unit does work, and it does block the network
# (`RestrictAddressFamilies=AF_UNIX`) and forbid new privileges. It does **not**
# isolate the filesystem - user scopes cannot mount, and `ProtectHome` was
# accepted and then silently ignored (measured: the repo stayed writable).
#
# Update 2026-11-25: on this workstation bubblewrap now works unprivileged, and
# the check prefers it (see BWRAP_ISOLATION_NOTE); the systemd unit above is the
# fallback where namespaces are still denied.
#
# So this check proves behaviour, and it says exactly what it did and did not
# contain. It is opt-in (`gate.behavioural`), because an artifact with a bug can
# still write outside its scratch directory.
#
# Fail closed: no systemd user scope, or a language with no behavioural check, is
# a failure, never a pass.
# --------------------------------------------------------------------------
NO_SCOPE_MARKERS = (
    "Failed to connect to bus",
    "System has not been booted",
    "Failed to start transient service unit",
)


def _behaviour_argv(interpreter: str, target: Path, sandbox: Path) -> list[str]:
    """A transient user unit: private /tmp, no network, no new privileges."""
    return [
        "systemd-run",
        "--user",
        "--pipe",
        "--quiet",
        "--wait",
        "--collect",
        "-p", "PrivateTmp=yes",
        "-p", "NoNewPrivileges=yes",
        "-p", "RestrictAddressFamilies=AF_UNIX",
        "-p", "SystemCallFilter=@system-service",
        f"--working-directory={sandbox}",
        f"--setenv=HOME={sandbox}",
        f"--setenv=TMPDIR={sandbox}",
        "--",
        interpreter,
        str(target),
    ]


# AF_UNIX stays open in the fallback, so the artifact can reach the user
# systemd manager (and start an unrestricted unit) and any same-uid socket such
# as the control socket. Only IP sockets are refused; that is not network
# isolation, and the note must not say it is.
ISOLATION_NOTE = (
    "[isolation] IP sockets: refused (AF_UNIX allowed); new privileges: denied; "
    "filesystem and IPC: NOT isolated (a user scope cannot mount - writes outside "
    "the scratch dir are not prevented, and the user systemd manager and "
    "same-uid sockets are reachable)"
)
# Measured 2026-11-25 on this workstation: unprivileged bubblewrap works, so the
# preferred runner is a bwrap namespace where the scratch dir is the only
# writable path, home is not mounted and the network namespace is empty. The
# systemd unit stays as the fallback where namespaces are denied.
BWRAP_ISOLATION_NOTE = (
    "[isolation] network: blocked; filesystem: isolated (bubblewrap - only the "
    "scratch dir is writable; home is not mounted apart from the interpreter's "
    "own tree, read-only)"
)


def _bwrap_argv(interpreter: str, target: Path, scratch: Path) -> list[str]:
    from faraday_ops.workbench import sandbox as sandbox_mod

    return sandbox_mod.wrap(["env", f"HOME={scratch}", f"TMPDIR={scratch}", interpreter, str(target)], scratch, "workspace-write")


def _interpreter(language: str) -> str | None:
    """The bare interpreter a sandbox can reach, not this process's venv path."""
    name = "python3" if language == "python" else "bash"
    found = shutil.which(name)
    if not found:
        return None
    # Resolved, so a venv shim hands over to the real interpreter the unit runs.
    return str(Path(found).resolve())


def verify_behaviour(path: Path, artifact_id: str, language: str) -> Check:
    """Run one artifact in a sandbox. Exit 0 is the only pass."""
    tool = "behaviour"
    if language not in BEHAVIOURAL_LANGUAGES:
        return Check(
            tool,
            ran=False,
            ok=False,
            output=f"no behavioural verifier for language '{language}'; the gate fails closed",
        )
    from faraday_ops.workbench import sandbox as sandbox_mod

    use_bwrap = sandbox_mod.available()
    if not use_bwrap and not shutil.which("systemd-run"):
        return Check(
            tool,
            ran=False,
            ok=False,
            output="neither bubblewrap nor systemd-run is usable; refusing to execute an artifact unsandboxed",
        )
    interpreter = _interpreter(language)
    if not interpreter:
        return Check(tool, ran=False, ok=False, output=f"no {language} interpreter on this node")

    with tempfile.TemporaryDirectory(prefix=f"{GATE_SCRATCH_PREFIX}run-") as raw:
        sandbox = Path(raw)
        name = f"artifact-{artifact_id}.py" if language == "python" else f"artifact-{artifact_id}.sh"
        target = sandbox / name
        shutil.copyfile(path, target)
        target.chmod(0o755)
        argv = (
            _bwrap_argv(interpreter, target, sandbox)
            if use_bwrap
            else _behaviour_argv(interpreter, target, sandbox)
        )
        ok, output = _run(argv, BEHAVIOUR_TIMEOUT)
    if not use_bwrap and any(marker in output for marker in NO_SCOPE_MARKERS):
        return Check(tool, ran=False, ok=False, output=f"no systemd user scope: {output[:600]}")
    if ok is None:
        return Check(tool, ran=False, ok=False, output=output)
    prefix = "exit 0" if ok else "non-zero exit"
    note = BWRAP_ISOLATION_NOTE if use_bwrap else ISOLATION_NOTE
    return Check(tool, ran=True, ok=ok, output=f"{prefix}: {output[:1200]}\n{note}")


# --------------------------------------------------------------------------
# OpenSCAD mesh verification
#
# `openscad --hardwarnings` only proves the model *compiles*. The claim that
# Faraday prints watertight geometry needs an actual mesh test, so the
# generated STL is read back and every edge must be shared by exactly two
# triangles. Non-manifold edges are precisely what makes a slicer produce
# walls with holes.
# --------------------------------------------------------------------------
# The reader and the edge test live in faraday_ops.geometry so a quote sums the
# same triangles the gate approved. Re-exported here for existing callers.
def check_stl_manifold(path: Path) -> tuple[bool, str]:
    """True only for a closed, manifold (watertight) mesh."""
    reader = _geometry_fn("read_stl_triangles")
    checker = _geometry_fn("check_manifold")
    if reader is None or checker is None:
        return False, MESH_PACK_MESSAGE
    return checker(reader(path))


# --------------------------------------------------------------------------
# Per-language verifiers
# --------------------------------------------------------------------------
def _verify_python(path: Path, artifact_id: str) -> list[Check]:
    checks: list[Check] = []
    ruff = find_tool("ruff")
    if ruff:
        # `--isolated` and an explicit rule set, measured 2026-11-21: without
        # them ruff loaded a user-level config that enabled isort, so a valid
        # artifact was rejected for a missing blank line after its imports. The
        # gate answers "is this code defective", not "is it formatted".
        checks.append(
            _check(
                "ruff",
                [ruff, "check", "--no-cache", "--isolated", "--select", "E9,F63,F7,F82", str(path)],
                timeout=60,
            )
        )
    else:
        checks.append(Check("ruff", ran=False, ok=False, output="ruff not installed; lint stage skipped"))
    checks.append(_check("py_compile", [sys.executable, "-m", "py_compile", str(path)]))
    return checks


def _verify_powershell(path: Path, artifact_id: str) -> list[Check]:
    pwsh = find_tool("pwsh")
    if not pwsh:
        return [Check("pwsh", ran=False, ok=False, output="pwsh not installed on this node")]
    script = (
        f"$errors = $null; $null = [System.Management.Automation.Language.Parser]::ParseFile("
        f"'{path}', [ref]$null, [ref]$errors); "
        "if ($errors) { $errors | ForEach-Object { Write-Error $_.Message }; exit 1 }; "
        "if (Get-Module -ListAvailable -Name PSScriptAnalyzer) { "
        f"Invoke-ScriptAnalyzer -Path '{path}' -Severity Error -EnableExit }} "
        "else { Write-Output 'PSScriptAnalyzer not installed; parse check only' }"
    )
    check = _check("pwsh", [pwsh, "-NoProfile", "-NonInteractive", "-Command", script], timeout=60)
    return [check]


def _verify_bash(path: Path, artifact_id: str) -> list[Check]:
    checks: list[Check] = []
    bash = find_tool("bash")
    if bash:
        checks.append(_check("bash -n", [bash, "-n", str(path)]))
    else:
        checks.append(Check("bash -n", ran=False, ok=False, output="bash not installed on this node"))
    shellcheck = find_tool("shellcheck")
    if shellcheck:
        checks.append(_check("shellcheck", [shellcheck, "-S", "error", str(path)], timeout=60))
    else:
        checks.append(Check("shellcheck", ran=False, ok=False, output="shellcheck not installed; static analysis skipped"))
    return checks


def _export_paths(artifact_id: str) -> tuple[Path, Path]:
    """Where a verified model lands in the Samba share."""
    dirs = ensure_dirs()
    return dirs["models"] / f"model-{artifact_id}.stl", dirs["previews"] / f"model-{artifact_id}.png"


def _openscad_command(openscad: str) -> list[str]:
    """Vendored BOSL2 is found through OPENSCADPATH.

    OpenSCAD 2021.01 (the snap on this machine) has no `-I`/`--include` option;
    it was added in 2023. OPENSCADPATH is the compatible way to expose a
    repository-local library, and `env` keeps the rest of the argv unchanged.
    """
    if not OPENSCAD_LIBRARIES.is_dir():
        return [openscad]
    return ["env", f"OPENSCADPATH={OPENSCAD_LIBRARIES}", openscad]


def _render_thumbnail(openscad: str, scad_path: Path, png_out: Path) -> Check:
    """Isometric PNG preview, headless via xvfb-run when it is installed.

    Best effort by design: geometry is what was verified, so a failed preview is
    reported as a failed *check* but never turns a watertight model into a
    rejection (build spec check 3 covers the GLX/headless question).
    """
    if _missing_mesh_pack():
        return _mesh_pack_check()
    xvfb = find_tool("xvfb-run")
    command = ([xvfb, "-a"] if xvfb else []) + [
        *_openscad_command(openscad),
        f"--camera={OPENSCAD_CAMERA}",
        "--projection=ortho",
        "-o",
        str(png_out),
        str(scad_path),
    ]
    check = _check("openscad_thumbnail", command, timeout=OPENSCAD_THUMBNAIL_TIMEOUT, limited=True)
    if check.ran and check.ok and not png_out.exists():
        return Check("openscad_thumbnail", ran=True, ok=False, output="openscad exited 0 but wrote no PNG")
    return check


# A face is two eyes and a mouth. The gate sets this floor itself rather than
# trusting the record's own `expected`, so a model cannot declare its way to one.
FACE_FEATURES = 3
# A model that says it has a face must be able to show it. The word is the claim:
# `head_base.scad` writes "// Facial Features" and exports its whole body as the
# probe, so the claim is what makes the erased face a rejection rather than a
# cutter or a hinge being asked for eyes it never had.
FACE_CLAIM = re.compile(
    r"\b(?:eye|eyes|mouth|tooth|teeth|facial|features?)\b",
    re.IGNORECASE,
)


def _measurement_check(path: Path) -> tuple[Check, dict[str, Any] | None]:
    """Does this artifact carry the pipeline's measurement, and is it still current?"""
    if modelrecord_mod is None:
        return Check("model_measurement", ran=True, ok=False, output=MESH_PACK_MESSAGE), None
    try:
        code = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return (
            Check("model_measurement", ran=True, ok=False, output=f"cannot read the artifact: {exc}"),
            None,
        )
    if not modelrecord_mod.has_claim(code):
        # A hand-written parametric part has no measurement to claim. The live
        # wall, component and face probes below still decide whether it prints;
        # absence of a record is no longer a failure by itself.
        return (
            Check(
                "model_measurement",
                ran=True,
                ok=True,
                output=(
                    "unclaimed model: no faraday-model record; live mesh checks "
                    "decide this artifact"
                ),
            ),
            None,
        )
    verdict = modelrecord_mod.verify(code)
    return (
        Check("model_measurement", ran=True, ok=bool(verdict["ok"]), output=str(verdict["detail"])),
        verdict.get("measured") if verdict["ok"] else None,
    )


def _structural_checks(
    path: Path, stl_out: Path, measured: dict[str, Any] | None
) -> list[Check]:
    """Re-measure the mesh the slicer would get, not the numbers in the record.

    The record proves the artifact came from the pipeline; these prove the mesh in
    front of us still has the wall thickness, the width and the face it claims. A
    hand-written record cannot carry a collapsing wall past this.

    An artifact with no record is measured the same way and then some: the drafts
    the gate exists to stop (a scaled sphere hollowed by scaling, a hulled head)
    carry no record either, and failing them on "no record" alone would never name
    the defect. So the mesh gets the wall floor and, if the source claims a face,
    the face probe, whether or not there is a record.
    """
    reader = _geometry_fn("read_stl_triangles")
    if reader is None or printcheck_mod is None or facecheck_mod is None:
        return [_mesh_pack_check()]
    triangles = reader(stl_out)
    checks: list[Check] = []
    if not isinstance(measured, dict):
        live = printcheck_mod.wall_thickness(triangles)
        checks.append(
            Check("print_wall", ran=True, ok=bool(live["ok"]), output=str(live["detail"]))
        )
        try:
            source = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            source = ""
        if FACE_CLAIM.search(source):
            volume = _geometry_fn("volume_mm3")
            if volume is None:
                return [_mesh_pack_check()]
            body = abs(volume(triangles))
            faces = facecheck_mod.inspect(path, expected=FACE_FEATURES, model_volume_mm3=body)
            checks.append(
                Check(
                    "face_probe",
                    ran=bool(faces["available"]),
                    ok=bool(faces["ok"]),
                    output=str(faces["detail"]),
                )
            )
        return checks
    kind = measured.get("kind")
    if kind == "cutter":
        wall = measured.get("wall_mm")
        if isinstance(wall, (int, float)):
            live = printcheck_mod.wall_thickness(triangles, wall_mm=float(wall))
            checks.append(Check("print_wall", ran=True, ok=bool(live["ok"]), output=str(live["detail"])))
        wanted = measured.get("width_mm")
        if isinstance(wanted, (int, float)):
            x0, _y0, _z0, x1, _y1, _z1 = printcheck_mod.bbox(triangles)
            actual = x1 - x0
            ok = abs(actual - float(wanted)) <= 0.05
            checks.append(
                Check(
                    "print_dims",
                    ran=True,
                    ok=ok,
                    output=f"widest {actual:.2f} mm on the mesh, {float(wanted):.2f} mm recorded",
                )
            )
    elif kind == "bobblehead":
        raw_features = measured.get("features")
        features = raw_features if isinstance(raw_features, dict) else {}
        expected = max(int(features.get("expected") or 0), FACE_FEATURES)
        centres = features.get("centres")
        tolerance = features.get("tol_mm")
        if not isinstance(centres, list) or len(centres) < expected:
            checks.append(
                Check(
                    "face_probe",
                    ran=True,
                    ok=False,
                    output=(
                        "the record declares a face but no feature positions, so "
                        "placement cannot be proven"
                    ),
                )
            )
        else:
            try:
                points = [(float(point[0]), float(point[1])) for point in centres]
                tolerance_mm = float(tolerance or 0.0)
            except (TypeError, ValueError, IndexError):
                checks.append(
                    Check(
                        "face_probe",
                        ran=True,
                        ok=False,
                        output="the record's feature positions are not usable; re-run the pipeline",
                    )
                )
            else:
                faces = facecheck_mod.inspect(
                    path, expected=expected, centres=points, tol_mm=tolerance_mm
                )
                checks.append(
                    Check(
                        "face_probe",
                        ran=bool(faces["available"]),
                        ok=bool(faces["ok"]),
                        output=str(faces["detail"]),
                    )
                )
        hinge = facecheck_mod.inspect_part(path, part=facecheck_mod.HINGE_PART)
        checks.append(
            Check(
                "hinge_probe",
                ran=bool(hinge["available"]),
                ok=bool(hinge["ok"]),
                output=str(hinge["detail"]),
            )
        )
    return checks


def _verify_openscad(path: Path, artifact_id: str) -> list[Check]:
    if _missing_mesh_pack():
        return [_mesh_pack_check()]
    measure, measured = _measurement_check(path)
    openscad = find_tool("openscad")
    if not openscad:
        return [measure, Check("openscad", ran=False, ok=False, output="openscad not installed on this node")]
    try:
        stl_out, png_out = _export_paths(artifact_id)
    except OSError as exc:
        return [measure, Check("exports_dir", ran=True, ok=False, output=f"cannot create the exports directory: {exc}")]

    compile_check = _check(
        "openscad --hardwarnings",
        [
            *_openscad_command(openscad),
            "--hardwarnings",
            "--export-format",
            "binstl",
            "-o",
            str(stl_out),
            str(path),
        ],
        timeout=OPENSCAD_TIMEOUT,
        limited=True,
    )
    checks = [measure, compile_check]
    if compile_check.ok and stl_out.exists():
        manifold, detail = check_stl_manifold(stl_out)
        checks.append(Check("stl_manifold", ran=True, ok=manifold, output=detail))
        if manifold:
            reader = _geometry_fn("read_stl_triangles")
            if reader is None:
                checks.append(_mesh_pack_check())
                return checks
            parts = printcheck_mod.components(reader(stl_out))
            checks.append(
                Check("print_components", ran=True, ok=bool(parts["ok"]), output=str(parts["detail"]))
            )
            checks.extend(_structural_checks(path, stl_out, measured))
            checks.append(_render_thumbnail(openscad, path, png_out))
    elif compile_check.ok:
        # Spec section 4: never leave a half-written model in the share.
        with contextlib.suppress(OSError):
            stl_out.unlink(missing_ok=True)
    return checks


LANGUAGES: dict[str, tuple[str, Callable[[Path, str], list[Check]]]] = {
    "python": (".py", _verify_python),
    "powershell": (".ps1", _verify_powershell),
    "bash": (".sh", _verify_bash),
    "openscad": (".scad", _verify_openscad),
}


# --------------------------------------------------------------------------
# Telemetry (feeds the daily refresh and the weekly evolution audit)
# --------------------------------------------------------------------------
_V1_COLUMNS = [
    ("timestamp", "TEXT"),
    ("language", "TEXT"),
    ("passed", "INTEGER"),
    ("attempt", "INTEGER"),
    ("error_snippet", "TEXT"),
]
_V2_COLUMNS = [
    ("model", "TEXT"),
    ("task_id", "TEXT"),
    ("artifact_sha256", "TEXT"),
    ("duration_ms", "INTEGER"),
    ("checks_json", "TEXT"),
]
# v3: what was executed, and how. A `verified` claim without evidence is the
# thing this column exists to prevent.
_V3_COLUMNS = [
    ("behaviour", "TEXT"),
]


def ensure_schema(db_path: Path) -> None:
    """Create or migrate verification_logs. Safe to call on every write."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS verification_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                language TEXT NOT NULL,
                passed INTEGER NOT NULL,
                attempt INTEGER NOT NULL,
                error_snippet TEXT,
                model TEXT,
                task_id TEXT,
                artifact_sha256 TEXT,
                duration_ms INTEGER,
                checks_json TEXT
            )
            """
        )
        existing = {row[1] for row in conn.execute("PRAGMA table_info(verification_logs)")}
        for name, decl in _V1_COLUMNS + _V2_COLUMNS + _V3_COLUMNS:
            # Name and declaration come from the fixed lists above, never from input.
            if name not in existing:
                conn.execute(f"ALTER TABLE verification_logs ADD COLUMN {name} {decl}")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_vlogs_ts ON verification_logs(timestamp)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_vlogs_sha ON verification_logs(artifact_sha256)")
        conn.execute(f"PRAGMA user_version = {int(SCHEMA_VERSION)}")
        conn.commit()
    finally:
        conn.close()


def log_verification(
    db_path: Path,
    *,
    language: str,
    passed: bool,
    attempt: int,
    error_snippet: str,
    model: str | None,
    task_id: str | None,
    artifact_sha256: str,
    duration_ms: int,
    checks: Iterable[Check],
    behaviour: str | None = None,
) -> None:
    """Write one telemetry row. Raises on failure; the caller surfaces it.

    The previous version returned silently when the DB was missing, so failed
    verification quietly stopped feeding the self-improvement loop.
    """
    ensure_schema(db_path)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            INSERT INTO verification_logs (
                timestamp, language, passed, attempt, error_snippet,
                model, task_id, artifact_sha256, duration_ms, checks_json, behaviour
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                datetime.now(UTC).isoformat(),
                language,
                int(passed),
                attempt,
                error_snippet[:2000],
                model,
                task_id,
                artifact_sha256,
                duration_ms,
                json.dumps([c.as_dict() for c in checks]),
                behaviour,
            ),
        )
        conn.commit()
    finally:
        conn.close()


# --------------------------------------------------------------------------
# Public entry point (also the MCP tool body)
# --------------------------------------------------------------------------
def _publish(code: str, language: str, suffix: str, artifact_id: str) -> dict[str, str]:
    """Put a verified artifact where the operator can reach it.

    OpenSCAD models are already written by their check, so they are only
    collected; a verified script is written once. A publish failure is an error
    string in `artifacts`, never a silent pass.
    """
    try:
        dirs = ensure_dirs()
    except OSError as exc:
        return {"error": f"cannot create the exports directory: {exc}"}
    if language == "openscad":
        published: dict[str, str] = {}
        for label, path in (
            ("stl", dirs["models"] / f"model-{artifact_id}.stl"),
            ("thumbnail", dirs["previews"] / f"model-{artifact_id}.png"),
        ):
            if path.exists():
                published[label] = str(path)
        return published
    target = dirs["code"] / f"code-{artifact_id}{suffix}"
    try:
        target.write_text(code, encoding="utf-8")
    except OSError as exc:
        return {"error": f"cannot write {target}: {exc}"}
    return {"code": str(target)}


def _next_action(passed: bool, attempt: int, reason: str | None = None) -> str:
    if reason:
        return reason
    if passed:
        return "deliver_to_dispatcher"
    return "escalate_to_deepseek_architect" if attempt >= 3 else "retry_qwen_coder"


def verify_artifact(
    code: str,
    language: str,
    attempt: int = 1,
    *,
    model: str | None = None,
    task_id: str | None = None,
    db_path: str | os.PathLike[str] | None = None,
    behavioural: bool = False,
) -> dict[str, Any]:
    """Verify one artifact. Never raises for a bad artifact; always fails closed."""
    started = time.perf_counter()
    lang = (language or "").strip().lower()
    sha = hashlib.sha256(code.encode("utf-8")).hexdigest()
    artifact_id = sha[:12]
    checks: list[Check] = []
    executed: list[Check] = []
    reason: str | None = None
    diagnostics = ""
    tmp_path: Path | None = None

    if lang not in LANGUAGES:
        reason = "reject_unknown_language"
        diagnostics = (
            f"no verifier is registered for language '{language}'. "
            f"Known languages: {', '.join(sorted(LANGUAGES))}. The gate fails closed."
        )
    else:
        suffix, verifier = LANGUAGES[lang]
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                suffix=suffix,
                prefix=GATE_SCRATCH_PREFIX,
                delete=False,
                encoding="utf-8",
                newline="\n",
            ) as handle:
                handle.write(code)
                tmp_path = Path(handle.name)
            checks = verifier(tmp_path, artifact_id)
            if behavioural:
                checks.append(verify_behaviour(tmp_path, artifact_id, lang))
        finally:
            if tmp_path is not None:
                with contextlib.suppress(OSError):
                    tmp_path.unlink(missing_ok=True)
                with contextlib.suppress(OSError):
                    shutil.rmtree(tmp_path.parent / "__pycache__", ignore_errors=True)

        executed = [c for c in checks if c.ran and c.tool not in INFORMATIONAL_CHECKS]
        if not executed:
            reason = "fail_closed_no_validator"
            diagnostics = "no validator could run on this node; refusing to pass unverified code"
        else:
            diagnostics = "\n".join(
                f"[{c.tool}] {('PASS' if c.ok else 'FAIL') if c.ran else 'SKIP'}: {c.output}"
                for c in checks
            )

    # Only checks that actually ran can pass or fail the artifact; a skipped
    # validator is not evidence either way.
    passed = bool(executed) and not reason and all(c.ok for c in executed)
    if behavioural:
        # A behavioural request that could not actually run is a failure, not a
        # check that quietly drops out of the executed list.
        stage = [c for c in checks if c.tool == "behaviour"]
        if not stage or not all(c.ran and c.ok for c in stage):
            passed = False
            if not reason:
                reason = "fail_closed_behaviour"
    artifacts: dict[str, str] = {}
    if passed:
        artifacts = _publish(code, lang, LANGUAGES[lang][0], artifact_id)
    duration_ms = int((time.perf_counter() - started) * 1000)

    telemetry_error: str | None = None
    try:
        log_verification(
            resolve_db_path(db_path),
            language=lang or "<empty>",
            passed=passed,
            attempt=attempt,
            error_snippet=diagnostics,
            model=model,
            task_id=task_id,
            artifact_sha256=sha,
            duration_ms=duration_ms,
            checks=checks,
            behaviour=json.dumps(
                [c.as_dict() for c in checks if c.tool == "behaviour"]
            )
            if behavioural
            else None,
        )
    except Exception as exc:  # noqa: BLE001 - surfaced, never swallowed
        telemetry_error = f"{type(exc).__name__}: {exc}"

    result: dict[str, Any] = {
        "verified": passed,
        "language": lang,
        "attempt": attempt,
        "next_action": _next_action(passed, attempt, reason),
        "checks": [c.as_dict() for c in checks],
        "artifacts": artifacts,
        "diagnostics": diagnostics,
        "artifact_sha256": sha,
        "duration_ms": duration_ms,
        "behavioural": bool(behavioural),
    }
    if telemetry_error:
        result["telemetry_error"] = telemetry_error
    return result


# --------------------------------------------------------------------------
# MCP server wrapper (Hermes calls this)
# --------------------------------------------------------------------------
TOOL_DESCRIPTION = (
    "Verify a generated artifact before delivery. Returns {verified, next_action, checks, "
    "diagnostics}. Fails closed: an unknown language or a node without the validator is a "
    "failure, never a pass. OpenSCAD is checked for a watertight (manifold) mesh, not just for "
    "compiling. Call again with the same content and attempt+1 after a fix."
)


def _server_class():
    """mcp v2 renamed FastMCP to MCPServer. Support either so a pinned pin can move."""
    try:
        from mcp.server.mcpserver import MCPServer

        return MCPServer
    except ImportError:  # mcp < 2
        from mcp.server.fastmcp import FastMCP

        return FastMCP


def build_server():  # pragma: no cover - requires the mcp SDK
    server = _server_class()("faraday-verifier-gate")

    @server.tool()
    def verify_artifact_tool(
        code: str,
        language: str,
        attempt: int = 1,
        model: str | None = None,
        task_id: str | None = None,
    ) -> str:
        """Verify a generated artifact before delivery.

        Returns {verified, next_action, checks, diagnostics}. Fails closed: an
        unknown language or a node without the validator is a failure, never a
        pass. OpenSCAD is checked for a watertight (manifold) mesh, not just for
        compiling. Call again with the same content and attempt+1 after a fix.
        """
        return json.dumps(
            verify_artifact(code, language, attempt, model=model, task_id=task_id),
            indent=2,
        )

    return server


def main() -> int:  # pragma: no cover - entry point
    if len(sys.argv) > 1 and sys.argv[1] == "--self-test":
        db = resolve_db_path()
        print(f"[verifier_gate] db: {db}")
        print(f"[verifier_gate] languages: {', '.join(sorted(LANGUAGES))}")
        for tool in ("ruff", "bash", "shellcheck", "pwsh", "openscad"):
            print(f"[verifier_gate] {tool}: {find_tool(tool) or 'MISSING'}")
        print(json.dumps(verify_artifact("print('ok')\n", "python", db_path=db), indent=2))
        missing = _missing_mesh_pack()
        if missing:
            mesh = verify_artifact("cube([10, 10, 10]);\n", "openscad", db_path=db)
            unavailable = ", ".join(f"faraday_ops.{name}" for name in missing)
            print(f"[verifier_gate] mesh unavailable (shop pack missing): {unavailable}")
            print(f"[verifier_gate] mesh model verified: {mesh['verified']} (expected False)")
        else:
            print("[verifier_gate] mesh checks available (shop pack present)")
        return 0

    build_server().run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
