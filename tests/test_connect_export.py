from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops import config as config_mod
from faraday_ops import connect_export as ce


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    (root / "config").mkdir(parents=True)
    (root / "mcp_servers").mkdir()
    (root / "mcp_servers" / "demo.py").write_text("# demo\n")
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "fhome"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(config_mod, "REPO_ROOT", root)
    return root


def write_registry(repo: Path, body: str) -> Path:
    path = repo / "config" / "mcp_servers.yaml"
    path.write_text('version: "1"\nservers:\n' + body, encoding="utf-8")
    return path


def test_shareable_skips_servers_without_share_true(repo):
    reg = write_registry(
        repo,
        "  a:\n    command: ['/bin/a']\n    share: true\n"
        "  b:\n    command: ['/bin/b']\n"
        "  c:\n    command: ['/bin/c']\n    share: false\n",
    )
    assert [s.id for s in ce.shareable(reg)] == ["a"]


def test_shareable_resolves_relative_commands_against_the_checkout(repo):
    reg = write_registry(
        repo,
        "  a:\n    command: ['bin\\tool.exe', 'mcp_servers/demo.py', '--flag', 'node']\n"
        "    share: true\n"
        "  b:\n    command: ['mcp_servers/run.sh']\n    share: true\n"
        "  c:\n    command: ['npx', 'x']\n    share: true\n",
    )
    a, b, c = ce.shareable(reg)
    assert a.command[0] == str(repo / "bin" / "tool.exe")
    assert a.command[1] == str(repo / "mcp_servers" / "demo.py")
    assert a.command[2:] == ("--flag", "node")
    assert b.command == (str(repo / "mcp_servers" / "run.sh"),)
    assert c.command == ("npx", "x")
    assert all(Path(s.command[0]).is_absolute() for s in (a, b))


def test_shareable_carries_env_names_never_values(repo, monkeypatch):
    monkeypatch.setenv("DEMO_TOKEN", "s3cret-value")
    reg = write_registry(
        repo,
        "  a:\n    command: ['/bin/a']\n    share: true\n    env_names: [DEMO_TOKEN]\n"
        "  r:\n    url: http://127.0.0.1:9/mcp\n    share: true\n    bearer_env: R_TOKEN\n",
    )
    a, r = ce.shareable(reg)
    assert a.env_names == ("DEMO_TOKEN",) and a.url is None
    assert r.command is None and r.url == "http://127.0.0.1:9/mcp"
    assert r.bearer_env == "R_TOKEN"
    assert "s3cret-value" not in repr((a, r))


def test_a_literal_secret_in_env_refuses_that_server_and_names_the_key(repo):
    reg = write_registry(
        repo,
        "  a:\n    command: ['/bin/a']\n    share: true\n"
        "    env:\n      API_KEY: hunter2-literal\n      OK: ${OK}\n",
    )
    with pytest.raises(ce.ExportError) as err:
        ce.shareable(reg)
    assert "API_KEY" in str(err.value)
    assert "hunter2-literal" not in str(err.value)
    assert "OK" not in str(err.value).replace("API_KEY", "").replace("export", "")


def test_a_literal_secret_in_an_unshared_server_is_not_exported_or_refused(repo):
    reg = write_registry(
        repo, "  a:\n    command: ['/bin/a']\n    env:\n      K: literal\n"
    )
    assert ce.shareable(reg) == []


def test_overlay_share_flag_is_honoured(repo, tmp_path):
    from faraday_ops import plugin_api
    from faraday_ops.plugin_api import Plugin
    from types import SimpleNamespace

    reg = write_registry(repo, "  a:\n    command: ['/bin/a']\n")
    plug_dir = tmp_path / "plug"
    plug_dir.mkdir()
    (plug_dir / "mcp_servers.yaml").write_text(
        "servers:\n  a:\n    share: true\n", encoding="utf-8"
    )

    def setup(host):
        host.data_dir(plug_dir)

    registry = plugin_api.load_plugins({}, entry_points=[
        SimpleNamespace(name="mcpplug", load=lambda: Plugin("mcpplug", setup))
    ])
    plugin_api.set_active(registry)
    try:
        assert [s.id for s in ce.shareable(reg)] == ["a"]
    finally:
        plugin_api.set_active(None)


def test_default_registry_servers_are_not_shared_by_default(repo):
    # Existing servers carry no `share` key, so they default to False.
    from faraday_ops.workbench.mcp import McpManager

    reg = write_registry(repo, "  a:\n    command: ['/bin/a']\n")
    assert McpManager(config_path=reg, repo_root=repo)._load()["a"].share is False


def test_a_missing_registry_is_an_export_error(repo):
    with pytest.raises(ce.ExportError):
        ce.shareable(repo / "config" / "nope.yaml")
