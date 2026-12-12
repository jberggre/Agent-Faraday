"""The App's settings survive closing and reopening Faraday.

The App keeps its choices in browser storage, which is keyed by origin. The
host binds a new port each launch, so the host keeps a copy of those settings
in the Faraday home and hands it back to the page on the next launch.
"""
from __future__ import annotations

import http.client
import json
from pathlib import Path

import pytest

from faraday_ops.workbench import host as host_mod
from faraday_ops.workbench import ui_state

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "globalThis.__FARADAY_UI_STATE__ = "


def _request(port, method, path, *, cookie=None, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    sent = {"Host": f"127.0.0.1:{port}"}
    if cookie:
        sent["Cookie"] = f"{host_mod.COOKIE_NAME}={cookie}"
    if headers:
        sent.update(headers)
    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        sent.setdefault("Content-Type", "application/json")
    conn.request(method, path, body=data, headers=sent)
    response = conn.getresponse()
    payload = response.read()
    out = {name.lower(): value for name, value in response.getheaders()}
    conn.close()
    return response.status, out, payload


def _open(host):
    """Follow the launch link like the browser does and return the session cookie."""
    host.start()
    status, headers, _ = _request(host.port, "GET", f"/faraday/?k={host.nonce}")
    assert status == 302
    return headers["set-cookie"].split(";", 1)[0].split("=", 1)[1]


def _snapshot(port, cookie):
    status, headers, body = _request(port, "GET", host_mod.UI_STATE_SCRIPT, cookie=cookie)
    assert status == 200
    assert headers["content-type"].startswith("text/javascript")
    text = body.decode()
    assert text.startswith(PREFIX) and text.endswith(";\n")
    return json.loads(text[len(PREFIX):-2])


def _save(port, cookie, changes, *, origin=True):
    headers = {"Origin": f"http://127.0.0.1:{port}"} if origin else {}
    return _request(
        port, "PUT", host_mod.UI_STATE_ROUTE, cookie=cookie, body={"changes": changes}, headers=headers
    )


@pytest.fixture()
def make_host(tmp_path):
    made = []
    state_file = tmp_path / "state" / "app-ui-state.json"

    def make():
        host = host_mod.WorkbenchHost(
            app_root=ROOT / "web" / "workbench",
            socket_path=tmp_path / "no-control.sock",
            token_path=tmp_path / "no-control.token",
            ui_state_path=state_file,
        )
        made.append(host)
        return host

    yield make, state_file
    for host in made:
        host.close()


def test_a_setting_changed_before_a_restart_is_there_after_it(make_host) -> None:
    make, state_file = make_host
    first = make()
    cookie = _open(first)
    assert _snapshot(first.port, cookie) == {"saved": False, "items": {}}
    theme = json.dumps({"theme": "nebula-light", "sidebarOpen": False})
    status, _, body = _save(first.port, cookie, {"faraday.app.ui.v1": theme, "faraday-node-mode": "1"})
    assert status == 200, body
    first.close()

    # A new launch binds a new port, where the browser hands the page an empty storage.
    second = make()
    cookie = _open(second)
    assert _snapshot(second.port, cookie) == {
        "saved": True,
        "items": {"faraday-node-mode": "1", "faraday.app.ui.v1": theme},
    }
    assert state_file.is_file()


def test_a_setting_removed_before_a_restart_stays_removed(make_host) -> None:
    make, _ = make_host
    first = make()
    cookie = _open(first)
    _save(first.port, cookie, {"faraday.live.face": "nebula", "faraday.live.palette": "{}"})
    _save(first.port, cookie, {"faraday.live.face": None})
    first.close()

    second = make()
    cookie = _open(second)
    assert _snapshot(second.port, cookie)["items"] == {"faraday.live.palette": "{}"}


def test_the_snapshot_and_the_save_are_owner_only(make_host) -> None:
    make, state_file = make_host
    host = make()
    _open(host)
    status, _, _ = _request(host.port, "GET", host_mod.UI_STATE_SCRIPT)
    assert status == 403
    status, _, _ = _save(host.port, None, {"faraday.app.ui.v1": "{}"})
    assert status == 403
    assert not state_file.exists()


@pytest.mark.parametrize("site", ["same-site", "cross-site"])
def test_another_page_cannot_load_the_snapshot_as_a_script(make_host, site) -> None:
    # SameSite ignores ports, so a page on another 127.0.0.1 port sends the owner's cookie
    # with a <script src> to the snapshot and could read the saved settings from the global.
    make, _ = make_host
    host = make()
    cookie = _open(host)
    _save(host.port, cookie, {"faraday.app.ui.v1": '{"theme":"dark"}'})
    status, _, body = _request(
        host.port, "GET", host_mod.UI_STATE_SCRIPT, cookie=cookie, headers={"Sec-Fetch-Site": site}
    )
    assert status == 403
    assert b"dark" not in body
    status, _, _ = _request(
        host.port, "GET", host_mod.UI_STATE_SCRIPT, cookie=cookie, headers={"Sec-Fetch-Site": "same-origin"}
    )
    assert status == 200


def test_a_cross_origin_save_is_refused(make_host) -> None:
    make, state_file = make_host
    host = make()
    cookie = _open(host)
    status, _, _ = _request(
        host.port,
        "PUT",
        host_mod.UI_STATE_ROUTE,
        cookie=cookie,
        body={"changes": {"faraday.app.ui.v1": "{}"}},
        headers={"Origin": "http://127.0.0.1:1"},
    )
    assert status == 403
    status, _, _ = _save(host.port, cookie, {"faraday.app.ui.v1": "{}"}, origin=False)
    assert status == 403
    assert not state_file.exists()


@pytest.mark.parametrize(
    ("body", "ctype", "status"),
    [
        (b"not json", "application/json", 400),
        (b'{"changes": {"theme": "dark"}}', "application/json", 400),
        (b'{"changes": {"faraday.app.ui.v1": 3}}', "application/json", 400),
        (b'{"changes": []}', "application/json", 400),
        (b'{"changes": {"faraday.app.ui.v1": "{}"}}', "text/plain", 415),
    ],
)
def test_a_bad_save_is_refused_and_keeps_nothing(make_host, body, ctype, status) -> None:
    make, state_file = make_host
    host = make()
    cookie = _open(host)
    got, _, _ = _request(
        host.port,
        "PUT",
        host_mod.UI_STATE_ROUTE,
        cookie=cookie,
        body=body,
        headers={"Origin": f"http://127.0.0.1:{host.port}", "Content-Type": ctype},
    )
    assert got == status
    assert not state_file.exists()


def test_the_snapshot_cannot_end_its_script_element(tmp_path) -> None:
    target = tmp_path / "ui.json"
    ui_state.apply_changes({"faraday.app.ui.v1": '</script><script>alert(1)</script>&'}, target)
    script = ui_state.snapshot_script(target).decode()
    assert "</script>" not in script and "<" not in script and "&" not in script
    assert json.loads(script[len(PREFIX):-2])["items"]["faraday.app.ui.v1"].startswith("</script>")


def test_the_store_keeps_only_app_keys_within_limits(tmp_path) -> None:
    target = tmp_path / "ui.json"
    with pytest.raises(ui_state.UiStateError):
        ui_state.apply_changes({"theme": "dark"}, target)
    with pytest.raises(ui_state.UiStateError):
        ui_state.apply_changes({"faraday.x": "y" * (ui_state.MAX_VALUE_CHARS + 1)}, target)
    with pytest.raises(ui_state.UiStateError):
        ui_state.apply_changes({f"faraday.k{i}": "v" for i in range(ui_state.MAX_KEYS + 1)}, target)
    assert not target.exists()
    # Keys written into the file by hand that the App does not own are ignored.
    target.write_text(json.dumps({"items": {"theme": "dark", "faraday.ok": "1", "faraday.n": 2}}))
    assert ui_state.load(target) == {"saved": True, "items": {"faraday.ok": "1"}}


def test_a_broken_file_lets_the_browser_copy_win(tmp_path) -> None:
    target = tmp_path / "ui.json"
    target.write_text("{not json")
    assert ui_state.load(target) == {"saved": False, "items": {}}
    ui_state.apply_changes({"faraday.app.ui.v1": "{}"}, target)
    assert ui_state.load(target) == {"saved": True, "items": {"faraday.app.ui.v1": "{}"}}


def test_the_default_file_is_in_the_faraday_home(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("FARADAY_HOME", str(tmp_path / "home"))
    assert ui_state.default_path() == tmp_path / "home" / "state" / "app-ui-state.json"


@pytest.mark.parametrize(("page", "first_module"), [("app.html", "app-main.js"), ("live.html", "live/node.js")])
def test_the_app_pages_load_the_saved_settings_before_their_own_scripts(page, first_module) -> None:
    html = (ROOT / "web" / "workbench" / page).read_text(encoding="utf-8")
    snapshot = html.index('<script src="/faraday/ui-state-snapshot.js"></script>')
    mirror = html.index('<script type="module" src="/faraday/assets/ui-state.js"></script>')
    own = html.index(f'src="/faraday/assets/{first_module}"')
    assert snapshot < mirror < own
