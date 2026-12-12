"""A small, beginner-friendly first-run wizard for Faraday.

The wizard asks a few plain questions, says what this machine can run, and
writes only the files it needs. Nothing here downloads a model or spends money.
Tests pass every answer as an argument and never touch a terminal.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, TextIO

from . import config as config_mod
from . import fsutil

EXPERIENCE_CHOICES = ("never_coded", "know_a_little", "developer")
DEFAULT_EXPERIENCE = "know_a_little"
DEFAULT_ENGINE = "local"
DEFAULT_SECRETS = Path("~/.config/faraday/secrets.env")
SANDBOX_FIX = "sudo apt install bubblewrap"
SANDBOX_FIX_SCRIPT = "bash tools/fix_sandbox.sh"


def write_secret_env(env_path: Path, updates: dict[str, str]) -> Path:
    """Update or append KEY=VALUE pairs, keep unrelated keys, and lock the file down."""
    path = Path(env_path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        existing = path.read_text(encoding="utf-8")
    except OSError:
        existing = ""

    pending = {key: value for key, value in updates.items() if value}
    for key, value in pending.items():
        if any(ch in key for ch in ("\r", "\n", "\x00", "=")) or any(
            ch in value for ch in ("\r", "\n", "\x00")
        ):
            raise ValueError(f"invalid secret entry for {key!r}")
    lines: list[str] = []
    written: set[str] = set()
    for line in existing.splitlines():
        stripped = line.strip()
        is_pair = bool(stripped) and not stripped.startswith("#") and "=" in stripped
        key = stripped.split("=", 1)[0].strip() if is_pair else ""
        if key in pending:
            if key not in written:
                lines.append(f"{key}={pending[key]}")
                written.add(key)
            continue
        lines.append(line)

    for key, value in pending.items():
        if key not in written:
            lines.append(f"{key}={value}")

    fsutil.atomic_write_text(
        path,
        "\n".join(lines) + ("\n" if lines else ""),
        mode=0o600,
    )
    return path


def _write(stdout: TextIO, message: str) -> None:
    stdout.write(message)
    stdout.flush()


def _ask(prompt: str, *, stdin: TextIO, stdout: TextIO, default: str = "") -> str:
    _write(stdout, prompt)
    answer = stdin.readline()
    if answer == "":
        return default
    return answer.strip() or default


def _choice(value: str) -> str:
    """Accept an experience name or its 1-based number from the short menu."""
    if value in EXPERIENCE_CHOICES:
        return value
    numbers = {"1": "never_coded", "2": "know_a_little", "3": "developer"}
    if value in numbers:
        return numbers[value]
    raise ValueError(
        f"experience_level must be one of {', '.join(EXPERIENCE_CHOICES)}"
    )


def _prompt_experience(stdin: TextIO, stdout: TextIO) -> str:
    while True:
        raw = _ask(
            "How much have you coded before? "
            "1) never 2) a little 3) developer [2]: ",
            stdin=stdin,
            stdout=stdout,
            default=DEFAULT_EXPERIENCE,
        )
        try:
            return _choice(raw)
        except ValueError:
            _write(
                stdout,
                "Please choose 1, 2, or 3 (or one of: "
                + ", ".join(EXPERIENCE_CHOICES)
                + ").\n",
            )


def _prompt_engine(stdin: TextIO, stdout: TextIO) -> str:
    raw = _ask(
        "Use a local model or a hosted API? local/hosted [local]: ",
        stdin=stdin,
        stdout=stdout,
        default=DEFAULT_ENGINE,
    )
    return raw.lower() if raw.lower() in ("local", "hosted") else DEFAULT_ENGINE


def _prompt_api_key(stdin: TextIO, stdout: TextIO) -> tuple[str, str]:
    env_name = _ask(
        "API key variable name (leave blank to skip): ",
        stdin=stdin,
        stdout=stdout,
    )
    if not env_name:
        return "", ""
    secret = _ask(
        f"Paste the value for {env_name} (leave blank to skip): ",
        stdin=stdin,
        stdout=stdout,
    )
    return env_name, secret


def _recommended_model() -> str | None:
    """Best local worker for this machine, or None when probes are unavailable."""
    try:
        from . import hardware, modelplan

        plan = modelplan.recommend(hardware.detect(), modelplan.load_catalog())
        pick = plan.picks.get("worker")
        return pick.entry.id if pick is not None else None
    except Exception:  # noqa: BLE001 - a machine without probes is a valid machine
        return None


def _sandbox_status() -> tuple[bool, str]:
    """Whether bubblewrap works, and the exact fix when it does not."""
    try:
        from .workbench import sandbox

        if sandbox.available():
            return True, ""
        _usable, reason = sandbox.diagnose()
        if sys.platform == "darwin":
            return False, reason
        return False, (
            f"{reason} Install it with: {SANDBOX_FIX}. "
            f"If it is installed but blocked, run: {SANDBOX_FIX_SCRIPT}."
        )
    except Exception:  # noqa: BLE001 - the wizard must still finish
        if sys.platform == "darwin":
            return False, "Could not test the sandbox."
        return False, (
            f"Could not test the sandbox. Install bubblewrap with: {SANDBOX_FIX}. "
            f"If it is installed but blocked, run: {SANDBOX_FIX_SCRIPT}."
        )


def run_init(
    cfg: dict[str, Any],
    *,
    experience_level: str | None = None,
    engine: str | None = None,
    api_key_env: str | None = None,
    api_key: str | None = None,
    monthly_cap_usd: float | None = None,
    secrets_path: Path | None = None,
    data_dir: Path | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> dict[str, Any]:
    """Ask the few questions a new owner needs, then write what they chose.

    Passing ``stdin`` makes the wizard interactive. Without it every omitted
    answer takes its default, so a script or a test never waits on a prompt.
    """
    interactive = stdin is not None
    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout

    if interactive:
        _write(stdout, "\nWelcome to Faraday. A few quick questions.\n\n")

    if experience_level is None:
        experience_level = (
            _prompt_experience(stdin, stdout) if interactive else DEFAULT_EXPERIENCE
        )
    else:
        experience_level = _choice(experience_level)

    if engine is None:
        engine = _prompt_engine(stdin, stdout) if interactive else DEFAULT_ENGINE
    engine = engine.strip() or DEFAULT_ENGINE

    if interactive:
        if api_key_env is None and api_key is None:
            api_key_env, api_key = _prompt_api_key(stdin, stdout)
        elif api_key_env and not api_key:
            api_key = _ask(
                f"Paste the value for {api_key_env} (leave blank to skip): ",
                stdin=stdin,
                stdout=stdout,
            )
        elif api_key and api_key_env is None:
            api_key_env = _ask(
                "API key variable name (leave blank to skip): ",
                stdin=stdin,
                stdout=stdout,
            )

    secrets_written = bool(api_key and api_key_env)
    target_secrets = Path(secrets_path) if secrets_path is not None else DEFAULT_SECRETS
    if secrets_written:
        write_secret_env(target_secrets, {str(api_key_env): str(api_key)})

    target_data = (
        Path(data_dir).expanduser()
        if data_dir is not None
        else config_mod.data_dir(cfg)
    )
    target_data.mkdir(parents=True, exist_ok=True)
    try:
        from .workbench.store import StoreError, WorkbenchStore

        store = WorkbenchStore(target_data / "workbench.db")
        store.migrate()
        store.save_preferences({"experience_level": experience_level})
    except (OSError, StoreError):
        pass  # non-fatal if store cannot be opened during init

    recommended = _recommended_model()
    sandbox_ok, sandbox_hint = _sandbox_status()

    _write(
        stdout,
        f"Recommended local worker: {recommended or 'none found on this machine'}\n",
    )
    if sandbox_ok:
        _write(stdout, "Sandbox: bubblewrap is ready.\n")
    else:
        _write(stdout, f"Sandbox: not ready. {sandbox_hint}\n")

    return {
        "ok": True,
        "experience_level": experience_level,
        "engine": engine,
        "recommended_model": recommended,
        "sandbox_ok": sandbox_ok,
        "sandbox_hint": sandbox_hint,
        "secrets_written": secrets_written,
        "monthly_cap_usd": monthly_cap_usd,
    }
