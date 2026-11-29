"""The one-command sandbox fix: the script and the profile are what they say, and grant only user namespaces."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "fix_sandbox.sh"
PROFILE = ROOT / "deploy" / "apparmor" / "faraday-bwrap"


def test_the_script_is_valid_bash():
    assert subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True).returncode == 0


def test_the_script_explains_asks_tests_and_can_undo():
    text = SCRIPT.read_text()
    for needle in ("--undo", "Press Enter", "apparmor_parser -r", "systemd-run --user", "restart faraday-control", "faraday ok"):
        assert needle in text, needle


def test_the_profile_grants_only_user_namespaces_to_bwrap():
    text = PROFILE.read_text()
    body = re.sub(r"#.*", "", text)
    assert "/usr/bin/bwrap" in body and re.search(r"^\s*userns,\s*$", body, re.M)
    for forbidden in ("capability", "network", "file,", "ptrace", "mount", "signal"):
        assert forbidden not in body, forbidden


def test_the_loop_does_not_run_gpu_probes_after_a_failed_session():
    script = ROOT / "tools" / "campaign_cycle.sh"
    if not script.exists():
        pytest.skip("the campaign loop is private and is not in the public build")
    text = script.read_text()
    assert "healthy()" in text and "skipping the live checks" in text
    assert text.index("session failed") < text.index("then run_live; fi")
