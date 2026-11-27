"""Tools at parity with flagship harnesses: glob, multi-edit, forgiving patches,
read-before-write, diagnostics after an edit, a todo list and web fetch."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from faraday_ops import session
from faraday_ops.workbench.tools import ToolContext, ToolRegistry


@pytest.fixture
def root(tmp_path: Path) -> Path:
    path = tmp_path / "work"
    path.mkdir()
    return path


def ctx_for(root: Path) -> ToolContext:
    return ToolContext(root, session.Session(perms="manual"))


def test_glob_finds_files_and_skips_vendored_dirs(root: Path) -> None:
    (root / "pkg").mkdir()
    (root / "pkg" / "a.py").write_text("", encoding="utf-8")
    (root / "b.py").write_text("", encoding="utf-8")
    (root / "node_modules").mkdir()
    (root / "node_modules" / "c.py").write_text("", encoding="utf-8")
    result = ToolRegistry().call("fs_glob", {"pattern": "**/*.py"}, ctx_for(root))
    assert result.ok
    assert result.output.splitlines() == ["b.py", "pkg/a.py"]


def test_a_file_must_be_read_before_it_is_changed(root: Path) -> None:
    (root / "x.py").write_text("a = 1\n", encoding="utf-8")
    registry, ctx = ToolRegistry(), ctx_for(root)
    refused = registry.call("fs_patch", {"path": "x.py", "old": "1", "new": "2"}, ctx)
    assert not refused.ok and "read x.py" in refused.error
    assert registry.call("fs_read", {"path": "x.py"}, ctx).ok
    assert registry.call("fs_patch", {"path": "x.py", "old": "1", "new": "2"}, ctx).ok


def test_a_file_changed_since_it_was_read_is_refused(root: Path) -> None:
    (root / "x.py").write_text("a = 1\n", encoding="utf-8")
    registry, ctx = ToolRegistry(), ctx_for(root)
    registry.call("fs_read", {"path": "x.py"}, ctx)
    (root / "x.py").write_text("a = 5\n", encoding="utf-8")
    refused = registry.call("fs_write", {"path": "x.py", "content": "b = 2\n"}, ctx)
    assert not refused.ok and "changed since" in refused.error


def test_a_new_file_needs_no_read(root: Path) -> None:
    assert ToolRegistry().call("fs_write", {"path": "new.txt", "content": "hi\n"}, ctx_for(root)).ok


def test_patch_tolerates_indentation_and_trailing_space(root: Path) -> None:
    source = "def f():\n    if x:   \n        return 1\n"
    (root / "m.py").write_text(source, encoding="utf-8")
    registry, ctx = ToolRegistry(), ctx_for(root)
    registry.call("fs_read", {"path": "m.py"}, ctx)
    result = registry.call(
        "fs_patch",
        {"path": "m.py", "old": "if x:\n    return 1", "new": "if x:\n    return 2"},
        ctx,
    )
    assert result.ok, result.error
    assert (root / "m.py").read_text(encoding="utf-8") == "def f():\n    if x:\n        return 2\n"


def test_an_ambiguous_fuzzy_match_is_refused(root: Path) -> None:
    (root / "m.py").write_text("  a = 1\n    a = 1\n", encoding="utf-8")
    registry, ctx = ToolRegistry(), ctx_for(root)
    registry.call("fs_read", {"path": "m.py"}, ctx)
    result = registry.call("fs_patch", {"path": "m.py", "old": "a = 1", "new": "a = 2"}, ctx)
    assert not result.ok and "2" in result.error


def test_multi_edit_is_all_or_nothing(root: Path) -> None:
    (root / "m.py").write_text("one\ntwo\nthree\n", encoding="utf-8")
    registry, ctx = ToolRegistry(), ctx_for(root)
    registry.call("fs_read", {"path": "m.py"}, ctx)
    good = registry.call(
        "fs_multi_edit",
        {"path": "m.py", "edits": [{"old": "one", "new": "1"}, {"old": "three", "new": "3"}]},
        ctx,
    )
    assert good.ok, good.error
    assert (root / "m.py").read_text(encoding="utf-8") == "1\ntwo\n3\n"
    bad = registry.call(
        "fs_multi_edit",
        {"path": "m.py", "edits": [{"old": "two", "new": "2"}, {"old": "missing", "new": "x"}]},
        ctx,
    )
    assert not bad.ok
    assert (root / "m.py").read_text(encoding="utf-8") == "1\ntwo\n3\n"


def test_multi_edit_previews_as_a_write(root: Path) -> None:
    (root / "m.py").write_text("one\n", encoding="utf-8")
    registry, ctx = ToolRegistry(), ctx_for(root)
    registry.call("fs_read", {"path": "m.py"}, ctx)
    preview = registry.preview("fs_multi_edit", {"path": "m.py", "edits": [{"old": "one", "new": "1"}]}, ctx)
    assert preview.action == "write" and "+1" in preview.diff


def test_an_edit_that_breaks_python_reports_it(root: Path) -> None:
    result = ToolRegistry().call("fs_write", {"path": "bad.py", "content": "def f(:\n"}, ctx_for(root))
    assert result.ok
    assert "diagnostics" in result.output and "bad.py" in result.output


def test_a_clean_edit_reports_no_diagnostics(root: Path) -> None:
    result = ToolRegistry().call("fs_write", {"path": "ok.py", "content": "x = 1\n"}, ctx_for(root))
    assert result.ok and "diagnostics" not in result.output


def test_todo_write_keeps_a_visible_list(root: Path) -> None:
    registry, ctx = ToolRegistry(), ctx_for(root)
    result = registry.call(
        "todo_write",
        {"items": [{"content": "read code", "status": "completed"}, {"content": "fix bug", "status": "in_progress"}]},
        ctx,
    )
    assert result.ok
    assert "[x] read code" in result.output and "[>] fix bug" in result.output
    assert registry.spec("todo_write").kind == "read"
    assert result.data["todos"][1]["status"] == "in_progress"


class _Page(BaseHTTPRequestHandler):
    def log_message(self, *args):
        del args

    def do_GET(self):
        body = b"<html><head><script>var x=1;</script><style>p{}</style></head><body><h1>Title</h1><p>Hello &amp; welcome</p></body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body)


def test_web_fetch_returns_readable_text_and_needs_approval(root: Path) -> None:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Page)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        registry = ToolRegistry()
        assert registry.spec("web_fetch").kind == "network"
        url = f"http://127.0.0.1:{httpd.server_address[1]}/"
        # A local test server is private, so this test opts in explicitly.
        ctx = ToolContext(root, session.Session(perms="manual"), cfg={"workbench": {"runtime": {"web_fetch_allow_private": True}}})
        result = registry.call("web_fetch", {"url": url}, ctx)
    finally:
        httpd.shutdown()
    assert result.ok, result.error
    assert "Title" in result.output and "Hello & welcome" in result.output
    assert "var x" not in result.output


def test_web_fetch_refuses_other_schemes(root: Path) -> None:
    result = ToolRegistry().call("web_fetch", {"url": "file:///etc/passwd"}, ctx_for(root))
    assert not result.ok


def test_fuzzy_patch_refuses_inconsistent_indentation(root: Path) -> None:
    (root / "c.yaml").write_text("a:\n  b:\n    c: 1\n  d: 2\n", encoding="utf-8")
    registry, ctx = ToolRegistry(), ctx_for(root)
    registry.call("fs_read", {"path": "c.yaml"}, ctx)
    # The model stripped the first line's indent but kept the rest: the
    # per-line offsets disagree, so no single shift is right.
    result = registry.call("fs_patch", {"path": "c.yaml", "old": "b: \n    c: 1\n  d: 2", "new": "b: \n    c: 5\n  d: 2"}, ctx)
    text = (root / "c.yaml").read_text()
    # Either refused, or applied with every line's indentation preserved.
    assert (not result.ok and text == "a:\n  b:\n    c: 1\n  d: 2\n") or text == "a:\n  b:\n    c: 5\n  d: 2\n", text


def test_fuzzy_patch_shifts_a_uniformly_dedented_block(root: Path) -> None:
    (root / "m.py").write_text("class A:\n    def f(self):\n        return 1\n", encoding="utf-8")
    registry, ctx = ToolRegistry(), ctx_for(root)
    registry.call("fs_read", {"path": "m.py"}, ctx)
    result = registry.call("fs_patch", {"path": "m.py", "old": "def f(self):\n    return 1", "new": "def f(self):\n    if True:\n        return 2"}, ctx)
    assert result.ok, result.error
    assert (root / "m.py").read_text() == "class A:\n    def f(self):\n        if True:\n            return 2\n"


def test_fuzzy_patch_keeps_crlf_line_endings(root: Path) -> None:
    (root / "w.txt").write_bytes(b"one  \r\ntwo\r\nthree\r\n")
    registry, ctx = ToolRegistry(), ctx_for(root)
    registry.call("fs_read", {"path": "w.txt"}, ctx)
    assert registry.call("fs_patch", {"path": "w.txt", "old": "one\ntwo", "new": "ONE\nTWO"}, ctx).ok
    assert (root / "w.txt").read_bytes() == b"ONE\r\nTWO\r\nthree\r\n"


def test_a_truncated_read_does_not_license_a_whole_file_write(root: Path) -> None:
    (root / "big.txt").write_text("line\n" * 20_000, encoding="utf-8")
    registry, ctx = ToolRegistry(), ctx_for(root)
    read = registry.call("fs_read", {"path": "big.txt"}, ctx)
    assert read.truncated
    refused = registry.call("fs_write", {"path": "big.txt", "content": "short\n"}, ctx)
    assert not refused.ok and "whole file" in refused.error


def test_reads_can_page_through_a_file_by_line(root: Path) -> None:
    (root / "n.txt").write_text("".join(f"{i}\n" for i in range(1, 101)), encoding="utf-8")
    result = ToolRegistry().call("fs_read", {"path": "n.txt", "offset": 10, "limit": 3}, ctx_for(root))
    assert result.output == "10\n11\n12\n"
    assert result.data["total_lines"] == 100


def test_web_fetch_refuses_private_addresses_by_default(root: Path) -> None:
    for url in ("http://127.0.0.1:9/", "http://localhost:11434/api/tags", "http://169.254.169.254/latest/", "http://10.0.0.1/"):
        result = ToolRegistry().call("web_fetch", {"url": url}, ctx_for(root))
        assert not result.ok and "private" in result.error, (url, result.error)
