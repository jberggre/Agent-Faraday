"""Tests for faraday_ops.learn_interview: consent enforcement and provider lockdown."""

from pathlib import Path

import pytest

from faraday_ops import learn_interview


# ---------------------------------------------------------------------------
# Fake runner that records calls and returns a canned report
# ---------------------------------------------------------------------------

class _FakeRunner:
    """Minimal fake for offload.run that records its arguments."""

    def __init__(self, return_value: dict | None = None):
        self.calls: list[tuple] = []
        self.kwargs: list[dict] = []
        self._return = return_value or {"ok": True, "stdout": "rules | use small commits"}

    def __call__(self, cfg, name, prompt, *, cwd=None, timeout_s=None):
        self.calls.append((cfg, name, prompt))
        self.kwargs.append({"cwd": cwd, "timeout_s": timeout_s})
        return self._return


# ---------------------------------------------------------------------------
# Minimal config fixture: two providers (one locked-down, one not)
# ---------------------------------------------------------------------------

def _make_cfg(read_only_provider: bool = False) -> dict:
    """Return a minimal offload config with two providers."""
    return {
        "offload": {
            "enabled": True,
            "providers": [
                {
                    "name": "gemini",
                    "mode": "batch",
                    "command": ["gemini", "--prompt", "{prompt}"],
                    "read_only": read_only_provider,
                },
                {
                    "name": "copilot",
                    "mode": "batch",
                    "command": ["copilot-cli", "--prompt", "{prompt}"],
                },
            ],
        }
    }


# ---------------------------------------------------------------------------
# Test 1: no_send_without_approval
# ---------------------------------------------------------------------------

def test_no_send_without_approval():
    """ConsentError is raised when approved=False; runner is never called."""
    cfg = _make_cfg()
    fake = _FakeRunner()
    with pytest.raises(learn_interview.ConsentError):
        learn_interview.interview(cfg, "gemini", approved=False, runner=fake)
    assert fake.calls == []


# ---------------------------------------------------------------------------
# Test 2: unlocked_provider_needs_the_extra_approval
# ---------------------------------------------------------------------------

def test_unlocked_provider_needs_the_extra_approval():
    """An unlocked provider needs extra_approved=True; plain approval is not enough."""
    cfg = _make_cfg()  # gemini is NOT read_only, so it's unlocked
    fake = _FakeRunner()
    # approved only → ConsentError
    with pytest.raises(learn_interview.ConsentError):
        learn_interview.interview(cfg, "gemini", approved=True, extra_approved=False, runner=fake)
    assert fake.calls == []

    # both approvals → runs
    learn_interview.interview(
        cfg, "gemini", approved=True, extra_approved=True, runner=fake
    )
    assert fake.calls  # was called at least once


# ---------------------------------------------------------------------------
# Test 3: locked_provider_runs_with_plain_approval
# ---------------------------------------------------------------------------

def test_locked_provider_runs_with_plain_approval():
    """A read_only provider runs with just approved=True."""
    cfg = _make_cfg(read_only_provider=True)  # gemini is read_only → locked down
    fake = _FakeRunner()
    learn_interview.interview(
        cfg, "gemini", approved=True, runner=fake
    )
    assert fake.calls  # was called


# ---------------------------------------------------------------------------
# Test 4: runs_in_an_empty_temp_directory_that_is_removed
# ---------------------------------------------------------------------------

def test_runs_in_an_empty_temp_directory_that_is_removed():
    """cwd is a fresh temp dir (exists and empty during call), gone after."""
    cfg = _make_cfg(read_only_provider=True)
    cwd_snapshot: list[str | None] = [None]
    exists_during_call: list[bool] = [False]

    def recording_runner(cfg, name, prompt, *, cwd=None, timeout_s=None):
        cwd_snapshot[0] = cwd
        if cwd:
            p = Path(cwd)
            exists_during_call[0] = p.exists() and len(list(p.iterdir())) == 0
        return {"ok": True, "stdout": "rules | test fact"}

    learn_interview.interview(cfg, "gemini", approved=True, runner=recording_runner)
    assert cwd_snapshot[0] is not None
    cwd_path = Path(cwd_snapshot[0])
    # During the call it existed and was empty
    assert exists_during_call[0]
    # After the call it is gone
    assert not cwd_path.exists()


