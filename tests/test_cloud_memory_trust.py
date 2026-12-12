from __future__ import annotations

import pytest

from faraday_ops import cloud_memory


HOSTED = {
    "provider": "openai",
    "base_url": "https://api.example.com/v1",
    "api_key_env": "HAS_KEY",
}
LOCAL = {"provider": "ollama", "host": "http://127.0.0.1:11434"}


@pytest.fixture(autouse=True)
def _keys(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_resolve_api_key(cfg: dict, env_name: str) -> str:
        return "k" if str(env_name) == "HAS_KEY" else ""

    monkeypatch.setattr(
        "faraday_ops.workbench.model.resolve_api_key", fake_resolve_api_key
    )


def test_local_seat_defaults_to_full() -> None:
    assert cloud_memory.seat_trust({}, LOCAL) == "full"


def test_hosted_seat_defaults_to_none() -> None:
    assert cloud_memory.seat_trust({}, HOSTED) == "none"


def test_seat_trust_reads_memory_trust() -> None:
    assert cloud_memory.seat_trust({}, {**HOSTED, "memory_trust": "cleaned"}) == "cleaned"
    assert cloud_memory.seat_trust({}, {**HOSTED, "memory_trust": "full"}) == "full"


def test_unknown_memory_trust_is_none() -> None:
    assert cloud_memory.seat_trust({}, {**HOSTED, "memory_trust": "bogus"}) == "none"


def test_seat_usable() -> None:
    assert cloud_memory.seat_usable({}, {**LOCAL, "enabled": False}) is False
    assert cloud_memory.seat_usable({}, {**HOSTED, "api_key_env": "HAS_KEY"}) is True
    assert cloud_memory.seat_usable({}, {**HOSTED, "api_key_env": "MISSING"}) is False


def test_machine_trust_is_lowest_usable_seat() -> None:
    cfg = {"seats": {"chat_providers": {"a": {**LOCAL, "memory_trust": "cleaned"}}}}
    assert cloud_memory.machine_trust(cfg) == "cleaned"
    cfg["seats"]["chat_providers"]["b"] = dict(HOSTED)
    assert cloud_memory.machine_trust(cfg) == "none"


def test_machine_trust_full_when_only_local() -> None:
    cfg = {"seats": {"chat_providers": {"a": dict(LOCAL)}}}
    assert cloud_memory.machine_trust(cfg) == "full"


@pytest.mark.parametrize(
    ("fallback", "allow_hosted", "expected"),
    [
        (dict(HOSTED), False, "full"),
        (dict(HOSTED), True, "none"),
        ({**HOSTED, "api_key_env": "MISSING"}, True, "full"),
    ],
)
def test_hosted_runtime_fallback_counts_only_with_allow_hosted(
    fallback: dict, allow_hosted: bool, expected: str
) -> None:
    cfg = {
        "workbench": {
            "runtime": {
                "provider": "ollama",
                "allow_hosted": allow_hosted,
                "fallbacks": [fallback],
            }
        }
    }
    assert cloud_memory.machine_trust(cfg) == expected


def test_run_trust() -> None:
    assert cloud_memory.run_trust({}, HOSTED, private=True) == "full"
    assert (
        cloud_memory.run_trust({}, {**HOSTED, "memory_trust": "cleaned"}, private=False)
        == "cleaned"
    )
    assert cloud_memory.run_trust({}, dict(HOSTED), private=False) == "none"


def test_trust_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(cfg: dict, spec: dict) -> str:
        raise RuntimeError("boom")

    monkeypatch.setattr(cloud_memory, "seat_trust", boom)
    assert cloud_memory.machine_trust({}) == "none"
    assert cloud_memory.run_trust({}, dict(HOSTED), private=False) == "none"


def test_allow_hosted_seat_respects_memory_trust() -> None:
    assert cloud_memory.machine_trust({"seats": {"chat_providers": {"x": {"allow_hosted": True, "memory_trust": "cleaned"}}}}) == "cleaned"


def test_allow_hosted_seat_without_trust_is_none() -> None:
    assert cloud_memory.machine_trust({"seats": {"chat_providers": {"x": {"allow_hosted": True}}}}) == "none"


def test_disabled_allow_hosted_seat_does_not_count() -> None:
    assert cloud_memory.machine_trust({"seats": {"chat_providers": {"x": {"allow_hosted": True, "enabled": False}}}}) == "full"


def test_runtime_memory_trust_applies_to_default_seat() -> None:
    assert cloud_memory.machine_trust({"workbench": {"runtime": {"provider": "anthropic", "memory_trust": "cleaned"}}}) == "cleaned"


def test_run_trust_allow_hosted_chat_spec() -> None:
    assert cloud_memory.run_trust({}, {"allow_hosted": True}, private=False) == "none"
    assert cloud_memory.run_trust({}, {"allow_hosted": True, "memory_trust": "cleaned"}, private=False) == "cleaned"
