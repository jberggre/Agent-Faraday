"""Tests for export path resolution and directory creation."""

from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops import exports


@pytest.fixture()
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("FARADAY_DATA_DIR", str(data))
    return data


def test_resolve_exports_dir_override_wins_over_environment(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_root = data_dir / "from_env"
    override = data_dir / "from_override"
    monkeypatch.setenv(exports.EXPORTS_ENV, str(env_root))

    result = exports.resolve_exports_dir(override)

    assert isinstance(result, Path)
    assert result == override
    assert result != env_root


def test_resolve_exports_dir_environment_beats_system_root(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    system_root = data_dir / "system" / "faraday" / "exports"
    system_root.parent.mkdir(parents=True)
    monkeypatch.setattr(exports, "SYSTEM_ROOT", system_root)
    env_root = data_dir / "env_share"
    monkeypatch.setenv(exports.EXPORTS_ENV, str(env_root))

    assert exports.resolve_exports_dir() == env_root


def test_resolve_exports_dir_falls_back_to_development_root(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing_system_root = data_dir / "absent" / "exports"
    monkeypatch.setattr(exports, "SYSTEM_ROOT", missing_system_root)
    monkeypatch.setattr(exports, "DEVELOPMENT_ROOT", data_dir / "dev_exports")
    assert not missing_system_root.parent.exists()

    assert exports.resolve_exports_dir() == data_dir / "dev_exports"


def test_resolve_exports_dir_empty_override_uses_environment(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_root = data_dir / "env_exports"
    monkeypatch.setenv(exports.EXPORTS_ENV, str(env_root))

    assert exports.resolve_exports_dir(override="") == env_root


def test_resolve_exports_dir_expands_user(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(data_dir))
    monkeypatch.setenv(exports.EXPORTS_ENV, "~/exports")

    assert exports.resolve_exports_dir() == data_dir / "exports"


def test_ensure_dirs_creates_exact_structure(data_dir: Path, tmp_path: Path) -> None:
    root = tmp_path / "exports"

    dirs = exports.ensure_dirs(root)

    assert dirs == {
        "root": root,
        "models": root / "models",
        "previews": root / "models" / "previews",
        "listings": root / "listings",
        "code": root / "code",
    }
    assert all(path.is_dir() for path in dirs.values())
    assert sorted(child.name for child in root.iterdir()) == [
        "code",
        "listings",
        "models",
    ]


def test_ensure_dirs_is_idempotent_and_keeps_files(
    data_dir: Path, tmp_path: Path
) -> None:
    root = tmp_path / "exports"
    dirs = exports.ensure_dirs(root)
    marker = dirs["code"] / "keep.py"
    marker.write_text("keep", encoding="utf-8")

    assert exports.ensure_dirs(root) == dirs
    assert marker.read_text(encoding="utf-8") == "keep"
    assert sorted(child.name for child in root.iterdir()) == [
        "code",
        "listings",
        "models",
    ]


def test_ensure_dirs_default_root_comes_from_exports_env(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = data_dir / "exports"
    monkeypatch.setenv(exports.EXPORTS_ENV, str(root))

    dirs = exports.ensure_dirs()

    assert dirs["root"] == root
    assert dirs["root"] != data_dir
    assert (root / "models" / "previews").is_dir()
    assert not (data_dir / "models").exists()


def test_ensure_dirs_raises_when_root_is_a_file(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")

    with pytest.raises(FileExistsError):
        exports.ensure_dirs(blocker)

    assert blocker.read_text(encoding="utf-8") == "not a directory"
