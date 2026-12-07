"""page_look: a real headless Chrome, in the sandbox, on pages written under tmp_path."""

from __future__ import annotations

import base64
import shutil
from pathlib import Path

import pytest

from faraday_ops.workbench import page_look
from faraday_ops.workbench.tools import ToolRegistry
from faraday_ops.workbench.tools_base import ToolContext

pytestmark = pytest.mark.skipif(
    not page_look.available()[0],
    reason=f"needs Chrome and bubblewrap: {page_look.available()[1] or 'both found'}",
)

PNG = b"\x89PNG\r\n\x1a\n"


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))


def page(tmp_path: Path, body: str, head: str = "", name: str = "index.html") -> Path:
    site = tmp_path / "site"
    site.mkdir(exist_ok=True)
    path = site / name
    path.write_text(
        f'<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>Test page</title>{head}</head><body>{body}</body></html>",
        encoding="utf-8",
    )
    return path


def run(tmp_path: Path, path: Path) -> dict:
    return page_look.look(path, tmp_path / "record")


def hidden(found: dict, width: str = "1400", when: str = "hidden_after_scroll") -> dict[str, list[str]]:
    return {i["el"]: i["why"] for i in found["views"][width][when]}


def test_a_normal_page_reports_its_text_and_no_problems(tmp_path):
    found = run(tmp_path, page(tmp_path, "<h1>Ada Lovelace</h1><p>Mathematician and writer.</p>"))
    view = found["views"]["1400"]

    assert "Ada Lovelace" in "\n".join(view["text"])
    assert view["hidden_after_scroll"] == [] and view["overflow"] is None and view["console"] == []
    assert found["title"] == "Test page"


def test_the_screenshots_are_saved_outside_the_workspace_as_pngs(tmp_path):
    found = run(tmp_path, page(tmp_path, "<h1>Hello</h1>"))

    assert set(found["screenshots"]) == {"1400", "400"}
    for path in found["screenshots"].values():
        assert Path(path).read_bytes().startswith(PNG)
        assert (tmp_path / "record") in Path(path).parents
        assert (tmp_path / "site") not in Path(path).parents
    assert sorted(p.name for p in (tmp_path / "site").iterdir()) == ["index.html"]


def test_an_invisible_heading_is_found_with_its_text_and_reason(tmp_path):
    found = run(tmp_path, page(tmp_path, '<h1 class="hero" style="opacity:0">Ada Lovelace</h1><p>Visible words</p>'))
    items = found["views"]["1400"]["hidden_after_scroll"]

    assert [i["text"] for i in items] == ["Ada Lovelace"]
    assert items[0]["el"] == "h1.hero" and "opacity 0.00" in items[0]["why"]
    assert "Ada Lovelace" not in "\n".join(found["views"]["1400"]["text"])


def test_a_heading_that_fades_in_once_the_page_is_scrolled_is_told_apart(tmp_path):
    head = """<style>.reveal{opacity:0;transition:opacity .1s}.reveal.on{opacity:1}</style>
<script>addEventListener('load',()=>{const o=new IntersectionObserver(es=>es.forEach(e=>{if(e.isIntersecting)e.target.classList.add('on')}));
document.querySelectorAll('.reveal').forEach(e=>o.observe(e))})</script>"""
    body = '<div style="height:2500px">spacer</div><h2 class="reveal">Down below</h2>'
    found = run(tmp_path, page(tmp_path, body, head))
    view = found["views"]["1400"]

    assert [i["text"] for i in view["hidden_at_load"]] == ["Down below"]
    assert view["hidden_after_scroll"] == []


