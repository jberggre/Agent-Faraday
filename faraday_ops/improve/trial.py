"""Run one measured change in disposable copies, offline.

The copies hold files only, never a `.git`: a program being measured can write anywhere in
its copy, and git run afterwards in a folder it controls would run its commands outside the
sandbox. So git reads the project's objects once, before anything is measured.
"""
from __future__ import annotations

import contextlib
import fnmatch
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath, PureWindowsPath
from statistics import median
from typing import Any

from .. import rails
from ..workbench import procs, sandbox
from . import store as store_mod

MAX_DIFF_BYTES = 400 * 1024
_COMMIT_ID = re.compile(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})\Z")
_MODE_LINE = re.compile(
    r"^(?P<kind>new file mode|new mode|old file mode|old mode)\s+(?P<mode>[0-7]{6})\r?$",
    re.MULTILINE,
)
_INDEX_MODE = re.compile(
    r"^index [0-9a-fA-F]+\.\.[0-9a-fA-F]+ (?P<mode>[0-7]{6})\r?$",
    re.MULTILINE,
)
_FILTER_ATTR = re.compile(rb"(?:^|\s)filter=([^\s#]+)")
_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "USER")
_GIT_CONFIG = (
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.attributesFile=/dev/null",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.autocrlf=false",
    "-c",
    "core.sparseCheckout=false",
    "-c",
    "core.sparseCheckoutCone=false",
    "-c",
    "filter.lfs.clean=",
    "-c",
    "filter.lfs.smudge=",
    "-c",
    "filter.lfs.process=",
    "-c",
    "filter.lfs.required=false",
    "-c",
    "submodule.recurse=false",
)

