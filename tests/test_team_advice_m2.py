"""M2: team advice route, enrich_catalogue, and local_sizes."""
from __future__ import annotations

from tests.conftest import repo_config_file

import http.client
import json
import socket
import threading
from pathlib import Path


from faraday_ops import paths, session
from faraday_ops.control import server as control_server
from faraday_ops.workbench import WorkbenchStore, catalogue
from faraday_ops.workbench.service import WorkbenchService
from faraday_ops.workbench.conversations import ConversationIndex


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: Path, timeout: float = 5.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self.unix_path = str(path)

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix_path)


def start_server(tmp_path: Path, service=None):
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


def http_request(path: Path, route: str, token: str, method: str = "GET", body: dict | None = None):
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


# ---------------------------------------------------------------------------
# Test enrich_catalogue
# ---------------------------------------------------------------------------

def test_enrich_catalogue_adds_size_mb_for_local_models():
    """size_mb comes from tag_sizes for non-hosted models."""
    from faraday_ops.workbench.team_advice import enrich_catalogue

    cfg = {"seats": {"chat_providers": {}, "seats": {}}}
    providers = [
        {"id": "ollama", "hosted": False, "models": [
            {"model": "qwen3:8b"},
            {"model": "llama3.1"},
        ]},
        {"id": "openai", "hosted": True, "models": [
            {"model": "gpt-4o"},
        ]},
    ]
    tag_sizes = {"qwen3:8b": 5000.0, "llama3.1": 7000.0}
    result = enrich_catalogue(cfg, providers, tag_sizes, set())

    assert result[0]["models"][0]["size_mb"] == 5000.0
    assert result[0]["models"][1]["size_mb"] == 7000.0
    # hosted models should not get size_mb from tag_sizes
    assert "size_mb" not in result[1]["models"][0]


def test_enrich_catalogue_adds_tools_measured_and_key_env():
    """tools_measured and key_env come from chat_providers match."""
    from faraday_ops.workbench.team_advice import enrich_catalogue

    cfg = {
        "seats": {
            "chat_providers": {
                "chat:openai1": {"provider": "openai", "model": "gpt-4o", "api_key_env": "OPENAI_API_KEY"},
            },
            "seats": {},
        }
    }
    providers = [
        {"id": "ollama", "hosted": False, "models": [{"model": "qwen3:8b"}]},
        {"id": "openai", "hosted": True, "models": [{"model": "gpt-4o"}]},
    ]
    result = enrich_catalogue(cfg, providers, {}, set())

    gpt_row = result[1]["models"][0]
    assert gpt_row["tools_measured"] is True
    assert gpt_row["key_env"] == "OPENAI_API_KEY"


def test_enrich_catalogue_sets_key_set_for_hosted():
    """key_set is True when key_env is in key_names_set, False otherwise."""
    from faraday_ops.workbench.team_advice import enrich_catalogue

    cfg = {
        "seats": {
            "chat_providers": {
                "chat:openai1": {"provider": "openai", "model": "gpt-4o", "api_key_env": "OPENAI_API_KEY"},
            },
            "seats": {},
        }
    }
    providers = [
        {"id": "openai", "hosted": True, "models": [{"model": "gpt-4o"}]},
    ]

    # key is set
    result1 = enrich_catalogue(cfg, providers, {}, {"OPENAI_API_KEY"})
    assert result1[0]["models"][0]["key_set"] is True

    # key is not set
    result2 = enrich_catalogue(cfg, providers, {}, set())
    assert result2[0]["models"][0]["key_set"] is False


def test_enrich_catalogue_sets_vision_from_seats():
    """vision is True when a seat has vision:true and lists the model."""
    from faraday_ops.workbench.team_advice import enrich_catalogue

    cfg = {
        "seats": {
            "chat_providers": {
                "openai1": {"provider": "openai", "model": "gpt-4o-vision", "api_key_env": "OPENAI_API_KEY"},
            },
            "seats": {
                "owner": {"vision": True, "chat": ["chat:openai1"]},
            },
        }
    }
    providers = [
        {"id": "openai", "hosted": True, "models": [{"model": "gpt-4o-vision"}]},
    ]
    result = enrich_catalogue(cfg, providers, {}, set())
    assert result[0]["models"][0]["vision"] is True


