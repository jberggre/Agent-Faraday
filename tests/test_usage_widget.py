"""The owner's own allowance widget, read from this computer only, and never trusted with more than numbers."""
from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from faraday_ops import usage_widget

NOW = "2026-12-01T10:00:00+00:00"
WHEN = datetime(2026, 12, 1, 10, 5, tzinfo=UTC)
PAYLOAD = {
    "app": "CodeMode", "version": 2, "generated_at": NOW,
    "providers": [
        {"provider_id": "copilot", "label": "GitHub Copilot", "plan": "Pro", "error": "", "hint": "", "captured_at": NOW,
         "from_cache": False, "windows": [{"label": "Premium requests", "percent": 100.0, "resets_at": "2027-01-01T00:00:00+00:00", "unlimited": False}]},
        {"provider_id": "antigravity", "label": "Antigravity", "plan": "", "error": "", "hint": "", "captured_at": NOW,
         "from_cache": True, "windows": [{"label": "5-hour", "percent": 20.0}, {"label": "Week", "percent": 64.5}]},
        {"provider_id": "claude", "label": "Claude", "plan": "", "error": "sign in again", "hint": "x", "windows": []},
        {"provider_id": "cursor", "label": "Cursor", "error": "", "captured_at": NOW, "windows": [{"label": "All", "unlimited": True}]},
    ],
}


@pytest.fixture
def widget():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, dict(self.headers)))
            status, body = reply[0]
            self.send_response(status)
            for key, value in extra.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    seen, extra, reply = [], {}, [(200, json.dumps(PAYLOAD).encode())]
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    usage_widget.reset()
    yield f"http://127.0.0.1:{server.server_port}/usage.json", seen, reply, extra
    server.shutdown()
    server.server_close()
    usage_widget.reset()


def cfg(url, **more):
    return {"usage_widget": {"enabled": True, "url": url, **more}}


def test_off_unless_asked_for(widget):
    url, seen, _reply, _extra = widget
    for setting in ({}, {"usage_widget": {"url": url}}, {"usage_widget": {"enabled": "yes", "url": url}}):
        # The widget's page is never asked; the built-in monitor answers instead.
        assert usage_widget.read(setting) == {"ok": False, "reason": "not checked yet", "rows": [], "source": "built-in"}
        off = {**setting, "usage_monitor": {"enabled": False}}
        assert usage_widget.read(off) == {"ok": False, "reason": "off", "rows": []}
    assert seen == []


def test_what_is_left_in_words_and_numbers(widget):
    url, seen, _reply, _extra = widget
    got = usage_widget.read(cfg(url))
    assert got["ok"] is True and [row["id"] for row in got["rows"]] == ["copilot", "antigravity", "claude", "cursor"]
    copilot, antigravity, claude, cursor = got["rows"]
    assert (copilot["name"], copilot["used_percent"], copilot["resets_at"]) == ("GitHub Copilot", 100.0, "2027-01-01T00:00:00+00:00")
    assert (antigravity["used_percent"], antigravity["window"], antigravity["old"]) == (64.5, "Week", True)
    assert (claude["used_percent"], claude["problem"]) == (None, "sign in again")
    assert (cursor["used_percent"], cursor["unlimited"]) == (None, True)
    assert [path for path, _ in seen] == ["/usage.json"]
    assert not {"Authorization", "Cookie"} & set(seen[0][1])


def test_it_is_asked_at_most_once_a_minute(widget, monkeypatch):
    url, seen, _reply, _extra = widget
    now = [1000.0]
    monkeypatch.setattr(usage_widget.time, "monotonic", lambda: now[0])
    usage_widget.read(cfg(url))
    usage_widget.read(cfg(url))
    assert len(seen) == 1
    now[0] += 61
    usage_widget.read(cfg(url))
    assert len(seen) == 2


@pytest.mark.parametrize(
    "url",
    ["http://example.com/usage.json", "https://127.0.0.1/usage.json", "http://127.0.0.1.example.com/", "file:///etc/passwd",
     "http://user@127.0.0.1:1/usage.json", "http://localhost.example.com/", "", None, "http://[::2]/", "http://0.0.0.0/"],
)
def test_only_this_computer_is_asked(url):
    usage_widget.reset()
    assert usage_widget.read(cfg(url))["reason"] == "the address must be on this computer"


@pytest.mark.parametrize(
    "body",
    [b"", b"not json", b"[]", b"{}", json.dumps({**PAYLOAD, "app": "Other"}).encode(), b"x" * 1_100_000,
     json.dumps({"app": "CodeMode", "providers": "many"}).encode()],
)
def test_an_odd_answer_is_not_numbers(widget, body):
    url, _seen, reply, _extra = widget
    reply[0] = (200, body)
    got = usage_widget.read(cfg(url))
    assert got["ok"] is False and got["rows"] == [] and got["reason"]


