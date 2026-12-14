"""Hermetic tests for `faraday_ops.resources` and `pyproject.toml`."""
from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from faraday_ops import resources


def test_asset_dir_resolves_checkout_assets() -> None:
    cfg_dir = resources.asset_dir("config")
    web_dir = resources.asset_dir("web/workbench")
    # A checkout ships config.example.yaml; a staged bundle ships config.yaml.
    assert cfg_dir.is_dir() and (cfg_dir / "config.example.yaml").is_file()
    assert web_dir.is_dir() and (web_dir / "app.html").is_file()


def test_list_assets_returns_sorted_relative_files() -> None:
    files = resources.list_assets("web/workbench")
    assert "app.html" in files
    assert files == sorted(files)


def test_unknown_asset_raises_file_not_found() -> None:
    with pytest.raises(FileNotFoundError, match="unknown asset group"):
        resources.asset_dir("not-a-real-asset")


def test_asset_dir_falls_back_to_bundled_package_data(tmp_path: Path, monkeypatch) -> None:
    fake_pkg = tmp_path / "pkg" / "faraday_ops"
    bundled = fake_pkg / "_bundled" / "config"
    bundled.mkdir(parents=True)
    (bundled / "config.example.yaml").write_text("ui: {default: app}\n", encoding="utf-8")
    monkeypatch.setattr(resources, "package_root", lambda: fake_pkg)
    monkeypatch.setattr(resources, "checkout_root", lambda: tmp_path / "empty-checkout")

    class _FakeFiles:
        def joinpath(self, *parts: str) -> Path:
            return fake_pkg.joinpath(*parts)

    monkeypatch.setattr(resources.importlib.resources, "files", lambda _name: _FakeFiles())
    resolved = resources.asset_dir("config")
    assert resolved == bundled


def test_pyproject_toml_is_valid_and_declares_package_data() -> None:
    data = tomllib.loads((resources.checkout_root() / "pyproject.toml").read_text(encoding="utf-8"))
    pkg_data = data["tool"]["setuptools"]["package-data"]["faraday_ops"]
    assert "site_templates/**/*" in pkg_data
    assert "_bundled/**/*" in pkg_data


def test_stage_bundled_copies_all_known_assets(tmp_path: Path) -> None:
    staged = resources.stage_bundled(tmp_path / "_bundled")
    for asset in resources.KNOWN_ASSETS:
        assert (staged / asset).is_dir()
    assert (staged / "web" / "workbench" / "app.html").is_file()
    assert (staged / "config" / "agents.yaml").is_file()