def test_enrich_catalogue_vision_false_when_no_vision_seat():
    """vision is not set when no seat has vision:true."""
    from faraday_ops.workbench.team_advice import enrich_catalogue

    cfg = {
        "seats": {
            "chat_providers": {
                "chat:openai1": {"provider": "openai", "model": "gpt-4o", "api_key_env": "OPENAI_API_KEY"},
            },
            "seats": {
                "owner": {"vision": False, "chat": ["chat:openai1"]},
            },
        }
    }
    providers = [
        {"id": "openai", "hosted": True, "models": [{"model": "gpt-4o"}]},
    ]
    result = enrich_catalogue(cfg, providers, {}, set())
    assert "vision" not in result[0]["models"][0]


# ---------------------------------------------------------------------------
# Test local_sizes
# ---------------------------------------------------------------------------

def test_local_sizes_parses_tags_payload():
    """local_sizes maps name to size/1e6 from a fixture payload."""
    cfg = {"models": {"local_ollama_host": "http://127.0.0.1:11434"}}
    fixture = {
        "models": [
            {"name": "qwen3:8b", "size": 5000000000},
            {"name": "llama3.1", "size": 7000000000},
        ]
    }

    def fake_fetch(url):
        assert url == "http://127.0.0.1:11434/api/tags"
        return fixture

    result = catalogue.local_sizes(cfg, fetch=fake_fetch)
    assert result == {"qwen3:8b": 5000.0, "llama3.1": 7000.0}


def test_local_sizes_returns_empty_on_fetch_exception():
    """local_sizes returns {} when fetch raises."""
    cfg = {"models": {"local_ollama_host": "http://127.0.0.1:11434"}}

    def fake_fetch(url):
        raise ConnectionError("nope")

    result = catalogue.local_sizes(cfg, fetch=fake_fetch)
    assert result == {}


def test_local_sizes_returns_empty_on_bad_host():
    """local_sizes returns {} when host is invalid."""
    cfg = {"models": {"local_ollama_host": "not-a-url"}}
    result = catalogue.local_sizes(cfg)
    assert result == {}


# ---------------------------------------------------------------------------
# Test service.team_advice route via HTTP
# ---------------------------------------------------------------------------

def test_team_advice_route_exists_and_returns_ok(tmp_path: Path):
    """The GET /v1/workbench/team/advice route exists and returns advice."""
    from faraday_ops.workbench.service import WorkbenchService
    from faraday_ops.workbench.customization import CustomizationService

    # Set up a minimal config with seats and chat providers
    skills = tmp_path / "repo" / "skills"
    (skills / "demo").mkdir(parents=True)
    roster_path = tmp_path / "repo" / "config" / "agents.yaml"
    roster_path.parent.mkdir()
    roster_path.write_text(
        'version: "1.0"\n'
        'policy:\n  unknown_task: "refuse"\n'
        "agents:\n"
        "  builder:\n"
        '    display_name: "Builder"\n'
        '    kind: "model"\n'
        '    model: "qwen3:8b"\n'
        '    status: "cold"\n'
        '    mandate: "Build tasks."\n'
        "    tools: [ops_health]\n"
        "    skills: [demo-skill]\n"
        '    escalation: "owner"\n'
        "    max_attempts: 1\n"
        "    tasks:\n"
        '      - id: "build_task"\n'
        '        trigger: "test"\n'
        "        tools: [ops_health]\n"
        '        done_when: "answered"\n',
        encoding="utf-8",
    )
    (skills / "demo" / "demo-skill.md").write_text(
        "---\nskill: demo-skill\nagent: builder\ntasks: [build_task]\ntools: [ops_health]\n"
        'stop_when: "answered"\n---\n# Demo\n',
        encoding="utf-8",
    )

    config_path = tmp_path / "repo" / "config.yaml"
    config_path.write_text(
        "seats:\n"
        "  seats:\n"
        "    owner:\n"
        "      vision: false\n"
        "      chat: []\n"
        "  chat_providers:\n"
        "    local-demo:\n"
        "      provider: ollama\n"
        '      model: qwen3:8b\n'
        "  presets: {}\n"
        "offload: {providers: []}\n",
        encoding="utf-8",
    )

    store = WorkbenchStore(tmp_path / "task_advice.db")
    store.migrate()
    service = WorkbenchService(
        {
            "_source_path": str(config_path),
            "seats": {
                "chat_providers": {"local-demo": {"provider": "ollama", "model": "qwen3:8b"}},
                "seats": {"owner": {"vision": False, "chat": ["chat:local-demo"]}},
                "presets": {},
            },
        },
        store=store,
        conversations=ConversationIndex(store, tmp_path / "sessions"),
        customization=CustomizationService(
            roster_path=roster_path,
            skills_dir=skills,
            store=store,
            revisions_dir=tmp_path / "customization-revisions",
        ),
    )

    server, socket_path, token, thread = start_server(tmp_path, service)
    try:
        status, payload = http_request(socket_path, "/v1/workbench/team/advice", token)
        assert status == 200
        assert payload["ok"] is True
        assert "advice" in payload
        assert isinstance(payload["advice"], list)
    finally:
        server.shutdown()
        thread.join(timeout=3)


