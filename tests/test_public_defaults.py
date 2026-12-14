"""The public build ships with autonomy off: a stranger's first run must start nothing."""
import yaml

from tests.conftest import repo_config_file

CONFIG = yaml.safe_load(repo_config_file().read_text())


def test_the_eye_is_off_by_default() -> None:
    assert CONFIG["eye"]["enabled"] is False


def test_autonomous_sprints_and_planning_are_off_by_default() -> None:
    assert CONFIG["daemon"]["sprints_enabled"] is False
    assert CONFIG["daemon"]["planning_enabled"] is False
