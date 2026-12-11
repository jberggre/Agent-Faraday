"""The roster in routing.json: a job's helpers, switched on and in order, decide who gets it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from faraday_ops import config as config_mod
from faraday_ops import router
from faraday_ops.workbench import delegate
from faraday_ops.workbench.tools import ToolError


def _cfg() -> dict[str, Any]:
    def provider(name: str, **extra: Any) -> dict[str, Any]:
        return {
            "name": name,
            "mode": "batch",
            "command": ["assistant", "{prompt}"],
            "read_only": True,
            "family": name,
            "capabilities": ["code", "text"],
            **extra,
        }

    providers = [
        provider("plain"),
        provider("strong", strengths=["review"]),
        provider("weak", weak_at=["review"]),
        provider("builder", read_only=False),
    ]
    return {"offload": {"enabled": True, "chain": [p["name"] for p in providers], "providers": providers}}


def _plan(cfg: dict[str, Any], roles: dict[str, list[str]] | None = None, **kwargs: Any) -> dict[str, Any]:
    routing = {"order": [], "disabled": kwargs.pop("disabled", []), "roles": roles or {}}
    return router.plan(cfg, routing=routing, **kwargs)


def _reason(result: dict[str, Any], name: str) -> str:
    return next(entry["reason"] for entry in result["skipped"] if entry["name"] == name)


def test_a_schema_1_file_loads_with_no_roles(tmp_path: Path) -> None:
    target = tmp_path / "routing.json"
    target.write_text(json.dumps({"schema_version": 1, "order": ["weak"], "disabled": ["plain"]}))
    loaded = router.load_routing(target)
    assert loaded["roles"] == {}
    assert loaded["order"] == ["weak"] and loaded["disabled"] == ["plain"]


def test_save_keeps_roles_and_unknown_names(tmp_path: Path) -> None:
    target = tmp_path / "routing.json"
    router.save_routing(
        {"order": [], "disabled": [], "roles": {"review": ["gone", "plain"], "juggling": ["x"]}}, target
    )
    loaded = router.load_routing(target)
    assert loaded["schema_version"] == 2
    assert loaded["roles"] == {"review": ["gone", "plain"], "juggling": ["x"]}


def test_toggle_and_reorder_keep_roles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "routing.json"
    monkeypatch.setattr(router.paths, "routing_file", lambda: target)
    router.save_routing({"order": [], "disabled": [], "roles": {"review": ["weak", "plain"]}})
    cfg = _cfg()
    router.toggle(cfg, "plain")
    router.reorder(cfg, "weak", direction=-1)
    loaded = router.load_routing()
    assert loaded["roles"] == {"review": ["weak", "plain"]}
    assert loaded["disabled"] == ["plain"]


def test_a_bad_roles_value_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "routing.json"
    target.write_text(json.dumps({"roles": {"review": "plain"}}))
    with pytest.raises(router.RoutingError, match="routing.roles.review"):
        router.load_routing(target)


def test_without_roles_routing_is_unchanged() -> None:
    cfg = _cfg()
    assert _plan(cfg, task="review", only_read_only=True)["order"] == ["strong", "plain", "weak"]
    assert router.plan(cfg, routing={"order": [], "disabled": []}, task="review")["order"] == _plan(
        cfg, task="review"
    )["order"]


def test_without_roles_the_shipped_config_routes_as_before() -> None:
    cfg = config_mod.load()
    cfg.setdefault("offload", {})["enabled"] = True
    for task in ("review", "implement"):
        with_empty = router.plan(cfg, routing={"order": [], "disabled": [], "roles": {}}, task=task)
        schema_1 = router.plan(cfg, routing={"order": [], "disabled": []}, task=task)
        assert with_empty["order"] == schema_1["order"]
        assert with_empty["roles_used"] is False


def test_a_helper_off_for_the_job_is_skipped_with_the_roster_reason() -> None:
    result = _plan(_cfg(), {"review": ["weak"]}, task="review", only_read_only=True)
    assert result["order"] == ["weak"]
    assert result["roles_used"] is True
    assert _reason(result, "strong") == "off for Reviews code in the roster"


def test_the_owners_order_replaces_strengths() -> None:
    result = _plan(_cfg(), {"review": ["weak", "plain", "strong"]}, task="review", only_read_only=True)
    assert result["order"] == ["weak", "plain", "strong"]


def test_a_job_the_owner_did_not_set_is_untouched_by_another_jobs_list() -> None:
    result = _plan(_cfg(), {"review": ["weak"]}, task="research", only_read_only=True)
    assert result["order"] == ["plain", "strong", "weak"]
    assert result["roles_used"] is False


def test_an_empty_list_refuses_the_job() -> None:
    cfg = _cfg()
    result = _plan(cfg, {"review": []}, task="review")
    assert result["order"] == [] and result["role_empty"] is True
    assert result["reason"] == "no helper is on for Reviews code in the roster"


def test_disabled_and_resting_still_skip_a_helper_on_the_list(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cfg()
    result = _plan(cfg, {"review": ["weak", "plain"]}, task="review", disabled=["weak"])
    assert result["order"] == ["plain"]
    assert _reason(result, "weak") == "disabled in routing.json"
    monkeypatch.setattr(
        router.offload_mod,
        "provider_health",
        lambda *_a, **_k: {"plain": {"needs_login": True}},
    )
    result = _plan(cfg, {"review": ["weak", "plain"]}, task="review")
    assert result["order"] == ["weak"]
    assert _reason(result, "plain").startswith("needs sign-in")


def _with_roles(monkeypatch: pytest.MonkeyPatch, roles: dict[str, list[str]]) -> None:
    monkeypatch.setattr(
        router, "load_routing", lambda *_a, **_k: {"order": [], "disabled": [], "roles": roles}
    )


def test_delegation_follows_the_list(monkeypatch: pytest.MonkeyPatch) -> None:
    _with_roles(monkeypatch, {"review": ["weak", "plain"]})
    assert delegate.choose(_cfg(), [], None, task="review") == ["weak", "plain"]


def test_delegation_refuses_a_job_nobody_is_on_for(monkeypatch: pytest.MonkeyPatch) -> None:
    _with_roles(monkeypatch, {"review": []})
    with pytest.raises(ToolError, match="no helper is on for Reviews code"):
        delegate.choose(_cfg(), [], None, task="review")


def test_naming_a_helper_that_is_off_for_the_job_is_refused_with_the_roster_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _with_roles(monkeypatch, {"review": ["weak"]})
    with pytest.raises(ToolError, match="off for Reviews code in the roster"):
        delegate.choose(_cfg(), [], "strong", task="review")


def test_a_writing_job_list_reaches_only_writers(monkeypatch: pytest.MonkeyPatch) -> None:
    _with_roles(monkeypatch, {"implement": ["plain", "builder"]})
    assert delegate.choose(_cfg(), ["write"], None, task="implement") == ["builder"]
