"""Safe project-file attachments and bounded project-file discovery."""

from __future__ import annotations

import base64
import binascii
import os
import re
import shutil
import stat
import subprocess
import tempfile
import unicodedata
import uuid
from pathlib import Path
from typing import Any

MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_TEXT_BYTES = 1_000_000  # what fs_read accepts
PDF_TIMEOUT_S = 30.0
MAX_WALK_ENTRIES = 5000
MAX_RESULTS = 50
ALLOWED_SUFFIXES = {
    ".txt",
    ".md",
    ".csv",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".xml",
    ".html",
    ".css",
    ".js",
    ".ts",
    ".py",
    ".sh",
    ".sql",
    ".log",
    ".pdf",
}
SKIP_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "__pycache__",
    ".faraday_attachments",
}
_PRIVATE_KEY_LINE = re.compile(rb"(?im)^.*BEGIN[^\r\n]*PRIVATE KEY[^\r\n]*\r?$")


class ContextItemError(ValueError):
    """A context file is invalid, unsafe, or cannot be kept in the project."""


def _clean_name(name: str) -> str:
    if not isinstance(name, str) or not name.strip():
        raise ContextItemError("file name is required")
    leaf = Path(name.strip().replace("\\", "/")).name
    leaf = "".join(char for char in leaf if unicodedata.category(char) != "Cc").strip()
    return leaf[:160] or "file"


def _is_secret_name(name: str) -> bool:
    folded = name.casefold()
    return (
        folded == ".env"
        or folded.startswith(".env.")
        or folded.endswith((".pem", ".key"))
        or folded == "id_rsa"
        or folded.startswith("id_rsa.")
        or re.match(r"(credentials?|secrets?|tokens?|passwords?|service[-_]account)\b", folded) is not None
    )


