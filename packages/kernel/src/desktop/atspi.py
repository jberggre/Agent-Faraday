#!/usr/bin/env python3
# Read-only AT-SPI helper for the virtual desktop. Runs under system Python 3 with gi and Atspi.
# Reads one JSON command per stdin line and writes one JSON reply per line on stdout.
# Startup refuses the owner's real session (DISPLAY :1, or a bus under /run/user/), then refuses
# any application on the bus that is not a descendant of --driver-pid. Errors go to stdout as JSON.
import json
import os
import sys
from collections import deque

MAX_NODES_CEILING = 500
ROLE_CAP = 64
NAME_CAP = 500
TEXT_CAP = 500
ID_CAP = 64
ERROR_CAP = 300
WINDOW_ROLES = ("frame", "window", "dialog")
OWNER_BUS_MARK = "/run/user/"
BUS_VARIABLES = ("DBUS_SESSION_BUS_ADDRESS", "AT_SPI_BUS_ADDRESS")


def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def refuse(message, code=2):
    emit({"ok": False, "error": str(message)[:ERROR_CAP]})
    sys.exit(code)


def cap(value, limit):
    return value[:limit] if isinstance(value, str) else ""


def display_number(display):
    if not display.startswith(":"):
        return None
    head = display[1:].split(".")[0]
    return int(head) if head.isdigit() else None


def driver_pid_from_argv(argv):
    if "--driver-pid" not in argv:
        return None
    index = argv.index("--driver-pid")
    if index + 1 >= len(argv) or not argv[index + 1].isdigit():
        return None
    return int(argv[index + 1])


def check_environment(argv):
    display = os.environ.get("DISPLAY", "")
    number = display_number(display)
    if number is None:
        refuse("DISPLAY must look like :N for the virtual desktop")
    if number == 1:
        refuse("DISPLAY :1 is the owner's real desktop and is refused")
    for name in BUS_VARIABLES:
        value = os.environ.get(name, "")
        if not value:
            refuse(f"{name} is missing and is refused")
        if OWNER_BUS_MARK in value:
            refuse(f"{name} points at the owner's session under /run/user/ and is refused")
    driver_pid = driver_pid_from_argv(argv)
    if driver_pid is None:
        refuse("--driver-pid is required")
    return driver_pid


def parent_pid(pid):
    with open(f"/proc/{pid}/stat") as handle:
        data = handle.read()
    return int(data.rsplit(")", 1)[1].split()[1])


def is_descendant(pid, ancestor):
    current = pid
    for _ in range(64):
        if current == ancestor:
            return True
        if current <= 1:
            return False
        try:
            current = parent_pid(current)
        except (OSError, ValueError, IndexError):
            return False
    return False


def child_at(acc, index):
    try:
        return acc.get_child_at_index(index)
    except Exception:
        return None


def children(acc):
    try:
        count = acc.get_child_count()
    except Exception:
        return []
    found = []
    for index in range(count):
        child = child_at(acc, index)
        if child is not None:
            found.append((index, child))
    return found


def check_apps(desktop, driver_pid):
    for _, app in children(desktop):
        getter = getattr(app, "get_process_id", None)
        if getter is None:
            refuse("this AT-SPI binding cannot report application process ids; refusing")
        try:
            app_pid = int(getter())
        except Exception:
            refuse("cannot read the process id of an application on the bus; refusing")
        if not is_descendant(app_pid, driver_pid):
            refuse("an application on this bus is not a child of the driver; refusing")


def text_of(acc):
    getter = getattr(acc, "get_text_iface", None)
    if getter is None:
        return ""
    try:
        iface = getter()
        return cap(iface.get_text(0, -1) if iface is not None else "", TEXT_CAP)
    except Exception:
        return ""


def name_of(acc):
    try:
        return cap(acc.get_name(), NAME_CAP)
    except Exception:
        return ""


def role_of(acc):
    try:
        return cap(acc.get_role_name(), ROLE_CAP)
    except Exception:
        return ""


def list_windows(desktop):
    windows = []
    for app_index, app in children(desktop):
        for win_index, win in children(app):
            if role_of(win) in WINDOW_ROLES:
                windows.append({
                    "id": f"{app_index}.{win_index}",
                    "title": name_of(win),
                    "app": name_of(app),
                })
    return windows


def find_window(desktop, window_id):
    parts = window_id.split(".")
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        return None
    app = child_at(desktop, int(parts[0]))
    if app is None:
        return None
    return child_at(app, int(parts[1]))


def read_tree(window, max_nodes):
    nodes = []
    queue = deque([(window, "0")])
    while queue and len(nodes) < max_nodes:
        acc, node_id = queue.popleft()
        nodes.append({
            "role": role_of(acc),
            "name": name_of(acc),
            "text": text_of(acc),
            "id": cap(node_id, ID_CAP),
        })
        for index, child in children(acc):
            if len(queue) + len(nodes) >= max_nodes:
                break
            queue.append((child, f"{node_id}.{index}"))
    return nodes


def handle(desktop, command):
    name = command.get("cmd")
    if name == "list_windows":
        emit({"ok": True, "windows": list_windows(desktop)})
    elif name == "read_tree":
        limit = command.get("max_nodes")
        if type(limit) is not int or limit < 1:
            emit({"ok": False, "error": "max_nodes must be a positive integer"})
            return
        window = find_window(desktop, str(command.get("window", "")))
        if window is None:
            emit({"ok": False, "error": "window not found"})
            return
        emit({"ok": True, "nodes": read_tree(window, min(limit, MAX_NODES_CEILING))})
    else:
        emit({"ok": False, "error": "unknown command"})


def main(argv):
    driver_pid = check_environment(argv)
    try:
        import gi
        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
    except Exception as exc:
        refuse(f"AT-SPI bindings are not available: {exc}")
    Atspi.init()
    desktop = Atspi.get_desktop(0)
    check_apps(desktop, driver_pid)
    for line in sys.stdin:
        try:
            command = json.loads(line)
        except ValueError:
            continue
        if not isinstance(command, dict):
            continue
        check_apps(desktop, driver_pid)
        try:
            handle(desktop, command)
        except Exception as exc:
            emit({"ok": False, "error": f"command failed: {exc}"[:ERROR_CAP]})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
