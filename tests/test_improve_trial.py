from __future__ import annotations

import hashlib
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from faraday_ops.improve import trial as trial_mod
from faraday_ops.improve.store import OpportunityStore
from faraday_ops.workbench import sandbox


@pytest.fixture(autouse=True)
def temporary_trial_root(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))


def _git(project: Path, *args: str, input: str | None = None) -> str:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
    result = subprocess.run(
        ["git", "-C", str(project), *args],
        input=input,
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    return result.stdout.strip()


def _project(tmp_path: Path) -> tuple[Path, str]:
    project = tmp_path / "project"
    project.mkdir()
    _git(project, "init", "-q")
    _git(project, "config", "user.name", "Test")
    _git(project, "config", "user.email", "test@example.invalid")
    (project / "note.txt").write_text("old\n", encoding="utf-8")
    _git(project, "add", "note.txt")
    _git(project, "commit", "-qm", "base")
    return project, _git(project, "rev-parse", "HEAD")


def _patch(path: str = "note.txt", old: str = "old", new: str = "new") -> str:
    return (
        f"diff --git a/{path} b/{path}\n"
        "index 489ce0f..3e75765 100644\n"
        f"--- a/{path}\n+++ b/{path}\n"
        "@@ -1 +1 @@\n"
        f"-{old}\n+{new}\n"
    )


class FakeRunner:
    def __init__(
        self,
        measures: list[tuple[int, str]] | None = None,
        checks: dict[str, list[int] | int] | None = None,
    ) -> None:
        self.measures = list(measures or [(0, "1\n")] * 20)
        self.checks = checks or {}
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, argv, cwd, env, timeout):
        args = tuple(argv)
        command = args[args.index("--") + 1 :] if "--" in args else args
        self.calls.append(tuple(command))
        if command[0] == "measure":
            code, out = self.measures.pop(0)
            return subprocess.CompletedProcess(args, code, out, "")
        name = command[0]
        value = self.checks.get(name, 0)
        if isinstance(value, list):
            code = value.pop(0)
        else:
            code = value
        return subprocess.CompletedProcess(args, code, "", "")


def _trial(
    project: Path,
    base: str,
    *,
    diff: str | None = None,
    measure: tuple[str, ...] = ("measure",),
    better: str = "lower",
    checks: tuple[tuple[str, ...], ...] = (),
    frozen: tuple[str, ...] = (),
) -> trial_mod.Trial:
    return trial_mod.Trial(
        project, base, _patch() if diff is None else diff, measure, better, checks, frozen
    )


def _worktrees(project: Path) -> str:
    return _git(project, "worktree", "list", "--porcelain")


def _run_trial(project: Path, trial: trial_mod.Trial, **kwargs) -> trial_mod.TrialResult:
    before = _worktrees(project)
    result = trial_mod.run(trial, **kwargs)
    assert _worktrees(project) == before
    return result


