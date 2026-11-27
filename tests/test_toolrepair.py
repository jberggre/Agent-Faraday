"""Local models often write a tool call as text; the runtime recovers it."""

from __future__ import annotations

from faraday_ops.workbench import toolrepair

TOOLS = {"fs_read", "fs_write", "shell_run"}


def test_a_hermes_style_tool_call_tag_is_recovered():
    text = 'Let me look.\n<tool_call>\n{"name": "fs_read", "arguments": {"path": "a.py"}}\n</tool_call>'
    prose, calls = toolrepair.recover(text, TOOLS)
    assert calls == [{"name": "fs_read", "arguments": {"path": "a.py"}}]
    assert prose == "Let me look."


def test_a_fenced_json_call_is_recovered():
    text = 'I will read it:\n```json\n{"name": "fs_read", "arguments": {"path": "b.py"}}\n```'
    _, calls = toolrepair.recover(text, TOOLS)
    assert calls == [{"name": "fs_read", "arguments": {"path": "b.py"}}]


def test_common_json_slips_are_repaired():
    text = "<tool_call>{'name': 'fs_read', 'arguments': {'path': 'c.py',},}</tool_call>"
    _, calls = toolrepair.recover(text, TOOLS)
    assert calls == [{"name": "fs_read", "arguments": {"path": "c.py"}}]


def test_alternative_key_names_are_understood():
    text = '```json\n{"tool": "shell_run", "parameters": {"argv": ["ls"]}}\n```'
    _, calls = toolrepair.recover(text, TOOLS)
    assert calls == [{"name": "shell_run", "arguments": {"argv": ["ls"]}}]


def test_an_unknown_tool_is_not_invented():
    text = '<tool_call>{"name": "rm_rf", "arguments": {}}</tool_call>'
    prose, calls = toolrepair.recover(text, TOOLS)
    assert calls == []
    assert prose == text


def test_prose_with_json_examples_is_left_alone():
    text = 'The config looks like {"name": "fs_read"} but that is just an example.'
    prose, calls = toolrepair.recover(text, TOOLS)
    assert calls == []
    assert prose == text


def test_several_calls_are_kept_in_order():
    text = (
        '<tool_call>{"name": "fs_read", "arguments": {"path": "1"}}</tool_call>'
        '<tool_call>{"name": "fs_read", "arguments": {"path": "2"}}</tool_call>'
    )
    _, calls = toolrepair.recover(text, TOOLS)
    assert [c["arguments"]["path"] for c in calls] == ["1", "2"]
