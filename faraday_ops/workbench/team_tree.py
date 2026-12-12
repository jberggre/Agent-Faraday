"""Team tree: Faraday's agents as a hierarchy of positions, models and helpers.

``build(agents, seats_cfg, helpers)`` turns the roster dict (from agents.yaml),
a seats config dict (from config.yaml ``seats`` section) and a list of helper
state dicts into a tree-shaped position map.

``trace(tree, route)`` walks one named route through that tree and returns the
ordered steps with each position's measured helper states.

The front desk (the position that runs ``route_request``) is drawn first,
directly under the owner, because every request reaches it first and it decides
where the request goes. Drawing it there does not change who it escalates to:
``reports_to`` stays the agent's ``escalation`` line, while ``shown_under`` says
where the Team page draws it.
"""

from __future__ import annotations

from typing import Any

# The task that makes a position the front desk: it routes every request.
ROUTING_TASK = "route_request"


def build(
    agents: dict[str, Any],
    seats_cfg: dict[str, Any],
    helpers: list[dict[str, Any]],
    images_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the team tree for *agents*, *seats_cfg* and *helpers*.

    Parameters
    ----------
    agents:
        The ``agents`` mapping from agents.yaml (agent name → agent dict).
    seats_cfg:
        The ``seats`` section from config.yaml (a dict with keys ``seats``,
        ``presets``, ``chat_providers``, ``private_keywords``).
    helpers:
        Helper state dicts as returned by ``offload.helper_states()``.

    Returns
    -------
    dict with keys ``root``, ``positions``, ``routes``, ``helpers``.
    """
    # Build a lookup from helper name → state dict for quick access.
    helper_map: dict[str, dict[str, Any]] = {}
    for h in helpers:
        helper_map[h["name"]] = h

    # Collect position ids in the order they appear in agents (file order).
    agent_ids = list(agents.keys())

    # The real seats section is nested under the "seats" key.
    seat_map: dict[str, Any] = seats_cfg.get("seats", {})

    # First pass: create every position.
    positions: list[dict[str, Any]] = []
    for aid in agent_ids:
        agent = agents[aid]
        seat = seat_map.get(aid, {})
        chat_raw = seat.get("chat", [])
        delegate_raw = seat.get("delegate", [])

        # Strip the ``chat:`` prefix from chat entries.
        chat = [c.replace("chat:", "", 1) if c.startswith("chat:") else c for c in chat_raw]

        # Strip the ``cli:`` prefix from delegate entries.
        hands_to = [d.replace("cli:", "", 1) if d.startswith("cli:") else d for d in delegate_raw]

        pos: dict[str, Any] = {
            "id": aid,
            "name": agent.get("display_name", aid),
            "model": agent.get("model", ""),
            "mandate": agent.get("mandate", ""),
            "reports_to": agent.get("escalation", "owner"),
            "reports": [],  # filled in second pass
            "chat": chat,
            "hands_to": hands_to,
            "tasks": [t["id"] for t in agent.get("tasks", [])],
            "vision": aid == "vision",
            "front_desk": False,
        }
        if agent.get("kind") == "sentinel":
            # A deterministic watcher the background workers run; it has no model to choose.
            pos["managed_by"] = "workers"
        positions.append(pos)

    # Second pass: wire the ``reports`` lists.
    # Every position whose escalation points to another agent gets listed
    # under that agent's ``reports`` list, in file order.
    for pos in positions:
        esc = pos["reports_to"]
        if esc != "owner":
            # Find the parent position by id.
            for other in positions:
                if other["id"] == esc:
                    other["reports"].append(pos["id"])

    # The front desk is drawn first, straight under the owner. Its reports_to
    # (who gets the requests it cannot place) is left as it is.
    front_desk = next((p for p in positions if ROUTING_TASK in p["tasks"]), None)
    for pos in positions:
        pos["shown_under"] = pos["reports_to"]
    if front_desk is not None:
        front_desk["front_desk"] = True
        front_desk["shown_under"] = "owner"
        positions.remove(front_desk)
        positions.insert(0, front_desk)

    # Routes come from the presets section of the config.
    routes: dict[str, list[str]] = {k: list(v) for k, v in seats_cfg.get("presets", {}).items()}

    # Images position (when images_cfg has a providers key).
    if images_cfg and "providers" in images_cfg:
        order = images_cfg.get("order", [])
        provider_ids = list(images_cfg["providers"].keys())
        images_pos: dict[str, Any] = {
            "id": "images",
            "name": "Images",
            "model": "",
            "mandate": "",
            "reports_to": "dispatcher",
            "shown_under": "dispatcher",
            "front_desk": False,
            "reports": [],
            "chat": [],
            "hands_to": list(order),
            "tasks": [],
            "vision": False,
            "kind": "images",
            "managed_by": "workers",
            "options": provider_ids,
        }
        positions.append(images_pos)

        # Wire dispatcher's reports to include "images".
        for other in positions:
            if other["id"] == "dispatcher":
                other["reports"].append("images")
                break

        # Add helper entries for each provider.
        for pid in provider_ids:
            helpers.append({"name": pid, "state": "unknown"})

    return {
        "root": "owner",
        "positions": positions,
        "routes": routes,
        "helpers": helpers,
    }


def trace(
    tree: dict[str, Any],
    route: str,
) -> list[dict[str, Any]]:
    """Walk *route* in *tree* and return the ordered steps.

    For each position id in ``tree["routes"][route]`` a step is emitted:

    .. code-block:: python

        {"position": <id>, "model": <model>, "then": [{"helper": <name>, "state": <state>}, ...]}

    The ``then`` list contains every helper from the position's seat,
    ordered as in the seat's ``delegate`` list, with their measured state.
    """
    routes = tree.get("routes", {})
    route_ids = routes.get(route, [])

    # Build a lookup from position id → position dict.
    pos_map: dict[str, dict[str, Any]] = {}
    for p in tree.get("positions", []):
        pos_map[p["id"]] = p

    steps: list[dict[str, Any]] = []
    for pid in route_ids:
        pos = pos_map.get(pid, {})
        # Gather helper states from the position's seat delegate list.
        # The "images" position uses hands_to for provider order, not helpers,
        # so its then chain is always empty.
        then_list: list[dict[str, str]] = []
        if pid != "images":
            for hname in pos.get("hands_to", []):
                state = "unknown"
                if hname in tree.get("helpers", {}):
                    state = tree["helpers"][hname].get("state", "unknown")
                else:
                    # helpers is a list; search by name.
                    for h in tree.get("helpers", []):
                        if h["name"] == hname:
                            state = h.get("state", "unknown")
                            break
                then_list.append({"helper": hname, "state": state})

        steps.append({
            "position": pid,
            "model": pos.get("model", ""),
            "then": then_list,
        })

    return steps
