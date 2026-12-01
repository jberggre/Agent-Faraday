"""A new file that only its own tests use proves nothing about the code that was changed."""
from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops.workbench import unused
from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from test_workbench_runtime import make_runtime, wait_for


def put(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def web(tmp_path):
    put(tmp_path, "web/app.js", "const a = 'latest';\n")
    put(tmp_path, "web/latest.js", "export const ok = () => true;\n")
    put(tmp_path, "web/test/late.test.mjs", 'import { ok } from "../latest.js";\n')
    return tmp_path


def test_a_helper_only_its_test_loads_is_named(web):
    assert unused.tested_only(web, ["web/latest.js", "web/test/late.test.mjs"], ["web/app.js"]) == ["web/latest.js"]


@pytest.mark.parametrize(
    "text", ['import { ok } from "./latest.js";\n', "const x = require('./latest');\n", 'const m = await import("./latest.js");\n']
)
def test_a_helper_the_app_loads_is_fine(web, text):
    put(web, "web/app.js", text)
    assert unused.tested_only(web, ["web/latest.js"], ["web/app.js"]) == []


def test_a_page_that_loads_it_counts(web):
    put(web, "web/index.html", '<script type="module" src="latest.js"></script>')
    assert unused.tested_only(web, ["web/latest.js"], ["web/app.js"]) == []


def test_a_mention_in_a_document_does_not_count(web):
    put(web, "README.md", "see web/latest.js")
    assert unused.tested_only(web, ["web/latest.js"], ["web/app.js"]) == ["web/latest.js"]


def test_a_new_library_with_its_tests_is_fine(web):
    assert unused.tested_only(web, ["web/latest.js", "web/test/late.test.mjs"], []) == []


def test_a_file_no_test_uses_is_not_its_business(web):
    put(web, "web/test/late.test.mjs", "// nothing\n")
    assert unused.tested_only(web, ["web/latest.js"], ["web/app.js"]) == []


@pytest.mark.parametrize(
    ("user", "named"),
    [
        ("import os\n", True), ("from pkg.slug import make\n", False), ("from .slug import make\n", False),
        ("from . import slug\n", False), ("import pkg.slug as s\n", False), ("from pkg import (\n    other,\n    slug,\n)\n", False),
        ("slug = 'x'\n", True),
    ],
)
def test_python_imports(tmp_path, user, named):
    put(tmp_path, "pkg/main.py", user)
    put(tmp_path, "pkg/slug.py", "def make(): ...\n")
    put(tmp_path, "tests/test_slug.py", "from pkg.slug import make\n")
    assert unused.tested_only(tmp_path, ["pkg/slug.py"], ["pkg/main.py"]) == (["pkg/slug.py"] if named else [])


def test_another_language_changed_is_not_a_reason(web):
    put(web, "tool.py", "x = 1\n")
    assert unused.tested_only(web, ["web/latest.js"], ["tool.py"]) == []


@pytest.mark.parametrize("name", ["../x.js", "/etc/x.js", "web/nothing.js", "a\x00b.js"])
def test_odd_names_are_ignored(web, name):
    assert unused.tested_only(web, [name], ["web/app.js"]) == []


def _write(path, content):
    return ModelReply(tool_calls=[{"name": "fs_write", "arguments": {"path": path, "content": content}}])


def _patch(path, old, new):
    return ModelReply(tool_calls=[{"name": "fs_patch", "arguments": {"path": path, "old": old, "new": new}}])


def _run(tmp_path, *more):
    runtime, fake, workspace, _s, _b = make_runtime(
        tmp_path,
        [
            ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": "app.js"}}]),
            _patch("app.js", "let a = 1;", "let a = 2;"),
            _write("late.js", "export const ok = () => true;\n"),
            _write("test/late.test.mjs", 'import { ok } from "../late.js";\n'),
            ModelReply(text="All done, the tests pass."),
            *more,
        ],
        approval_timeout_s=5,
    )
    (workspace / "app.js").write_text("let a = 1;\n")
    run = runtime.start(RunRequest("fix it", str(workspace)))
    import time

    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        payload = runtime.inspect(run["run_id"])
        for item in payload["approvals"]:
            if item["status"] == "pending":
                runtime.approve(run["run_id"], item["id"], True)
        if payload["run"]["status"] in ("succeeded", "failed"):
            break
        time.sleep(0.02)
    payload = wait_for(runtime, run["run_id"], {"succeeded"})
    text = [e["data"]["text"] for e in payload["events"] if e["kind"] == "run.done"][-1]
    return text, fake


def test_the_model_is_asked_once_and_a_fix_ends_it(tmp_path):
    text, fake = _run(tmp_path, _patch("app.js", "let a = 2;", 'import { ok } from "./late.js";'), ModelReply(text="Now used."))
    asked = [m for m in fake.calls[-1]["messages"] if "Only tests load" in str(m.get("content"))]
    assert len(asked) == 1 and "late.js" in asked[0]["content"]
    assert text.startswith("Now used.") and "only its tests" not in text


def test_the_owner_is_told_when_it_stays_that_way(tmp_path):
    text, _f = _run(tmp_path, ModelReply(text="It is fine."))
    assert "`late.js` is loaded only by its tests" in text
