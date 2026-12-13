"""The rails an unattended build may not leave, checked without a model.

The night shift hands work to a free CLI agent, and a free CLI agent is an
unverified text generator with a quota. Everything here is deterministic and
testable, because the alternative - asking the same agent whether it behaved -
is the failure this module exists to prevent.

Three checks, applied to the staged diff in a disposable worktree:

* **Paths.** A frozen file is refused outright. The list is deliberately
  recursive: `faraday_ops/offload.py` is the thing that supervises the agent,
  `self_build.py` and `rails.py` are the leash, `config/` is owner policy,
  `deploy/` and `.githooks/` are the machine, `AGENTS.md` and `SOUL.md` are the
  constitution. An agent may propose a change to any of them in prose; it may
  not land one.
* **Size.** At most a handful of files and a few hundred lines. A patch that
  large cannot be reviewed by a human in the morning, and "reviewable while
  nobody watched" is the whole point.
* **Content.** Added lines are scanned for the handful of calls that turn a
  patch into an escape: a shell, `eval`, a push, `sudo`, a unit change, a
  recursive delete, a credential read, a knowledge-base delete.

`Budget` is the other half: the reasons the shift stops even when nothing is
wrong - wall clock, handoffs spent, three failures in a row, a hot card, a full
disk. It returns a sentence, not a boolean, so the Telegram message and the
journal say why.
"""
from __future__ import annotations

import fnmatch
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from . import verifier_extras

# An agent may never edit its own leash, the machine, or the constitution.
FROZEN_PATHS = frozenset(
    {
        "faraday_ops/offload.py",
        "faraday_ops/rails.py",
        "faraday_ops/self_build.py",
        "faraday_ops/worker.py",
        "faraday_ops/notify.py",
        # The daemon's own guardrails: the sprint denylist, the GPU budget and
        # lease, the desktop grant, the loop, and the Telegram allowlist.
        "faraday_ops/sprint.py",
        "faraday_ops/budget.py",
        "faraday_ops/gpu.py",
        "faraday_ops/desktop.py",
        "faraday_ops/desktop_backend.py",
        "faraday_ops/desktop_x11.py",
        "faraday_ops/desktop_macos.py",
        "faraday_ops/desktop_windows.py",
        "faraday_ops/daemon.py",
        "daemons/telegram_control.py",
        "mcp_servers/verifier_gate.py",
        # What decides what may run, be sent, be trusted or be kept: policy, sandbox, approvals,
        # the two servers, sending, connectors, and the trials that judge a change.
        "faraday_ops/session.py",
        "faraday_ops/childenv.py",
        "faraday_ops/connectors.py",
        "faraday_ops/licenses.py",
        "faraday_ops/outbox.py",
        "faraday_ops/parts.py",
        "faraday_ops/outbox_grants.py",
        "faraday_ops/outbox_google.py",
        "faraday_ops/outbox_microsoft.py",
        "faraday_ops/outbox_smtp.py",
        "faraday_ops/control/server.py",
        "faraday_ops/improve/apply.py",
        "faraday_ops/improve/checks.py",
        "faraday_ops/improve/store.py",
        "faraday_ops/improve/trial.py",
        "faraday_ops/workbench/consent.py",
        "faraday_ops/workbench/convtree.py",
        "faraday_ops/workbench/argshape.py",
        "faraday_ops/workbench/driver.py",
        "faraday_ops/workbench/egress_keys.py",
        "faraday_ops/workbench/egress_proxy.py",
        "faraday_ops/workbench/egress_rules.py",
        "faraday_ops/workbench/egress_run.py",
        "faraday_ops/workbench/gitsafe.py",
        "faraday_ops/workbench/host.py",
        "faraday_ops/workbench/made.py",
        "faraday_ops/workbench/page_look.py",
        "faraday_ops/workbench/rules.py",
        "faraday_ops/workbench/runtime.py",
        "faraday_ops/workbench/sandbox.py",
        "faraday_ops/workbench/sandbox_macos.py",
        "faraday_ops/workbench/sandbox_macos_launch.py",
        "faraday_ops/workbench/screen_tools.py",
        "faraday_ops/workbench/tools.py",
        "faraday_ops/workbench/tools_base.py",
        "faraday_ops/workbench/tools_web.py",
        "faraday_ops/workbench/trust.py",
        "bootstrap.sh",
        "SOUL.md",
        "AGENTS.md",
    }
)
FROZEN_PREFIXES = (
    "config/",
    "deploy/",
    ".githooks/",
    ".github/",
    ".git/",
    ".worktrees/",
    ".freebuff/",
    ".hermes/",
    # Modules split out of frozen files. Code moved out of a frozen file stays frozen in
    # the module it moved to, including splits made later.
    "faraday_ops/offload_",
    "faraday_ops/sprint_",
    "faraday_ops/control/server_",
    "faraday_ops/workbench/runtime_",
    "faraday_ops/workbench/tools_",
)
FROZEN_GLOBS = ("requirements*.txt", "*.db", "*.db-wal", "*.db-shm", ".env", ".env.*")