def _decode(data_base64: str) -> bytes:
    if not isinstance(data_base64, str):
        raise ContextItemError("file data must be valid base64")
    encoded = data_base64.strip()
    if len(encoded) > (MAX_FILE_BYTES * 4 // 3) + 4:
        raise ContextItemError("file exceeds 5 MiB")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ContextItemError("file data must be valid base64") from exc
    if len(data) > MAX_FILE_BYTES:
        raise ContextItemError("file exceeds 5 MiB")
    return data


def _pdf_text(data: bytes) -> str:
    """The text of a PDF. The parser reads a file it did not make, so it runs in a sandbox."""
    converter, sandbox = shutil.which("pdftotext"), shutil.which("bwrap")
    if converter is None or sandbox is None:
        raise ContextItemError("reading a PDF needs pdftotext and bubblewrap on this computer")
    with tempfile.TemporaryDirectory(prefix="faraday-pdf-") as raw:
        source = Path(raw) / "in.pdf"
        source.write_bytes(data)
        argv = [sandbox, "--die-with-parent", "--new-session", "--unshare-all", "--clearenv"]
        argv += ["--ro-bind", "/usr", "/usr", "--ro-bind-try", "/etc/fonts", "/etc/fonts"]
        for link in ("bin", "lib", "lib64"):
            if Path("/", link).is_symlink():
                argv += ["--symlink", os.readlink(Path("/", link)), f"/{link}"]
        argv += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--ro-bind", str(source), "/in.pdf"]
        argv += ["--", converter, "-layout", "-enc", "UTF-8", "/in.pdf", "-"]
        try:
            done = subprocess.run(
                argv, capture_output=True, timeout=PDF_TIMEOUT_S, check=False, stdin=subprocess.DEVNULL
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ContextItemError("could not read this PDF") from exc
    if done.returncode != 0:
        raise ContextItemError("could not read this PDF")
    return done.stdout.decode("utf-8", errors="replace").replace("\x00", "")


def _safe_attachment_dir(root: Path) -> Path:
    try:
        project = Path(root).resolve(strict=True)
        if not project.is_dir():
            raise ContextItemError("project must be a directory")
        directory = project / ".faraday_attachments"
        try:
            info = directory.lstat()
        except FileNotFoundError:
            directory.mkdir(mode=0o700)
            info = directory.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise ContextItemError("attachment directory must stay inside project")
        resolved = directory.resolve(strict=True)
        if not resolved.is_relative_to(project):
            raise ContextItemError("attachment directory must stay inside project")
        return resolved
    except ContextItemError:
        raise
    except OSError as exc:
        raise ContextItemError(f"could not create attachment directory: {exc}") from exc


def attach_file(root: Path, name: str, data_base64: str) -> dict[str, Any]:
    """Write an allowed text or PDF file under the project's attachment folder."""
    leaf = _clean_name(name)
    if _is_secret_name(leaf):
        raise ContextItemError("Files that may contain secrets cannot be attached")
    suffix = Path(leaf).suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        raise ContextItemError("only text, document, and PDF files are allowed")
    data = _decode(data_base64)
    if _PRIVATE_KEY_LINE.search(data):
        raise ContextItemError("Files that may contain secrets cannot be attached")
    if suffix == ".pdf":
        if not data.startswith(b"%PDF-"):
            raise ContextItemError("PDF files must start with %PDF-")
        text = _pdf_text(data)
        if not text.strip():
            raise ContextItemError("this PDF has no text to read; attach it as a picture instead")
        # A run reads text, so the text is what is kept.
        data = text.encode("utf-8")[:MAX_TEXT_BYTES].decode("utf-8", errors="ignore").encode("utf-8")
        if _PRIVATE_KEY_LINE.search(data):
            raise ContextItemError("Files that may contain secrets cannot be attached")
        leaf = f"{Path(leaf).stem}.txt"
    else:
        if len(data) > MAX_TEXT_BYTES:
            raise ContextItemError("text files over 1 MB cannot be read by a run; attach a smaller part")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ContextItemError("text files must be valid UTF-8") from exc
        if "\x00" in text:
            raise ContextItemError("text files must not contain a NUL byte")

    directory = _safe_attachment_dir(Path(root))
    stem = Path(leaf).stem.lstrip(".") or "file"
    suffix = Path(leaf).suffix.lower()
    for attempt in range(100):
        candidate = (
            f"{stem}{suffix}"
            if attempt == 0
            else f"{stem}-{uuid.uuid4().hex[:6]}{suffix}"
        )
        target = directory / candidate
        try:
            descriptor = os.open(
                target,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
            )
        except FileExistsError:
            continue
        except OSError as exc:
            raise ContextItemError(f"could not save file: {exc}") from exc
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(data)
        except OSError as exc:
            target.unlink(missing_ok=True)
            raise ContextItemError(f"could not save file: {exc}") from exc
        return {"ok": True, "path": f".faraday_attachments/{candidate}"}
    raise ContextItemError("could not choose a unique file name")


def list_project_files(
    root: Path, q: str = "", limit: int | str = MAX_RESULTS
) -> dict[str, Any]:
    """Return matching project-relative files without following links."""
    try:
        project = Path(root).resolve(strict=True)
    except OSError as exc:
        raise ContextItemError(f"project is not available: {exc}") from exc
    if not project.is_dir():
        raise ContextItemError("project must be a directory")
    try:
        requested = int(limit)
    except (TypeError, ValueError) as exc:
        raise ContextItemError("limit must be an integer") from exc
    max_results = min(MAX_RESULTS, max(0, requested))
    if max_results == 0:
        return {"ok": True, "files": []}
    needle = str(q or "").casefold()
    files: list[str] = []
    pending = [project]
    walked = 0
    while pending and walked < MAX_WALK_ENTRIES and len(files) < max_results:
        current = pending.pop()
        try:
            entries = os.scandir(current)
        except OSError:
            continue
        with entries:
            for entry in entries:
                walked += 1
                if walked > MAX_WALK_ENTRIES:
                    break
                if entry.name.startswith("."):
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name not in SKIP_DIRS:
                            pending.append(Path(entry.path))
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                candidate = Path(entry.path)
                try:
                    relative = candidate.relative_to(project).as_posix()
                except ValueError:
                    continue
                if needle in relative.casefold():
                    files.append(relative)
                    if len(files) >= max_results:
                        break
    return {"ok": True, "files": sorted(files)}