# ---------------------------------------------------------------------------
# Test 5: sends_exactly_the_fixed_question
# ---------------------------------------------------------------------------

def test_sends_exactly_the_fixed_question():
    """The prompt sent to the runner equals learn_interview.QUESTION."""
    cfg = _make_cfg(read_only_provider=True)
    fake = _FakeRunner()
    learn_interview.interview(cfg, "gemini", approved=True, runner=fake)
    assert fake.calls[0][2] == learn_interview.QUESTION


# ---------------------------------------------------------------------------
# Test 6: candidates_report_lockdown_from_config
# ---------------------------------------------------------------------------

def test_candidates_report_lockdown_from_config():
    """candidates() reports gemini as locked_down when read_only=True."""
    cfg_locked = _make_cfg(read_only_provider=True)
    cands = learn_interview.candidates(cfg_locked)
    names = {c.name for c in cands}
    assert "gemini" in names
    assert "copilot" in names
    gemini_c = next(c for c in cands if c.name == "gemini")
    assert gemini_c.locked_down is True

    cfg_unlocked = _make_cfg(read_only_provider=False)
    cands2 = learn_interview.candidates(cfg_unlocked)
    gemini_c2 = next(c for c in cands2 if c.name == "gemini")
    assert gemini_c2.locked_down is False


# ---------------------------------------------------------------------------
# Test 7: candidates reports reason correctly
# ---------------------------------------------------------------------------

def test_candidates_reason_for_locked_provider():
    """A locked-down provider has a non-empty reason."""
    cfg = _make_cfg(read_only_provider=True)
    cands = learn_interview.candidates(cfg)
    gemini_c = next(c for c in cands if c.name == "gemini")
    assert gemini_c.locked_down is True
    assert gemini_c.reason  # non-empty


def test_candidates_reason_for_unlocked_provider():
    """An unlocked provider has a reason explaining why."""
    cfg = _make_cfg(read_only_provider=False)
    cands = learn_interview.candidates(cfg)
    copilot_c = next(c for c in cands if c.name == "copilot")
    assert copilot_c.locked_down is False
    assert copilot_c.reason  # non-empty


# ---------------------------------------------------------------------------
# Test: real config fields flow through candidates()
# ---------------------------------------------------------------------------

def test_real_config_fields_flow_through_candidates():
    """Build a cfg dict shaped like config/config.yaml's offload section and check
    that read_only flows as locked_down for gemini-style providers, while plain
    ones are not locked down."""
    # Mirrors the real config.yaml structure (name, mode, command, read_only,
    # env_from, family, etc.)
    cfg = {
        "offload": {
            "enabled": True,
            "providers": [
                {
                    "name": "gemini",
                    "mode": "batch",
                    "handoff": "paste",
                    "command": ["gemini", "-p", "{prompt}", "--skip-trust",
                                "--approval-mode", "plan", "-m", "gemini-3-flash-preview"],
                    "env_from": {"GEMINI_API_KEY": "GEMINI_API_KEY"},
                    "family": "google",
                    "read_only": True,
                    "timeout_s": 120,
                    "produces_code": True,
                },
                {
                    "name": "copilot",
                    "mode": "batch",
                    "handoff": "paste",
                    "command": ["copilot-cli", "-p", "{prompt}"],
                    "timeout_s": 300,
                    "produces_code": True,
                },
            ],
        }
    }
    cands = learn_interview.candidates(cfg)
    names = {c.name for c in cands}
    assert "gemini" in names
    assert "copilot" in names
    gemini_c = next(c for c in cands if c.name == "gemini")
    assert gemini_c.locked_down is True
    assert gemini_c.reason == "read-only mode configured"
    copilot_c = next(c for c in cands if c.name == "copilot")
    assert copilot_c.locked_down is False
    assert copilot_c.reason == "no read-only mode configured"


# ---------------------------------------------------------------------------
# Test 8: interview returns stdout on success
# ---------------------------------------------------------------------------