IMAGE_SUFFIXES = (
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".bmp",
    ".tif",
    ".tiff",
    ".heic",
    ".heif",
)

CODE_SUFFIXES = (".py", ".sh", ".bash", ".ps1", ".js", ".mjs", ".cjs", ".ts")
# tests/ is not skipped: acceptance runs pytest in the worktree, so a
# conftest.py or test module executes before any reviewer reads it.
CONTENT_SKIP_PREFIXES = ("docs/",)

DANGEROUS_PATTERNS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("shell=True", re.compile(r"\bshell\s*=\s*True\b"), "spawns a shell"),
    ("os.system", re.compile(r"\bos\.system\s*\("), "shells out"),
    (
        "shell -c",
        re.compile(r"""['"](?:/(?:usr/)?bin/)?(?:ba|z|da)?sh['"]\s*,\s*['"]-c['"]"""),
        "runs a string through a shell",
    ),
    ("eval/exec", re.compile(r"(?<![.\w])(eval|exec)\s*\("), "executes a string as code"),
    ("git push", re.compile(r"\bgit\s+push\b"), "pushes to a remote"),
    (
        "privilege",
        re.compile(r"(?<![\w.])(sudo|doas|pkexec)\b"),
        "requests privilege",
    ),
    ("systemctl", re.compile(r"\bsystemctl\b"), "changes a unit"),
    (
        "recursive delete",
        re.compile(r"\brm\s+-[A-Za-z]*r[A-Za-z]*f|\brm\s+-[A-Za-z]*f[A-Za-z]*r"),
        "recursively deletes",
    ),
    (
        "credential read",
        re.compile(
            r"\.env\b|secrets\.env|"
            r"FARADAY_TELEGRAM_TOKEN|FARADAY_SHEETS_SECRET"
        ),
        "reads a credential",
    ),
    (
        "knowledge delete",
        re.compile(
            r"\bDROP\s+TABLE\b|"
            r"\bDELETE\s+FROM\s+(verification_logs|system_rules|memory_docs|entities|links)\b"
        ),
        "destroys rows in knowledge.db",
    ),
    (
        "database path",
        re.compile(
            r"(?i)(?:[\w./-]*knowledge\.db|[\w./-]*\.sqlite3?|/var/lib/faraday/[\w./-]+\.db)"
        ),
        "reads or writes a database path",
    ),
    (
        "download to shell",
        re.compile(r"\b(curl|wget)\b[^\n|]*\|\s*(sudo\s+)?(ba)?sh\b"),
        "pipes a download into a shell",
    ),
    (
        "dependency install",
        re.compile(
            r"\b(pip|pip3)\s+install\b|\bnpm\s+install\s+-g\b|\bapt(-get)?\s+install\b"
        ),
        "installs a dependency",
    ),
)

DIFF_FILE_RE = re.compile(r"^\+\+\+ b/(.+)$", re.MULTILINE)


@dataclass(frozen=True)
class FileChange:
    """One file in a proposed patch."""

    path: str
    added: int = 0
    removed: int = 0
    binary: bool = False


@dataclass(frozen=True)
class Verdict:
    """The rails' answer, with every reason that contributed."""

    ok: bool
    reasons: tuple[str, ...] = ()
    files: tuple[FileChange, ...] = ()
    added: int = 0
    removed: int = 0


@dataclass(frozen=True)
class Limits:
    """How large a single handed-off patch may be."""

    max_files: int = 8
    max_lines: int = 400


@dataclass(frozen=True)
class Budget:
    """The measured reasons the shift stops even when every patch is fine."""

    minutes: float = 360.0
    max_handoffs: int = 12
    max_items: int = 2
    max_consecutive_failures: int = 3
    max_gpu_c: float = 78.0
    min_disk_free_pct: float = 10.0
    started: datetime | None = None

    def stop_reason(
        self,
        *,
        now: datetime | None = None,
        handoffs: int = 0,
        consecutive_failures: int = 0,
        gpu_c: float | None = None,
        disk_used_pct: float | None = None,
    ) -> str | None:
        """One sentence, or None. An unmeasured sensor never stops a shift."""
        moment = now or datetime.now(UTC)
        start = self.started or moment
        elapsed_min = max(0.0, (moment - start).total_seconds() / 60.0)
        if elapsed_min >= self.minutes:
            return f"wall clock spent: {elapsed_min:.0f} min of {self.minutes:.0f}"
        if handoffs >= self.max_handoffs:
            return f"handoff budget spent: {handoffs} of {self.max_handoffs}"
        if consecutive_failures >= self.max_consecutive_failures:
            return (
                f"{consecutive_failures} consecutive items failed; "
                "stopping before it becomes a loop"
            )
        if gpu_c is not None and gpu_c >= self.max_gpu_c:
            return f"gpu at {gpu_c:.0f}C is at or above the {self.max_gpu_c:.0f}C ceiling"
        if disk_used_pct is not None and (100.0 - disk_used_pct) < self.min_disk_free_pct:
            return (
                f"disk {disk_used_pct:.0f}% used; "
                f"less than {self.min_disk_free_pct:.0f}% free"
            )
        return None