def test_a_redirect_is_not_followed(widget):
    url, seen, reply, extra = widget
    reply[0], extra["Location"] = (302, b""), "http://example.com/"
    assert usage_widget.read(cfg(url))["ok"] is False and len(seen) == 1


def test_not_running_is_said_plainly():
    usage_widget.reset()
    assert usage_widget.read(cfg("http://127.0.0.1:9/usage.json"))["reason"] == "the widget is not answering"


@pytest.mark.parametrize(
    "window", [{"percent": "100"}, {"percent": True}, {"percent": float("nan")}, {"percent": -5}, {"percent": 1e9}, None, "x", {}]
)
def test_numbers_that_are_not_percentages_are_not_used(widget, window):
    url, _seen, reply, _extra = widget
    provider = {**PAYLOAD["providers"][0], "windows": [window]}
    reply[0] = (200, json.dumps({**PAYLOAD, "providers": [provider, None, {"provider_id": 5}]}).encode())
    rows = usage_widget.read(cfg(url))["rows"]
    assert [row["id"] for row in rows] == ["copilot"] and rows[0]["used_percent"] is None


def test_text_is_cut_and_cleaned(widget):
    url, _seen, reply, _extra = widget
    provider = {**PAYLOAD["providers"][0], "label": "A\x1b[2J\n" + "b" * 500, "error": "e" * 900}
    reply[0] = (200, json.dumps({**PAYLOAD, "providers": [provider] * 60}).encode())
    rows = usage_widget.read(cfg(url))["rows"]
    assert len(rows) <= 20 and len(rows[0]["name"]) <= 60 and "\x1b" not in rows[0]["name"] and len(rows[0]["problem"]) <= 200


def test_who_has_nothing_left_until_when(widget):
    url, _seen, _reply, _extra = widget
    assert usage_widget.spent(cfg(url), now=WHEN) == {"copilot": "GitHub Copilot: Premium requests is used up until 2027-01-01"}


@pytest.mark.parametrize("change", [{"from_cache": True}, {"captured_at": "2020-01-01T00:00:00+00:00"}, {"error": "x"}])
def test_an_old_or_broken_reading_spends_nobody(widget, change):
    url, _seen, reply, _extra = widget
    reply[0] = (200, json.dumps({**PAYLOAD, "providers": [{**PAYLOAD["providers"][0], **change}]}).encode())
    assert usage_widget.spent(cfg(url), now=WHEN) == {}


def test_a_window_that_has_reset_since_spends_nobody(widget):
    url, _seen, reply, _extra = widget
    provider = {**PAYLOAD["providers"][0], "windows": [{"label": "Day", "percent": 100, "resets_at": "2026-01-01T00:00:00+00:00"}]}
    reply[0] = (200, json.dumps({**PAYLOAD, "providers": [provider]}).encode())
    assert usage_widget.spent(cfg(url), now=WHEN) == {}


def test_a_spent_helper_is_tried_last_and_the_reason_is_kept(widget, monkeypatch, tmp_path):
    from faraday_ops import offload

    url, _seen, _reply, _extra = widget
    names, reasons = offload.apply_policy(
        {**cfg(url), "offload": {"policy": {"enabled": True}}}, ["copilot", "antigravity", "gemini"], log_dir=tmp_path / "logs", now=WHEN
    )
    assert names == ["antigravity", "gemini", "copilot"] and "used up" in reasons["copilot"]


def test_it_is_among_the_quotas_the_app_shows(widget, tmp_path):
    from faraday_ops.workbench import WorkbenchStore
    from faraday_ops.workbench.service import WorkbenchService

    url, _seen, _reply, _extra = widget
    store = WorkbenchStore(tmp_path / "wb.db")
    store.migrate()
    shown = WorkbenchService(cfg(url), store=store).quotas()["allowance"]
    assert shown["ok"] is True and shown["rows"][0]["id"] == "copilot"


def test_numbers_and_routing_share_one_reading(widget):
    url, seen, _reply, _extra = widget
    usage_widget.spent(cfg(url), now=WHEN)
    usage_widget.read(cfg(url))
    usage_widget.spent(cfg(url), now=WHEN)
    assert len(seen) == 1


def test_the_default_address_is_the_widgets_own(monkeypatch):
    asked = []
    monkeypatch.setattr(usage_widget, "_fetch", lambda url: asked.append(url) or b"{}")
    usage_widget.reset()
    usage_widget.read({"usage_widget": {"enabled": True}})
    assert asked == ["http://127.0.0.1:8787/usage.json"]