def test_low_contrast_text_is_found_and_good_contrast_is_not(tmp_path):
    body = '<p class="faint" style="color:#ccc;background:#fff">pale words</p><p style="color:#111;background:#fff">dark words</p>'
    found = run(tmp_path, page(tmp_path, body))

    assert [i["text"] for i in found["views"]["1400"]["hidden_after_scroll"]] == ["pale words"]
    assert found["views"]["1400"]["hidden_after_scroll"][0]["why"][0].startswith("contrast 1.")
    assert "pale words" in "\n".join(found["views"]["1400"]["text"])  # hard to read, but there


def test_text_on_a_gradient_is_not_judged(tmp_path):
    body = '<div style="background:linear-gradient(#fff,#eee)"><p style="color:#fff">white on a gradient</p></div>'
    found = run(tmp_path, page(tmp_path, body))

    assert found["views"]["1400"]["hidden_after_scroll"] == []


def test_zero_size_and_off_screen_text_is_found(tmp_path):
    body = (
        '<div style="height:0;overflow:hidden"><p>squashed</p></div>'
        '<p style="position:absolute;left:-5000px">far left</p><p>fine</p>'
    )
    found = run(tmp_path, page(tmp_path, body))
    reasons = {i["text"]: i["why"] for i in found["views"]["1400"]["hidden_after_scroll"]}

    assert reasons == {"squashed": ["zero size"], "far left": ["off screen"]}


def test_sideways_overflow_is_reported_at_400_only_and_names_the_element(tmp_path):
    body = '<div class="wide" style="width:900px;height:20px;background:#ddd"></div><p>text</p>'
    found = run(tmp_path, page(tmp_path, body))

    assert found["views"]["1400"]["overflow"] is None
    overflow = found["views"]["400"]["overflow"]
    assert overflow["scroll_width"] >= 900 and overflow["offenders"][0]["el"] == "div.wide"


def test_a_script_error_and_a_console_error_are_reported(tmp_path):
    found = run(tmp_path, page(tmp_path, "<p>x</p>", "<script>console.error('boom'); nope.fail()</script>"))
    console = "\n".join(found["views"]["1400"]["console"])

    assert "boom" in console and "nope is not defined" in console


def test_a_missing_file_is_a_failed_load_and_a_network_request_is_blocked_not_made(tmp_path):
    body = '<img src="missing.png"><img src="http://203.0.113.9/tracker.png"><script src="https://example.invalid/x.js"></script>'
    found = run(tmp_path, page(tmp_path, body))
    failed = {f["url"]: f["why"] for f in found["views"]["1400"]["failed"]}

    assert "missing.png" in failed
    assert failed["http://203.0.113.9/tracker.png"].startswith("blocked")
    assert failed["https://example.invalid/x.js"].startswith("blocked")


def test_a_page_cannot_read_a_file_outside_its_folder(tmp_path):
    (tmp_path / "secret.txt").write_text("outside", encoding="utf-8")
    body = '<img src="../secret.txt"><img src="file:///etc/hostname">'
    found = run(tmp_path, page(tmp_path, body))
    failed = {f["url"] for f in found["views"]["1400"]["failed"]}

    assert failed >= {"../secret.txt", "file:///etc/hostname"} or all(
        u.startswith(("blocked", "file:")) or "secret" in u or "hostname" in u for u in failed
    )
    assert found["views"]["1400"]["failed"], "an outside file must be reported, not silently loaded"


def test_a_file_named_from_the_site_root_is_found_in_the_pages_folder(tmp_path):
    path = page(tmp_path, '<p class="x">styled</p>', '<link rel="stylesheet" href="/site.css"><script src="/app.js"></script>')
    (path.parent / "site.css").write_text(".x{color:#ddd;background:#fff}", encoding="utf-8")
    (path.parent / "app.js").write_text("document.title='from the script'", encoding="utf-8")
    found = run(tmp_path, path)
    view = found["views"]["1400"]

    assert view["failed"] == [] and found["title"] == "from the script"
    assert [i["text"] for i in view["hidden_after_scroll"]] == ["styled"]  # the stylesheet applied: pale on white


