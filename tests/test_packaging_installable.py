"""Tests for packaging installability and sandbox .pth handling."""
from __future__ import annotations

import tomllib
from pathlib import Path


def test_pyproject_declares_compatible_license_and_mcp_servers() -> None:
    """pyproject.toml must use PEP 639 license format and include mcp_servers."""
    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    
    # License must be in PEP 639 format (dict, not string)
    license_field = data["project"]["license"]
    assert isinstance(license_field, dict), f"license must be a dict, got {type(license_field)}"
    assert license_field.get("text") == "MIT"
    
    # mcp_servers must be in packages.find include
    include = data["tool"]["setuptools"]["packages"]["find"]["include"]
    assert "mcp_servers*" in include, f"mcp_servers* not in include: {include}"


def test_package_markers_and_verifier_run_check_exist() -> None:
    """Required marker files and public alias must exist."""
    repo_root = Path(__file__).resolve().parent.parent
    
    # mcp_servers/__init__.py must exist
    init_file = repo_root / "mcp_servers" / "__init__.py"
    assert init_file.exists(), f"missing {init_file}"
    
    # faraday_ops/py.typed must exist
    typed_file = repo_root / "faraday_ops" / "py.typed"
    assert typed_file.exists(), f"missing {typed_file}"
    
    # verifier_gate must expose run_check as public alias
    from mcp_servers import verifier_gate
    assert hasattr(verifier_gate, "run_check"), "verifier_gate.run_check not found"
    assert callable(verifier_gate.run_check), "verifier_gate.run_check is not callable"


def test_interpreter_roots_includes_safe_pth_targets_and_skips_home(
    tmp_path: Path, monkeypatch
) -> None:
    """_interpreter_roots must mount safe .pth targets but skip $HOME."""
    from faraday_ops.workbench import sandbox
    
    # Create a fake site-packages matching the active Python version
    import sys

    fake_prefix = tmp_path / "fake_prefix"
    ver = f"python{sys.version_info.major}.{sys.version_info.minor}"
    site_packages = fake_prefix / "lib" / ver / "site-packages"
    site_packages.mkdir(parents=True)
    
    # Create a safe directory that should be mounted
    safe_dir = tmp_path / "safe_package"
    safe_dir.mkdir()
    
    # Create a .pth file pointing to the safe directory
    pth_file = site_packages / "safe.pth"
    pth_file.write_text(str(safe_dir) + "\n", encoding="utf-8")
    
    # Create a .pth file pointing to $HOME (should be skipped)
    home = Path.home().resolve()
    home_pth = site_packages / "home.pth"
    home_pth.write_text(str(home) + "\n", encoding="utf-8")
    
    # Create a .pth file with a comment (should be ignored)
    comment_pth = site_packages / "comment.pth"
    comment_pth.write_text("# this is a comment\n", encoding="utf-8")
    
    # Create a .pth file with an import line (should be ignored)
    import_pth = site_packages / "import.pth"
    import_pth.write_text("import os\n", encoding="utf-8")
    
    # Monkeypatch sys.prefix to point to our fake prefix
    monkeypatch.setattr(sandbox.sys, "prefix", str(fake_prefix))
    monkeypatch.setattr(sandbox.sys, "base_prefix", str(fake_prefix))
    monkeypatch.setattr(sandbox.sys, "executable", str(fake_prefix / "bin" / "python"))
    
    roots = sandbox._interpreter_roots()
    
    # The safe directory should be in roots
    assert str(safe_dir) in roots, f"safe_dir not in roots: {roots}"
    
    # $HOME should NOT be in roots
    assert str(home) not in roots, f"$HOME should not be mounted: {roots}"


def test_setup_py_defines_build_py_staging_bundled_assets(tmp_path: Path) -> None:
    """setup.py must stage runtime assets into build_lib/faraday_ops/_bundled for wheels."""
    import ast
    import importlib.util

    repo_root = Path(__file__).resolve().parent.parent
    setup_py = repo_root / "setup.py"
    assert setup_py.is_file(), "setup.py missing: wheel builds omit _bundled assets"

    source = setup_py.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(setup_py))
    classes = {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}
    assert "BuildPy" in classes, "setup.py must define BuildPy(build_py)"
    assert "stage_bundled" in source, "BuildPy must call stage_bundled()"
    assert 'cmdclass={"build_py": BuildPy}' in source

    if importlib.util.find_spec("setuptools") is not None:
        from setuptools import Distribution

        spec = importlib.util.spec_from_file_location("faraday_test_setup", setup_py)
        assert spec is not None and spec.loader is not None
        dist = Distribution({"name": "faraday", "packages": []})
        namespace: dict[str, object] = {}
        exec(compile(tree, str(setup_py), "exec"), {"__name__": "faraday_test_setup"}, namespace)
        build_py_cls = namespace["BuildPy"]
        cmd = build_py_cls(dist)  # type: ignore[operator]
        cmd.editable_mode = False
        cmd.build_lib = str(tmp_path)
        cmd.run()
        assert (tmp_path / "faraday_ops" / "_bundled" / "config" / "config.yaml").is_file()
        assert (tmp_path / "faraday_ops" / "_bundled" / "skills").is_dir()
        assert not (repo_root / "faraday_ops" / "_bundled").exists()


def test_release_workflow_and_ruff_exclude_handle_bundled_assets() -> None:
    """Release workflow must not stage _bundled before ruff, and ruff must exclude _bundled."""
    repo_root = Path(__file__).resolve().parent.parent

    pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    exclude = pyproject["tool"]["ruff"].get("extend-exclude", [])
    assert "faraday_ops/_bundled" in exclude, f"ruff extend-exclude missing faraday_ops/_bundled: {exclude}"

    manifest = repo_root / "MANIFEST.in"
    assert manifest.is_file(), "MANIFEST.in missing: sdist builds omit runtime asset directories"
    manifest_text = manifest.read_text(encoding="utf-8")
    for asset_dir in ("config", "skills", "mcp_servers", "web/workbench"):
        assert f"recursive-include {asset_dir}" in manifest_text, f"MANIFEST.in missing {asset_dir}"

    release_yml = (repo_root / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    ruff_pos = release_yml.find("ruff check")
    assert ruff_pos != -1
    assert "stage_bundled" not in release_yml[:ruff_pos], "stage_bundled() must not run before ruff check"