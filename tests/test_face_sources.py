"""Tests for the eye's satellite name sources."""
from __future__ import annotations

import sqlite3
import threading
import time

from faraday_ops import config, face_sources
from faraday_ops.eye import run as eye_run
from faraday_ops.eye_mood import MoodBoard
from faraday_ops.face_field import FaceField
from faraday_ops.workbench.store import WorkbenchStore


class _Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def _add_worktree(repo, name, *, checkout_exists=True):
    checkout = repo / name
    if checkout_exists:
        checkout.mkdir(parents=True)
        (checkout / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
    gitdir = repo / ".git" / "worktrees" / name / "gitdir"
    gitdir.parent.mkdir(parents=True, exist_ok=True)
    gitdir.write_text(str(checkout / ".git"), encoding="utf-8")


def test_worktree_names_reads_gitdir_files_and_skips_stale_entries(tmp_path):
    repo = tmp_path / "repo"
    _add_worktree(repo, "alpha")
    _add_worktree(repo, "gone", checkout_exists=False)
    assert face_sources.worktree_names(repo) == ["alpha"]


def test_worktree_names_with_a_git_file_or_no_git(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").write_text("gitdir: /elsewhere\n", encoding="utf-8")
    assert face_sources.worktree_names(repo) == []
    assert face_sources.worktree_names(tmp_path / "empty") == []


def test_project_names_reads_a_real_workbench_store(tmp_path):
    db = tmp_path / "workbench.db"
    store = WorkbenchStore(db)
    store.migrate()
    store.add_project("/projects/beta", "Beta")
    store.add_project("/projects/alpha", "Alpha")
    assert face_sources.project_names(db) == ["Alpha", "Beta"]


def test_project_names_missing_database_is_empty(tmp_path):
    db = tmp_path / "missing.db"
    assert face_sources.project_names(db) == []


def test_project_names_without_the_table_is_empty(tmp_path):
    db = tmp_path / "other.db"
    with sqlite3.connect(db) as connection:
        connection.execute("CREATE TABLE other (id INTEGER)")
    assert face_sources.project_names(db) == []


def test_project_names_never_creates_a_database(tmp_path):
    db = tmp_path / "untouched.db"
    face_sources.project_names(db)
    assert not db.exists()


def test_source_defaults_to_the_install_root():
    assert face_sources.SatelliteSource().repo_root == config.REPO_ROOT


def test_source_caches_within_the_ttl_and_refreshes_after_it(monkeypatch, tmp_path):
    reads = []

    def worktrees(repo):
        reads.append("worktrees")
        return [f"wt-{len(reads)}"]

    def projects(db):
        reads.append("projects")
        return []

    monkeypatch.setattr(face_sources, "worktree_names", worktrees)
    monkeypatch.setattr(face_sources, "project_names", projects)
    clock = _Clock()
    source = face_sources.SatelliteSource(tmp_path, ttl_s=10.0, clock=clock)
    assert source.names(background=False) == ["wt-1"]
    assert source.names(background=False) == ["wt-1"]
    assert reads == ["worktrees", "projects"]
    clock.t = 10.0
    assert source.names(background=False) == ["wt-3"]
    assert reads == ["worktrees", "projects", "worktrees", "projects"]


def test_source_dedupes_orders_worktrees_first_and_limits(monkeypatch, tmp_path):
    monkeypatch.setattr(face_sources, "worktree_names", lambda repo: ["wt-a", "shared", "wt-b"])
    monkeypatch.setattr(face_sources, "project_names", lambda db: ["shared", "project"])
    all_names = face_sources.SatelliteSource(tmp_path, clock=_Clock(), limit=10)
    limited = face_sources.SatelliteSource(tmp_path, clock=_Clock(), limit=2)
    assert all_names.names(background=False) == ["wt-a", "shared", "wt-b", "project"]
    assert limited.names(background=False) == ["wt-a", "shared"]


def test_source_keeps_the_previous_names_when_a_refresh_fails(monkeypatch, tmp_path):
    state = {"fail": False}

    def projects(db):
        if state["fail"]:
            raise RuntimeError("database is busy")
        return ["project"]

    monkeypatch.setattr(face_sources, "worktree_names", lambda repo: [])
    monkeypatch.setattr(face_sources, "project_names", projects)
    clock = _Clock()
    source = face_sources.SatelliteSource(tmp_path, ttl_s=1.0, clock=clock)
    assert source.names(background=False) == ["project"]
    state["fail"] = True
    clock.t = 2.0
    assert source.names(background=False) == ["project"]


class _Source:
    def __init__(self, names=None, error=None) -> None:
        self.names_list = names or []
        self.error = error

    def names(self):
        if self.error is not None:
            raise self.error
        return list(self.names_list)


class _RecordingField(FaceField):
    def __init__(self) -> None:
        super().__init__(40, 16)
        self.sets = []

    def set_satellites(self, names) -> None:
        self.sets.append(list(names))
        super().set_satellites(names)


class _Backend:
    def __init__(self) -> None:
        self.frames = 0

    def visible(self):
        return True

    def draw(self, glyphs, colours):
        self.frames += 1


class _Listener:
    def poll(self):
        pass


def _drive_loop(field, source):
    now = [0.0]

    def clock():
        now[0] += 1 / 15
        return now[0]

    backend = _Backend()
    eye_run.loop(backend, MoodBoard(clock=lambda: 0.0), _Listener(), field,
                 fps=15, brightness=1.0, reduced_motion=False,
                 stop=threading.Event(), clock=clock, sleep=lambda _s: None,
                 max_frames=3, satellite_source=source)
    return backend


def test_the_loop_sets_satellites_from_the_source_after_each_frame():
    field, source = _RecordingField(), _Source(["alpha", "beta"])
    backend = _drive_loop(field, source)
    assert backend.frames == 3
    assert field.sets == [["alpha", "beta"]] * 3


def test_a_failing_satellite_source_does_not_stop_frames():
    field, source = _RecordingField(), _Source(error=RuntimeError("no names"))
    assert _drive_loop(field, source).frames == 3
    assert field.sets == []


def test_reduced_motion_sets_satellites_before_the_first_draw():
    field, source = _RecordingField(), _Source(["alpha"])
    events = []
    backend = _Backend()
    backend.draw = lambda glyphs, colours: events.append("draw")
    original_set = field.set_satellites

    def record(names):
        events.append("satellites")
        original_set(names)

    field.set_satellites = record
    now = [0.0]

    def clock():
        now[0] += 1 / 15
        return now[0]

    eye_run.loop(backend, MoodBoard(clock=lambda: 0.0), _Listener(), field,
                 fps=15, brightness=1.0, reduced_motion=True,
                 stop=threading.Event(), clock=clock, sleep=lambda _s: None,
                 max_frames=1, satellite_source=source)
    assert events == ["satellites", "draw"]


def test_a_bad_worktree_entry_does_not_hide_the_good_ones(tmp_path):
    repo = tmp_path / "repo"
    _add_worktree(repo, "alpha")
    broken = repo / ".git" / "worktrees" / "zz-broken"
    broken.mkdir(parents=True)
    (broken / "gitdir").mkdir()  # read_text() on a directory raises
    _add_worktree(repo, "omega")
    assert face_sources.worktree_names(repo) == ["alpha", "omega"]


def test_names_starts_no_thread_before_the_first_stale_read(monkeypatch, tmp_path):
    monkeypatch.setattr(face_sources, "worktree_names", lambda repo: [])
    monkeypatch.setattr(face_sources, "project_names", lambda db: [])
    source = face_sources.SatelliteSource(tmp_path, clock=_Clock())
    assert source._thread is None
    assert source.names() == []
    source.close()
    assert not source._thread.is_alive()


def test_at_most_one_background_refresh_is_started(monkeypatch, tmp_path):
    release = threading.Event()
    calls = []

    def projects(db):
        calls.append(1)
        assert release.wait(2.0), "the background refresh never started"
        return ["done"]

    monkeypatch.setattr(face_sources, "worktree_names", lambda repo: [])
    monkeypatch.setattr(face_sources, "project_names", projects)
    source = face_sources.SatelliteSource(tmp_path, ttl_s=0.0, clock=_Clock())
    assert source.names() == []
    thread = source._thread
    assert thread is not None
    assert source.names() == []
    assert source._thread is thread
    assert calls == [1]
    release.set()
    source.close()
    assert not thread.is_alive()


def test_a_locked_database_does_not_delay_names(tmp_path):
    db = tmp_path / "workbench.db"
    store = WorkbenchStore(db)
    store.migrate()
    store.add_project("/projects/beta", "Beta")
    source = face_sources.SatelliteSource(tmp_path, db_path=db, clock=_Clock())
    connection = sqlite3.connect(db, timeout=0.2)
    try:
        connection.execute("BEGIN EXCLUSIVE")
        connection.execute("UPDATE projects SET name = name").fetchall()
        began = time.perf_counter()
        assert source.names() == []
        assert time.perf_counter() - began < 0.05
    finally:
        connection.rollback()
        connection.close()
        source.close()