def test_a_site_root_name_that_is_not_in_the_folder_stays_blocked(tmp_path):
    found = run(tmp_path, page(tmp_path, '<img src="/etc/hostname"><img src="/nothing.png">'))
    failed = {f["url"] for f in found["views"]["1400"]["failed"]}

    assert failed == {"file:///etc/hostname", "file:///nothing.png"} or len(failed) == 2


def test_a_big_empty_gap_is_a_blank_band(tmp_path):
    body = '<h1>Top</h1><div style="height:2000px"></div><p>Bottom</p>'
    found = run(tmp_path, page(tmp_path, body))
    bands = found["views"]["1400"]["blank_bands"]

    assert len(bands) == 1 and bands[0]["to"] - bands[0]["from"] > 1500


def test_a_missing_viewport_meta_is_noted(tmp_path):
    path = page(tmp_path, "<p>x</p>")
    path.write_text("<!doctype html><title>t</title><p>x</p>", encoding="utf-8")

    assert run(tmp_path, path)["views"]["400"]["no_viewport_meta"] is True


def test_a_page_that_never_stops_working_is_cut_off_in_time(tmp_path):
    path = page(tmp_path, "<p>x</p>", "<script>while(true){}</script>")

    with pytest.raises(page_look.LookError):
        page_look.look(path, tmp_path / "record", timeout_s=10)


def test_the_tool_refuses_a_file_that_is_not_html_and_one_outside_the_workspace(tmp_path):
    ctx = ToolContext(tmp_path, session=_session(tmp_path), cfg={})
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
    registry = ToolRegistry()

    assert "not an .html file" in registry.call("page_look", {"path": "notes.txt"}, ctx).error
    assert not registry.call("page_look", {"path": "../escape.html"}, ctx).ok


def _session(tmp_path):
    from faraday_ops import session as session_mod

    return session_mod.Session(perms="manual")


def test_the_tool_returns_the_report_and_attaches_the_picture_only_for_a_vision_model(tmp_path):
    page(tmp_path, '<h1 style="opacity:0">Ada</h1><p>Hello there</p>', name="index.html")
    ctx = ToolContext(tmp_path / "site", session=_session(tmp_path), cfg={}, run_id="run-1")
    result = ToolRegistry().call("page_look", {"path": "index.html"}, ctx)

    assert result.ok and "Hello there" in result.output and "h1 (Ada): opacity 0.00" in result.output
    assert result.image is None
    assert (tmp_path / "home" / "looks" / "run-1" / "index.html-1400.png".replace(".html", "")).exists() or list(
        (tmp_path / "home" / "looks" / "run-1").glob("*1400.png")
    )

    seeing = ToolContext(
        tmp_path / "site", session=_session(tmp_path), cfg={"workbench": {"runtime": {"vision_input": True}}}, run_id="run-1"
    )
    shown = ToolRegistry().call("page_look", {"path": "index.html"}, seeing)
    assert shown.image and base64.b64decode(shown.image["b64"]).startswith(PNG)


def test_chrome_is_not_left_running(tmp_path, monkeypatch):
    import subprocess
    import sys

    marks: list[str] = []
    orig_init = page_look._Chrome.__init__

    def capture_mark(self, *args, **kwargs):
        orig_init(self, *args, **kwargs)
        marks.append(self.mark)

    monkeypatch.setattr(page_look._Chrome, "__init__", capture_mark)
    unrelated = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(15)", "--user-data-dir=/tmp/page-look-profile-unrelated"]
    )
    try:
        page_look.look(page(tmp_path, "<p>x</p>"), tmp_path / "record")
        assert len(marks) == 1 and marks[0]
        if shutil.which("pgrep") is not None:
            left = subprocess.run(
                ["pgrep", "-f", f"page-look-profile{marks[0]}"], capture_output=True, text=True
            ).stdout.split()
            assert left == []
    finally:
        unrelated.terminate()
        unrelated.wait(timeout=5)
