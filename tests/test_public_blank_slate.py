"""The public export is a blank slate: nothing of the owner's setup or history ships.

The words to look for are the owner's, so they are not written here: they are read at test time from
sources the export never ships (the private terms file, the private checkout's git config and its own
config). Without those, as in the public tree itself, the test skips with a reason.
"""
from __future__ import annotations

from tests.conftest import repo_config_file

import importlib
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# Named in two halves: the public tree has no exporter, and no exported test may import one by name.
EXPORTER_NAME = "export_" + "public"
EXPORTER = ROOT / "tools" / (EXPORTER_NAME + ".py")
TERMS_FILE = Path(os.environ.get("FARADAY_PRIVATE_TERMS") or "~/.config/faraday/private-terms.txt").expanduser()
# The one deliberate mention: the licence credit (owner decision 2026-12-03).
ALLOWED_FILES = {"LICENSE"}
# Generic example addresses (a router's default subnet) are fine; the owner's own subnet is not.
GENERIC_LAN = re.compile(r"\b192\.168\.1\.\d{1,3}\b")
LAN = re.compile(r"\b192\.168\.\d{1,3}\.\d{1,3}\b")
EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@(?!example\.(?:com|org)\b)[A-Za-z0-9.-]+\.(?!(?:test|invalid|example)\b)[A-Za-z]{2,}\b")
SKIP_PARTS = {".git", "node_modules", "__pycache__", ".venv"}
BINARY = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".pdf", ".db", ".pyc", ".zip", ".gz", ".glb"}


def _git(*args: str) -> str:
    try:
        out = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


def private_terms() -> tuple[list[str], list[str]]:
    """(words that must not ship, the owner's own LAN prefixes), from sources outside the export."""
    words: list[str] = []
    if TERMS_FILE.is_file():
        for line in TERMS_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                words.append(line)
    if not words:
        return [], []
    words += [_git("config", "user.email")]
    remote = _git("remote", "get-url", "origin")
    match = re.search(r"[:/]([^/:]+)/[^/]+?(?:\.git)?$", remote)
    if match:
        words.append(match.group(1))
    # The folder the owner's own config uses for reviews: neutral in the public config, so never shipped.
    import yaml

    config = yaml.safe_load(repo_config_file(ROOT).read_text(encoding="utf-8")) or {}
    folder = str((config.get("workbench") or {}).get("review_folder") or "")
    if folder and folder != "~/Faraday Review":
        words.append(Path(folder).name)
    sys.path.insert(0, str(ROOT / "tools"))
    exporter = importlib.import_module(EXPORTER_NAME)

    prefixes = [
        ".".join(old.split(".")[:3]) + "." for old, _new in exporter.SUBSTITUTIONS if LAN.fullmatch(old)
    ]
    return sorted({w for w in words if len(w) >= 4}), prefixes


@pytest.fixture(scope="module")
def export(tmp_path_factory):
    if not EXPORTER.is_file():
        pytest.skip("the exporter is private; this guard only runs in the private checkout")
    words, prefixes = private_terms()
    if not words:
        pytest.skip(f"no private terms at {TERMS_FILE}; set FARADAY_PRIVATE_TERMS to a file of words that must not ship")
    out = tmp_path_factory.mktemp("export") / "tree"
    sys.path.insert(0, str(ROOT / "tools"))
    exporter = importlib.import_module(EXPORTER_NAME)
    exporter.main(["--out", str(out)])
    return out, words, prefixes


def _files(out: Path):
    for path in sorted(out.rglob("*")):
        rel = path.relative_to(out)
        if path.is_file() and not (SKIP_PARTS & set(rel.parts)) and path.suffix.lower() not in BINARY:
            try:
                yield rel.as_posix(), path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue


def test_the_export_names_none_of_the_owners_words(export) -> None:
    out, words, _prefixes = export
    rx = re.compile("|".join(re.escape(w) for w in words), re.IGNORECASE)
    hits = [
        f"{rel}:{n}"
        for rel, text in _files(out)
        if rel not in ALLOWED_FILES
        for n, line in enumerate(text.splitlines(), 1)
        if rx.search(line)
    ]
    assert not hits, f"{len(hits)} line(s) name the owner; first: {hits[:10]}"


def test_the_export_has_no_email_address_or_owner_lan_address(export) -> None:
    out, _words, prefixes = export
    hits: list[str] = []
    for rel, text in _files(out):
        if rel in ALLOWED_FILES:
            continue
        for n, line in enumerate(text.splitlines(), 1):
            for ip in LAN.findall(line):
                if any(ip.startswith(p) for p in prefixes) or not GENERIC_LAN.fullmatch(ip):
                    hits.append(f"{rel}:{n} lan")
            if EMAIL.search(line):
                hits.append(f"{rel}:{n} email")
    assert not hits, f"{len(hits)} hit(s); first: {hits[:10]}"


def test_the_export_ships_no_account_project_or_database(export) -> None:
    out, _words, _prefixes = export
    shipped = {p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()}
    assert not [f for f in shipped if f.endswith((".db", ".db-wal", ".env", ".pem", ".key"))]
    assert not [f for f in shipped if f.startswith(("data/", "var/", ".faraday/"))]
    assert "config/local.yaml" not in shipped
