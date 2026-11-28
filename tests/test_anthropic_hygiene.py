from faraday_ops.workbench.anthropic_model import coalesce_adjacent, to_anthropic


def test_adjacent_users_merge_and_empty_text_is_dropped():
    system, messages = to_anthropic([
        {"role": "user", "content": "first"},
        {"role": "user", "content": "second"},
    ])
    assert system == []
    assert messages == [{"role": "user", "content": [{"type": "text", "text": "first\n\nsecond"}]}]


def test_assistant_only_empty_content_is_dropped_but_tool_pairs_remain():
    system, messages = to_anthropic([
        {"role": "assistant", "content": ""},
        {"role": "assistant", "content": "answer", "tool_calls": [
            {"id": "call/1", "function": {"name": "fs_read", "arguments": "{}"}}
        ]},
        {"role": "tool", "tool_call_id": "call/1", "content": "ok"},
    ])
    assert system == []
    assert messages[0]["role"] == "assistant"
    tool_use = next(block for block in messages[0]["content"] if block["type"] == "tool_use")
    assert tool_use["id"] == "call_1"
    assert messages[1]["content"][0]["tool_use_id"] == "call_1"


def test_coalesce_keeps_tool_result_blocks_valid():
    messages = [
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "a", "content": "A"}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "b", "content": "B"}]},
    ]
    coalesced = coalesce_adjacent(messages)
    assert len(coalesced) == 1
    assert [block["tool_use_id"] for block in coalesced[0]["content"]] == ["a", "b"]


# -- review round (Antigravity, 2026-11-28) ----------------------------------------
def test_merged_user_turns_keep_tool_results_before_text():
    from faraday_ops.workbench.anthropic_model import to_anthropic

    _, messages = to_anthropic([
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "function": {"name": "fs_read", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "ok"},
        {"role": "user", "content": "carry on"},
    ])
    user = messages[-1]
    assert user["role"] == "user"
    assert user["content"][0]["type"] == "tool_result"
    assert user["content"][-1]["type"] == "text"


def test_user_text_then_tool_result_is_reordered_not_left_text_first():
    from faraday_ops.workbench.anthropic_model import coalesce_adjacent

    merged = coalesce_adjacent([
        {"role": "user", "content": [{"type": "text", "text": "hi"}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "c1", "content": "ok"}]},
    ])
    assert [b["type"] for b in merged[0]["content"]] == ["tool_result", "text"]


def test_coalescing_does_not_mutate_the_callers_blocks():
    from faraday_ops.workbench.anthropic_model import coalesce_adjacent

    first = {"role": "user", "content": [{"type": "text", "text": "one"}]}
    second = {"role": "user", "content": [{"type": "text", "text": "two"}]}
    coalesce_adjacent([first, second])
    assert first["content"][0]["text"] == "one"


def test_two_ids_that_sanitize_alike_stay_distinct_and_paired():
    from faraday_ops.workbench.anthropic_model import to_anthropic

    _, messages = to_anthropic([
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c.1", "function": {"name": "a", "arguments": "{}"}},
            {"id": "c/1", "function": {"name": "b", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "c.1", "content": "A"},
        {"role": "tool", "tool_call_id": "c/1", "content": "B"},
    ])
    uses = [b["id"] for b in messages[0]["content"] if b["type"] == "tool_use"]
    results = [b["tool_use_id"] for b in messages[1]["content"] if b["type"] == "tool_result"]
    assert len(set(uses)) == 2
    assert uses == results
