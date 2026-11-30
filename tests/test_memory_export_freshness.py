from __future__ import annotations

from pathlib import Path

from faraday_ops import memory_export as me
from faraday_ops import memoryfiles
from faraday_ops.knowledge import Knowledge
from faraday_ops.learn_clean import Fact
from faraday_ops.learn_store import save


def _cfg(*names: str) -> dict:
    return {"memory": {"export_targets": list(names)}}


def _facts() -> list[Fact]:
    return [Fact(text="Prefer concise answers.", category="rules", sources=("test",))]


def test_learn_refreshes_a_block_that_already_exists(tmp_path: Path, monkeypatch):
    home = tmp_path / "faraday"
    home.mkdir()
    monkeypatch.setenv("FARADAY_HOME", str(home))
    target = tmp_path / "AGENTS.md"
    target.write_text("# Handwritten\n\n" + me.START + "\nold\n" + me.END + "\nafter\n", encoding="utf-8")
    monkeypatch.setattr(me, "targets", lambda cfg, *, home=None: {"agents": target})

    with Knowledge(tmp_path / "knowledge.db") as kb:
        save(_facts(), home=home, kb=kb, cfg=_cfg("agents"))

    text = target.read_text(encoding="utf-8")
    assert text.startswith("# Handwritten\n")
    assert text.endswith("after\n")
    assert text.count(me.START) == 1
    assert "## USER.md" in text
    assert "Prefer concise answers." in text


def test_learn_does_not_create_a_target(tmp_path: Path, monkeypatch):
    home = tmp_path / "faraday"
    home.mkdir()
    monkeypatch.setenv("FARADAY_HOME", str(home))
    target = tmp_path / "AGENTS.md"
    monkeypatch.setattr(me, "targets", lambda cfg, *, home=None: {"agents": target})

    with Knowledge(tmp_path / "knowledge.db") as kb:
        save(_facts(), home=home, kb=kb, cfg=_cfg("agents"))

    assert not target.exists()
    assert (home / "USER.md").exists() or (home / "memories" / "USER.md").exists()
    assert (home / "learned.json").exists()


def test_learn_still_saves_when_the_target_is_read_only(tmp_path: Path, monkeypatch, caplog):
    home = tmp_path / "faraday"
    home.mkdir()
    monkeypatch.setenv("FARADAY_HOME", str(home))
    target = tmp_path / "AGENTS.md"
    target.write_text(me.START + "\nold\n" + me.END + "\n", encoding="utf-8")
    target.chmod(0o444)
    monkeypatch.setattr(me, "targets", lambda cfg, *, home=None: {"agents": target})

    with Knowledge(tmp_path / "knowledge.db") as kb:
        result = save(_facts(), home=home, kb=kb, cfg=_cfg("agents"))

    assert result["in_user_md"] == 1
    assert "Prefer concise answers." in Path(memoryfiles.path_for("USER.md", home=home)).read_text(encoding="utf-8")
    assert "memory export refresh failed" in caplog.text
