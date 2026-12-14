"""Every test that reads the repository configuration reads the right file.

A checkout does not carry `config/config.yaml`: that file belongs to the machine and is
ignored by git. The suite therefore reads `config/config.example.yaml` when no local copy
exists. If someone leaves a direct read behind, the suite fails on a fresh clone only, which
is the machine where it is hardest to notice; this test fails on every machine instead.
"""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
TESTS = REPO_ROOT / "tests"
PATTERN = re.compile(r'config"? \/ ?"config\.yaml"')
ALLOWED = {
    # Their own fixtures: this file and the packaged bundle check write their own copy.
    "conftest.py",
    "test_backup.py",
    "test_health.py",
    # Writes its own copy in tmp_path, then edits that copy.
    "test_team_apply.py",
    "test_packaging_installable.py",
    # Its own pattern, and it checks the guard in this file rather than reading the machine's file.
    "test_repo_config_source.py",
}


def test_no_test_reads_the_machine_config_directly():
    offenders = []
    for path in sorted(TESTS.rglob("*.py")):
        if path.name in ALLOWED:
            continue
        if PATTERN.search(path.read_text(encoding="utf-8")):
            offenders.append(path.name)
    assert not offenders, (
        "these tests read config/config.yaml, which a fresh clone does not have; "
        "read repo_config_file() from tests.conftest instead: " + ", ".join(offenders)
    )


def test_the_shipped_example_is_the_fallback():
    from tests.conftest import repo_config_file

    target = repo_config_file()
    assert target.is_file(), target
    assert target.name in {"config.yaml", "config.example.yaml"}
    if not (REPO_ROOT / "config" / "config.yaml").is_file():
        assert target.name == "config.example.yaml"