FAILED_IDS = re.compile(r"^(?:FAILED|ERROR) ([^\s]+)", re.MULTILINE)  # pytest's own summary
Runner = Callable[[Sequence[str], Path, dict[str, str], float], subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class Trial:
    project: Path
    base: str
    diff: str
    measure: tuple[str, ...]
    better: str
    checks: tuple[tuple[str, ...], ...]
    frozen: tuple[str, ...] = ()


@dataclass(frozen=True)
class TrialResult:
    ok: bool
    reason: str
    before: float | None
    after: float | None
    test: str
    failed_before: bool
    passed_after: bool
    checks: tuple[dict, ...]
    files: tuple[str, ...]
    seconds: float

    def evidence(self) -> dict[str, Any]:
        """Return the bounded fields accepted by OpportunityStore.advance."""
        result: dict[str, Any] = {
            "before": self.before,
            "after": self.after,
            "test": self.test,
            "failed_before": self.failed_before,
            "passed_after": self.passed_after,
            "checks": list(self.checks),
            "files": list(self.files),
            "seconds": self.seconds,
        }
        return store_mod._clean(result)


@dataclass(frozen=True)
class _Outcome:
    code: int
    stdout: str
    stderr: str
    seconds: float
    timed_out: bool = False
    cancelled: bool = False


class _Stopped(RuntimeError):
    def __init__(self, reason: str) -> None:
        self.reason = reason


def _result(
    started: float,
    reason: str,
    *,
    before: float | None = None,
    after: float | None = None,
    test: str = "",
    failed_before: bool = False,
    passed_after: bool = False,
    checks: Sequence[dict] = (),
    files: Sequence[str] = (),
) -> TrialResult:
    return TrialResult(
        False,
        reason,
        before,
        after,
        test,
        failed_before,
        passed_after,
        tuple(checks),
        tuple(files),
        max(0.0, time.monotonic() - started),
    )


def _environment() -> dict[str, str]:
    env = {key: os.environ[key] for key in _ENV_KEYS if key in os.environ}
    env.update(
        {
            "HOME": "/tmp",
            "TMPDIR": "/tmp",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    return env


def _git_env(home: Path) -> dict[str, str]:
    env = {key: os.environ[key] for key in _ENV_KEYS if key in os.environ}
    env.update(
        {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(home / "config"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_TERMINAL_PROMPT": "0",
        }
    )
    return env


def _git(
    project: Path,
    args: Sequence[str],
    *,
    env: dict[str, str],
    timeout: float,
    input_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    command = ["git", "-C", str(project), *_GIT_CONFIG, *args]
    return subprocess.run(
        command,
        input=input_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=max(0.05, timeout),
        stdin=subprocess.DEVNULL if input_text is None else None,
        check=False,
    )


def _remaining(deadline: float) -> float:
    return max(0.0, deadline - time.monotonic())


def _git_checked(
    project: Path,
    args: Sequence[str],
    *,
    env: dict[str, str],
    deadline: float,
    input_text: str | None = None,
) -> str:
    remaining = _remaining(deadline)
    if remaining <= 0:
        raise _Stopped("trial timed out")
    try:
        result = _git(project, args, env=env, timeout=remaining, input_text=input_text)
    except subprocess.TimeoutExpired as exc:
        raise _Stopped("trial timed out") from exc
    if result.returncode:
        raise ValueError("git operation failed")
    return result.stdout


def _configured_filters(project: Path, base: str, env: dict[str, str], deadline: float) -> tuple[str, ...]:
    listing = _git_checked(
        project,
        ["ls-tree", "-r", "-z", "--name-only", base],
        env=env,
        deadline=deadline,
    )
    filters: set[str] = {"lfs"}
    for raw_path in listing.split("\0"):
        if not raw_path or PurePosixPath(raw_path).name != ".gitattributes":
            continue
        content = _git_checked(
            project,
            ["show", f"{base}:{raw_path}"],
            env=env,
            deadline=deadline,
        ).encode("utf-8", errors="replace")
        filters.update(match.group(1).decode("ascii", errors="ignore") for match in _FILTER_ATTR.finditer(content))
    args: list[str] = []
    for name in sorted(filters):
        args.extend(
            (
                "-c",
                f"filter.{name}.clean=",
                "-c",
                f"filter.{name}.smudge=",
                "-c",
                f"filter.{name}.process=",
                "-c",
                f"filter.{name}.required=false",
            )
        )
    return tuple(args)


def _base_tree(
    project: Path, base: str, env: dict[str, str], deadline: float
) -> tuple[set[str], set[str]]:
    output = _git_checked(
        project,
        ["ls-tree", "-r", "-z", base],
        env=env,
        deadline=deadline,
    )
    symlinks: set[str] = set()
    submodules: set[str] = set()
    for record in output.split("\0"):
        if not record:
            continue
        metadata, raw_path = record.split("\t", 1)
        mode = metadata.split(" ", 1)[0]
        if mode == "120000":
            symlinks.add(raw_path.replace("\\", "/").casefold())
        elif mode == "160000":
            submodules.add(raw_path.replace("\\", "/").casefold())
    return symlinks, submodules


def _changed_paths(project: Path, diff: str, timeout: float) -> tuple[str, ...]:
    if "\x00" in diff or "GIT binary patch" in diff or "Binary files " in diff:
        raise ValueError("binary diffs are not allowed")
    parsed = subprocess.run(
        ["git", "-C", str(project), *_GIT_CONFIG, "apply", "--numstat", "-z"],
        input=diff.encode("utf-8"),
        capture_output=True,
        check=False,
        env=_git_env(Path("/dev/null")),
        timeout=max(0.001, timeout),
    )
    if parsed.returncode:
        raise ValueError("diff is not a valid unified patch")
    parts = parsed.stdout.split(b"\0")
    found: list[str] = []
    index = 0
    while index < len(parts):
        entry = parts[index]
        index += 1
        if not entry:
            continue
        fields = entry.split(b"\t", 2)
        if len(fields) != 3:
            raise ValueError("diff is not a valid unified patch")
        additions, deletions, raw_path = fields
        if additions == b"-" or deletions == b"-":
            raise ValueError("binary diffs are not allowed")
        if raw_path:
            names = (raw_path,)
        else:
            if index + 1 >= len(parts):
                raise ValueError("diff has an incomplete rename")
            names = (parts[index], parts[index + 1])
            index += 2
        for raw_name in names:
            try:
                found.append(raw_name.decode("utf-8", errors="strict"))
            except UnicodeDecodeError as exc:
                raise ValueError("diff paths must be valid UTF-8") from exc
    if not found:
        raise ValueError("diff contains no file changes")
    return tuple(found)


def _normal_path(value: str) -> str:
    return _display_path(value).casefold()


def _display_path(value: str) -> str:
    path = value.replace("\\", "/")
    if path.startswith("/") or PurePosixPath(path).is_absolute() or PureWindowsPath(value).is_absolute():
        raise ValueError("absolute paths are not allowed")
    components = [part for part in path.split("/") if part not in {"", "."}]
    if any(part == ".." for part in components):
        raise ValueError("parent paths are not allowed")
    if not components:
        raise ValueError("empty paths are not allowed")
    return "/".join(components)


def _is_frozen(path: str, extra: Sequence[str]) -> bool:
    normalized = path.casefold()
    blocked = {".git", ".githooks", ".github", ".gitmodules", ".gitattributes"}
    if any(part in blocked for part in normalized.split("/")):
        return True
    if rails.frozen_path(normalized):
        return True
    for item in extra:
        try:
            pattern = _normal_path(item)
        except ValueError:
            pattern = item.replace("\\", "/").casefold().lstrip("./")
        if fnmatch.fnmatchcase(normalized, pattern):
            return True
    return False


def _validate_trial(trial: Trial, deadline: float) -> tuple[Path, tuple[str, ...]]:
    project = Path(trial.project).expanduser().resolve()
    if not project.is_dir() or not (project / ".git").exists():
        raise ValueError("project is not a git repository")
    if not isinstance(trial.base, str) or not _COMMIT_ID.fullmatch(trial.base):
        raise ValueError("base must be a full commit id")
    if not isinstance(trial.diff, str) or not trial.diff:
        raise ValueError("diff is empty")
    try:
        size = len(trial.diff.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise ValueError("diff is not valid UTF-8") from exc
    if size > MAX_DIFF_BYTES:
        raise ValueError("diff is over 400 KB")
    if trial.better not in {"lower", "higher", "pass"}:
        raise ValueError("better must be lower, higher, or pass")
    if not isinstance(trial.measure, (tuple, list)) or not trial.measure:
        raise ValueError("measure must be a non-empty argv")
    if any(not isinstance(item, str) or not item.strip() for item in trial.measure):
        raise ValueError("measure must be a non-empty argv")
    if not isinstance(trial.checks, (tuple, list)):
        raise ValueError("checks must be a sequence of argv values")
    for check in trial.checks:
        if not isinstance(check, (tuple, list)) or not check:
            raise ValueError("each check must be a non-empty argv")
        if any(not isinstance(item, str) or not item.strip() for item in check):
            raise ValueError("each check must be a non-empty argv")
    remaining = _remaining(deadline)
    if remaining <= 0:
        raise _Stopped("trial timed out")
    paths = _changed_paths(project, trial.diff, remaining)
    normalised = tuple(_normal_path(path) for path in paths)
    for path in normalised:
        if _is_frozen(path, trial.frozen):
            raise ValueError("diff touches a frozen path")
    for mode_line in _MODE_LINE.finditer(trial.diff):
        mode = int(mode_line.group("mode"), 8)
        if mode in {0o120000, 0o160000} or (
            mode_line.group("kind").startswith("new") and mode & 0o111
        ):
            raise ValueError("symlinks, submodules, and executable files are not allowed")
    if any(int(mode, 8) in {0o120000, 0o160000} for mode in _INDEX_MODE.findall(trial.diff)):
        raise ValueError("symlinks and submodules are not allowed")
    displayed = tuple(dict.fromkeys(_display_path(path) for path in paths))
    return project, displayed


def _make_worktree_root(project: Path) -> Path:
    bases = [Path(tempfile.gettempdir()), Path("/var/tmp"), Path("/dev/shm")]
    for base in bases:
        try:
            resolved = base.resolve()
            if not resolved.is_dir():
                continue
            if resolved == project or resolved.is_relative_to(project):
                continue
            root = Path(tempfile.mkdtemp(prefix="faraday-trial-", dir=resolved))
            root.chmod(0o700)
            if root.is_relative_to(project) or root.is_relative_to(project / ".worktrees"):
                root.rmdir()
                continue
            return root
        except OSError:
            continue
    raise ValueError("no private temporary directory outside the project")


def _remaining_or_stop(deadline: float, cancel: threading.Event | None) -> float:
    if cancel is not None and cancel.is_set():
        raise _Stopped("trial cancelled")
    remaining = _remaining(deadline)
    if remaining <= 0:
        raise _Stopped("trial timed out")
    return remaining


def _execute(
    argv: Sequence[str],
    worktree: Path,
    env: dict[str, str],
    *,
    deadline: float,
    cancel: threading.Event | None,
    runner: Runner | None,
) -> _Outcome:
    remaining = _remaining_or_stop(deadline, cancel)
    wrapped = sandbox.wrap(list(argv), worktree, "workspace-write")
    command_env = dict(env)
    started = time.monotonic()
    if runner is not None:
        result = runner(wrapped, worktree, command_env, remaining)
        elapsed = max(0.0, time.monotonic() - started)
        if cancel is not None and cancel.is_set():
            return _Outcome(result.returncode, result.stdout or "", result.stderr or "", elapsed, cancelled=True)
        timed_out = elapsed >= remaining or result.returncode == 124
        return _Outcome(result.returncode, result.stdout or "", result.stderr or "", elapsed, timed_out=timed_out)

    table = procs.ProcessTable()
    try:
        pid = table.start(wrapped, worktree, command_env)
    except procs.ProcError:
        return _Outcome(127, "", "command could not start", time.monotonic() - started)
    timeout = False
    cancelled = False
    try:
        while True:
            _, _, _, code = table.read(pid)
            if code is not None:
                break
            if cancel is not None and cancel.is_set():
                cancelled = True
                break
            if time.monotonic() >= deadline:
                timeout = True
                break
            time.sleep(min(0.05, max(0.001, _remaining(deadline))))
    finally:
        table.stop(pid)
    output, _, _, code = table.read(pid)
    exit_code = code if code is not None else 124
    return _Outcome(
        exit_code,
        output,
        "",
        max(0.0, time.monotonic() - started),
        timed_out=timeout or exit_code == 124,
        cancelled=cancelled,
    )


def _clean_tail(text: str) -> str:
    return store_mod._SECRET_TEXT.sub("[redacted]", text)[-2000:]


def _last_number(text: str) -> float | None:
    lines = text.splitlines()
    line = next((line.strip() for line in reversed(lines) if line.strip()), "")
    try:
        value = float(line)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _export_base(
    project: Path, root: Path, base: str, env: dict[str, str], deadline: float, filters: Sequence[str]
) -> Path:
    """The files of `base`, written with a private index so the project's own is not touched."""
    tree = root / "base"
    tree.mkdir(mode=0o700)
    private = {**env, "GIT_INDEX_FILE": str(root / "index")}
    _git_checked(project, [*filters, "read-tree", base], env=private, deadline=deadline)
    _git_checked(
        project, [*filters, "checkout-index", "--all", f"--prefix={tree}/"], env=private, deadline=deadline
    )
    return tree


def _apply_diff(tree: Path, diff: str, env: dict[str, str], deadline: float) -> None:
    """Outside any repository, before anything has run in this copy. All of it or none of it."""
    outside = {**env, "GIT_CEILING_DIRECTORIES": str(tree.parent)}
    for step in (("apply", "--check"), ("apply",)):
        _git_checked(tree, step, env=outside, deadline=deadline, input_text=diff)


def _remove(path: Path) -> None:
    """Delete a copy even where the program took permissions away; links are not followed."""
    for folder, names, _files in os.walk(path, topdown=True, followlinks=False):
        for name in [".", *names]:
            entry = os.path.join(folder, name)
            if not os.path.islink(entry):
                with contextlib.suppress(OSError):
                    os.chmod(entry, 0o700)
    shutil.rmtree(path, ignore_errors=True)


def _fresh(source: Path, run: Path) -> Path:
    """A new copy for one command, so no run can leave anything for the next."""
    if run.exists() or run.is_symlink():
        _remove(run)
    if run.exists():
        raise ValueError("a copy could not be removed")
    shutil.copytree(source, run, symlinks=True)
    return run


def _got_worse(before: _Outcome, after: _Outcome) -> bool:
    """A check that failed before fails now in a new place, or no longer runs to its end."""
    if after.timed_out and not before.timed_out:
        return True
    # pytest: 1 is "tests failed", 2 and up is "could not run them all". Any other way of ending is worse too.
    if before.code in (1, 2) and after.code not in (0, before.code):
        return True
    return bool(set(FAILED_IDS.findall(after.stdout)) - set(FAILED_IDS.findall(before.stdout)))


def _record_check(
    argv: tuple[str, ...],
    outcome: _Outcome,
    before_failed: bool,
) -> dict[str, Any]:
    return {
        "argv": argv,
        "exit": outcome.code,
        "seconds": round(outcome.seconds, 3),
        "tail": _clean_tail(outcome.stdout + outcome.stderr),
        "failed_before": before_failed,
        "passed_after": outcome.code == 0 and not outcome.timed_out and not outcome.cancelled,
    }


def run(
    trial: Trial,
    *,
    timeout_s: float = 1800,
    cancel: threading.Event | None = None,
    runner: Runner | None = None,
) -> TrialResult:
    """Measure a patch in isolation; only evidence can make a trial succeed."""
    started = time.monotonic()
    if not isinstance(timeout_s, (int, float)) or not math.isfinite(float(timeout_s)) or timeout_s <= 0:
        return _result(started, "timeout must be a positive finite number")
    deadline = started + float(timeout_s)
    if cancel is not None and cancel.is_set():
        return _result(started, "trial cancelled")
    try:
        project, files = _validate_trial(trial, deadline)
    except _Stopped as exc:
        return _result(started, exc.reason)
    except subprocess.TimeoutExpired:
        return _result(started, "trial timed out")
    except (AttributeError, TypeError, ValueError, OSError) as exc:
        return _result(started, str(exc) or "invalid trial")

    pre_env = _git_env(Path("/dev/null"))
    try:
        top = _git_checked(
            project,
            ["rev-parse", "--show-toplevel"],
            env=pre_env,
            deadline=deadline,
        ).strip()
        if Path(top).resolve() != project:
            return _result(started, "project must be the git repository root", files=files)
        resolved_base = _git_checked(
            project,
            ["rev-parse", "--verify", f"{trial.base}^{{commit}}"],
            env=pre_env,
            deadline=deadline,
        ).strip()
        if resolved_base.casefold() != trial.base.casefold():
            return _result(started, "base commit id does not exist", files=files)
        symlinks, submodules = _base_tree(project, trial.base, pre_env, deadline)
        for raw_path in files:
            path = raw_path.casefold()
            if any(path == link or path.startswith(link + "/") for link in symlinks):
                return _result(started, "diff path goes through a symlink", files=files)
            if any(path == link or path.startswith(link + "/") for link in submodules):
                return _result(started, "diff touches a submodule", files=files)
        filter_options = _configured_filters(project, trial.base, pre_env, deadline)
    except _Stopped as exc:
        return _result(started, exc.reason, files=files)
    except (OSError, ValueError, subprocess.SubprocessError, UnicodeError):
        return _result(started, "project is not a git repository or base is unavailable", files=files)

    if runner is None and not sandbox.available():
        return _result(started, "bubblewrap sandbox is unavailable")

    root: Path | None = None
    env: dict[str, str] = {}
    git_env: dict[str, str] = {}
    check_results: list[dict] = []
    before_value: float | None = None
    after_value: float | None = None
    test_name = " ".join(trial.measure)
    failed_before = False
    passed_after = False

    try:
        root = _make_worktree_root(project)
        env = _environment()
        git_env = _git_env(root)
        base_tree = _export_base(project, root, trial.base, git_env, deadline, filter_options)
        changed_tree = _fresh(base_tree, root / "changed")
        try:
            _apply_diff(changed_tree, trial.diff, git_env, deadline)
        except ValueError:
            raise ValueError("the diff does not apply to this base") from None
        work = root / "work"

        before_values: list[float] = []
        measure = tuple(trial.measure)
        for _ in range(3 if trial.better != "pass" else 1):
            _remaining_or_stop(deadline, cancel)
            worktree = _fresh(base_tree, work)
            outcome = _execute(measure, worktree, env, deadline=deadline, cancel=cancel, runner=runner)
            if outcome.cancelled:
                raise _Stopped("trial cancelled")
            if outcome.timed_out:
                raise _Stopped("trial timed out")
            if trial.better == "pass":
                if outcome.code in {126, 127}:
                    raise ValueError("measure could not start")
                if outcome.code == 0:
                    raise ValueError("measure did not fail on base")
                failed_before = True
                break
            if outcome.code != 0:
                raise ValueError("measure failed on base")
            value = _last_number(outcome.stdout)
            if value is None:
                raise ValueError("measure did not print a finite number")
            before_values.append(value)
        if before_values:
            before_value = float(median(before_values))

        baseline_checks: list[_Outcome] = []
        for check in trial.checks:
            _remaining_or_stop(deadline, cancel)
            worktree = _fresh(base_tree, work)
            outcome = _execute(tuple(check), worktree, env, deadline=deadline, cancel=cancel, runner=runner)
            if outcome.cancelled:
                raise _Stopped("trial cancelled")
            baseline_checks.append(outcome)

        worktree = _fresh(changed_tree, work)
        measurement_failure: str | None = None
        clearly_better = trial.better == "pass"
        if trial.better == "pass":
            outcome = _execute(measure, worktree, env, deadline=deadline, cancel=cancel, runner=runner)
            if outcome.cancelled:
                raise _Stopped("trial cancelled")
            if outcome.timed_out:
                raise _Stopped("trial timed out")
            if outcome.code != 0:
                measurement_failure = "measure did not pass after the change"
            else:
                passed_after = True
        else:
            after_values: list[float] = []
            for _ in range(3):
                _remaining_or_stop(deadline, cancel)
                worktree = _fresh(changed_tree, work)
                outcome = _execute(measure, worktree, env, deadline=deadline, cancel=cancel, runner=runner)
                if outcome.cancelled:
                    raise _Stopped("trial cancelled")
                if outcome.timed_out:
                    raise _Stopped("trial timed out")
                if outcome.code != 0:
                    measurement_failure = "measure failed after the change"
                    break
                value = _last_number(outcome.stdout)
                if value is None:
                    measurement_failure = "measure did not print a finite number"
                    break
                after_values.append(value)
            if after_values:
                after_value = float(median(after_values))
            if measurement_failure is None:
                clearly_better = (
                    all(after < before for after in after_values for before in before_values)
                    if trial.better == "lower"
                    else all(after > before for after in after_values for before in before_values)
                )

        regression = False
        for check, before_check in zip(trial.checks, baseline_checks, strict=True):
            _remaining_or_stop(deadline, cancel)
            worktree = _fresh(changed_tree, work)
            after_check = _execute(tuple(check), worktree, env, deadline=deadline, cancel=cancel, runner=runner)
            if after_check.cancelled:
                raise _Stopped("trial cancelled")
            before_failed = (
                before_check.code != 0 or before_check.timed_out or before_check.cancelled
            )
            record = _record_check(tuple(check), after_check, before_failed)
            record["seconds"] = round(before_check.seconds + after_check.seconds, 3)
            record["before_exit"] = before_check.code
            record["before_tail"] = _clean_tail(before_check.stdout + before_check.stderr)
            check_results.append(record)
            if after_check.code != 0 and (not before_failed or _got_worse(before_check, after_check)):
                regression = True

        if regression:
            raise ValueError("a check regressed")
        if measurement_failure is not None:
            raise ValueError(measurement_failure)
        if not clearly_better:
            raise ValueError("not clearly better")

        result = TrialResult(
            True,
            "measured improvement",
            before_value,
            after_value,
            test_name,
            failed_before,
            passed_after,
            tuple(check_results),
            files,
            max(0.0, time.monotonic() - started),
        )
        final_result = result
    except _Stopped as exc:
        final_result = _result(
            started,
            exc.reason,
            before=before_value,
            after=after_value,
            test=test_name,
            failed_before=failed_before,
            passed_after=passed_after,
            checks=check_results,
            files=files,
        )
    except KeyboardInterrupt:
        final_result = _result(
            started,
            "trial interrupted",
            before=before_value,
            after=after_value,
            test=test_name,
            failed_before=failed_before,
            passed_after=passed_after,
            checks=check_results,
            files=files,
        )
    except (OSError, ValueError, subprocess.SubprocessError, UnicodeError) as exc:
        final_result = _result(
            started,
            str(exc) or "trial failed",
            before=before_value,
            after=after_value,
            test=test_name,
            failed_before=failed_before,
            passed_after=passed_after,
            checks=check_results,
            files=files,
        )
    except RuntimeError as exc:
        final_result = _result(
            started,
            f"trial runner failed ({type(exc).__name__})",
            before=before_value,
            after=after_value,
            test=test_name,
            failed_before=failed_before,
            passed_after=passed_after,
            checks=check_results,
            files=files,
        )
    finally:
        if root is not None:
            _remove(root)
    return replace(final_result, seconds=max(0.0, time.monotonic() - started))