def test_a_web_proxy_never_sees_it(widget, monkeypatch):
    url, seen, _reply, _extra = widget
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9/")
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    assert usage_widget.read(cfg(url))["ok"] is True and len(seen) == 1


def test_too_much_is_refused_even_when_it_is_valid(widget):
    url, _seen, reply, _extra = widget
    reply[0] = (200, json.dumps({**PAYLOAD, "padding": "x" * 1_100_000}).encode())
    assert usage_widget.read(cfg(url))["ok"] is False


@pytest.mark.parametrize("when", ["2026-12-01T10:00:00", "yesterday", 5, None])
def test_a_time_it_cannot_compare_spends_nobody_and_breaks_nothing(widget, when):
    url, _seen, reply, _extra = widget
    provider = {**PAYLOAD["providers"][0], "captured_at": when}
    reply[0] = (200, json.dumps({**PAYLOAD, "providers": [provider]}).encode())
    assert usage_widget.spent(cfg(url), now=WHEN) in ({}, {"copilot": "GitHub Copilot: Premium requests is used up until 2027-01-01"})
    if when != "2026-12-01T10:00:00":
        usage_widget.reset()
        assert usage_widget.spent(cfg(url), now=WHEN) == {}


def test_the_window_name_is_cleaned_too(widget):
    url, _seen, reply, _extra = widget
    provider = {**PAYLOAD["providers"][0], "windows": [{"label": "W\x1b[2J" + "w" * 300, "percent": 100}]}
    reply[0] = (200, json.dumps({**PAYLOAD, "providers": [provider]}).encode())
    said = usage_widget.spent(cfg(url), now=WHEN)["copilot"]
    assert "\x1b" not in said and len(said) < 180


@pytest.mark.parametrize("names", [["copilot"], ["copilot", "copilot-review"]])
def test_when_only_spent_helpers_are_left_they_are_still_offered_with_the_reason(widget, tmp_path, names):
    from faraday_ops import offload

    url, _seen, _reply, _extra = widget
    got, reasons = offload.apply_policy({**cfg(url), "offload": {"policy": {"enabled": True}}}, names, log_dir=tmp_path / "logs", now=WHEN)
    assert got == names and all("used up" in reasons[name] for name in names)


@pytest.mark.parametrize("later", [timedelta(hours=2), timedelta(days=7), timedelta(hours=-2)])
def test_a_widget_that_stopped_updating_spends_nobody(widget, later):
    url, _seen, _reply, _extra = widget
    assert usage_widget.spent(cfg(url), now=WHEN + later) == {}


def test_a_limit_that_has_reset_by_now_spends_nobody(widget):
    url, _seen, reply, _extra = widget
    provider = {**PAYLOAD["providers"][0], "windows": [{"label": "Hour", "percent": 100, "resets_at": "2026-12-01T10:03:00+00:00"}]}
    reply[0] = (200, json.dumps({**PAYLOAD, "providers": [provider]}).encode())
    assert usage_widget.spent(cfg(url), now=WHEN) == {}


def test_the_helper_check_says_what_is_left_and_what_is_old(widget, monkeypatch, tmp_path):
    from faraday_ops import offload

    url, _seen, reply, _extra = widget
    monkeypatch.setattr(offload, "providers", lambda _cfg: {})
    found = offload.doctor({**cfg(url), "data_dir": str(tmp_path)})["allowance"]
    assert "GitHub Copilot: 100% used (Premium requests)" in found[0]
    assert any(line.startswith("Antigravity: 64.5% used (Week), an old reading") for line in found)
    assert any("sign in again" in line for line in found)
    usage_widget.reset()
    reply[0] = (500, b"")
    assert offload.doctor({**cfg(url), "data_dir": str(tmp_path)})["allowance"] == ["usage widget: the widget is not answering"]
    assert offload.doctor({"data_dir": str(tmp_path)})["allowance"] == []


def test_a_window_with_only_used_and_limit_still_gives_a_percent(widget):
    """CodeMode sends `percent: null` with `used` and `limit` for request-count windows (measured against its own
    snapshot code, 2026-12-04); that used to read as 'not known'."""
    url, _seen, reply, _extra = widget
    reply[0] = (200, json.dumps({
        "app": "CodeMode", "version": 2, "generated_at": NOW,
        "providers": [{"provider_id": "copilot", "label": "GitHub Copilot", "captured_at": NOW, "from_cache": False,
                       "windows": [{"label": "Premium requests", "percent": None, "used": 120, "limit": 300,
                                    "resets_at": "2027-01-01T00:00:00+00:00"}]}],
    }).encode())
    rows = usage_widget.read(cfg(url))["rows"]
    assert rows[0]["used_percent"] == 40.0
