"""Tests for faraday_ops.publish_local: publish, rollback, prune."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from faraday_ops import publish_local
from faraday_ops.publish_local import PublishError


class FakeRunner:
    """A fake subprocess runner that records argv and returns a result."""

    def __init__(self, returncode: int = 0, stderr: str = "") -> None:
        self.returncode = returncode
        self.stderr = stderr
        self.calls: list[list[str]] = []

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        result = subprocess.CompletedProcess(argv, self.returncode, stdout="", stderr=self.stderr)
        return result


def _make_site(tmp_path: Path, name: str = "site") -> Path:
    """Create a small site folder with a couple of files."""
    site = tmp_path / name
    site.mkdir()
    (site / "index.html").write_text("<html>hello</html>", encoding="utf-8")
    (site / "style.css").write_text("body { color: red; }", encoding="utf-8")
    return site


def test_digest_is_stable_and_changes_with_content(tmp_path: Path) -> None:
    site = _make_site(tmp_path)
    d1 = publish_local.files_digest(site)
    d2 = publish_local.files_digest(site)
    assert d1 == d2
    assert len(d1) == 64  # sha256 hex

    (site / "index.html").write_text("<html>changed</html>", encoding="utf-8")
    d3 = publish_local.files_digest(site)
    assert d3 != d1


def test_a_symbolic_link_is_refused(tmp_path: Path) -> None:
    site = _make_site(tmp_path)
    link = site / "link"
    link.symlink_to(site / "index.html")
    with pytest.raises(PublishError, match="symbolic links are not published"):
        publish_local.files_digest(site)


def test_publish_preview_switches_the_link(tmp_path: Path) -> None:
    site = _make_site(tmp_path)
    home = tmp_path / "home"
    runner = FakeRunner()
    record = publish_local.publish(
        "myapp", site, environment="preview", runner=runner, home=home
    )
    assert record["status"] == "live"
    assert record["environment"] == "preview"
    cur = publish_local.current("myapp", home=home)
    assert cur == record["id"]


def test_second_publish_supersedes_the_first(tmp_path: Path) -> None:
    site = _make_site(tmp_path)
    home = tmp_path / "home"
    runner = FakeRunner()
    r1 = publish_local.publish("myapp", site, environment="preview", runner=runner, home=home)
    (site / "index.html").write_text("<html>v2</html>", encoding="utf-8")
    r2 = publish_local.publish("myapp", site, environment="preview", runner=runner, home=home)
    assert r1["id"] != r2["id"]
    # The first should now be superseded.
    from faraday_ops import releases
    rec1 = releases.get("myapp", r1["id"], home=home)
    assert rec1["status"] == "superseded"
    cur = publish_local.current("myapp", home=home)
    assert cur == r2["id"]


def test_production_without_a_yes_writes_nothing(tmp_path: Path) -> None:
    site = _make_site(tmp_path)
    home = tmp_path / "home"
    runner = FakeRunner()
    with pytest.raises(PublishError, match="publishing to production needs the owner's yes"):
        publish_local.publish("myapp", site, environment="production", runner=runner, home=home)
    # No records, no artifacts.
    assert not (home / "releases" / "myapp" / "records").exists()
    assert not (home / "releases" / "myapp" / "artifacts").exists()


def test_unit_restart_failure_puts_the_previous_release_back(tmp_path: Path) -> None:
    site = _make_site(tmp_path)
    home = tmp_path / "home"
    runner_ok = FakeRunner(returncode=0)
    runner_fail = FakeRunner(returncode=1, stderr="unit failed")

    r1 = publish_local.publish("myapp", site, environment="preview", runner=runner_ok, home=home)
    (site / "index.html").write_text("<html>v2</html>", encoding="utf-8")
    with pytest.raises(PublishError, match="unit myunit failed to restart"):
        publish_local.publish(
            "myapp", site, environment="preview", unit="myunit", runner=runner_fail, home=home
        )
    # The link should be back on the first release.
    cur = publish_local.current("myapp", home=home)
    assert cur == r1["id"]
    # The first should be live again.
    from faraday_ops import releases
    rec1 = releases.get("myapp", r1["id"], home=home)
    assert rec1["status"] == "live"


def test_rollback_goes_to_the_previous_release_and_marks_both(tmp_path: Path) -> None:
    site = _make_site(tmp_path)
    home = tmp_path / "home"
    runner = FakeRunner()
    r1 = publish_local.publish("myapp", site, environment="preview", runner=runner, home=home)
    (site / "index.html").write_text("<html>v2</html>", encoding="utf-8")
    r2 = publish_local.publish("myapp", site, environment="preview", runner=runner, home=home)

    result = publish_local.rollback("myapp", runner=runner, home=home)
    assert result["from"] == r2["id"]
    assert result["to"] == r1["id"]
    cur = publish_local.current("myapp", home=home)
    assert cur == r1["id"]

    from faraday_ops import releases
    rec1 = releases.get("myapp", r1["id"], home=home)
    assert rec1["status"] == "live"
    rec2 = releases.get("myapp", r2["id"], home=home)
    assert rec2["status"] == "rolled_back"


def test_rollback_skips_failed_releases(tmp_path: Path) -> None:
    site = _make_site(tmp_path)
    home = tmp_path / "home"
    runner = FakeRunner()
    r1 = publish_local.publish("myapp", site, environment="preview", runner=runner, home=home)
    (site / "index.html").write_text("<html>v2</html>", encoding="utf-8")
    r2 = publish_local.publish("myapp", site, environment="preview", runner=runner, home=home)
    (site / "index.html").write_text("<html>v3</html>", encoding="utf-8")
    r3 = publish_local.publish("myapp", site, environment="preview", runner=runner, home=home)

    # Mark r2 as failed.
    from faraday_ops import releases
    releases.set_status("myapp", r2["id"], "failed", home=home)

    result = publish_local.rollback("myapp", runner=runner, home=home)
    # Should skip r2 and go to r1.
    assert result["from"] == r3["id"]
    assert result["to"] == r1["id"]


def test_rollback_with_nothing_older_is_an_error(tmp_path: Path) -> None:
    site = _make_site(tmp_path)
    home = tmp_path / "home"
    runner = FakeRunner()
    publish_local.publish("myapp", site, environment="preview", runner=runner, home=home)
    with pytest.raises(PublishError, match="nothing to roll back to"):
        publish_local.rollback("myapp", runner=runner, home=home)


def test_prune_keeps_ten_and_never_the_current_one(tmp_path: Path) -> None:
    site = _make_site(tmp_path)
    home = tmp_path / "home"
    runner = FakeRunner()
    ids: list[str] = []
    for i in range(15):
        (site / "index.html").write_text(f"<html>v{i}</html>", encoding="utf-8")
        record = publish_local.publish("myapp", site, environment="preview", runner=runner, home=home)
        ids.append(record["id"])

    cur = publish_local.current("myapp", home=home)
    removed = publish_local.prune("myapp", keep=10, home=home)
    # Should have removed 5 (15 - 10 = 5), but never the current one.
    assert len(removed) == 5
    assert cur not in removed
    # The current one should still exist.
    assert publish_local.current("myapp", home=home) == cur


def test_stage_refuses_path_traversal_release_id(tmp_path: Path) -> None:
    site = _make_site(tmp_path)
    home = tmp_path / "home"
    from faraday_ops.releases import ReleaseError
    with pytest.raises(ReleaseError, match="invalid release id"):
        publish_local.stage("myapp", site, "../../escape", home=home)


def test_first_publish_unit_failure_clears_current_link(tmp_path: Path) -> None:
    site = _make_site(tmp_path)
    home = tmp_path / "home"
    runner_fail = FakeRunner(returncode=1, stderr="boom")
    with pytest.raises(PublishError, match="unit myunit failed to restart"):
        publish_local.publish(
            "myapp", site, environment="preview", unit="myunit", runner=runner_fail, home=home
        )
    assert publish_local.current("myapp", home=home) is None