def test_interview_returns_stdout_on_success():
    """When the runner reports ok=True, interview returns stdout."""
    cfg = _make_cfg(read_only_provider=True)
    fake = _FakeRunner(return_value={"ok": True, "stdout": "rules | hello world"})
    result = learn_interview.interview(cfg, "gemini", approved=True, runner=fake)
    assert result == "rules | hello world"


# ---------------------------------------------------------------------------
# Test 9: interview raises ConsentError on runner failure
# ---------------------------------------------------------------------------

def test_interview_raises_on_runner_failure():
    """When the runner reports ok=False, a plain error is raised with reason."""
    cfg = _make_cfg(read_only_provider=True)
    fake = _FakeRunner(return_value={"ok": False, "stdout": "", "reason": "quota exceeded"})
    with pytest.raises(RuntimeError) as exc_info:
        learn_interview.interview(cfg, "gemini", approved=True, runner=fake)
    assert "quota exceeded" in str(exc_info.value)


# -- defects found in review of the first version ---------------------------

def _cfg_with_interview_command() -> dict:
    return {
        "offload": {
            "enabled": True,
            "providers": [
                {
                    "name": "copilot",
                    "mode": "batch",
                    "command": ["copilot", "-p", "{prompt}", "--allow-all-tools"],
                    "interview_command": ["copilot", "-p", "{prompt}", "--deny-tool", "shell"],
                }
            ],
        }
    }


def test_candidates_treat_an_interview_command_as_locked_down():
    [candidate] = learn_interview.candidates(_cfg_with_interview_command())
    assert candidate.locked_down is True


def test_the_interview_command_replaces_the_command_as_a_list():
    seen = {}

    def runner(cfg, name, prompt, *, cwd=None, timeout_s=None):
        seen["command"] = learn_interview.offload.providers(cfg)[name].command
        return {"ok": True, "stdout": "rules | x"}

    learn_interview.interview(_cfg_with_interview_command(), "copilot", approved=True, runner=runner)
    assert list(seen["command"]) == ["copilot", "-p", "{prompt}", "--deny-tool", "shell"]


def test_the_temp_directory_is_removed_even_when_the_runner_raises():
    seen = {}

    def runner(cfg, name, prompt, *, cwd=None, timeout_s=None):
        seen["cwd"] = cwd
        raise OSError("boom")

    with pytest.raises(OSError):
        learn_interview.interview(_make_cfg(read_only_provider=True), "gemini", approved=True, runner=runner)
    assert not Path(seen["cwd"]).exists()


def test_consent_error_survives_being_reraised_inside_a_context_manager():
    import contextlib

    @contextlib.contextmanager
    def guard():
        yield

    with pytest.raises(learn_interview.ConsentError), guard():
        learn_interview.interview(_make_cfg(), "gemini", approved=False)


# ---------------------------------------------------------------------------
# The interview's scratch folder must be allowed by the offload root check. A live run was
# refused ("cwd ... is outside the allowed offload roots") because only the repo root is allowed
# and the scratch folder lives in the system temp directory (found by review, 2026-11-28).
# ---------------------------------------------------------------------------

def test_the_scratch_folder_is_allowed_by_the_config_the_runner_receives():
    from faraday_ops import offload

    seen = {}

    def runner(cfg, provider, prompt, *, cwd, timeout_s):
        seen["cwd"] = cwd
        seen["roots"] = list(offload._offload_cfg(cfg).get("cwd_roots") or [])
        return {"ok": True, "stdout": "x"}

    cfg = _make_cfg(read_only_provider=True)
    learn_interview.interview(cfg, "gemini", approved=True, runner=runner)
    assert seen["cwd"] in seen["roots"]


def test_the_callers_config_is_not_widened():
    from faraday_ops import offload

    cfg = _make_cfg(read_only_provider=True)
    before = list(offload._offload_cfg(cfg).get("cwd_roots") or [])
    learn_interview.interview(cfg, "gemini", approved=True, runner=_FakeRunner(return_value={"ok": True, "stdout": "x"}))
    assert list(offload._offload_cfg(cfg).get("cwd_roots") or []) == before
