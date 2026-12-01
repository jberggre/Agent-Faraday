"""Owner-controlled application and reversal of measured improvement cards."""
from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from .. import config as config_mod
from . import store as store_mod, trial as trial_mod

MAX_CARD_BYTES = trial_mod.MAX_DIFF_BYTES + 32 * 1024
_GIT_OPTIONS = (
    *trial_mod._GIT_CONFIG,
    "-c",
    "commit.gpgSign=false",
)
_FILTER_CACHE: dict[tuple[str, str], tuple[str, ...]] = {}
_RUNNER = Callable[
    [Sequence[str], Path, dict[str, str], float],
    subprocess.CompletedProcess[str],
]
_HOOK = Callable[[str], None]


def _json_digest(value: dict[str, Any]) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def card_digest(card: dict[str, Any]) -> str:
    """Digest exactly the data rendered in the owner's card."""
    visible = {
        key: card.get(key)
        for key in (
            "what",
            "why",
            "before",
            "after",
            "files",
            "diff",
            "risk",
            "checks",
            "base",
            "measure",
            "better",
            "frozen",
            "id",
            "project",
        )
    }
    return _json_digest(visible)


def attach(
    store: store_mod.OpportunityStore,
    opportunity_id: str,
    trial: trial_mod.Trial,
    result: trial_mod.TrialResult,
    *,
    runner: _RUNNER | None = None,
) -> dict[str, Any]:
    """Attach the exact measured patch and the evidence needed to review it."""
    row = store.get(opportunity_id)
    if row is None:
        raise ValueError(f"no opportunity {opportunity_id!r}")
    if row["state"] not in {"tested", "ready"}:
        raise ValueError("only a tested or ready opportunity can receive a card")
    if not result.ok:
        raise ValueError("a failed trial cannot become a ready card")
    if Path(trial.project).expanduser().resolve() != Path(row["project"]).resolve():
        raise ValueError("trial project does not match the opportunity")
    if not isinstance(trial.diff, str) or not trial.diff:
        raise ValueError("card diff is empty")
    encoded_diff = trial.diff.encode("utf-8")
    if len(encoded_diff) > trial_mod.MAX_DIFF_BYTES:
        raise ValueError("card diff is over 400 KB")
    if store_mod._SECRET_TEXT.search(trial.diff):
        raise ValueError("card diff contains a credential-like value")
    deadline = time.monotonic() + 30
    _, parsed_files = trial_mod._validate_trial(trial, deadline)
    files = list(parsed_files)
    if list(result.files) != files:
        raise ValueError("trial result files do not match the tested diff")
    verified = trial_mod.run(trial, runner=runner)
    if not verified.ok:
        raise ValueError(f"diff could not be verified for the card: {verified.reason}")
    card: dict[str, Any] = {
        "id": opportunity_id,
        "project": row["project"],
        "what": " ".join(str(row["title"]).splitlines()).strip()[:500],
        "why": str(
            row["evidence"].get("why")
            or row["evidence"].get("cause")
            or result.reason
        )[:1000],
        "before": verified.before,
        "after": verified.after,
        "files": files,
        "diff": trial.diff,
        "risk": str(
            row["evidence"].get("risk")
            or "Review the complete diff; only the listed files are changed."
        )[:1000],
        "checks": [list(check) for check in trial.checks],
        "base": trial.base,
        "measure": list(trial.measure),
        "better": trial.better,
        "frozen": list(trial.frozen),
        "diff_sha256": hashlib.sha256(encoded_diff).hexdigest(),
    }
    if not card["what"]:
        raise ValueError("card title must not be empty")
    command_text = [
        *card["measure"],
        *(part for check in card["checks"] for part in check),
        card["what"],
        card["why"],
        card["risk"],
    ]
    if any(store_mod._SECRET_TEXT.search(str(part)) for part in command_text):
        raise ValueError("card contains a credential-like value")
    card["digest"] = card_digest(card)
    if len(json.dumps(card, ensure_ascii=False).encode("utf-8")) > MAX_CARD_BYTES:
        raise ValueError("improvement card is over its storage limit")
    stored = store.save_card(opportunity_id, card)
    if row["state"] == "tested":
        ready = store.advance(
            opportunity_id,
            "ready",
            "the measured card is ready for owner review",
            evidence=verified.evidence(),
        )
        if ready["state"] != "ready":
            raise ValueError("ready-card capacity is full")
        stored = store.get(opportunity_id) or stored
    return stored["card"]


