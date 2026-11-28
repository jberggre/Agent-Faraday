"""Tests for _bounded_history summarisation of dropped turns."""

from __future__ import annotations

from faraday_ops.workbench.runtime import _bounded_history


def _make_messages(n: int) -> list[dict[str, str]]:
    """Return n alternating user/assistant messages starting with user."""
    msgs: list[dict[str, str]] = []
    for i in range(n):
        role = "user" if i % 2 == 0 else "assistant"
        content = f"{role} message {i}"
        msgs.append({"role": role, "content": content})
    return msgs


def _make_record(transcript: list[dict[str, str]]) -> dict:
    return {"transcript": transcript}


# (a) Long transcript: 60 alternating messages → summary + verbatim tail.
def test_long_transcript_has_summary_and_verbatim_tail():
    transcript = _make_messages(60)
    record = _make_record(transcript)
    history = _bounded_history(record, "current goal")

    # Roles must be only user/assistant
    for m in history:
        assert m["role"] in ("user", "assistant"), f"bad role {m['role']}"

    # First message should be the summary (a user message)
    assert history[0]["role"] == "user"
    assert "[Summary of earlier turns in this session, shortened]" in history[0]["content"]

    # The last original user request should appear somewhere in the output
    first_user_content = transcript[0]["content"]  # "user message 0"
    full_text = " ".join(m["content"] for m in history)
    assert first_user_content in full_text, f"first user msg not found; text={full_text[:500]}"

    # The most recent turns should be verbatim (last few messages intact)
    # Find the last assistant message content from original transcript
    last_assistant = transcript[-2]["content"] if len(transcript) >= 2 else ""
    assert last_assistant in full_text, f"last assistant msg not found; text={full_text[:500]}"


# (b) Short transcript: 4 messages → no summary, returned as-is.
def test_short_transcript_no_summary():
    transcript = _make_messages(4)
    record = _make_record(transcript)
    history = _bounded_history(record, "current goal")

    # No summary marker should appear
    for m in history:
        assert "[Summary of earlier turns in this session, shortened]" not in m["content"]

    # Should be exactly the original messages (minus current_prompt if it matches last)
    assert len(history) == 4


# (c) Summary is deterministic, ≤1500 chars, says it's a summary.
def test_summary_deterministic_and_bounded():
    transcript = _make_messages(60)
    record = _make_record(transcript)

    h1 = _bounded_history(record, "current goal")
    h2 = _bounded_history(record, "current goal")

    assert h1 == h2, "summary is not deterministic"

    summary_text = h1[0]["content"]
    assert len(summary_text) <= 1500, f"summary too long: {len(summary_text)} chars"
    assert "summary" in summary_text.lower() or "earlier turns" in summary_text.lower()


# (d) Bigger window → bigger verbatim budget; tiny window → 12_000 floor.
def test_window_affects_verbatim_budget():
    # Build a transcript where each message is ~3500 chars so the per-message cap
    # doesn't swallow everything and the total budget actually matters.
    long_content = "x" * 3500
    transcript: list[dict[str, str]] = []
    for i in range(60):
        role = "user" if i % 2 == 0 else "assistant"
        transcript.append({"role": role, "content": long_content})

    record = _make_record(transcript)

    # Default (no window): uses 12_000 char budget.
    h_default = _bounded_history(record, "current goal")
    default_total_chars = sum(len(m["content"]) for m in h_default)

    # With a large window (e.g., 80_000 tokens → 320_000 chars budget):
    h_large = _bounded_history(record, "current goal", window_tokens=80_000)
    large_total_chars = sum(len(m["content"]) for m in h_large)

    assert large_total_chars > default_total_chars, (
        f"large window should give more verbatim chars: {large_total_chars} vs {default_total_chars}"
    )


