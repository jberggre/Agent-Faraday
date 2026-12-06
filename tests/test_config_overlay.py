"""The owner's private overlay at <FARADAY_HOME>/config.yaml is laid over the
public default config/config.yaml.

The public repo's config must stay the default: a person's own settings live in
their harness home and are merged on top, never written back into the repo.
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from faraday_ops import config as config_mod
from faraday_ops import paths


def _write(path: Path, data: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def _overlay_path() -> Path:
    return paths.home() / "config.yaml"


def test_overlay_merges_nested_keys(monkeypatch, tmp_path):
    default = _write(
        tmp_path / "default.yaml",
        {
            "operator": {"name": "default", "site": {"url": "http://default/"}},
            "storage": {"sqlite_path": "~/.faraday/data/knowledge.db"},
        },
    )
    overlay = _write(
        _overlay_path(),
        {"operator": {"name": "owner", "site": {"url": "http://owner/"}}},
    )
    monkeypatch.setattr(config_mod, "DEFAULT_CONFIG", default)

    cfg = config_mod.load()

    # The overlay wins on conflicts...
    assert config_mod.get(cfg, "operator", "name") == "owner"
    assert config_mod.get(cfg, "operator", "site", "url") == "http://owner/"
    # ...keys only in the default survive...
    assert config_mod.get(cfg, "storage", "sqlite_path") == "~/.faraday/data/knowledge.db"
    # ...and the overlay is named so a caller can report where it came from.
    assert cfg["_overlay_path"] == str(overlay)


def test_lists_and_scalars_are_replaced_not_merged(monkeypatch, tmp_path):
    default = _write(
        tmp_path / "default.yaml",
        {
            "storage": {"extensions": ["fts5", "sqlite-vec"]},
            "offload": {"chain": ["opencode-zen", "copilot"]},
            "ui": {"face": "nebula"},
        },
    )
    _write(
        _overlay_path(),
        {
            "storage": {"extensions": ["fts5"]},
            "offload": {"chain": ["copilot"]},
            "ui": {"face": "sparky"},
        },
    )
    monkeypatch.setattr(config_mod, "DEFAULT_CONFIG", default)

    cfg = config_mod.load()

    assert config_mod.get(cfg, "storage", "extensions") == ["fts5"]
    assert config_mod.get(cfg, "offload", "chain") == ["copilot"]
    assert config_mod.get(cfg, "ui", "face") == "sparky"


def test_no_overlay_file_changes_nothing(monkeypatch, tmp_path):
    default = _write(
        tmp_path / "default.yaml",
        {"operator": {"name": "default"}, "storage": {"sqlite_path": "x.db"}},
    )
    monkeypatch.setattr(config_mod, "DEFAULT_CONFIG", default)
    assert not _overlay_path().exists()

    cfg = config_mod.load()

    assert config_mod.get(cfg, "operator", "name") == "default"
    assert config_mod.get(cfg, "storage", "sqlite_path") == "x.db"
    assert "_overlay_path" not in cfg


@pytest.mark.parametrize(
    "overlay_text",
    [
        "operator: [unclosed\n  bad: : yaml",  # invalid YAML
        "- just\n- a\n- list",  # valid YAML, not a mapping
    ],
)
def test_bad_overlay_raises_config_error_naming_the_file(monkeypatch, tmp_path, overlay_text):
    default = _write(tmp_path / "default.yaml", {"operator": {"name": "default"}})
    overlay = _overlay_path()
    overlay.parent.mkdir(parents=True, exist_ok=True)
    overlay.write_text(overlay_text, encoding="utf-8")
    monkeypatch.setattr(config_mod, "DEFAULT_CONFIG", default)

    with pytest.raises(config_mod.ConfigError) as excinfo:
        config_mod.load()

    assert str(overlay) in str(excinfo.value)


def test_overlay_applies_when_the_default_path_is_passed_explicitly(monkeypatch, tmp_path):
    # A supervised child is handed the parent's _source_path and loads it by
    # name; that explicit path is the default, so the overlay still applies.
    default = _write(tmp_path / "default.yaml", {"operator": {"name": "default"}})
    _write(_overlay_path(), {"operator": {"name": "owner"}})
    monkeypatch.setattr(config_mod, "DEFAULT_CONFIG", default)

    cfg = config_mod.load(config_mod.DEFAULT_CONFIG)

    assert config_mod.get(cfg, "operator", "name") == "owner"
    assert cfg["_overlay_path"] == str(_overlay_path())


def test_other_config_paths_get_no_overlay(monkeypatch, tmp_path):
    default = _write(tmp_path / "default.yaml", {"operator": {"name": "default"}})
    _write(_overlay_path(), {"operator": {"name": "owner"}})
    other = _write(tmp_path / "other.yaml", {"operator": {"name": "other"}})
    monkeypatch.setattr(config_mod, "DEFAULT_CONFIG", default)

    cfg = config_mod.load(other)

    assert config_mod.get(cfg, "operator", "name") == "other"
    assert "_overlay_path" not in cfg


def test_loaded_config_names_its_overlay(monkeypatch, tmp_path):
    default = _write(tmp_path / "default.yaml", {"operator": {"name": "default"}})
    overlay = _overlay_path()
    monkeypatch.setattr(config_mod, "DEFAULT_CONFIG", default)

    # No overlay file: the key is absent.
    assert "_overlay_path" not in config_mod.load()

    _write(overlay, {"operator": {"name": "owner"}})
    assert config_mod.load()["_overlay_path"] == str(overlay)