def _git(
    project: Path,
    args: Sequence[str],
    *,
    env: dict[str, str],
    input_text: str | None = None,
    timeout: float = 60,
    index: Path | None = None,
    check: bool = True,
) -> str:
    command_env = dict(env)
    if index is not None:
        command_env["GIT_INDEX_FILE"] = str(index)
    filter_options = _filter_options(project, command_env, timeout)
    command = ["git", "-C", str(project), *_GIT_OPTIONS, *filter_options, *args]
    try:
        result = subprocess.run(
            command,
            input=input_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=command_env,
            timeout=max(0.1, timeout),
            stdin=subprocess.DEVNULL if input_text is None else None,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"git operation failed: {exc}") from exc
    if check and result.returncode:
        detail = (result.stderr or result.stdout).strip()[-1000:]
        raise ValueError(f"git operation failed: {detail or 'unknown error'}")
    return result.stdout


def _filter_options(project: Path, env: dict[str, str], timeout: float) -> tuple[str, ...]:
    probe = subprocess.run(
        ["git", "-C", str(project), *_GIT_OPTIONS, "rev-parse", "--verify", "HEAD^{commit}"],
        capture_output=True,
        text=True,
        env=env,
        timeout=max(0.1, timeout),
        check=False,
    )
    if probe.returncode:
        return ()
    head = probe.stdout.strip()
    key = (str(project), head)
    cached = _FILTER_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        filters = trial_mod._configured_filters(
            project,
            head,
            env,
            time.monotonic() + max(0.1, timeout),
        )
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise ValueError(f"repository filters could not be disabled: {exc}") from exc
    _FILTER_CACHE[key] = filters
    return filters


def _git_env() -> dict[str, str]:
    env = {
        key: os.environ[key]
        for key in trial_mod._ENV_KEYS
        if key in os.environ
    }
    env.update(
        {
            "HOME": "/tmp",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_OPTIONAL_LOCKS": "0",
        }
    )
    return env


def _project(card: dict[str, Any]) -> Path:
    project = Path(card.get("project") or "").expanduser().resolve()
    if not project.is_dir() or not (project / ".git").exists():
        raise ValueError("opportunity project is not a git repository")
    top = Path(_git(project, ["rev-parse", "--show-toplevel"], env=_git_env()).strip()).resolve()
    if top != project:
        raise ValueError("opportunity project must be the repository root")
    return project


def _verify_card(row: dict[str, Any]) -> dict[str, Any]:
    card = row.get("card")
    if not isinstance(card, dict) or not card:
        raise ValueError("opportunity has no attached card")
    diff = card.get("diff")
    if not isinstance(diff, str):
        raise ValueError("card diff is missing")
    digest = hashlib.sha256(diff.encode("utf-8")).hexdigest()
    if digest != card.get("diff_sha256"):
        raise ValueError("stored card diff hash does not match the tested diff")
    if card.get("digest") != card_digest(card):
        raise ValueError("stored card digest does not match its displayed contents")
    if card.get("id") != row.get("id") or card.get("project") != row.get("project"):
        raise ValueError("stored card identity does not match its opportunity")
    if not isinstance(card.get("files"), list) or not isinstance(card.get("checks"), list):
        raise ValueError("stored card is missing its file list or checks")
    return card


