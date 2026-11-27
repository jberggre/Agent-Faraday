"""Review 2026-11-26 area A: deploy files and notes that must say what is true."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from mcp_servers import verifier_gate as vg

REPO = Path(__file__).resolve().parent.parent
SYSTEMD = REPO / "deploy" / "systemd"


def test_ollama_listens_on_loopback_only():
    text = (SYSTEMD / "ollama.service.d" / "override.conf").read_text()
    hosts = re.findall(r'Environment="OLLAMA_HOST=([^"]+)"', text)
    assert hosts == ["127.0.0.1:11434"]


def test_every_faraday_python_unit_pins_the_same_data_dir():
    pinned = {}
    for unit in sorted(SYSTEMD.glob("*.service")):
        text = unit.read_text()
        execs = [line for line in text.splitlines() if line.startswith("ExecStart=")]
        if not any(".venv/bin/python" in line or "bin/faraday-daemon" in line for line in execs):
            continue  # cloudflared, the Node site
        match = re.search(r"^Environment=FARADAY_DATA_DIR=(\S+)$", text, re.M)
        pinned[unit.name] = match.group(1) if match else None
    assert pinned, "no faraday units found"
    # One data directory for every unit: the owner's hub uses the system path, and the
    # public tree's units use the home directory (the exporter rewrites unit files only).
    assert len(set(pinned.values())) == 1, pinned
    assert set(pinned.values()) <= {"/var/lib/faraday", "%h/.faraday/data"}, pinned


def test_the_systemd_fallback_note_does_not_claim_network_or_ipc_isolation():
    note = vg.ISOLATION_NOTE
    assert "network: blocked" not in note
    assert "IPC" in note and "NOT isolated" in note


def test_pre_commit_checks_renamed_images():
    hook = (REPO / ".githooks" / "pre-commit").read_text()
    assert "--diff-filter=ACMR" in hook


def test_pre_commit_blocks_an_image_renamed_out_of_uploads(tmp_path):
    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
            cwd=tmp_path,
            capture_output=True,
            text=True,
        )

    git("init", "-q")
    (tmp_path / "uploads").mkdir()
    (tmp_path / "uploads" / "x.jpg").write_bytes(b"\xff\xd8\xff")
    git("add", "uploads/x.jpg")
    git("commit", "-q", "--no-verify", "-m", "seed")
    git("mv", "uploads/x.jpg", "x.jpg")
    hook = subprocess.run(
        ["bash", str(REPO / ".githooks" / "pre-commit")],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
    )
    assert hook.returncode == 1, hook.stderr
    assert "x.jpg" in hook.stderr


