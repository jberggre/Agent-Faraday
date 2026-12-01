from __future__ import annotations

from faraday_ops import custom_commands, repl


def test_loads_only_valid_owner_command_files_and_expands_arguments(tmp_path):
    commands = tmp_path / "commands"
    commands.mkdir()
    (commands / "fix-tests.md").write_text(
        "---\ndescription: Repair tests\n---\nRun tests: $ARGUMENTS\nAgain: $ARGUMENTS\n",
        encoding="utf-8",
    )
    (commands / "bad_name.md").write_text("ignored", encoding="utf-8")
    (commands / "empty.md").write_text("---\ndescription: Empty\n---\n \n", encoding="utf-8")

    loaded = custom_commands.load(tmp_path)

    assert set(loaded) == {"fix-tests"}
    command = loaded["fix-tests"]
    assert command.description == "Repair tests"
    assert custom_commands.expand(command, 'unit  "$ARGUMENTS"') == (
        'Run tests: unit  "$ARGUMENTS"\nAgain: unit  "$ARGUMENTS"'
    )


def test_load_ignores_unsafe_or_unreadable_files_and_project_commands(tmp_path):
    owner = tmp_path / "owner"
    commands = owner / "commands"
    commands.mkdir(parents=True)
    (commands / "too-large.md").write_bytes(b"x" * 16001)
    (commands / "not-utf8.md").write_bytes(b"\xff")
    (commands / "directory.md").mkdir()
    (commands / "outside-link.md").symlink_to(tmp_path / "outside.md")
    (tmp_path / "outside.md").write_text("outside prompt", encoding="utf-8")

    project = tmp_path / "project"
    (project / "commands").mkdir(parents=True)
    (project / "commands" / "project-only.md").write_text(
        "must not load", encoding="utf-8"
    )

    assert custom_commands.load(owner) == {}


def test_expand_appends_arguments_when_placeholder_is_absent(tmp_path):
    commands = tmp_path / "commands"
    commands.mkdir()
    (commands / "review.md").write_text("Review the patch.", encoding="utf-8")

    command = custom_commands.load(tmp_path)["review"]
    assert custom_commands.expand(command, "keep  spacing") == (
        "Review the patch.\n\nkeep  spacing"
    )
    assert custom_commands.expand(command, "") == "Review the patch."


def test_unknown_slash_command_uses_owner_prompt_as_plain_text(
    tmp_path, monkeypatch
):
    commands = tmp_path / "commands"
    commands.mkdir()
    (commands / "fix-tests.md").write_text(
        "Run these tests: $ARGUMENTS", encoding="utf-8"
    )
    monkeypatch.setattr(custom_commands.paths, "home", lambda: tmp_path)
    seen = {}

    def fake_turn(state, prompt, *, on_delta=None, **_kwargs):
        seen["prompt"] = prompt
        if on_delta:
            on_delta("chunk")
        return {
            "ok": True,
            "provider": "test-provider",
            "result": {"ok": True, "stdout": "answer"},
            "hooks": ["turn-hook"],
        }

    monkeypatch.setattr(repl, "turn", fake_turn)
    state = repl.ReplState(cfg={})
    deltas = []
    result = repl._handle(
        state,
        '/fix-tests unit  "$ARGUMENTS"',
        on_delta=deltas.append,
    )

    assert seen["prompt"] == 'Run these tests: unit  "$ARGUMENTS"'
    assert deltas == ["chunk"]
    assert result["ok"] is True
    assert "answer" in result["output"]
    assert state.last_hooks == ["turn-hook"]


def test_expanded_slash_stays_text_and_builtins_win(tmp_path, monkeypatch):
    commands = tmp_path / "commands"
    commands.mkdir()
    (commands / "fix-tests.md").write_text("/status", encoding="utf-8")
    (commands / "status.md").write_text("shadow", encoding="utf-8")
    monkeypatch.setattr(custom_commands.paths, "home", lambda: tmp_path)
    prompts = []
    monkeypatch.setattr(
        repl,
        "turn",
        lambda state, prompt, **_kwargs: prompts.append(prompt)
        or {
            "ok": True,
            "provider": "test-provider",
            "result": {"ok": True, "stdout": "plain answer"},
        },
    )
    state = repl.ReplState(cfg={})

    repl._handle(state, "/fix-tests")
    builtin = repl._handle(state, "/status")

    assert prompts == ["/status"]
    assert builtin["output"] != "plain answer"


def test_help_lists_owner_commands_only_when_present(tmp_path, monkeypatch):
    monkeypatch.setattr(custom_commands.paths, "home", lambda: tmp_path)
    state = repl.ReplState(cfg={})
    no_commands = repl._handle(state, "/help")["output"]
    assert "your commands" not in no_commands.lower()

    commands = tmp_path / "commands"
    commands.mkdir()
    (commands / "fix-tests.md").write_text(
        "---\ndescription: Repair tests\n---\nRun tests.", encoding="utf-8"
    )
    help_text = repl._handle(state, "/help")["output"]
    assert "your commands" in help_text.lower()
    assert "/fix-tests" in help_text
    assert "Repair tests" in help_text
