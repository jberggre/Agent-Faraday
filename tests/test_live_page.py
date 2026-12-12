from __future__ import annotations

import re
from pathlib import Path

from tests.test_workbench_host import _request


pytest_plugins = ("tests.test_workbench_host",)


WORKBENCH = Path(__file__).resolve().parents[1] / "web" / "workbench"


def test_live_page_uses_the_app_owner_gate_and_is_served_as_html(served, app_root):
    (app_root / "live.html").write_text(
        '<!doctype html><html><body><main id="faraday-live"></main></body></html>',
        encoding="utf-8",
    )
    instance, _ = served

    status, _, _ = _request(instance.port, "GET", "/faraday/live.html")
    assert status == 403

    status, headers, body = _request(
        instance.port, "GET", "/faraday/live.html", cookie=instance.session
    )
    assert status == 200
    assert headers["content-type"].startswith("text/html")
    assert b'id="faraday-live"' in body


def test_live_page_references_only_local_assets():
    page = (WORKBENCH / "live.html").read_text(encoding="utf-8")
    stylesheet = re.search(r'<link[^>]+href="([^"]+)"', page)
    script = re.search(r'<script type="module"[^>]+src="([^"]+)"', page)
    assert stylesheet and script
    assert stylesheet.group(1).startswith("/faraday/assets/")
    assert script.group(1).startswith("/faraday/assets/")
    # The saved-settings snapshot is the one script the host writes, not a bundle file.
    for src in re.findall(r'<script[^>]+src="([^"]+)"', page):
        assert src.startswith("/faraday/assets/") or src == "/faraday/ui-state-snapshot.js"
    assert not re.search(r"https?://", page, re.IGNORECASE)

    for asset in (stylesheet.group(1), script.group(1)):
        relative = asset.removeprefix("/faraday/assets/")
        assert (WORKBENCH / relative).is_file()

    modules = re.findall(r'<script type="module"[^>]+src="([^"]+)"', page)
    pending = [WORKBENCH / src.removeprefix("/faraday/assets/") for src in modules]
    visited = set()
    while pending:
        source = pending.pop()
        if source in visited:
            continue
        visited.add(source)
        text = source.read_text(encoding="utf-8")
        # A placeholder may show an address; loading from one is what must not happen.
        assert not re.search(r"""(?:src=|href=|fetch\(|import\(|from\s|url\(|new \w+\()\s*["'`]https?://""", text, re.IGNORECASE)
        for imported in re.findall(r"""(?:from\s*|import\s*)["']([^"']+)["']""", text):
            assert imported.startswith(".")
            dependency = (source.parent / imported).resolve()
            assert dependency.is_relative_to(WORKBENCH.resolve())
            assert dependency.is_file()
            pending.append(dependency)


def test_live_page_launch_nonce_grants_session_and_preserves_node_query(served, app_root):
    (app_root / "live.html").write_text(
        '<!doctype html><html><body><main id="faraday-live"></main></body></html>',
        encoding="utf-8",
    )
    instance, _ = served

    status, headers, _ = _request(
        instance.port, "GET", f"/faraday/live.html?node=1&k={instance.nonce}"
    )

    assert status == 302
    assert headers["location"] == "/faraday/live.html?node=1"
    assert "httponly" in headers["set-cookie"].lower()
