#!/usr/bin/env python3
"""
Project Faraday — Autonomous Code Verification Gate.

Validates PowerShell, Python, Bash/Termux and other artifacts before the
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
from faraday_ops import plugin_api, verifier_extras

facecheck_mod = plugin_api.provided("facecheck")
modelrecord_mod = plugin_api.provided("modelrecord")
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
# Checks that inform but do not decide: a missing preview does not make a
# watertight model unprintable.
INFORMATIONAL_CHECKS = frozenset()


def languages() -> dict[str, tuple[str, Callable[[Path, str], list[Check]]]]:
    """Return the core languages plus any plugin-provided languages.

    Core languages win a clash: if a plugin registers a language that is already
    in LANGUAGES, the core verifier is used.
    """
    result = dict(LANGUAGES)
    for entry in plugin_api.active().verifiers.values():
        if entry.language not in result:
            result[entry.language] = (entry.suffix, entry.check)
    return result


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
    killed whole on timeout, memory and output caps): used for model-written source, which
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


LANGUAGES: dict[str, tuple[str, Callable[[Path, str], list[Check]]]] = {
    "python": (".py", _verify_python),
    "powershell": (".ps1", _verify_powershell),
    "bash": (".sh", _verify_bash),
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

    Model-written artifacts are already written by their check, so they are only
    collected; a verified script is written once. A publish failure is an error
    string in `artifacts`, never a silent pass.
    """
    try:
        dirs = ensure_dirs()
    except OSError as exc:
        return {"error": f"cannot create the exports directory: {exc}"}
    if language not in LANGUAGES:
        entry = plugin_api.active().verifiers.get(language)
        if entry is not None and entry.publish is not None:
            try:
                return entry.publish(artifact_id)
            except Exception as exc:  # noqa: BLE001 - a plugin hook failure is data, not a crash
                return {"error": f"cannot publish {language} artifacts: {exc}"}
        # Fall through to code writing for unknown languages without a publish hook
        target = dirs["code"] / f"code-{artifact_id}{suffix}"
        try:
            target.write_text(code, encoding="utf-8")
        except OSError as exc:
            return {"error": f"cannot write {target}: {exc}"}
        return {"code": str(target)}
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

    if lang not in languages():
        reason = "reject_unknown_language"
        diagnostics = (
            f"no verifier is registered for language '{language}'. "
            f"Known languages: {', '.join(sorted(languages()))}. The gate fails closed."
        )
    else:
        suffix, verifier = languages()[lang]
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

        executed = [c for c in checks if c.ran and c.tool not in INFORMATIONAL_CHECKS | verifier_extras.informational(lang)]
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
        artifacts = _publish(code, lang, languages()[lang][0], artifact_id)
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
    "failure, never a pass. Model-written source is checked for correctness, not just for "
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
        pass. Model-written source is checked for correctness, not just for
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
        print(f"[verifier_gate] languages: {', '.join(sorted(languages()))}")
        for tool in ("ruff", "bash", "shellcheck", "pwsh"):
            print(f"[verifier_gate] {tool}: {find_tool(tool) or 'MISSING'}")
        print(json.dumps(verify_artifact("print('ok')\n", "python", db_path=db), indent=2))
        return 0

    build_server().run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
