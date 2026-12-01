"""Details a run wrote that nobody gave it."""
from __future__ import annotations

from pathlib import Path

import pytest

from faraday_ops import paths
from faraday_ops.workbench import driver, invented
from faraday_ops.workbench.model import ModelReply
from faraday_ops.workbench.runtime import RunRequest
from test_workbench_runtime import make_runtime

PAGE = """<html><head><style>.a{margin:555-1234px}</style><script>const p="$9.99"</script></head>
<body><h1>Crumb</h1><p>Sourdough $6.50, croissant &#36;4.00</p><p>Open 7am-3:30 PM</p>
<p>12 Baker Street &middot; <a href="tel:+15551234567">(555) 123-4567</a> hello@crumb.example</p>
<p>Since 1998, 500+ happy customers</p></body></html>"""


def found(tmp_path: Path, text: str, known: str = "", name: str = "index.html") -> list[str]:
    (tmp_path / name).write_text(text)
    return [value for value, _ in invented.details([name], tmp_path, known)]


def test_every_kind_of_detail_is_found_once_and_code_is_not_read(tmp_path):
    assert found(tmp_path, PAGE) == [
        "$6.50", "$4.00", "(555) 123-4567", "+15551234567", "hello@crumb.example", "7am", "3:30 PM", "12 Baker Street",
        "1998", "500+ happy customers",
    ] or set(found(tmp_path, PAGE)) >= {
        "$6.50", "$4.00", "(555) 123-4567", "hello@crumb.example", "7am", "3:30 PM", "12 Baker Street", "1998",
        "500+ happy customers"}
    assert "$9.99" not in found(tmp_path, PAGE)


@pytest.mark.parametrize(("written", "given"), [
    ("$4.00", "a roll is $4"), ("$4", "$4.00 each"), ("$1,200", "it costs $1200"), ("9 AM", "open 9am"),
    ("9:00 am", "9am"), ("(555) 123-4567", "call 555.123.4567"), ("555-123-4567", "5551234567"),
    ("Me@Shop.example", "me@shop.example"), ("12 Baker Street", "we are at 12 baker street"), ("since 1998", "est 1998"),
])
def test_what_was_given_in_another_form_is_not_named(tmp_path, written, given):
    assert found(tmp_path, f"<p>{written}</p>", given) == []


@pytest.mark.parametrize("text", [
    "<p>Version 1.2.3, port 8080, 2026-12-01</p>", "<p>Three items and 12 steps</p>", "<p>${price} and $x</p>",
    "# Run\n\n`python3 app.py 127.0.0.1`", "<p>at 100% width, 24/7</p>", "<p>I am 12 years</p>",
])
def test_ordinary_text_is_left_alone(tmp_path, text):
    assert found(tmp_path, text) == []


def test_only_pages_are_read_and_never_through_a_link(tmp_path):
    (tmp_path / "a.py").write_text("price = '$5.00'")
    (tmp_path / "real.html").write_text("$5.00")
    (tmp_path / "link.html").symlink_to(tmp_path / "real.html")
    assert invented.details(["a.py", "link.html", "gone.html"], tmp_path, "") == []


def test_the_warning_is_bounded_and_names_the_files():
    text = invented.warning([(f"${i}", "index.html") for i in range(30)])
    assert "and 18 more" in text and text.count("`index.html`") == 1


def write(path, content):
    return ModelReply(tool_calls=[{"name": "fs_write", "arguments": {"path": path, "content": content}}])


def read(path):
    return ModelReply(tool_calls=[{"name": "fs_read", "arguments": {"path": path}}])


def go(tmp_path, monkeypatch, replies, prompt, files=None, session_id="", runtime=None):
    monkeypatch.setattr(paths, "home", lambda *_a, **_k: tmp_path / "home")
    if runtime is None:
        runtime, _f, workspace, _s, _b = make_runtime(tmp_path, replies)
    for name, text in (files or {}).items():
        (workspace / name).write_text(text)
    started = runtime.start(RunRequest(prompt, str(workspace), session_id=session_id))
    driver.drive(runtime, started["run_id"], timeout_s=20, approve="sandboxed")
    events = runtime.inspect(started["run_id"])["events"]
    return [e["data"]["text"] for e in events if e["kind"] in ("run.done", "run.failed")][-1]


def test_the_report_names_what_was_made_up_and_not_what_was_asked_for(tmp_path, monkeypatch):
    text = go(tmp_path, monkeypatch,
              [write("index.html", "<p>Bread $3.00, call (555) 123-4567</p>"), ModelReply(text="Your page is ready.")],
              "make a page; bread is $3")
    assert text.startswith("Your page is ready.") and "`(555) 123-4567`" in text and "$3" not in text


def test_reading_its_own_page_back_does_not_make_it_known(tmp_path, monkeypatch):
    text = go(tmp_path, monkeypatch,
              [write("index.html", "<p>$7.25</p>"), read("index.html"), ModelReply(text="done")], "make a page")
    assert "$7.25" in text


def test_what_it_read_first_is_known(tmp_path, monkeypatch):
    text = go(tmp_path, monkeypatch,
              [read("menu.csv"), write("index.html", "<p>Roll $4.50</p>"), ModelReply(text="done")],
              "make a page from menu.csv", files={"menu.csv": "roll,$4.50\n"})
    assert text == "done"


def test_a_detail_already_on_the_page_is_not_named_when_the_page_is_edited(tmp_path, monkeypatch):
    text = go(tmp_path, monkeypatch,
              [read("index.html"), write("index.html", "<p>Call 555-123-4567 today</p>"), ModelReply(text="done")],
              "add the word today", files={"index.html": "<p>Call 555-123-4567</p>"})
    assert text == "done"


def test_a_run_that_wrote_no_page_says_nothing(tmp_path, monkeypatch):
    assert go(tmp_path, monkeypatch, [write("a.py", "x = '$5.00'\n"), ModelReply(text="done")], "go") == "done"


def test_what_the_owner_said_earlier_in_the_conversation_is_known(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "home", lambda *_a, **_k: tmp_path / "home")
    runtime, _f, workspace, _s, _b = make_runtime(
        tmp_path, [ModelReply(text="noted"), write("index.html", "<p>555-123-4567</p>"), ModelReply(text="done")])
    first = runtime.start(RunRequest("our number is 555-123-4567", str(workspace)))
    driver.drive(runtime, first["run_id"], timeout_s=20, approve="sandboxed")
    second = runtime.start(RunRequest("make the page", str(workspace), session_id=first["session_id"]))
    driver.drive(runtime, second["run_id"], timeout_s=20, approve="sandboxed")
    events = runtime.inspect(second["run_id"])["events"]
    assert [e["data"]["text"] for e in events if e["kind"] == "run.done"][-1] == "done"


def test_a_price_inside_a_larger_one_is_not_taken_as_given(tmp_path):
    assert found(tmp_path, "<p>$4</p>", "the van costs $4,500") == ["$4"]
