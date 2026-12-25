#!/usr/bin/env python3
# GTK3 fixture for the live AT-SPI proof: a labelled entry, a button and a checkbox.
# It refuses the owner's real session the same way atspi.py does, then shows its window for
# --seconds (default 60) and exits. Nothing else runs it.
import os
import sys

OWNER_BUS_MARK = "/run/user/"


def refuse_owner_session():
    display = os.environ.get("DISPLAY", "")
    head = display[1:].split(".")[0] if display.startswith(":") else ""
    if head == "1" or head == "01":
        sys.stdout.write('{"ok": false, "error": "DISPLAY :1 is the owner\'s real desktop and is refused"}\n')
        sys.exit(2)
    for name in ("DBUS_SESSION_BUS_ADDRESS", "AT_SPI_BUS_ADDRESS"):
        if OWNER_BUS_MARK in os.environ.get(name, ""):
            sys.stdout.write('{"ok": false, "error": "a bus under /run/user/ is refused"}\n')
            sys.exit(2)


def main(argv):
    refuse_owner_session()
    seconds = 60
    if "--seconds" in argv and argv.index("--seconds") + 1 < len(argv):
        seconds = int(argv[argv.index("--seconds") + 1])
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import GLib, Gtk

    window = Gtk.Window(title="Faraday Fixture")
    window.connect("destroy", Gtk.main_quit)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    label = Gtk.Label(label="Name")
    entry = Gtk.Entry()
    label.set_mnemonic_widget(entry)
    entry.get_accessible().set_name("Name")
    button = Gtk.Button(label="Save")
    check = Gtk.CheckButton(label="Remember me")
    for widget in (label, entry, button, check):
        box.pack_start(widget, False, False, 0)
    window.add(box)
    GLib.timeout_add_seconds(seconds, Gtk.main_quit)
    window.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
