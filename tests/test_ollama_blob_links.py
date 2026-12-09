"""scripts/ollama_blob_paths.py sync_links: replace old links, never delete a real file."""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _module():
    spec = importlib.util.spec_from_file_location("ollama_blob_paths", ROOT / "scripts" / "ollama_blob_paths.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _models(blob: Path) -> list[dict]:
    return [{"tag": "gemma4:12b", "blobs": [{"directive": "FROM", "readable": True, "path": str(blob)}]}]


def test_a_real_file_at_the_link_path_is_kept(tmp_path: Path):
    blob = tmp_path / "blob-sha256-1"
    blob.write_bytes(b"GGUF-new")
    links = tmp_path / "models"
    links.mkdir()
    mine = links / "gemma4-12b.gguf"
    mine.write_bytes(b"the owner's own model file")

    _module().sync_links(_models(blob), links)

    assert not mine.is_symlink()
    assert mine.read_bytes() == b"the owner's own model file"


def test_an_old_link_is_pointed_at_the_new_blob(tmp_path: Path):
    old, new = tmp_path / "blob-old", tmp_path / "blob-new"
    old.write_bytes(b"old")
    new.write_bytes(b"new")
    links = tmp_path / "models"
    links.mkdir()
    (links / "gemma4-12b.gguf").symlink_to(old)

    _module().sync_links(_models(new), links)

    assert (links / "gemma4-12b.gguf").resolve() == new.resolve()
