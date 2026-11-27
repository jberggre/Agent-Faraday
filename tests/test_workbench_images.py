"""Image input: the tool, its gating, and each adapter's wire shape."""
from __future__ import annotations

import base64
import io
import json
from pathlib import Path

import pytest

from faraday_ops import budget, compact, headless
from faraday_ops import session as session_mod
from faraday_ops.workbench import anthropic_model as am
from faraday_ops.workbench import model as model_mod
from faraday_ops.workbench import sandbox as sandbox_mod
from faraday_ops.workbench.model import FakeModel, ModelReply
from faraday_ops.workbench.tools import MAX_IMAGE_BYTES, ToolContext, ToolRegistry

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
VISION_CFG = {"workbench": {"runtime": {"vision_input": True}}}


def _ctx(ws: Path, cfg=VISION_CFG) -> ToolContext:
    return ToolContext(ws, session_mod.Session(mode="build", perms="smart"), cfg=cfg)


def test_png_is_returned_with_mime_size_and_base64(tmp_path: Path) -> None:
    (tmp_path / "a.png").write_bytes(PNG)
    result = ToolRegistry().call("fs_view_image", {"path": "a.png"}, _ctx(tmp_path))
    assert result.ok, result.error
    assert result.image["mime"] == "image/png" and base64.b64decode(result.image["b64"]) == PNG
    assert result.data["bytes"] == len(PNG) and "b64" not in json.dumps(result.as_dict())


def test_a_script_named_png_is_refused_by_content(tmp_path: Path) -> None:
    (tmp_path / "x.png").write_text("#!/bin/sh\necho hi\n")
    result = ToolRegistry().call("fs_view_image", {"path": "x.png"}, _ctx(tmp_path))
    assert not result.ok and "content" in result.error


def test_oversize_is_refused_with_its_size(tmp_path: Path) -> None:
    (tmp_path / "big.png").write_bytes(PNG + b"\x00" * MAX_IMAGE_BYTES)
    result = ToolRegistry().call("fs_view_image", {"path": "big.png"}, _ctx(tmp_path))
    assert not result.ok and str(MAX_IMAGE_BYTES) in result.error


def test_refused_when_the_model_has_no_vision(tmp_path: Path) -> None:
    (tmp_path / "a.png").write_bytes(PNG)
    result = ToolRegistry().call("fs_view_image", {"path": "a.png"}, _ctx(tmp_path, cfg={}))
    assert not result.ok and "vision_input" in result.error


def test_ollama_gets_bare_base64_strings() -> None:
    out = model_mod._ollama_messages([{"role": "user", "content": "x", "images": [{"mime": "image/png", "b64": "QUJD"}]}])
    assert out[0]["images"] == ["QUJD"]


def test_openai_gets_a_data_url_part() -> None:
    out = model_mod._openai_messages([{"role": "user", "content": "x", "images": [{"mime": "image/png", "b64": "QUJD"}]}])
    assert out[0]["content"][1] == {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}


def test_anthropic_gets_an_image_block_before_the_text() -> None:
    _, msgs = am.to_anthropic([{"role": "user", "content": "x", "images": [{"mime": "image/png", "b64": "QUJD"}]}])
    assert msgs[0]["content"][0] == {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}}


def test_an_image_costs_a_fixed_token_amount_not_its_bytes() -> None:
    big = {"role": "user", "content": "x", "images": [{"mime": "image/png", "b64": "A" * 400_000}]}
    assert compact.message_tokens(big) < compact.IMAGE_TOKENS + 50


needs_sandbox = pytest.mark.skipif(not sandbox_mod.available(), reason="no usable bubblewrap")


@needs_sandbox
def test_a_run_shows_the_image_to_the_model_without_putting_bytes_in_events(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.png").write_bytes(PNG)
    model = FakeModel(
        [
            ModelReply(tool_calls=[{"name": "fs_view_image", "arguments": {"path": "a.png"}}]),
            ModelReply(text="it is a png"),
        ]
    )
    out = io.StringIO()
    code = headless.run_headless(
        {"workbench": {"runtime": {"vision_input": True}, "workspaces": {"roots": [str(tmp_path)]}}},
        "what is in a.png?",
        str(ws),
        fmt="jsonl",
        out=out,
        model_factory=lambda _c, _a: model,
        store_path=tmp_path / "wb.db",
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "budget.json",
    )
    assert code == 0, out.getvalue()
    second = model.calls[1]["messages"]
    assert second[-1]["images"][0]["mime"] == "image/png"
    assert base64.b64encode(PNG).decode() not in out.getvalue()


@needs_sandbox
def test_the_tool_is_hidden_from_the_model_without_vision(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    model = FakeModel([ModelReply(text="ok")])
    headless.run_headless(
        {"workbench": {"workspaces": {"roots": [str(tmp_path)]}}},
        "hi",
        str(ws),
        fmt="json",
        out=io.StringIO(),
        model_factory=lambda _c, _a: model,
        store_path=tmp_path / "wb.db",
        gpu_sampler=lambda: budget.GpuSample(util_pct=0, temp_c=40, measured=True),
        budget_path=tmp_path / "budget.json",
    )
    names = {d["function"]["name"] for d in model.calls[0]["tools"]}
    assert "fs_view_image" not in names and "fs_read" in names
