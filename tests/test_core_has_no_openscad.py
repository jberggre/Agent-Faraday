"""C6: core must not offer OpenSCAD or scad as a language or tool."""
from __future__ import annotations

from pathlib import Path

from tests.conftest import repo_config_file



def test_runner_languages_have_no_scad():
    """faraday_ops/runner.py's LANGUAGE_ALIASES has no 'scad' key and its
    correction prompt lists only python, bash and powershell."""
    from faraday_ops import runner

    assert "scad" not in runner.LANGUAGE_ALIASES
    # The correction() prompt must not mention openscad
    import inspect
    source = inspect.getsource(runner.correction)
    assert "openscad" not in source.lower()


def test_daemon_tool_probe_has_no_openscad():
    """The tool list in faraday_ops/daemon.py no longer probes openscad."""
    from faraday_ops import daemon
    import inspect
    source = inspect.getsource(daemon)
    # The ("openscad", "openscad") entry must be gone
    assert '("openscad", "openscad")' not in source


def test_rails_code_suffixes_have_no_scad():
    """faraday_ops/rails.py CODE_SUFFIXES has no '.scad'."""
    from faraday_ops import rails

    assert ".scad" not in rails.CODE_SUFFIXES


def test_default_config_tool_lists_have_no_openscad():
    """The shipped config has no 'openscad' entry, and neither does a machine's own overlay."""
    shipped = repo_config_file()
    assert "openscad" not in shipped.read_text(encoding="utf-8").lower(), f"{shipped.name} still mentions openscad"
    overlay = Path.home() / ".faraday" / "config.yaml"
    if overlay.is_file():
        assert "openscad" not in overlay.read_text(encoding="utf-8").lower(), "the overlay still mentions openscad"