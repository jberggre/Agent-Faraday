from __future__ import annotations

import http.client
import json
import socket
import threading
from pathlib import Path

from faraday_ops import agents as agents_mod
from faraday_ops import config as config_mod
from faraday_ops import paths, session
from faraday_ops.control import server as control_server
from faraday_ops.workbench import WorkbenchStore
from faraday_ops.workbench.conversations import ConversationIndex
from faraday_ops.workbench.customization import CustomizationService
from faraday_ops.workbench.mcp import McpError
from faraday_ops.workbench.plugins import PluginRegistry
from faraday_ops.workbench.service import WorkbenchService
from faraday_ops.workbench.settings import SettingsService
from faraday_ops.workbench.workspaces import WorkspaceService


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: Path, timeout: float = 5.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self.unix_path = str(path)

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix_path)


def start(tmp_path: Path, service=None):
    store = WorkbenchStore(paths.workbench_db())
    store.migrate()
    sessions = paths.sessions_dir()
    session.save_session(
        {
            "id": "fs-aaaaaaaaaaaa",
            "cwd": "/work/a",
            "transcript": [{"role": "user", "content": "hello workbench"}],
        },
        directory=sessions,
    )
    index = ConversationIndex(store, sessions)
    index.rebuild()
    if service is None:
        service = WorkbenchService({}, store=store, conversations=index)
    socket_path = tmp_path / "control.sock"
    token_path = tmp_path / "control.token"
    server = control_server.make_server(
        {},
        socket_path=socket_path,
        token_path=token_path,
        snapshot_fn=lambda _cfg: {"ok": True, "kind": "snapshot"},
        workbench=service,
    )
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    return server, socket_path, token_path.read_text(encoding="utf-8").strip(), thread


def request(
    path: Path, route: str, token: str, method: str = "GET", body: dict | None = None
):
    connection = UnixHTTPConnection(path)
    headers = {"Authorization": f"Bearer {token}"}
    encoded = json.dumps(body) if body is not None else None
    if encoded is not None:
        headers["Content-Type"] = "application/json"
    connection.request(method, route, body=encoded, headers=headers)
    response = connection.getresponse()
    raw = response.read().decode("utf-8")
    status = response.status
    connection.close()
    return status, json.loads(raw)


class FakeMcp:
    def list(self):
        return {
            "ok": True,
            "at": "now",
            "version": "test",
            "servers": [
                {
                    "id": "demo",
                    "command": ["python", "demo.py"],
                    "cwd": "/tmp/demo",
                    "env_names": ["DEMO_TOKEN"],
                    "agents": ["builder"],
                    "read_only": ["read"],
                    "enabled": True,
                    "status": "configured",
                    "tools_cached": 2,
                }
            ],
        }

    def health(self, server_id):
        return {
            "ok": True,
            "server": server_id,
            "healthy": True,
            "status": "ok",
            "detail": "",
            "latency_ms": 4,
        }

    def tools(self, server_id, refresh=False):
        return {
            "ok": True,
            "server": server_id,
            "cached": not refresh,
            "tools": [
                {
                    "name": "demo.read",
                    "remote": "read",
                    "read_only": True,
                    "description": "Read.",
                    "input_schema": {},
                },
                {
                    "name": "demo.mutate",
                    "remote": "mutate",
                    "read_only": False,
                    "description": "Write.",
                    "input_schema": {},
                },
            ],
        }

    def call(self, server_id, tool, arguments=None, *, agent="", owner=False):
        if tool != "demo.read":
            raise McpError(
                403, "mcp_permission_denied", "only read-only tools are callable here"
            )
        return {
            "ok": True,
            "server": server_id,
            "tool": tool,
            "success": True,
            "result": {
                "ok": True,
                "text": "read ok",
                "structured": None,
                "is_error": False,
            },
        }

    def reload(self):
        return self.list()


