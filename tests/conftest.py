import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

from tests.leak_guard import faraday_agents, new_agents

# A module whose optional extra is not installed here is skipped, not a collection error:
# one missing package used to abort the whole run before a single test executed.
from tests.conftest_app_wrapper import unavailable as _unavailable_modules

collect_ignore = _unavailable_modules()


def repo_config_file(repo_root: Path | None = None) -> Path:
    """The configuration a test should read: the machine's own, else the shipped example.

    A checkout never carries `config/config.yaml`; that file belongs to the machine and is
    ignored by git. Reading it directly made 21 test files fail on a fresh clone for a reason
    that had nothing to do with the code they test.
    """
    root = Path(repo_root) if repo_root is not None else Path(__file__).resolve().parent.parent
    own = root / "config" / "config.yaml"
    return own if own.is_file() else root / "config" / "config.example.yaml"


# Make the repo root importable so tests run against mcp_servers/ without packaging.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Shared marker: skip when no sandbox (bubblewrap / systemd-run) is usable.
from faraday_ops.workbench import sandbox as _sandbox  # noqa: E402
from faraday_ops import plugin_api as _plugin_api  # noqa: E402


def _raise_the_open_file_limit() -> None:
    """macOS starts every process with 256 open files; Linux with 1024 or more."""
    try:
        import resource
    except ImportError:  # Windows, or a test that blocks Unix-only modules
        return
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    want = 4096 if hard == resource.RLIM_INFINITY else min(4096, hard)
    if soft < want:
        resource.setrlimit(resource.RLIMIT_NOFILE, (want, hard))


if sys.platform == "darwin":
    _raise_the_open_file_limit()


@pytest.fixture(autouse=True)
def _empty_plugin_registry():
    """Ensure no installed plugin can change a core test."""
    _plugin_api.set_active(_plugin_api.Registry())
    yield
    _plugin_api.set_active(None)


def requires_sandbox(func):
    """Skip *func* when no sandbox is available, with the same reason the code produces."""
    return pytest.mark.skipif(
        not _sandbox.available(),
        reason="neither bubblewrap nor systemd-run is usable",
    )(func)


@pytest.fixture(scope="session", autouse=True)
def _session_env_backstop(tmp_path_factory):
    """Point machine-state variables at a session folder before any test runs.

    A run thread that outlives its test would otherwise resolve paths.home() to
    the owner's real ~/.faraday once the per-test monkeypatch is undone.
    """
    base = tmp_path_factory.mktemp("session-backstop")
    os.environ["FARADAY_HOME"] = str(base / "faraday-home")
    os.environ["FARADAY_DATA_DIR"] = str(base / "faraday-data")
    os.environ["XDG_CONFIG_HOME"] = str(base / "xdg-config")
    # Deliberately not restored at session end: a thread still running after the
    # last test must not reach the real home either.


@pytest.fixture(autouse=True)
def _no_real_mac_or_windows_screen(monkeypatch):
    """Tests never click, type or capture on a real Mac or Windows screen.

    On those platforms the backend picker would hand back the real backend, which posts
    events to the logged-in desktop. The suite gets the X11 backend there instead: its
    display access goes through the fakes the desktop tests install, and without them it
    finds no X server and refuses. Linux keeps its own picker.

    The environment switch reaches child processes too, so a test that starts a subprocess
    inherits the refusal.
    """
    from faraday_ops import desktop_backend

    monkeypatch.setenv("FARADAY_NO_REAL_DESKTOP", "1")
    real = desktop_backend.current

    def guarded():
        if sys.platform in ("darwin", "win32"):
            from faraday_ops.desktop_x11 import X11Backend

            return X11Backend()
        return real()

    monkeypatch.setattr(desktop_backend, "current", guarded)