def _head(project: Path) -> tuple[str, str]:
    env = _git_env()
    status = _git(
        project,
        ["status", "--porcelain=v1", "--untracked-files=all"],
        env=env,
    )
    if status:
        raise ValueError("project working tree must be clean")
    symbolic = _git(project, ["symbolic-ref", "-q", "HEAD"], env=env, check=False).strip()
    if not symbolic:
        raise ValueError("project is on a detached HEAD")
    head = _git(project, ["rev-parse", "--verify", "HEAD^{commit}"], env=env).strip()
    return symbolic, head


def _guard_project(project: Path, row: dict[str, Any]) -> tuple[str, str, dict[str, str]]:
    symbolic, head = _head(project)
    if project == config_mod.REPO_ROOT.resolve():
        raise ValueError("Faraday changes must go through the night shift.")
    if row.get("local_only") and _git(project, ["remote"], env=_git_env()).strip():
        raise ValueError("private projects with a hosted remote are refused")
    return symbolic, head, _git_env()


def _validate_paths(card: dict[str, Any]) -> tuple[str, ...]:
    trial = trial_mod.Trial(
        Path("/"),
        str(card.get("base") or ""),
        str(card["diff"]),
        tuple(card.get("measure") or ()),
        str(card.get("better") or ""),
        tuple(tuple(check) for check in card.get("checks") or ()),
        tuple(card.get("frozen") or ()),
    )
    paths = trial_mod._changed_paths(Path("/"), trial.diff, 10)
    displayed = tuple(dict.fromkeys(trial_mod._display_path(path) for path in paths))
    if list(displayed) != card.get("files"):
        raise ValueError("stored card files do not match its diff")
    for path in displayed:
        if trial_mod._is_frozen(path, trial.frozen):
            raise ValueError(f"diff touches a frozen path: {path}")
    return displayed


def _author(project: Path, env: dict[str, str]) -> tuple[str, str]:
    # Most people set this once for all their projects: read it as their own git would.
    own = {key: os.environ[key] for key in ("PATH", "HOME", "XDG_CONFIG_HOME") if key in os.environ}
    name, email = (
        subprocess.run(
            ["git", "-C", str(project), "config", "--get", key],
            capture_output=True, text=True, env=own, stdin=subprocess.DEVNULL, timeout=10, check=False,
        ).stdout.strip()
        for key in ("user.name", "user.email")
    )
    if not name or not email or "\n" in name or "\n" in email:
        raise ValueError("git does not know your name and email here; set user.name and user.email")
    return name, email


def _new_index(project: Path, commit: str, env: dict[str, str], root: Path) -> Path:
    index = root / "index"
    _git(project, ["read-tree", commit], env=env, index=index)
    return index


def _journal_workspace(project: Path, journal_key: str, env: dict[str, str]) -> Path:
    git_dir = Path(
        _git(project, ["rev-parse", "--absolute-git-dir"], env=env).strip()
    ).resolve()
    return git_dir / f"faraday-improve-journal-{journal_key}"