def test_task7_routes_reach_workspaces_agents_and_mcp(tmp_path: Path):
    root = tmp_path / "repo"
    root.mkdir()
    store = WorkbenchStore(tmp_path / "task7.db")
    store.migrate()
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    roster = agents_mod.load_roster()
    builder_task = roster.agents["builder"].tasks[0].id

    def fake_runner(_cfg, agent, task, _prompt, timeout_s=0):
        return {"ok": True, "text": f"{agent}/{task} answered"}

    service = WorkbenchService(
        {},
        store=store,
        conversations=ConversationIndex(store, sessions),
        workspaces=WorkspaceService({}, roots=[str(root)], repo_root=tmp_path),
        mcp=FakeMcp(),
        agent_runner=fake_runner,
    )
    server, socket_path, token, thread = start(tmp_path, service)
    try:
        status, payload = request(socket_path, "/v1/workbench/workspaces", token)
        assert status == 200 and payload["rows"][0]["path"] == str(root.resolve())
        workspace_id = payload["rows"][0]["id"]
        status, payload = request(
            socket_path, f"/v1/workbench/workspaces/{workspace_id}", token
        )
        assert status == 200 and payload["workspace"]["id"] == workspace_id

        status, payload = request(socket_path, "/v1/workbench/agents", token)
        assert status == 200 and any(
            agent["name"] == "builder" for agent in payload["agents"]
        )
        assert isinstance(payload["lint"], list)
        status, payload = request(
            socket_path,
            "/v1/workbench/agents/run",
            token,
            "POST",
            {"agent": "builder", "task": "not_a_task", "prompt": "x"},
        )
        assert status == 403 and payload["error"]["code"] == "agent_scope_refused"
        status, payload = request(
            socket_path,
            "/v1/workbench/agents/run",
            token,
            "POST",
            {"agent": "builder", "task": builder_task, "prompt": "x"},
        )
        assert (
            status == 200
            and payload["result"]["text"] == f"builder/{builder_task} answered"
        )

        status, payload = request(socket_path, "/v1/workbench/mcp", token)
        assert status == 200 and payload["servers"][0]["id"] == "demo"
        assert "DEMO_TOKEN" in payload["servers"][0]["env_names"]
        status, payload = request(socket_path, "/v1/workbench/mcp/demo/health", token)
        assert status == 200 and payload["healthy"] is True
        status, payload = request(socket_path, "/v1/workbench/mcp/demo/tools", token)
        assert status == 200 and [tool["name"] for tool in payload["tools"]] == [
            "demo.read",
            "demo.mutate",
        ]
        status, payload = request(
            socket_path,
            "/v1/workbench/mcp/demo/call",
            token,
            "POST",
            {"tool": "demo.read", "arguments": {}},
        )
        assert status == 200 and payload["success"] is True
        status, payload = request(
            socket_path,
            "/v1/workbench/mcp/demo/call",
            token,
            "POST",
            {"tool": "demo.mutate", "arguments": {}},
        )
        assert status == 403 and payload["error"]["code"] == "mcp_permission_denied"
        status, payload = request(
            socket_path, "/v1/workbench/mcp/reload", token, "POST", {}
        )
        assert status == 200 and payload["version"] == "test"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_task8_plugins_and_settings_routes_are_owner_gated(tmp_path: Path):
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        Path(config_mod.DEFAULT_CONFIG).read_text(encoding="utf-8"), encoding="utf-8"
    )
    store = WorkbenchStore(tmp_path / "task8.db")
    store.migrate()
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    service = WorkbenchService(
        {},
        store=store,
        conversations=ConversationIndex(store, sessions),
        plugins=PluginRegistry(
            store, plugins_dir=tmp_path / "plugins", trash_dir=tmp_path / "trash"
        ),
        settings=SettingsService(
            config_path, store=store, revisions_dir=tmp_path / "revisions"
        ),
    )
    server, socket_path, token, thread = start(tmp_path, service)
    source = tmp_path / "sample-plugin"
    source.mkdir()
    manifest = {
        "id": "sample-tools",
        "name": "Sample tools",
        "version": "1.0.0",
        "kind": "skill",
        "entrypoint": "SKILL.md",
        "permissions": ["skill:review"],
        "env_names": ["SAMPLE_TOKEN"],
    }
    (source / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    (source / "SKILL.md").write_text("# Sample\n", encoding="utf-8")
    try:
        status, payload = request(socket_path, "/v1/workbench/settings", token)
        original_ceiling = config_mod.get(config_mod.load(), "worker", "max_gpu_c")
        assert status == 200 and payload["values"]["worker.max_gpu_c"] == original_ceiling
        assert payload["confirm"] == "APPLY SETTINGS"
        status, payload = request(
            socket_path, "/v1/workbench/settings/revisions", token
        )
        assert status == 200 and payload["revisions"] == []
        status, payload = request(socket_path, "/v1/workbench/plugins", token)
        assert status == 200 and payload["plugins"] == []
        status, payload = request(
            socket_path,
            "/v1/workbench/plugins/validate",
            token,
            "POST",
            {"manifest": manifest},
        )
        assert status == 200 and payload["manifest"]["id"] == "sample-tools"
        status, payload = request(
            socket_path,
            "/v1/workbench/plugins/install",
            token,
            "POST",
            {"path": str(source)},
        )
        assert status == 200 and payload["plugin"]["enabled"] is False
        status, payload = request(
            socket_path, "/v1/workbench/plugins/sample-tools", token
        )
        assert status == 200 and payload["health"]["id"] == "sample-tools"
        status, payload = request(
            socket_path, "/v1/workbench/plugins/sample-tools/enable", token, "POST", {}
        )
        assert status == 200 and payload["plugin"]["enabled"] is True
        status, payload = request(
            socket_path, "/v1/workbench/plugins/sample-tools/remove", token, "POST", {}
        )
        assert status == 200 and payload["removed"] is True

        status, payload = request(
            socket_path,
            "/v1/workbench/settings/preview",
            token,
            "POST",
            {"patch": {"worker.max_gpu_c": 70}},
        )
        assert status == 200 and "70" in payload["diff"]
        preview_id = payload["preview_id"]
        status, payload = request(
            socket_path,
            "/v1/workbench/settings/apply",
            token,
            "POST",
            {"preview_id": preview_id, "confirm": "wrong"},
        )
        assert status == 403
        status, payload = request(
            socket_path,
            "/v1/workbench/settings/preview",
            token,
            "POST",
            {"patch": {"worker.max_gpu_c": 70}},
        )
        status, payload = request(
            socket_path,
            "/v1/workbench/settings/apply",
            token,
            "POST",
            {"preview_id": payload["preview_id"], "confirm": "APPLY SETTINGS"},
        )
        assert status == 200 and payload["values"]["worker.max_gpu_c"] == 70
        status, payload = request(
            socket_path, "/v1/workbench/settings/revisions", token
        )
        assert status == 200 and payload["revisions"][0]["applied"] is True
        revision_id = payload["revisions"][0]["id"]
        status, payload = request(
            socket_path,
            "/v1/workbench/settings/revert",
            token,
            "POST",
            {"revision": revision_id, "confirm": "REVERT SETTINGS"},
        )
        assert status == 200 and payload["values"]["worker.max_gpu_c"] == original_ceiling
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_all_workbench_routes_and_existing_control_routes(tmp_path: Path):
    server, socket_path, token, thread = start(tmp_path)
    try:
        status, _payload = request(socket_path, "/v1/workbench/bootstrap", "")
        assert status == 401
        status, payload = request(socket_path, "/v1/workbench/bootstrap", token)
        assert status == 200 and payload["counts"]["conversations"] == 1
        status, payload = request(socket_path, "/v1/workbench/conversations", token)
        assert status == 200 and payload["count"] == 1
        assert payload["rows"][0]["session_id"] == "fs-aaaaaaaaaaaa"
        status, payload = request(
            socket_path, "/v1/workbench/conversations?q=hello", token
        )
        assert status == 200 and payload["query"] == "hello" and payload["count"] == 1
        assert payload["rows"][0]["session_id"] == "fs-aaaaaaaaaaaa"
        status, payload = request(
            socket_path, "/v1/workbench/conversations/fs-aaaaaaaaaaaa", token
        )
        assert status == 200 and payload["conversation"]["record"]["cwd"] == "/work/a"
        status, payload = request(
            socket_path,
            "/v1/workbench/conversations/fs-aaaaaaaaaaaa/export?format=markdown",
            token,
        )
        assert (
            status == 200
            and payload["filename"] == "fs-aaaaaaaaaaaa.md"
            and "hello workbench" in payload["text"]
        )
        status, payload = request(
            socket_path,
            "/v1/workbench/conversations/fs-aaaaaaaaaaaa/rename",
            token,
            "POST",
            {"title": "Renamed conversation"},
        )
        assert (
            status == 200 and payload["conversation"]["title"] == "Renamed conversation"
        )
        status, payload = request(
            socket_path, "/v1/workbench/conversations/fs-bbbbbbbbbbbb", token
        )
        assert status == 404 and payload["error"]["code"] == "not_found"
        status, payload = request(socket_path, "/v1/workbench/preferences", token)
        assert status == 200 and payload["preferences"]["wallpaper"] == "off"
        status, payload = request(
            socket_path,
            "/v1/workbench/preferences",
            token,
            "PUT",
            {"wallpaper": "sparky", "sidebar": ["home"]},
        )
        assert status == 200
        assert payload["preferences"]["wallpaper"] == "sparky"
        assert payload["preferences"]["sidebar"] == ["home"]
        status, payload = request(
            socket_path, "/v1/workbench/preferences", token, "POST", {"reset": True}
        )
        assert status == 200
        assert payload["preferences"]["wallpaper"] == "off"
        assert payload["preferences"]["sidebar"] == [
            "home",
            "website",
            "network",
            "daemons",
            "automations",
            "agents",
            "providers",
            "logs",
            "settings",
        ]
        status, payload = request(socket_path, "/v1/workbench/preferences", token)
        assert status == 200 and payload["preferences"]["wallpaper"] == "off"
        assert payload["preferences"]["sidebar"] == [
            "home",
            "website",
            "network",
            "daemons",
            "automations",
            "agents",
            "providers",
            "logs",
            "settings",
        ]
        status, payload = request(
            socket_path,
            "/v1/workbench/preferences",
            token,
            "PUT",
            {"wallpaper": "video"},
        )
        assert status == 400 and payload["error"]["code"] == "invalid_preferences"
        status, payload = request(
            socket_path, "/v1/workbench/runs", token, "POST", {"prompt": "hello"}
        )
        assert status == 400 and payload["error"]["code"] == "invalid_workspace"
        status, payload = request(
            socket_path,
            "/v1/workbench/conversations/fs-aaaaaaaaaaaa/trash",
            token,
            "POST",
            {"confirm": "fs-aaaaaaaaaaaa"},
        )
        assert status == 200 and payload["ok"] is True
        status, payload = request(socket_path, "/v1/health", token)
        assert status == 200 and payload["service"] == "faraday-control"
        status, payload = request(socket_path, "/v1/snapshot", token)
        assert status == 200 and payload["kind"] == "snapshot"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_task8b_customization_routes_validate_preview_apply_and_revert(tmp_path: Path):
    root = tmp_path / "repo"
    skills = root / "skills"
    (skills / "demo").mkdir(parents=True)
    roster_path = root / "config" / "agents.yaml"
    roster_path.parent.mkdir()
    original_roster = (
        'version: "1.0"\n'
        'custom_metadata:\n  keep: "yes"\n'
        'policy:\n  unknown_task: "refuse"\n  owner_only_tools: [ops_notify]\n'
        "agents:\n"
        "  demo:\n"
        '    display_name: "Demo"\n'
        '    kind: "model"\n'
        '    model: "none"\n'
        '    status: "cold"\n'
        '    persona_scope: ["nebula"]\n'
        '    mandate: "One demo task."\n'
        "    tools: [ops_health]\n"
        "    skills: [demo-skill]\n"
        '    escalation: "owner"\n'
        "    max_attempts: 1\n"
        "    tasks:\n"
        '      - id: "demo_task"\n'
        '        trigger: "test"\n'
        "        tools: [ops_health]\n"
        '        done_when: "answered"\n'
    )
    original_skill = (
        "---\n"
        "skill: demo-skill\n"
        "agent: demo\n"
        "tasks: [demo_task]\n"
        "tools: [ops_health]\n"
        'stop_when: "answered"\n'
        "---\n"
        "# Demo\n\n"
        "Read the health result.\n"
    )
    roster_path.write_text(original_roster, encoding="utf-8")
    skill_path = skills / "demo" / "demo-skill.md"
    skill_path.write_text(original_skill, encoding="utf-8")
    store = WorkbenchStore(tmp_path / "task8b.db")
    store.migrate()
    service = WorkbenchService(
        {},
        store=store,
        conversations=ConversationIndex(store, tmp_path / "sessions"),
        customization=CustomizationService(
            roster_path=roster_path,
            skills_dir=skills,
            store=store,
            revisions_dir=tmp_path / "customization-revisions",
        ),
    )
    server, socket_path, token, thread = start(tmp_path, service)
    try:
        status, payload = request(
            socket_path, "/v1/workbench/customization/roster", token
        )
        assert status == 200 and payload["confirm"] == "APPLY ROSTER"
        assert payload["agents"][0]["name"] == "demo"

        status, payload = request(
            socket_path,
            "/v1/workbench/customization/roster/validate",
            token,
            "POST",
            {"draft": original_roster.replace('version: "1.0"', 'version: "1.1"')},
        )
        assert status == 200 and payload["valid"] is True

        status, _payload = request(
            socket_path,
            "/v1/workbench/customization/roster/validate",
            token,
            "POST",
            {
                "draft": original_roster.replace(
                    "tools: [ops_health]", "tools: [not_real]"
                )
            },
        )
        assert status == 400
        assert roster_path.read_text(encoding="utf-8") == original_roster

        status, payload = request(
            socket_path,
            "/v1/workbench/customization/roster/preview",
            token,
            "POST",
            {"draft": original_roster.replace('version: "1.0"', 'version: "1.1"')},
        )
        assert status == 200 and payload["preview_id"]
        roster_preview = payload["preview_id"]
        status, _payload = request(
            socket_path,
            "/v1/workbench/customization/roster/apply",
            token,
            "POST",
            {"preview_id": roster_preview, "confirm": "wrong"},
        )
        assert status == 403
        status, payload = request(
            socket_path,
            "/v1/workbench/customization/roster/preview",
            token,
            "POST",
            {"draft": original_roster.replace('version: "1.0"', 'version: "1.1"')},
        )
        status, payload = request(
            socket_path,
            "/v1/workbench/customization/roster/apply",
            token,
            "POST",
            {"preview_id": payload["preview_id"], "confirm": "APPLY ROSTER"},
        )
        assert status == 200 and payload["version"] == "1.1"
        assert 'custom_metadata:\n  keep: "yes"' in roster_path.read_text(
            encoding="utf-8"
        )

        status, payload = request(
            socket_path, "/v1/workbench/customization/skills", token
        )
        assert status == 200 and payload["skills"][0]["name"] == "demo-skill"
        status, payload = request(
            socket_path, "/v1/workbench/customization/skills/demo/demo-skill", token
        )
        assert status == 200 and "Read the health result" in payload["text"]
        status, _payload = request(
            socket_path, "/v1/workbench/customization/skills/demo/..%2Fconfig", token
        )
        assert status in {400, 403, 404}

        changed_skill = original_skill.replace(
            "Read the health result.", "Read it twice."
        )
        status, _payload = request(
            socket_path,
            "/v1/workbench/customization/skills/validate",
            token,
            "POST",
            {
                "agent": "demo",
                "name": "demo-skill",
                "text": original_skill.replace("agent: demo", "agent: other"),
            },
        )
        assert status == 400
        status, payload = request(
            socket_path,
            "/v1/workbench/customization/skills/preview",
            token,
            "POST",
            {"agent": "demo", "name": "demo-skill", "text": changed_skill},
        )
        assert status == 200 and "twice" in payload["diff"]
        status, payload = request(
            socket_path,
            "/v1/workbench/customization/skills/apply",
            token,
            "POST",
            {"preview_id": payload["preview_id"], "confirm": "APPLY SKILL"},
        )
        assert status == 200 and skill_path.read_text(encoding="utf-8") == changed_skill

        status, payload = request(
            socket_path, "/v1/workbench/customization/revisions", token
        )
        assert status == 200 and len(payload["revisions"]) == 2
        skill_revision = next(
            row for row in payload["revisions"] if row["kind"] == "skill"
        )
        status, payload = request(
            socket_path,
            "/v1/workbench/customization/revert",
            token,
            "POST",
            {"revision": skill_revision["id"], "confirm": "REVERT CUSTOMIZATION"},
        )
        assert status == 200 and payload["reverted"] == skill_revision["id"]
        assert skill_path.read_text(encoding="utf-8") == original_skill

        status, _payload = request(
            socket_path, "/v1/workbench/customization/roster", ""
        )
        assert status == 401
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _team_service(tmp_path: Path) -> WorkbenchService:
    """A service over a one-position roster and a config that offers one chat model."""
    skills = tmp_path / "repo" / "skills"
    (skills / "demo").mkdir(parents=True)
    roster_path = tmp_path / "repo" / "config" / "agents.yaml"
    roster_path.parent.mkdir()
    roster_path.write_text(
        'version: "1.0"\n'
        'policy:\n  unknown_task: "refuse"\n  owner_only_tools: [ops_notify]\n'
        "agents:\n"
        "  demo:\n"
        '    display_name: "Demo"\n'
        '    kind: "model"\n'
        '    model: "none"\n'
        '    status: "cold"\n'
        '    mandate: "One demo task."\n'
        "    tools: [ops_health]\n"
        "    skills: [demo-skill]\n"
        '    escalation: "owner"\n'
        "    max_attempts: 1\n"
        "    tasks:\n"
        '      - id: "demo_task"\n'
        '        trigger: "test"\n'
        "        tools: [ops_health]\n"
        '        done_when: "answered"\n',
        encoding="utf-8",
    )
    (skills / "demo" / "demo-skill.md").write_text(
        "---\nskill: demo-skill\nagent: demo\ntasks: [demo_task]\ntools: [ops_health]\n"
        'stop_when: "answered"\n---\n# Demo\n\nRead the health result.\n',
        encoding="utf-8",
    )
    config_path = tmp_path / "repo" / "config.yaml"
    config_path.write_text("seats:\n  seats: {}\n", encoding="utf-8")
    store = WorkbenchStore(tmp_path / "task_team.db")
    store.migrate()
    cfg = {
        "_source_path": str(config_path),
        "seats": {
            "chat_providers": {"local-demo": {"provider": "ollama", "model": "qwen3:8b"}},
            "seats": {"demo": {"chat": ["chat:local-demo"], "delegate": []}},
            "presets": {},
        },
        "offload": {"providers": [{"name": "nebula", "mode": "batch", "command": ["ollama", "{prompt}"]}]},
    }
    return WorkbenchService(
        cfg,
        store=store,
        conversations=ConversationIndex(store, tmp_path / "sessions"),
        customization=CustomizationService(
            roster_path=roster_path,
            skills_dir=skills,
            store=store,
            revisions_dir=tmp_path / "customization-revisions",
        ),
    )


def test_team_preview_route_refuses_an_empty_draft(tmp_path: Path) -> None:
    server, socket_path, token, thread = start(tmp_path, _team_service(tmp_path))
    try:
        status, payload = request(
            socket_path, "/v1/workbench/team/preview", token, "POST", {"changes": []}
        )
        assert status == 400
        assert "nothing changed" in payload["error"]["message"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_team_apply_route_needs_the_typed_phrase(tmp_path: Path) -> None:
    server, socket_path, token, thread = start(tmp_path, _team_service(tmp_path))
    agents_file = tmp_path / "repo" / "config" / "agents.yaml"
    before = agents_file.read_text(encoding="utf-8")
    try:
        status, payload = request(
            socket_path,
            "/v1/workbench/team/preview",
            token,
            "POST",
            {"changes": [{"op": "model", "position": "demo", "model": "qwen3:8b"}]},
        )
        assert status == 200, payload
        status, payload = request(
            socket_path,
            "/v1/workbench/team/apply",
            token,
            "POST",
            {"preview_id": payload["preview_id"], "confirm": "apply team"},
        )
        assert status == 403
        assert payload["error"]["code"] == "confirmation_mismatch"
        assert agents_file.read_text(encoding="utf-8") == before
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_the_models_route_lists_providers_and_local_models(tmp_path, monkeypatch) -> None:
    from faraday_ops.workbench import catalogue

    monkeypatch.setattr(catalogue, "local_tags", lambda cfg, timeout=1.0: ["qwen3:8b"])
    server, socket_path, token, thread = start(tmp_path)
    try:
        status, payload = request(socket_path, "/v1/workbench/models", token)
    finally:
        server.shutdown()
        thread.join(timeout=3)
    assert status == 200
    assert [item["id"] for item in payload["providers"]] == [
        "ollama",
        "llama_cpp",
        "openai",
        "anthropic",
    ]
    assert payload["providers"][0]["models"][0]["id"] == "ollama:qwen3:8b"


def test_the_devices_route_reports_honestly_and_refuses_unknown_projects(tmp_path) -> None:
    server, socket_path, token, thread = start(tmp_path)
    try:
        status, payload = request(socket_path, "/v1/workbench/devices", token)
        assert status == 200
        assert payload["hub"]["running"] is False
        assert payload["devices"] == []

        status, payload = request(
            socket_path,
            "/v1/workbench/devices/publish",
            token,
            "POST",
            {"device": "mac", "project": "/not/a/faraday/project"},
        )
    finally:
        server.shutdown()
        thread.join(timeout=3)
    assert status == 400
    assert payload["error"]["code"] == "unknown_project"


def test_run_approval_route_forwards_grant_run_through_service_to_runtime(tmp_path) -> None:
    import time
    from faraday_ops import budget
    from faraday_ops.workbench.events import EventBus
    from faraday_ops.workbench.model import FakeModel, ModelReply
    from faraday_ops.workbench.runtime import AgentRuntime

    ws = tmp_path / "workspace"
    ws.mkdir()
    store = WorkbenchStore(paths.workbench_db())
    store.migrate()
    events = EventBus(store)
    runtime = AgentRuntime(
        {},
        store=store,
        bus=events,
        model_factory=lambda _cfg, _agent: FakeModel(
            [
                ModelReply(tool_calls=[{"name": "fs_write", "arguments": {"path": "one.txt", "content": "1\n"}}]),
                ModelReply(tool_calls=[{"name": "fs_write", "arguments": {"path": "two.txt", "content": "2\n"}}]),
                ModelReply(text="both written"),
            ]
        ),
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "daemon_budget.json",
    )
    service = WorkbenchService({}, store=store, runtime=runtime, home=tmp_path)
    server, socket_path, token, thread = start(tmp_path, service=service)
    try:
        status, started = request(
            socket_path,
            "/v1/workbench/runs",
            token,
            "POST",
            {"prompt": "write two files", "workspace": str(ws)},
        )
        assert status in (200, 202), started
        run_id = started["run_id"]

        deadline = time.monotonic() + 5.0
        inspected = None
        while time.monotonic() < deadline:
            _, inspected = request(socket_path, f"/v1/workbench/runs/{run_id}", token)
            if inspected["run"]["status"] == "awaiting_approval":
                break
            time.sleep(0.02)
        assert inspected and inspected["run"]["status"] == "awaiting_approval", inspected
        approval_id = inspected["approvals"][0]["id"]

        status, decided = request(
            socket_path,
            f"/v1/workbench/runs/{run_id}/approvals/{approval_id}",
            token,
            "POST",
            {"approved": True, "grant_run": True},
        )
        assert status == 200, decided
        assert decided["grant_run"] is True

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            _, inspected = request(socket_path, f"/v1/workbench/runs/{run_id}", token)
            if inspected["run"]["status"] == "succeeded":
                break
            time.sleep(0.02)
        assert inspected["run"]["status"] == "succeeded", inspected
        assert (ws / "one.txt").read_text(encoding="utf-8") == "1\n"
        assert (ws / "two.txt").read_text(encoding="utf-8") == "2\n"
        assert inspected["approvals"][1].get("auto") is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