@pytest.fixture(autouse=True)
def _isolated_faraday_env(monkeypatch, tmp_path, tmp_path_factory, request):
    """Keep a developer shell or hub unit out of the suite.

    Several modules prefer the environment over the cfg they are handed, so an
    exported FARADAY_DATA_DIR would point the queue tests at live state and an
    exported token would let them send real messages. Tests set what they need.
    """
    for name in (
        "FARADAY_DATA_DIR",
        "FARADAY_HOME",
        "FARADAY_GOALS_FILE",
        "FARADAY_DB",
        "FARADAY_EXPORTS",
        "FARADAY_TELEGRAM_TOKEN",
        "FARADAY_TELEGRAM_CHAT_ID",
        "EXA_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    # Helper probes must never start real programs during a test run.
    monkeypatch.setenv("FARADAY_NO_HELPER_PROBE", "1")
    # No test may start a real banner window.
    monkeypatch.setenv("FARADAY_NO_BANNER", "1")
    # A test never reads the owner's real allowances, which would also reorder helpers.
    from faraday_ops import usage_widget

    real_fetch = usage_widget._fetch

    def fetch(url):
        if url == usage_widget.DEFAULT_URL:
            raise OSError("the owner's widget is not for tests")
        return real_fetch(url)

    monkeypatch.setattr(usage_widget, "_fetch", fetch)
    # Neither the developer's goals file nor their work queue belongs in a test:
    # an absent file is the stated hygiene-only mode. Tests that exercise goals
    # point this at their own file.
    monkeypatch.setenv("FARADAY_GOALS_FILE", str(tmp_path / "no-goals.md"))
    # With no override the data directory falls back to ./data in the checkout, and every test
    # that logs a console turn or runs a queue tick wrote there (data/autonomy.jsonl). Give each
    # test its own, unless it is about the default resolution itself.
    if request.node.get_closest_marker("uses_default_data_dir") is None:
        monkeypatch.setenv("FARADAY_DATA_DIR", str(tmp_path / "faraday-data"))
    # ~/.faraday is machine state: leases, the dashboard socket, checkpoints and
    # the units tree. A test that resolves the real home is a test that can end a
    # live drive or overwrite an owner's declaration.
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "faraday-home"))
    # The real systemd user directory is machine state; a test that writes
    # there can enable or reload an live units.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    # On macOS, faraday_ops/launchd.py writes to Path.home() / "Library/LaunchAgents"
    # when no folder is given. Point HOME at a tmp folder so tests never leak plists
    # into the real LaunchAgents folder.
    # The home sits beside tmp_path, not inside it: the sandbox refuses a workspace that
    # contains the home folder, and many tests use tmp_path as their workspace.
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    # Tests that commit need a git identity; write a minimal .gitconfig in the tmp home.
    (home / ".gitconfig").write_text(
        "[user]\n\tname = Faraday Test\n\temail = test@example.invalid\n"
    )
    # XDG_RUNTIME_DIR is where faraday_ops/state.py creates faraday/ on Linux.
    # Point it at a private tmp folder so tests never write to the real runtime dir.
    run = tmp_path_factory.mktemp("run")
    run.chmod(0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
    # A queue tick must never reach the network from the suite. Tests that want
    # research turn it back on explicitly and inject a provider.
    monkeypatch.setenv("FARADAY_RESEARCH", "off")
    # CI runners often cannot create the user namespace bubblewrap needs, and a build run
    # on Linux refuses to start without a sandbox. The sandbox tests clear this.
    monkeypatch.setenv("FARADAY_ALLOW_NO_SANDBOX", "1")
    # `python -m faraday_ops` hydrates ~/.config/faraday/secrets.env before the
    # CLI runs, and that path is outside FARADAY_HOME. Without this, a test that
    # spawns the CLI inherits the owner's Telegram token and sends real alerts
    # about its own tmp_path. Point hydration at a file that does not exist.
    monkeypatch.setenv("FARADAY_SECRETS_FILE", str(tmp_path / "no-secrets.env"))


def requires_playwright(func):
    """Skip *func* when Playwright is not installed."""
    import importlib.util
    return pytest.mark.skipif(
        importlib.util.find_spec("playwright") is None,
        reason="Playwright is not installed",
    )(func)


@pytest.fixture(autouse=True)
def _block_real_model(monkeypatch):
    """Prevent any test from reaching a real local Ollama model.

    D3's default verifier (_default_local_verifier) talks to the live Ollama
    instance.  In tests that would trigger D3 (mcp_call, delegate,
    image_generate, or web_fetch with a non-GET method) the verifier must not
    be called — raise RuntimeError so the gate fails closed and routes through
    approval instead.
    """
    from faraday_ops.safety import action_check

    def _raise(*_a, **_k):
        raise RuntimeError("no model in tests")

    monkeypatch.setattr(action_check, "_default_local_verifier", _raise)


_REPO_ROOT = Path(__file__).resolve().parent.parent

SLOW_FILES: tuple[str, ...] = (
    "tests/test_anthropic_model.py",
    "tests/test_art_visibility.py",
    "tests/test_budget.py",
    "tests/test_completion.py",
    "tests/test_connectors_live.py",
    "tests/test_console_flow.py",
    "tests/test_console_layout.py",
    "tests/test_console_moods.py",
    "tests/test_conversation_worktree_runs.py",
    "tests/test_convtree_bring.py",
    "tests/test_dashboard.py",
    "tests/test_google_read.py",
    "tests/test_headless_timeout.py",
    "tests/test_help_and_color.py",
    "tests/test_improve_apply.py",
    "tests/test_improve_end_to_end.py",
    "tests/test_improve_lessons_cycle.py",
    "tests/test_improve_new_failures.py",
    "tests/test_improve_store.py",
    "tests/test_improve_trial.py",
    "tests/test_install.py",
    "tests/test_look_at_the_page.py",
    "tests/test_measure_lessons.py",
    "tests/test_model_check.py",
    "tests/test_model_interrupt.py",
    "tests/test_node.py",
    "tests/test_offload.py",
    "tests/test_offload_watch.py",
    "tests/test_openai_compat_model.py",
    "tests/test_owner_first.py",
    "tests/test_owner_wait.py",
    "tests/test_page_look.py",
    "tests/test_parts.py",
    "tests/test_run_time_and_stuck.py",
    "tests/test_site_stage.py",
    "tests/test_tui.py",
    "tests/test_usage_widget.py",
    "tests/test_verbosity_and_color.py",
    "tests/test_verifier_gate.py",
    "tests/test_version.py",
    "tests/test_wo_t1.py",
    "tests/test_workbench_gpu_extend.py",
    "tests/test_workbench_hardening.py",
    "tests/test_workbench_host.py",
    "tests/test_workbench_procs.py",
    "tests/test_workbench_runtime.py",
)
_SLOW_SET = frozenset(SLOW_FILES)


def pytest_collection_modifyitems(config, items):
    """Mark known slow test files so `-m "not slow"` stays fast."""
    del config
    slow_marker = pytest.mark.slow
    for item in items:
        try:
            rel = Path(item.path).resolve().relative_to(_REPO_ROOT).as_posix()
        except ValueError:
            continue
        if rel in _SLOW_SET:
            item.add_marker(slow_marker)


_created_basetemp: str | None = None


def pytest_configure(config):
    """On macOS, keep pytest's tmp tree short enough for AF_UNIX sockets."""
    global _created_basetemp
    if sys.platform != "darwin":
        return
    if hasattr(config, "workerinput"):
        return
    if getattr(config.option, "basetemp", None) is not None:
        return
    _created_basetemp = tempfile.mkdtemp(prefix="fp-", dir="/tmp")
    config.option.basetemp = _created_basetemp


def pytest_unconfigure(config):
    global _created_basetemp
    del config
    if _created_basetemp is None:
        return
    shutil.rmtree(_created_basetemp, ignore_errors=True)
    _created_basetemp = None


def pytest_sessionstart(session):
    """Record the real LaunchAgents folder contents before tests run."""
    if sys.platform != "darwin" or os.environ.get("PYTEST_XDIST_WORKER"):
        return
    import pwd  # Unix only; the guard watches macOS's LaunchAgents

    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    session._faraday_launch_agents_before = faraday_agents(
        real_home / "Library" / "LaunchAgents"
    )


def pytest_sessionfinish(session, exitstatus):
    """Fail the run if tests leaked plists into the real LaunchAgents folder."""
    if sys.platform != "darwin" or os.environ.get("PYTEST_XDIST_WORKER"):
        return
    import pwd

    before = getattr(session, "_faraday_launch_agents_before", set())
    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    leaked = new_agents(before, real_home / "Library" / "LaunchAgents")
    if leaked:
        session.exitstatus = 1
        print(f"tests left launch agents in the real LaunchAgents folder: {leaked}")