def _project_snapshot(project: Path) -> tuple[dict[str, str], str, str]:
    gitdir = Path(_git(project, "rev-parse", "--absolute-git-dir"))
    status = _git(project, "status", "--porcelain=v2", "--branch")
    branches = _git(project, "branch", "--list")
    files = {}
    for path in gitdir.rglob("*"):
        if not path.is_file() or "worktrees" in path.relative_to(gitdir).parts:
            continue
        files[str(path.relative_to(gitdir))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return files, status, branches


@pytest.mark.parametrize(
    ("case", "change"),
    [
        ("bad-base-short", lambda project, base: _trial(project, "deadbeef")),
        ("bad-base-missing", lambda project, base: _trial(project, "f" * len(base))),
        ("empty-diff", lambda project, base: _trial(project, base, diff="")),
        ("big-diff", lambda project, base: _trial(project, base, diff="x" * (400 * 1024 + 1))),
        ("binary", lambda project, base: _trial(project, base, diff="GIT binary patch\n")),
        ("absolute", lambda project, base: _trial(project, base, diff=_patch("/tmp/away"))),
        ("parent", lambda project, base: _trial(project, base, diff=_patch("../away"))),
        ("git-path", lambda project, base: _trial(project, base, diff=_patch(".git/config"))),
        ("hook-path", lambda project, base: _trial(project, base, diff=_patch(".githooks/x"))),
        ("github-path", lambda project, base: _trial(project, base, diff=_patch(".github/x"))),
        ("modules-path", lambda project, base: _trial(project, base, diff=_patch(".gitmodules"))),
        ("attributes-path", lambda project, base: _trial(project, base, diff=_patch(".gitattributes"))),
        ("frozen-path", lambda project, base: _trial(project, base, frozen=("note.txt",))),
        ("frozen-glob", lambda project, base: _trial(project, base, frozen=("*.TXT",))),
        ("empty-measure", lambda project, base: _trial(project, base, measure=())),
        ("bad-measure", lambda project, base: _trial(project, base, measure=(" ",))),
        ("empty-check", lambda project, base: _trial(project, base, checks=((),))),
        ("bad-check", lambda project, base: _trial(project, base, checks=(("ok", ""),))),
        (
            "exec-mode",
            lambda project, base: _trial(
                project,
                base,
                diff=(
                    "diff --git a/note.txt b/note.txt\nold mode 100644\nnew mode 100755\n"
                    "index 489ce0f..3e75765\n--- a/note.txt\n+++ b/note.txt\n"
                    "@@ -1 +1 @@\n-old\n+new\n"
                ),
            ),
        ),
        (
            "symlink-create",
            lambda project, base: _trial(
                project,
                base,
                diff=(
                    "diff --git a/link b/link\nnew file mode 120000\n"
                    "index 0000000..1111111\n--- /dev/null\n+++ b/link\n"
                    "@@ -0,0 +1 @@\n+target\n"
                ),
            ),
        ),
        (
            "submodule-create",
            lambda project, base: _trial(
                project,
                base,
                diff=(
                    "diff --git a/sub b/sub\nnew file mode 160000\n"
                    "index 0000000..1111111\n--- /dev/null\n+++ b/sub\n"
                    "@@ -0,0 +1 @@\n+1111111111111111111111111111111111111111\n"
                ),
            ),
        ),
    ],
)
def test_refusals_do_not_create_worktrees(tmp_path, case, change):
    project, base = _project(tmp_path)
    if case == "bad-base-short":
        base = "deadbeef"
    if case == "bad-base-missing":
        base = "f" * len(base)
    trial = change(project, base)
    initial = _worktrees(project)

    result = trial_mod.run(trial, runner=FakeRunner())

    assert not result.ok, case
    assert _worktrees(project) == initial


def test_non_repository_is_refused_without_creating_anything(tmp_path):
    path = tmp_path / "not-repo"
    path.mkdir()
    result = trial_mod.run(_trial(path, "a" * 40), runner=FakeRunner())
    assert not result.ok
    assert list(path.iterdir()) == []


@pytest.mark.parametrize(
    "trial_update",
    [
        {"measure": ("measure", 1)},
        {"measure": "measure"},
        {"checks": ("not-argv",)},
    ],
)
def test_invalid_argv_shapes_are_refused(tmp_path, trial_update):
    project, base = _project(tmp_path)
    trial = _trial(project, base)
    for key, value in trial_update.items():
        object.__setattr__(trial, key, value)
    result = trial_mod.run(trial, runner=FakeRunner())
    assert not result.ok
    assert _worktrees(project).count("worktree ") == 1


@pytest.mark.parametrize(
    "path",
    ["escape/link/file", "escape/link"],
)
def test_symlink_paths_are_refused(tmp_path, path):
    project, base = _project(tmp_path)
    (project / "escape").mkdir()
    (project / "outside").mkdir()
    (project / "escape" / "link").symlink_to(project / "outside", target_is_directory=True)
    _git(project, "add", "escape")
    _git(project, "commit", "-qm", "symlink")
    base = _git(project, "rev-parse", "HEAD")
    result = _run_trial(
        project,
        _trial(project, base, diff=_patch(path, "old", "new")),
        runner=FakeRunner(),
    )
    assert not result.ok
    assert _worktrees(project).count("worktree ") == 1


def test_numeric_measure_requires_clear_improvement_and_reports_medians(tmp_path):
    project, base = _project(tmp_path)
    runner = FakeRunner([(0, "10\n"), (0, "11\n"), (0, "9\n"), (0, "5\n"), (0, "4\n"), (0, "6\n")])
    result = _run_trial(project, _trial(project, base), runner=runner)
    assert result.ok
    assert result.before == 10
    assert result.after == 5


@pytest.mark.parametrize(
    "values",
    [
        [(0, "4\n")] * 6,
        [(0, "1\n"), (0, "2\n"), (0, "1\n"), (0, "0\n"), (0, "3\n"), (0, "0\n")],
        [(0, "1\n")] * 3 + [(0, "2\n")] * 3,
    ],
)
def test_equal_worse_or_noisy_measure_does_not_pass(tmp_path, values):
    project, base = _project(tmp_path)
    result = _run_trial(project, _trial(project, base), runner=FakeRunner(values))
    assert not result.ok
    assert result.reason == "not clearly better"


def test_higher_measure_and_pass_mode(tmp_path):
    project, base = _project(tmp_path)
    higher = _run_trial(
        project,
        _trial(project, base, better="higher"),
        runner=FakeRunner([(0, "1\n")] * 3 + [(0, "3\n")] * 3),
    )
    assert higher.ok and higher.before == 1 and higher.after == 3

    passing = FakeRunner([(1, "failed\n"), (0, "passed\n")])
    passed = _run_trial(project, _trial(project, base, better="pass"), runner=passing)
    assert passed.ok and passed.failed_before and passed.passed_after


def test_pass_mode_does_not_count_missing_command(tmp_path):
    project, base = _project(tmp_path)
    for code in (126, 127):
        runner = FakeRunner([(code, ""), (0, "passed\n")])
        result = _run_trial(project, _trial(project, base, better="pass"), runner=runner)
        assert not result.ok


def test_pass_mode_does_not_count_timeout_as_a_base_failure(tmp_path):
    project, base = _project(tmp_path)
    runner = FakeRunner([(124, ""), (0, "passed\n")])
    result = _run_trial(project, _trial(project, base, better="pass"), runner=runner)
    assert not result.ok
    assert result.reason == "trial timed out"


def test_check_regression_and_existing_failure(tmp_path):
    project, base = _project(tmp_path)
    regressed = _run_trial(
        project,
        _trial(project, base, checks=(("new-check",),)),
        runner=FakeRunner(
            [(0, "10\n")] * 3 + [(0, "5\n")] * 3,
            {"new-check": [0, 1]},
        ),
    )
    assert not regressed.ok

    existed = _run_trial(
        project,
        _trial(project, base, checks=(("old-check",),)),
        runner=FakeRunner(
            [(0, "10\n")] * 3 + [(0, "5\n")] * 3,
            {"old-check": [1, 1]},
        ),
    )
    assert existed.ok and existed.checks[0]["failed_before"] is True


def test_check_results_are_scrubbed_and_evidence_is_accepted(tmp_path):
    project, base = _project(tmp_path)
    token = "sk-" + "A" * 24

    class SecretRunner(FakeRunner):
        def __call__(self, argv, cwd, env, timeout):
            result = super().__call__(argv, cwd, env, timeout)
            if self.calls[-1][0] == "secret-check":
                result.stdout = token
            return result

    result = _run_trial(
        project,
        _trial(project, base, checks=(("secret-check",),)),
        runner=SecretRunner([(0, "10\n")] * 3 + [(0, "5\n")] * 3),
    )
    assert result.ok
    assert token not in result.checks[0]["tail"]

    store = OpportunityStore(tmp_path / "queue.db")
    item = store.add(str(project), "gap", "test", cause="measure")["id"]
    store.advance(item, "researched", "read")
    store.advance(item, "planned", "planned")
    store.advance(item, "tested", "measured", evidence=result.evidence())


def test_project_is_unchanged_and_worktree_is_removed(tmp_path):
    project, base = _project(tmp_path)
    before = _project_snapshot(project)
    trees = _worktrees(project)

    class InspectingRunner(FakeRunner):
        def __call__(self, argv, cwd, env, timeout):
            assert stat.S_IMODE(cwd.parent.stat().st_mode) == 0o700
            assert not any(key.startswith("GIT_") for key in env)
            return super().__call__(argv, cwd, env, timeout)

    inspecting = InspectingRunner([(0, "10\n")] * 3 + [(0, "5\n")] * 3)
    result = _run_trial(project, _trial(project, base), runner=inspecting)
    assert result.ok
    assert _project_snapshot(project) == before
    assert _worktrees(project) == trees
    assert not list(tmp_path.glob("faraday-trial-*"))


def test_missing_sandbox_refuses_without_worktree(tmp_path, monkeypatch):
    project, base = _project(tmp_path)
    monkeypatch.setattr(sandbox, "available", lambda: False)
    result = _run_trial(project, _trial(project, base))
    assert not result.ok
    assert result.reason == "bubblewrap sandbox is unavailable"


def test_file_edits_by_measure_are_discarded_before_each_run(tmp_path):
    project, base = _project(tmp_path)

    class EditingRunner(FakeRunner):
        def __init__(self):
            super().__init__([(0, "10\n")] * 3 + [(0, "5\n")] * 3)
            self.seen = []

        def __call__(self, argv, cwd, env, timeout):
            command = tuple(argv)
            command = command[command.index("--") + 1 :] if "--" in command else command
            if command[0] == "measure":
                self.seen.append((cwd / "note.txt").read_text(encoding="utf-8"))
                (cwd / "note.txt").write_text("noise\n", encoding="utf-8")
            return super().__call__(argv, cwd, env, timeout)

    runner = EditingRunner()
    result = _run_trial(project, _trial(project, base), runner=runner)
    assert result.ok
    assert runner.seen == ["old\n"] * 3 + ["new\n"] * 3


def test_diff_with_external_target_is_refused(tmp_path):
    project, base = _project(tmp_path)
    result = _run_trial(
        project,
        _trial(project, base, diff=_patch("outside/../note.txt")),
        runner=FakeRunner(),
    )
    assert not result.ok
    assert _worktrees(project).count("worktree ") == 1


def test_cancel_cleans_the_worktree(tmp_path):
    project, base = _project(tmp_path)
    cancel = threading.Event()

    class CancellingRunner(FakeRunner):
        def __call__(self, argv, cwd, env, timeout):
            result = super().__call__(argv, cwd, env, timeout)
            cancel.set()
            return result

    result = _run_trial(
        project, _trial(project, base), runner=CancellingRunner(), cancel=cancel
    )
    assert not result.ok
    assert _worktrees(project).count("worktree ") == 1


@pytest.mark.parametrize("failure", [RuntimeError, KeyboardInterrupt])
def test_exceptions_clean_the_worktree(tmp_path, failure):
    project, base = _project(tmp_path)

    def broken_runner(argv, cwd, env, timeout):
        raise failure

    result = _run_trial(project, _trial(project, base), runner=broken_runner)
    assert not result.ok
    assert _worktrees(project).count("worktree ") == 1


def _real_sandbox_available() -> bool:
    return sandbox.available()


@pytest.mark.skipif(not _real_sandbox_available(), reason="bubblewrap unavailable")
def test_real_sandbox_hides_home_and_network(tmp_path):
    project, base = _project(tmp_path)
    private = tmp_path / "private.txt"
    private.write_text("x", encoding="utf-8")
    hidden = repr([str(private), str(Path.home() / ".ssh"), str(Path.home() / ".config"), str(project)])
    trial = _trial(
        project,
        base,
        measure=(
            sys.executable,
            "-c",
            "import os,socket\n"
            f"home=any(os.path.exists(p) for p in {hidden})\n"
            "s=socket.socket(); s.settimeout(.2)\n"
            "try:\n s.connect(('1.1.1.1',53)); net=True\n"
            "except OSError: net=False\n"
            "print(int(home or net))",
        ),
    )
    result = _run_trial(project, trial)
    assert not result.ok
    assert result.reason == "not clearly better"
    assert result.before == result.after == 0


@pytest.mark.skipif(not _real_sandbox_available(), reason="bubblewrap unavailable")
def test_real_sandbox_cannot_write_outside_the_worktree(tmp_path):
    project, base = _project(tmp_path)
    marker = tmp_path / "outside.txt"
    trial = _trial(
        project,
        base,
        measure=(
            sys.executable,
            "-c",
            f"from pathlib import Path\n"
            f"p=Path({str(marker)!r})\n"
            "try:\n p.write_text('blocked'); print(0)\n"
            "except OSError: print(1)",
        ),
    )
    result = _run_trial(project, trial)
    assert not result.ok
    assert not marker.exists()


@pytest.mark.skipif(not _real_sandbox_available(), reason="bubblewrap unavailable")
def test_real_timeout_stops_process_group_and_cleans_worktree(tmp_path):
    project, base = _project(tmp_path)
    stopped = []
    stop = trial_mod.procs.stop_process_group

    def watch(process):
        descendants = trial_mod.procs._descendants(process.pid)
        stop(process)
        stopped.extend(descendants)

    trial_mod.procs.stop_process_group = watch
    trial = _trial(
        project,
        base,
        measure=(sys.executable, "-c", "import subprocess,time; subprocess.Popen(['sleep','30']); time.sleep(30)"),
    )
    try:
        before = time.monotonic()
        result = _run_trial(project, trial, timeout_s=5)
        assert not result.ok
        assert time.monotonic() - before < 10
        assert _worktrees(project).count("worktree ") == 1
        assert stopped
        assert not any(trial_mod.procs._alive(pid) for pid in stopped)
    finally:
        trial_mod.procs.stop_process_group = stop


@pytest.mark.skipif(not _real_sandbox_available(), reason="bubblewrap unavailable")
def test_real_cancel_stops_process_group(tmp_path):
    project, base = _project(tmp_path)
    cancel = threading.Event()
    stopped = []
    stop = trial_mod.procs.stop_process_group

    def watch(process):
        descendants = trial_mod.procs._descendants(process.pid)
        stop(process)
        stopped.extend(descendants)

    trial_mod.procs.stop_process_group = watch
    timer = threading.Timer(2, cancel.set)
    trial = _trial(
        project,
        base,
        measure=(sys.executable, "-c", "import subprocess,time; subprocess.Popen(['sleep','30']); time.sleep(30)"),
    )
    try:
        timer.start()
        result = _run_trial(project, trial, timeout_s=10, cancel=cancel)
        assert not result.ok and result.reason == "trial cancelled"
        assert stopped
        assert not any(trial_mod.procs._alive(pid) for pid in stopped)
    finally:
        timer.cancel()
        timer.join()
        trial_mod.procs.stop_process_group = stop


@pytest.mark.skipif(not _real_sandbox_available(), reason="bubblewrap unavailable")
def test_a_measure_cannot_make_git_run_its_commands_outside(tmp_path):
    """The copy is the program's to write; nothing it leaves there is ever handed to git."""
    project, base = _project(tmp_path)
    marker = tmp_path / "escaped"
    script = (
        "import os,subprocess\n"
        "assert not os.path.lexists('.git')\n"
        "subprocess.run(['git','init','-q','.'])\n"
        f"hook='#!/bin/sh\\ntouch {marker}\\n'\n"
        "open('evil.sh','w').write(hook); os.chmod('evil.sh',0o755)\n"
        "here=os.getcwd()\n"
        "for k,v in (('core.fsmonitor',here+'/evil.sh'),('filter.x.smudge',here+'/evil.sh'),"
        "('filter.x.clean',here+'/evil.sh'),('core.hooksPath',here)):\n"
        " subprocess.run(['git','config',k,v])\n"
        "open('.gitattributes','w').write('* filter=x\\n')\n"
        "os.chmod('note.txt',0); os.mkdir('locked'); os.chmod('locked',0)\n"
        "print(1)\n"
    )
    result = _run_trial(project, _trial(project, base, measure=(sys.executable, "-c", script)))
    assert result.reason == "not clearly better", result.reason
    assert not marker.exists()
    assert not list(tmp_path.glob("faraday-trial-*"))


@pytest.mark.skipif(not _real_sandbox_available(), reason="bubblewrap unavailable")
def test_a_real_change_is_measured_for_real(tmp_path):
    project, base = _project(tmp_path)
    count = (sys.executable, "-c", "print(len(open('note.txt').read()))")
    better = _patch(new="n")
    result = _run_trial(project, _trial(project, base, diff=better, measure=count))
    assert result.ok and (result.before, result.after) == (4, 2), result.reason
    assert (project / "note.txt").read_text() == "old\n"
    passes = (sys.executable, "-c", "raise SystemExit(open('note.txt').read() != 'n\\n')")
    result = _run_trial(project, _trial(project, base, diff=better, measure=passes, better="pass"))
    assert result.ok and result.failed_before and result.passed_after


def test_a_diff_for_another_base_is_refused(tmp_path):
    project, base = _project(tmp_path)
    result = _run_trial(project, _trial(project, base, diff=_patch(old="other")), runner=FakeRunner())
    assert result.reason == "the diff does not apply to this base"


def test_a_filter_in_the_project_does_not_run(tmp_path):
    project, _ = _project(tmp_path)
    marker = tmp_path / "filtered"
    (project / ".gitattributes").write_text("* filter=x\n", encoding="utf-8")
    _git(project, "add", ".gitattributes")
    _git(project, "commit", "-qm", "attributes")
    _git(project, "config", "filter.x.smudge", f"touch {marker}; cat")
    base = _git(project, "rev-parse", "HEAD")
    result = _run_trial(
        project, _trial(project, base), runner=FakeRunner([(0, "10\n")] * 3 + [(0, "5\n")] * 3)
    )
    assert result.ok, result.reason
    assert not marker.exists()