def test_tiny_window_falls_back_to_floor():
    # With a tiny window the budget should still be at least 12_000.
    transcript = _make_messages(60)
    record = _make_record(transcript)

    _h_tiny = _bounded_history(record, "current goal", window_tokens=100)

    # The budget floor is 12_000 chars. With 60 messages of ~20 chars each,
    # the total content is small (~1200 chars), so all should fit.
    # But we verify that the budget didn't go below 12_000 by checking
    # that a transcript with many long messages still gets at least 12_000 budget.
    long_content = "y" * 3500
    transcript_long: list[dict[str, str]] = []
    for i in range(40):
        role = "user" if i % 2 == 0 else "assistant"
        transcript_long.append({"role": role, "content": long_content})

    record_long = _make_record(transcript_long)
    h_tiny_long = _bounded_history(record_long, "current goal", window_tokens=100)
    total_chars_long = sum(len(m["content"]) for m in h_tiny_long)

    # With 12_000 floor budget and 3500-char messages:
    # First message gets min(3500, 12000)=3500, second gets min(3500, 8500)=3500,
    # third gets min(3500, 5000)=3500, fourth gets min(3500, 1500)=1500 → total=12000.
    assert total_chars_long >= 12_000, (
        f"tiny window fell below floor: {total_chars_long} chars < 12_000"
    )


# (e) Ordinary content survives verbatim in the budgeted portion.
def test_ordinary_content_survives():
    # Build a transcript where one specific user message falls within the verbatim budget.
    long_content = "a" * 3500
    transcript: list[dict[str, str]] = []
    for i in range(60):
        role = "user" if i % 2 == 0 else "assistant"
        content = long_content if i != 50 else "python 3.12 in src/app/main.py"  # index 50 is inside the kept tail (the last 20)
        transcript.append({"role": role, "content": content})

    record = _make_record(transcript)
    h = _bounded_history(record, "current goal", window_tokens=80_000)

    full_text = " ".join(m["content"] for m in h)
    assert "python 3.12 in src/app/main.py" in full_text, (
        f"ordinary content was lost; text={full_text[:500]}"
    )


# (f) Roles stay only user or assistant.
def test_roles_are_only_user_or_assistant():
    transcript = _make_messages(60)
    record = _make_record(transcript)
    h = _bounded_history(record, "current goal", window_tokens=80_000)

    for m in h:
        assert m["role"] in ("user", "assistant"), f"invalid role: {m['role']}"


# (g) Summary names the first user request of the session.
def test_summary_names_first_user_request():
    transcript = _make_messages(60)
    record = _make_record(transcript)
    h = _bounded_history(record, "current goal")

    summary_text = h[0]["content"]
    first_user_content = transcript[0]["content"]  # "user message 0"
    assert first_user_content in summary_text, (
        f"summary should name first user request; text={summary_text[:300]}"
    )


# -- defects found in review of the first version --------------------------------

def test_the_summary_covers_only_the_dropped_turns():
    transcript = _make_messages(60)  # the last 20 (indices 40-59) are kept verbatim
    history = _bounded_history(_make_record(transcript), "current goal")
    summary = history[0]["content"]
    verbatim = " ".join(m["content"] for m in history[1:])
    assert "user message 40" in verbatim and "user message 40" not in summary
    assert "user message 0" in summary
    assert "It ended with: assistant message 39" in summary  # the last DROPPED assistant reply


def test_many_dropped_turns_keep_the_goal_and_the_ending_within_the_cap():
    transcript = []
    for i in range(0, 400, 2):
        transcript.append({"role": "user", "content": f"request {i // 2}: " + "x" * 190})
        transcript.append({"role": "assistant", "content": f"reply {i // 2}: " + "y" * 190})
    summary = _bounded_history(_make_record(transcript), "now")[0]["content"]
    assert len(summary) <= 1500
    assert "request 0:" in summary  # the original goal
    assert "It ended with: reply 189:" in summary  # transcript[-20:] keeps replies 190-199; 189 is the last dropped
    assert "not listed" in summary  # and it says that requests were left out


def test_the_verbatim_budget_is_capped_however_big_the_window(monkeypatch):
    from faraday_ops.workbench import runtime

    monkeypatch.setattr(runtime, "HISTORY_MAX_MESSAGES", 200)
    transcript = [{"role": "user" if i % 2 == 0 else "assistant", "content": "z" * 3900} for i in range(200)]
    history = _bounded_history(_make_record(transcript), "now", window_tokens=10_000_000)
    verbatim = sum(len(m["content"]) for m in history if not m["content"].startswith("[Summary"))
    assert 12_000 < verbatim <= 80_000


def test_a_transcript_that_fits_gets_no_summary_even_with_a_window():
    history = _bounded_history(_make_record(_make_messages(6)), "now", window_tokens=32_000)
    assert not any("[Summary" in m["content"] for m in history) and len(history) == 6