def _real_config_service(tmp_path: Path):
    import shutil

    import yaml

    from faraday_ops.workbench.conversations import ConversationIndex
    from faraday_ops.workbench.customization import CustomizationService
    from faraday_ops.workbench.service import WorkbenchService
    from faraday_ops.workbench.store import WorkbenchStore

    repo = Path(__file__).resolve().parent.parent
    (tmp_path / "config").mkdir()
    shutil.copy2(repo / "config" / "agents.yaml", tmp_path / "config" / "agents.yaml")
    shutil.copytree(repo / "skills", tmp_path / "skills")
    cfg = yaml.safe_load(repo_config_file(repo).read_text(encoding="utf-8"))
    store = WorkbenchStore(tmp_path / "wb.db")
    store.migrate()
    return WorkbenchService(
        cfg,
        store=store,
        conversations=ConversationIndex(store, tmp_path / "sessions"),
        customization=CustomizationService(
            roster_path=tmp_path / "config" / "agents.yaml",
            skills_dir=tmp_path / "skills",
            store=store,
            revisions_dir=tmp_path / "revisions",
        ),
    )


def test_service_advice_flags_a_model_that_does_not_fit(tmp_path, monkeypatch):
    from faraday_ops import gpu as gpu_mod
    from faraday_ops.workbench import catalogue as cat_mod

    service = _real_config_service(tmp_path)
    builder_model = service.cfg["seats"]["chat_providers"]["local-builder"]["model"]
    monkeypatch.setattr(gpu_mod, "read_gpu", lambda *a, **k: gpu_mod.Reading(total_mb=8000.0, free_mb=4000.0))
    monkeypatch.setattr(cat_mod, "local_sizes", lambda cfg, fetch=None: {builder_model: 9000.0, "tiny:1b": 1000.0})
    result = service.team_advice()
    assert result["ok"] is True
    kinds = {(item["position"], item["kind"]) for item in result["advice"]}
    assert ("builder", "model_too_big") in kinds


def test_service_advice_says_video_memory_is_unknown_when_it_cannot_be_read(tmp_path, monkeypatch):
    from faraday_ops import gpu as gpu_mod
    from faraday_ops.workbench import catalogue as cat_mod

    service = _real_config_service(tmp_path)
    monkeypatch.setattr(gpu_mod, "read_gpu", lambda *a, **k: gpu_mod.Reading(detail="no card"))
    monkeypatch.setattr(cat_mod, "local_sizes", lambda cfg, fetch=None: {})
    kinds = [item["kind"] for item in service.team_advice()["advice"]]
    assert "gpu_unknown" in kinds
    assert "model_too_big" not in kinds


def test_the_team_tree_route_has_the_images_node_under_the_front_desk(tmp_path):
    service = _real_config_service(tmp_path)
    tree = service.team_tree()["tree"]
    ids = [p["id"] for p in tree["positions"]]
    assert "images" in ids
    images = next(p for p in tree["positions"] if p["id"] == "images")
    assert images["reports_to"] == "dispatcher"
    assert images["hands_to"] == service.cfg["images"]["order"]
    assert "images" in next(p for p in tree["positions"] if p["id"] == "dispatcher")["reports"]