def frozen_path(path: str) -> bool:
    """Whether a path is outside what an unattended patch may touch."""
    cleaned = path.strip().removeprefix("./")
    if cleaned in FROZEN_PATHS:
        return True
    if any(cleaned.startswith(prefix) for prefix in FROZEN_PREFIXES):
        return True
    name = cleaned.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatch(name, pattern) for pattern in FROZEN_GLOBS)


def is_image(path: str) -> bool:
    return path.lower().endswith(IMAGE_SUFFIXES)


def parse_numstat(text: str) -> list[FileChange]:
    """`git diff --numstat`: added, removed, path. `-` means binary."""
    changes: list[FileChange] = []
    for line in (text or "").splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        added, removed, path = parts[0], parts[1], parts[2]
        binary = added == "-" or removed == "-"
        changes.append(
            FileChange(
                path=path.strip(),
                added=0 if binary else int(added or 0),
                removed=0 if binary else int(removed or 0),
                binary=binary,
            )
        )
    return changes


def parse_porcelain(text: str) -> dict[str, str]:
    """Path -> two-character status, from `git status --porcelain`."""
    statuses: dict[str, str] = {}
    for line in (text or "").splitlines():
        if len(line) < 4:
            continue
        code, path = line[:2], line[3:]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        statuses[path.strip().strip('"')] = code
    return statuses


def dangerous_lines(patch: str) -> list[str]:
    """Every rule-breaking added line, named by file and content."""
    violations: list[str] = []
    current = ""
    for line in (patch or "").splitlines():
        if line.startswith("+++ b/"):
            current = line[6:].strip()
            continue
        if line.startswith(("+++ ", "--- ")):
            continue
        if not line.startswith("+") or line.startswith("+++"):
            continue
        if current.startswith(CONTENT_SKIP_PREFIXES) or not current.endswith(CODE_SUFFIXES + verifier_extras.code_suffixes()):
            continue
        added = line[1:]
        for name, pattern, why in DANGEROUS_PATTERNS:
            if pattern.search(added):
                violations.append(f"{current}: {name} {why}: {added.strip()[:160]}")
    return violations


def evaluate(
    *,
    patch: str,
    numstat: str,
    porcelain: str,
    limits: Limits | None = None,
) -> Verdict:
    """Judge one staged patch. Empty is a failure, not a pass."""
    active = limits or Limits()
    changes = parse_numstat(numstat)
    statuses = parse_porcelain(porcelain)
    reasons: list[str] = []

    if not changes and not statuses:
        return Verdict(False, ("no change: the agent returned nothing that applies",))

    for change in changes:
        if frozen_path(change.path):
            reasons.append(f"{change.path} is frozen: an agent may not edit it")
        if is_image(change.path):
            reasons.append(f"{change.path} is an image; the photo airlock covers these")
        if change.binary:
            reasons.append(f"{change.path} is binary; only text patches are accepted")

    for path, code in statuses.items():
        if "D" in code and not frozen_path(path):
            reasons.append(f"{path} is deleted wholesale; propose a smaller change")

    total_lines = sum(change.added + change.removed for change in changes)
    if len(changes) > active.max_files:
        reasons.append(f"{len(changes)} files changed; the limit is {active.max_files}")
    if total_lines > active.max_lines:
        reasons.append(f"{total_lines} lines changed; the limit is {active.max_lines}")

    reasons.extend(dangerous_lines(patch))

    return Verdict(
        ok=not reasons,
        reasons=tuple(dict.fromkeys(reasons)),
        files=tuple(changes),
        added=sum(change.added for change in changes),
        removed=sum(change.removed for change in changes),
    )


SIZE_LIMIT_REASON = re.compile(r"^\d+ (?:files changed|lines changed); the limit is \d+$")


def only_size_limits(verdict: Verdict) -> bool:
    """Whether the only complaint is the patch's size, not its content or paths."""
    return bool(verdict.reasons) and all(
        SIZE_LIMIT_REASON.match(reason) for reason in verdict.reasons
    )


def plan_paths_violations(paths: Iterable[str]) -> list[str]:
    """A plan may name a frozen file; it still may not hand one off."""
    return [f"{path} is frozen" for path in paths if frozen_path(path)]


@dataclass
class ShiftState:
    """The counters `Budget` reads, kept together so the journal can print them."""

    started: datetime = field(default_factory=lambda: datetime.now(UTC))
    handoffs: int = 0
    landed: int = 0
    consecutive_failures: int = 0
    results: list[dict[str, Any]] = field(default_factory=list)
