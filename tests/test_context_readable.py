"""What the owner attaches must be something a run can read."""
from __future__ import annotations

import base64
import shutil
import subprocess
from pathlib import Path

import pytest

from faraday_ops import session
from faraday_ops.workbench import context_items as ci
from faraday_ops.workbench.tools import ToolContext, ToolRegistry

TINY_PDF = (
    b"%PDF-1.1\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
    b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 100]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>endobj\n"
    b"4 0 obj<</Length 44>>stream\nBT /F1 24 Tf 20 40 Td (Bakery prices) Tj ET\nendstream endobj\n"
    b"5 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj\ntrailer<</Root 1 0 R>>\n"
)


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def read(root: Path, path: str):
    return ToolRegistry().call("fs_read", {"path": path}, ToolContext(root, session.Session(mode="plan")))


@pytest.mark.skipif(
    shutil.which("pdftotext") is None or shutil.which("bwrap") is None, reason="pdftotext or bubblewrap is not installed"
)
def test_a_pdf_becomes_text_a_run_can_read(tmp_path):
    made = ci.attach_file(tmp_path, "menu.pdf", b64(TINY_PDF))
    assert made["path"].endswith(".txt")
    out = read(tmp_path, made["path"])
    assert out.ok and "Bakery prices" in out.output


def test_a_pdf_is_refused_plainly_when_it_cannot_be_read(tmp_path, monkeypatch):
    monkeypatch.setattr(ci.shutil, "which", lambda _n: None)
    with pytest.raises(ci.ContextItemError, match="pdftotext"):
        ci.attach_file(tmp_path, "menu.pdf", b64(TINY_PDF))


def test_a_pdf_without_text_is_refused_plainly(tmp_path, monkeypatch):
    monkeypatch.setattr(ci, "_pdf_text", lambda _d: "  \n\f ")
    with pytest.raises(ci.ContextItemError, match="no text"):
        ci.attach_file(tmp_path, "scan.pdf", b64(TINY_PDF))


def test_a_stuck_converter_is_a_plain_refusal(tmp_path, monkeypatch):
    def hang(*_a, **_k):
        raise subprocess.TimeoutExpired("pdftotext", 1)

    monkeypatch.setattr(ci.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(ci.subprocess, "run", hang)
    with pytest.raises(ci.ContextItemError, match="could not"):
        ci.attach_file(tmp_path, "menu.pdf", b64(TINY_PDF))


def test_text_too_big_for_a_run_to_read_is_refused_now_not_later(tmp_path):
    with pytest.raises(ci.ContextItemError, match="1 MB"):
        ci.attach_file(tmp_path, "big.txt", b64(b"a" * 1_000_001))
    made = ci.attach_file(tmp_path, "ok.txt", b64(b"a" * 900_000))
    assert read(tmp_path, made["path"]).ok


@pytest.mark.parametrize("name", ["credentials.json", "Secrets.yaml", "service-account.json", "token.txt"])
def test_files_named_like_secrets_are_refused(tmp_path, name):
    with pytest.raises(ci.ContextItemError, match="secrets"):
        ci.attach_file(tmp_path, name, b64(b"{}"))
