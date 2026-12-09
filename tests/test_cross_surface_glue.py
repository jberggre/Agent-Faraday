"""End-to-end cross-surface glue test: memory + connectors reach every surface."""
from __future__ import annotations

from pathlib import Path

from faraday_ops import connect_export, context_glue, knowledge as knowledge_mod, learn_store, memory_export


def test_one_fact_and_one_connector_reach_every_surface(tmp_path: Path, monkeypatch) -> None:
    faraday_home = tmp_path / "fhome"
    user_home = tmp_path / "home"
    repo_root = tmp_path / "repo"
    faraday_home.mkdir(parents=True)
    (user_home / ".claude").mkdir(parents=True)
    repo_root.mkdir(parents=True)

    monkeypatch.setenv("FARADAY_HOME", str(faraday_home))
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(memory_export.config_mod, "REPO_ROOT", repo_root)
    monkeypatch.setattr(connect_export.config_mod, "REPO_ROOT", repo_root)

    # 1. Save one owner fact (as Telegram / learn does) into USER.md via learn_store.
    fact = "Owner prefers dark mode and concise summaries."
    kb = knowledge_mod.Knowledge(tmp_path / "knowledge.db")
    saved = learn_store.save(
        [learn_store.Fact(text=fact, category="preference", sources=("telegram:owner",))],
        kb=kb,
        home=faraday_home,
    )
    assert saved["in_user_md"] >= 1

    # 2. Export owner memory block to AGENTS.md and ~/.claude/CLAUDE.md.
    block = memory_export.render({}, home=faraday_home)
    assert fact in block
    targets = memory_export.targets({}, home=user_home)
    res_agents = memory_export.apply(targets["agents"], block)
    res_claude = memory_export.apply(targets["claude-home"], block)
    assert res_agents["state"] == "created"
    assert res_claude["state"] == "created"
    assert fact in targets["agents"].read_text(encoding="utf-8")
    assert fact in targets["claude-home"].read_text(encoding="utf-8")

    # 3. Project one share: true MCP server into Claude, Copilot, and OpenCode configs.
    registry_file = repo_root / "config" / "mcp_servers.yaml"
    registry_file.parent.mkdir(parents=True)
    registry_file.write_text(
        "servers:\n"
        "  github_glue:\n"
        "    command: [npx, -y, '@modelcontextprotocol/server-github']\n"
        "    env_names: [GITHUB_TOKEN]\n"
        "    share: true\n",
        encoding="utf-8",
    )
    servers = connect_export.shareable(registry_path=registry_file)
    assert len(servers) == 1 and servers[0].id == "github_glue"
    for tool_name, target in connect_export.TARGETS.items():
        target_path = target.path(user_home, repo_root)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        out = connect_export.apply(target, target_path, servers)
        assert out["state"] == "created", tool_name
        assert "faraday-github_glue" in target_path.read_text(encoding="utf-8")
        assert "${GITHUB_TOKEN}" in target_path.read_text(encoding="utf-8") or "{env:GITHUB_TOKEN}" in target_path.read_text(encoding="utf-8")

    # 4. Workbench prompt context contains the exact same owner fact.
    prompt_ctx = context_glue.build_owner_context({"data_dir": str(tmp_path / "data")}, query="")
    assert fact in prompt_ctx


def test_persona_config_and_gateway_seen_kb_ids_dedup(tmp_path: Path, monkeypatch) -> None:
    from faraday_ops import gateway

    data_dir = tmp_path / "data"
    faraday_home = tmp_path / "fhome"
    data_dir.mkdir(parents=True)
    faraday_home.mkdir(parents=True)
    monkeypatch.setenv("FARADAY_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FARADAY_HOME", str(faraday_home))

    with knowledge_mod.Knowledge(data_dir / "knowledge.db") as kb:
        kb.add_document(
            "doc-nebula-1",
            "llama-swap setup",
            "llama-swap serves qwen4 on port 8080 cleanly.",
            persona_scope="nebula",
            source="note",
        )

    cfg = {
        "data_dir": str(data_dir),
        "memory": {"persona": "nebula"},
        "daemon": {"telegram": {"owner_ids": [7]}},
        "offload": {"secrets_file": str(tmp_path / "no-secrets.env")},
        "gateway": {"facts": False},
    }

    ctx = context_glue.build_owner_context(cfg, query="How does llama-swap work?")
    assert "llama-swap setup" in ctx

    prompts: list[str] = []

    def fake_ask(_cfg: dict, prompt: str) -> dict:
        prompts.append(prompt)
        return {"ok": True, "text": "ok", "model": "fake", "reason": "", "agent": "dispatcher"}

    sent: list[tuple[int, str]] = []

    def fake_send(chat_id: int, text: str) -> None:
        sent.append((chat_id, text))

    fake_send.delivers = True  # type: ignore[attr-defined]

    upd1 = {
        "update_id": 1,
        "message": {"message_id": 1, "from": {"id": 7, "is_bot": False}, "chat": {"id": 7, "type": "private"}, "text": "Tell me about llama-swap"},
    }
    upd2 = {
        "update_id": 2,
        "message": {"message_id": 2, "from": {"id": 7, "is_bot": False}, "chat": {"id": 7, "type": "private"}, "text": "Remind me about llama-swap again"},
    }

    gateway.handle_update(cfg, upd1, send=fake_send, ask=fake_ask)
    gateway.handle_update(cfg, upd2, send=fake_send, ask=fake_ask)

    assert len(prompts) == 2
    assert "Relevant knowledge:" in prompts[0]
    assert "llama-swap setup" in prompts[0]
    assert "Relevant knowledge:" not in prompts[1]
    assert gateway.load_session(cfg, 7)["seen_kb_ids"] == ["doc-nebula-1"]

    # Non-owner sender fails closed to sparky even when memory.persona is nebula.
    assert context_glue.default_persona({}) == "sparky"
    upd_non_owner = {
        "update_id": 3,
        "message": {"message_id": 3, "from": {"id": 99, "is_bot": False}, "chat": {"id": 99, "type": "private"}, "text": "Tell me about llama-swap"},
    }
    gateway.handle_update(cfg, upd_non_owner, send=fake_send, ask=fake_ask)
    assert len(prompts) == 3
    assert "llama-swap setup" not in prompts[2]