def _safe_path(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if (
        not value
        or path.is_absolute()
        or any(part in {"", ".", ".."} for part in value.split("/"))
        or "\x00" in value
    ):
        raise ValueError(f"journal contains an unsafe file path: {value!r}")
    return path


def _tree_blobs(project: Path, commit: str, env: dict[str, str]) -> dict[str, str]:
    listing = _git(
        project,
        ["ls-tree", "-rz", "--full-tree", commit],
        env=env,
    )
    blobs: dict[str, str] = {}
    for entry in listing.split("\0"):
        if not entry:
            continue
        metadata, separator, path = entry.partition("\t")
        if not separator:
            continue
        mode, kind, object_id = metadata.split()
        if kind == "blob" and mode != "160000":
            blobs[path] = object_id
    return blobs


def _working_blob(
    project: Path, relpath: PurePosixPath, env: dict[str, str]
) -> str | None:
    target = project.joinpath(*relpath.parts)
    current = project
    for part in relpath.parts[:-1]:
        current = current / part
        try:
            current.lstat()
        except FileNotFoundError:
            return None
        if not current.is_dir() or current.is_symlink():
            return "<not-a-file>"
    try:
        target.lstat()
    except FileNotFoundError:
        return None
    if target.is_symlink():
        content = os.fsencode(os.readlink(target))
    elif target.is_file():
        content = target.read_bytes()
    else:
        return "<not-a-file>"
    object_format = _git(
        project,
        ["rev-parse", "--show-object-format"],
        env=env,
    ).strip()
    header = f"blob {len(content)}\0".encode("ascii")
    try:
        digest = hashlib.new(object_format, header + content)
    except ValueError as exc:
        raise ValueError(f"unsupported git object format: {object_format}") from exc
    return digest.hexdigest()


def _file_versions(
    project: Path,
    files: Sequence[str],
    old: dict[str, str],
    new: dict[str, str],
    env: dict[str, str],
) -> tuple[list[str], bool]:
    conflicts: list[str] = []
    matches_new = True
    for filename in files:
        path = _safe_path(filename)
        actual = _working_blob(project, path, env)
        old_blob = old.get(filename)
        new_blob = new.get(filename)
        if actual not in {old_blob, new_blob}:
            conflicts.append(filename)
        if actual != new_blob:
            matches_new = False
    return conflicts, matches_new


def _checkout_to_temp(
    project: Path,
    commit: str,
    files: Sequence[str],
    env: dict[str, str],
    root: Path,
) -> dict[str, Path]:
    index = _new_index(project, commit, env, root)
    checkout = root / "checkout"
    checkout.mkdir(mode=0o700)
    blobs = _tree_blobs(project, commit, env)
    output: dict[str, Path] = {}
    for filename in files:
        path = _safe_path(filename)
        if filename not in blobs:
            continue
        _git(
            project,
            [
                "--literal-pathspecs",
                "checkout-index",
                "--force",
                f"--prefix={checkout}/",
                "--",
                filename,
            ],
            env=env,
            index=index,
        )
        output[filename] = checkout.joinpath(*path.parts)
    return output


def _install_commit_files(
    project: Path,
    commit: str,
    files: Sequence[str],
    env: dict[str, str],
    root: Path,
    hook: _HOOK | None = None,
    expected_blobs: dict[str, str] | None = None,
) -> None:
    materialized = _checkout_to_temp(project, commit, files, env, root)
    for filename in files:
        path = _safe_path(filename)
        target = project.joinpath(*path.parts)
        if expected_blobs is not None:
            actual = _working_blob(project, path, env)
            if actual != expected_blobs.get(filename):
                raise ValueError(f"owner changed {filename} while applying")
        source = materialized.get(filename)
        if source is None:
            target.unlink(missing_ok=True)
            _hook(hook, "file-written")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(source, target)
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
            staged = target.with_name(f".{target.name}.faraday-{root.name}")
            shutil.copyfile(source, staged, follow_symlinks=False)
            shutil.copystat(source, staged, follow_symlinks=False)
            os.replace(staged, target)
        _hook(hook, "file-written")


def _index_lock(project: Path, env: dict[str, str]) -> Path:
    value = _git(project, ["rev-parse", "--git-path", "index.lock"], env=env).strip()
    lock = Path(value)
    return lock if lock.is_absolute() else (project / lock).resolve()


def _process_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _remove_crashed_index_lock(
    project: Path, entry: dict[str, Any], env: dict[str, str]
) -> None:
    if not entry.get("code_running") or _process_is_alive(int(entry["process_id"])):
        return
    lock = _index_lock(project, env)
    try:
        modified_ns = lock.stat().st_mtime_ns
    except FileNotFoundError:
        return
    if modified_ns > int(entry["created_ns"]):
        lock.unlink()


def _ref_value(project: Path, ref: str, env: dict[str, str]) -> str | None:
    value = _git(project, ["rev-parse", "--verify", ref], env=env, check=False).strip()
    return value or None


def _status_paths(project: Path, env: dict[str, str]) -> set[str]:
    output = _git(
        project,
        ["status", "--porcelain=v1", "-z", "--untracked-files=all"],
        env=env,
    )
    entries = output.split("\0")
    paths: set[str] = set()
    index = 0
    while index < len(entries):
        entry = entries[index]
        index += 1
        if not entry:
            continue
        paths.add(entry[3:])
        if entry[:2].strip() in {"R", "C"} and index < len(entries):
            paths.add(entries[index])
            index += 1
    return paths


def _rebuild_index_if_safe(
    project: Path,
    branch_commit: str,
    files: Sequence[str],
    env: dict[str, str],
) -> bool:
    listed = set(files)
    if not _status_paths(project, env) <= listed:
        return False
    expected = _tree_blobs(project, branch_commit, env)
    if any(
        _working_blob(project, _safe_path(filename), env) != expected.get(filename)
        for filename in files
    ):
        return False
    _git(project, ["read-tree", branch_commit], env=env)
    return True


def _hook(hook: _HOOK | None, step: str) -> None:
    if hook is not None:
        hook(step)


def _improve_ref(opportunity_id: str) -> str:
    return f"refs/heads/faraday/improve-{opportunity_id}"


def _remove_workspace(project: Path, journal_key: str, env: dict[str, str]) -> None:
    workspace = _journal_workspace(project, journal_key, env)
    if workspace.is_symlink():
        raise ValueError(f"unsafe improvement journal workspace: {workspace}")
    if workspace.exists():
        if not workspace.is_dir():
            raise ValueError(f"unsafe improvement journal workspace: {workspace}")
        shutil.rmtree(workspace)


def recover(
    store: store_mod.OpportunityStore,
    project: str | os.PathLike[str] | None = None,
    *,
    _journal_key: str | None = None,
) -> list[dict[str, str]]:
    """Finish completed applies or safely roll back interrupted filesystem changes."""
    entries = store.pending_journal(project)
    if _journal_key is not None:
        entries = [item for item in entries if item["journal_key"] == _journal_key]
    results: list[dict[str, str]] = []
    for entry in entries:
        if entry["kind"] == "apply" and not entry["owner_token_consumed"]:
            raise store_mod.StoreError(
                f"apply journal for {entry['id']} does not record token consumption"
            )
        process_id = int(entry["process_id"])
        if _process_is_alive(process_id) and process_id != os.getpid():
            results.append(
                {
                    "id": entry["id"],
                    "project": entry["project"],
                    "status": "in_progress",
                }
            )
            continue
        repository = Path(entry["project"]).resolve()
        if not repository.is_dir():
            raise ValueError(f"recovery project is missing: {repository}")
        env = _git_env()
        owner_ref = str(entry["owner_ref"])
        symbolic = _git(
            repository,
            ["symbolic-ref", "-q", "HEAD"],
            env=env,
            check=False,
        ).strip()
        if symbolic != owner_ref:
            raise ValueError(
                f"recovery for {entry['id']} requires branch {owner_ref}; "
                f"current branch is {symbolic or 'detached'}"
            )
        files = [str(value) for value in entry["files"]]
        old_blobs = _tree_blobs(repository, str(entry["old_commit"]), env)
        new_blobs = _tree_blobs(repository, str(entry["new_commit"]), env)
        conflicts, matches_new = _file_versions(
            repository, files, old_blobs, new_blobs, env
        )
        if conflicts:
            raise ValueError(
                "recovery stopped; owner-changed files do not match either commit: "
                + ", ".join(conflicts)
            )
        if _process_is_alive(int(entry["process_id"])):
            if (
                int(entry["process_id"]) == os.getpid()
                and _journal_key == entry["journal_key"]
            ):
                pass
            else:
                results.append(
                    {
                        "id": entry["id"],
                        "project": entry["project"],
                        "status": "in_progress",
                    }
                )
                continue
        _remove_crashed_index_lock(repository, entry, env)
        current = _git(
            repository, ["rev-parse", "--verify", "HEAD"], env=env
        ).strip()
        is_complete = current == entry["new_commit"] and matches_new
        workspace = _journal_workspace(repository, entry["journal_key"], env)
        if workspace.exists():
            if workspace.is_symlink() or not workspace.is_dir():
                raise ValueError(f"unsafe improvement journal workspace: {workspace}")
            shutil.rmtree(workspace)
        if is_complete:
            _rebuild_index_if_safe(repository, current, files, env)
            store.finish_journal(entry["journal_key"], applied=True)
            results.append(
                {"id": entry["id"], "project": entry["project"], "status": "completed"}
            )
        else:
            workspace.mkdir(mode=0o700)
            try:
                _install_commit_files(
                    repository,
                    str(entry["old_commit"]),
                    files,
                    env,
                    workspace,
                )
                branch_value = _ref_value(repository, owner_ref, env)
                if branch_value == entry["new_commit"]:
                    _update_refs(
                        repository,
                        [
                            (
                                "update",
                                owner_ref,
                                str(entry["old_commit"]),
                                str(entry["new_commit"]),
                            )
                        ],
                        env,
                    )
                aux_ref = entry.get("aux_ref")
                if entry["kind"] == "apply":
                    apply_ref = _improve_ref(str(entry["id"]))
                    if _ref_value(repository, apply_ref, env) == entry["new_commit"]:
                        _update_refs(
                            repository,
                            [("delete", apply_ref, "", str(entry["new_commit"]))],
                            env,
                        )
                elif aux_ref:
                    value = _ref_value(repository, str(aux_ref), env)
                    if value is None:
                        _update_refs(
                            repository,
                            [("create", str(aux_ref), str(entry["old_commit"]), None)],
                            env,
                        )
                branch_value = _ref_value(repository, owner_ref, env)
                if branch_value is not None:
                    _rebuild_index_if_safe(repository, branch_value, files, env)
                store.finish_journal(entry["journal_key"], applied=False)
                results.append(
                    {
                        "id": entry["id"],
                        "project": entry["project"],
                        "status": "rolled_back",
                    }
                )
            finally:
                if workspace.exists():
                    shutil.rmtree(workspace)
        _remove_workspace(repository, entry["journal_key"], env)
    return results


def cards(
    store: store_mod.OpportunityStore,
    project: str | os.PathLike[str] | None = None,
) -> list[dict[str, Any]]:
    """Return displayable cards only after reconciling interrupted changes."""
    recover(store, project)
    result = []
    for state in ("ready", "applied"):
        for row in store.list(state=state, project=project):
            if row.get("card"):
                card = _verify_card(row)
                result.append(
                    {
                        **card,
                        "id": row["id"],
                        "project": row["project"],
                        "state": row["state"],
                    }
                )
    return result


def _create_commit(
    project: Path,
    parent: str,
    card: dict[str, Any],
    env: dict[str, str],
    index: Path,
) -> str:
    _git(project, ["apply", "--cached", "--check"], env=env, index=index, input_text=card["diff"])
    _git(project, ["apply", "--cached"], env=env, index=index, input_text=card["diff"])
    tree = _git(project, ["write-tree"], env=env, index=index).strip()
    name, email = _author(project, env)
    message = " ".join(str(card["what"]).splitlines()).strip()
    if not message or "co-authored-by:" in message.casefold():
        raise ValueError("card title cannot be used as a commit subject")
    commit_env = {
        **env,
        "GIT_AUTHOR_NAME": name,
        "GIT_AUTHOR_EMAIL": email,
        "GIT_COMMITTER_NAME": name,
        "GIT_COMMITTER_EMAIL": email,
    }
    commit = _git(
        project,
        ["-c", "commit.gpgSign=false", "commit-tree", tree, "-p", parent, "-m", message],
        env=commit_env,
    ).strip()
    if not re.fullmatch(r"[0-9a-f]{40,64}", commit):
        raise ValueError("git did not produce a commit")
    return commit


def _update_refs(
    project: Path,
    commands: Sequence[tuple[str, str, str, str | None]],
    env: dict[str, str],
) -> None:
    lines = ["start"]
    for action, ref, new, old in commands:
        if action == "create":
            lines.append(f"create {ref} {new}")
        elif action == "delete":
            lines.append(f"delete {ref} {old}")
        else:
            lines.append(f"update {ref} {new} {old}")
    lines.extend(("prepare", "commit", ""))
    _git(project, ["update-ref", "--stdin"], env=env, input_text="\n".join(lines))


def apply(
    store: store_mod.OpportunityStore,
    opportunity_id: str,
    token: str,
    *,
    runner: _RUNNER | None = None,
    hook: _HOOK | None = None,
) -> dict[str, Any]:
    row = store.get(opportunity_id)
    # Only this project's: another one being away or on another branch is no reason to stop here.
    active = recover(store, row["project"]) if row else []
    row = store.get(opportunity_id)
    if row is None or row["state"] != "ready":
        raise ValueError("only a ready card can be applied")
    if any(
        item["status"] == "in_progress" and item["project"] == row["project"]
        for item in active
    ):
        raise ValueError(
            "another improvement operation is in progress for this project"
        )
    card = _verify_card(row)
    project = _project({**card, "project": row["project"]})
    owner_ref, head, env = _guard_project(project, row)
    trial = trial_mod.Trial(
        project,
        head,
        card["diff"],
        tuple(card["measure"]),
        card["better"],
        tuple(tuple(check) for check in card["checks"]),
        tuple(card.get("frozen") or ()),
    )
    if head != card["base"]:
        _git(project, ["apply", "--check"], env=env, input_text=card["diff"])
    measured = trial_mod.run(trial, runner=runner)
    if not measured.ok:
        raise ValueError(f"trial did not pass again on HEAD: {measured.reason}")
    _validate_paths(card)
    if _head(project) != (owner_ref, head):
        raise ValueError("project changed while the card was being re-tested")
    with tempfile.TemporaryDirectory(prefix="faraday-improve-") as directory:
        root = Path(directory)
        index = _new_index(project, head, env, root)
        commit = _create_commit(project, head, card, env, index)
    _hook(hook, "commit-created")
    improve_ref = _improve_ref(opportunity_id)
    _git(project, ["check-ref-format", improve_ref], env=env)
    journal_key = store.begin_apply_journal(
        opportunity_id,
        token,
        project=project,
        owner_ref=owner_ref,
        old_commit=head,
        new_commit=commit,
        files=list(card["files"]),
    )
    try:
        _hook(hook, "journal-written")
        _update_refs(project, [("create", improve_ref, commit, None)], env)
        _hook(hook, "ref-created")
        old_blobs = _tree_blobs(project, head, env)
        workspace = _journal_workspace(project, journal_key, env)
        workspace.mkdir(mode=0o700)
        try:
            _install_commit_files(
                project,
                commit,
                card["files"],
                env,
                workspace,
                hook=hook,
                expected_blobs=old_blobs,
            )
            _git(project, ["read-tree", commit], env=env)
            _hook(hook, "index-updated")
        finally:
            if workspace.exists():
                shutil.rmtree(workspace)
        _hook(hook, "files-written")
        _update_refs(project, [("update", owner_ref, commit, head)], env)
        _hook(hook, "branch-updated")
        applied = store.finish_journal(journal_key, applied=True)
        _hook(hook, "record-finished")
    except BaseException:
        recover(store, project, _journal_key=journal_key)
        raise
    return {
        **applied,
        "commit": commit,
        "branch": improve_ref.removeprefix("refs/heads/"),
    }


def undo(
    store: store_mod.OpportunityStore,
    opportunity_id: str,
    *,
    runner: _RUNNER | None = None,
    hook: _HOOK | None = None,
) -> dict[str, Any]:
    row = store.get(opportunity_id)
    # Only this project's: another one being away or on another branch is no reason to stop here.
    active = recover(store, row["project"]) if row else []
    row = store.get(opportunity_id)
    if row is None or row["state"] != "applied":
        raise ValueError("only an applied card can be undone")
    if any(
        item["status"] == "in_progress" and item["project"] == row["project"]
        for item in active
    ):
        raise ValueError(
            "another improvement operation is in progress for this project"
        )
    card = _verify_card(row)
    project = _project({**card, "project": row["project"]})
    owner_ref, head, env = _guard_project(project, row)
    expected_ref = str(card.get("owner_ref") or "")
    commit = str(card.get("applied_commit") or "")
    parent = str(card.get("applied_parent") or "")
    if not expected_ref or not commit or not parent:
        raise ValueError("applied card is missing its undo reference")
    if owner_ref != expected_ref:
        raise ValueError("switch to the branch where this card was applied before undoing")
    _validate_paths(card)
    if _head(project) != (owner_ref, head):
        raise ValueError("project changed while the card was being checked for undo")
    fast_undo = head == commit
    improve_ref = _improve_ref(opportunity_id)
    with tempfile.TemporaryDirectory(prefix="faraday-improve-undo-") as directory:
        root = Path(directory)
        if fast_undo:
            target = parent
            revert_commit = None
        else:
            index = _new_index(project, head, env, root)
            # Reverse only this card's patch against the current tree. A conflicting
            # later edit is refused before any ref or working-file changes.
            patch = _git(
                project,
                ["diff", "--no-ext-diff", "--no-renames", f"{parent}..{commit}"],
                env=env,
            )
            _git(
                project,
                ["apply", "--cached", "--check", "--reverse"],
                env=env,
                index=index,
                input_text=patch,
            )
            _git(
                project,
                ["apply", "--cached", "--reverse"],
                env=env,
                index=index,
                input_text=patch,
            )
            tree = _git(project, ["write-tree"], env=env, index=index).strip()
            name, email = _author(project, env)
            commit_env = {
                **env,
                "GIT_AUTHOR_NAME": name,
                "GIT_AUTHOR_EMAIL": email,
                "GIT_COMMITTER_NAME": name,
                "GIT_COMMITTER_EMAIL": email,
            }
            revert_commit = _git(
                project,
                ["commit-tree", tree, "-p", head, "-m", f"Undo: {card['what']}"],
                env=commit_env,
            ).strip()
            target = revert_commit
        _hook(hook, "commit-created")
        journal_key = store.begin_undo_journal(
            opportunity_id,
            project=project,
            owner_ref=owner_ref,
            old_commit=head,
            new_commit=target,
            files=list(card["files"]),
            aux_ref=improve_ref if fast_undo else None,
        )
        try:
            _hook(hook, "journal-written")
            old_blobs = _tree_blobs(project, head, env)
            workspace = _journal_workspace(project, journal_key, env)
            workspace.mkdir(mode=0o700)
            try:
                _install_commit_files(
                    project,
                    target,
                    card["files"],
                    env,
                    workspace,
                    hook=hook,
                    expected_blobs=old_blobs,
                )
                _git(project, ["read-tree", target], env=env)
                _hook(hook, "index-updated")
            finally:
                if workspace.exists():
                    shutil.rmtree(workspace)
            _hook(hook, "files-written")
            refs: list[tuple[str, str, str, str | None]] = [
                ("update", owner_ref, target, head)
            ]
            if fast_undo:
                refs.append(("delete", improve_ref, "", commit))
            _update_refs(project, refs, env)
            _hook(hook, "branch-updated")
            undone = store.finish_journal(journal_key, applied=True)
            _hook(hook, "record-finished")
        except BaseException:
            recover(store, project, _journal_key=journal_key)
            raise
    return {**undone, "commit": revert_commit, "head": target}
