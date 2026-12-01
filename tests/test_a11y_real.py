"""The real accessibility service and a real window, on a virtual display nobody sees."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NEEDS = ("xvfb-run", "Xvfb", "dbus-run-session", "xprop", "xwininfo")


def _can() -> bool:
    if any(shutil.which(name) is None for name in NEEDS):
        return False
    probe = "import gi; gi.require_version('Gtk','3.0'); gi.require_version('Atspi','2.0'); from gi.repository import Gtk, Atspi"
    # A sandbox may have the programs and still not be able to start a display: then there is nothing to test.
    starts = ["xvfb-run", "-a", "dbus-run-session", "--", "python3", "-I", "-c", probe]
    try:
        return subprocess.run(starts, capture_output=True, check=False, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


WINDOW = r"""
import gi, sys
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib
win = Gtk.Window(title="Compose"); win.set_default_size(500, 300)
box = Gtk.VBox(); win.add(box)
def entry(name, secret=False):
    e = Gtk.Entry(); e.get_accessible().set_name(name); e.set_visibility(not secret)
    if secret: e.set_input_purpose(Gtk.InputPurpose.PASSWORD)
    box.add(e); return e
to = entry("To"); entry("PIN", True)
box.add(Gtk.Label(label="just words"))
hidden = Gtk.Button(label="Hidden"); box.add(hidden)
off = Gtk.Notebook(); off.append_page(Gtk.Button(label="First tab"), Gtk.Label(label="A"))
off.append_page(Gtk.Button(label="Second tab"), Gtk.Label(label="B")); box.add(off)
box.add(Gtk.Button(label="Send"))
win.show_all(); hidden.hide(); to.grab_focus()
def ready():
    win.get_window().focus(0)  # there is no window manager here to do it
    GLib.timeout_add(600, tell); return False
def tell():
    print(win.get_window().get_xid(), flush=True); return False
gi.require_version("GdkX11", "3.0")
from gi.repository import GdkX11
GLib.timeout_add(1200, ready); GLib.timeout_add_seconds(40, Gtk.main_quit); Gtk.main()
"""

DRIVER = r"""
import json, subprocess, sys
sys.path.insert(0, sys.argv[1])
from faraday_ops import a11y
app = subprocess.Popen(["python3", "-I", "-c", sys.argv[2]], stdout=subprocess.PIPE, text=True)
try:
    window = int(app.stdout.readline())
    rows = a11y.controls(window)
    send = next((r for r in rows if r.name == "Send"), None)
    at = a11y.identify(window, send.bounds[0] + 2, send.bounds[1] + 2) if send else None
    focused = a11y.focused(window)
    show = lambda r: r and [r.role, r.name, r.editable, r.password]
    print(json.dumps({"rows": [show(r) for r in rows], "at": show(at), "focused": show(focused),
                      "other": len(a11y.controls(window + 99999))}))
finally:
    app.terminate()
"""


@pytest.mark.skipif(not _can(), reason="no virtual display with accessibility here")
def test_a_real_window_describes_its_controls(tmp_path: Path) -> None:
    done = subprocess.run(
        ["xvfb-run", "-a", "dbus-run-session", "--", sys.executable, "-c", DRIVER, str(ROOT), WINDOW],
        capture_output=True, text=True, timeout=90, check=False,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "GTK_MODULES": "gail:atk-bridge", "NO_AT_BRIDGE": "0",
             "XDG_RUNTIME_DIR": str(tmp_path), "LANG": "C.UTF-8", "GDK_BACKEND": "x11"},
    )
    lines = [line for line in done.stdout.splitlines() if line.startswith("{")]
    said = json.loads(lines[-1]) if lines else pytest.fail(done.stderr[-1500:])
    names = [row[1] for row in said["rows"]]
    assert "Send" in names and "To" in names, said
    assert "Hidden" not in names and "Second tab" not in names and "just words" not in names
    by = {row[1]: row for row in said["rows"]}
    assert by["To"][2:] == [True, False]
    assert by["PIN"][2:] == [False, True]
    assert by["Send"][2:] == [False, False]
    assert said["at"][1] == "Send" and said["focused"][1] == "To"
    assert said["other"] == 0
