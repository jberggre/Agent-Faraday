"""Edit a single line inside an agents.yaml text blob.

``edit_agent_line(agents_text, position, key, value)`` walks the raw YAML
text looking for ``  <position>:`` (two-space indent under ``agents:``), then
finds ``    <key>: ...`` (four-space indent) inside that block and replaces
only the value portion — preserving quote style and any trailing ``# comment``.

Every other line is returned byte-for-byte identical.
"""

from __future__ import annotations

import difflib
import re
import shutil
import tempfile
import textwrap
from pathlib import Path
from typing import Any

from faraday_ops.agents import RosterError, load_roster, lint
from .seats_draft import SeatsDraftError, add_seat, set_seat, set_images_order


class TeamEditError(ValueError):
    """Raised when a position or key cannot be found in the agents text."""


def _validate_no_newline_or_quote(value: str, label: str) -> None:
    """Raise TeamEditError if *value* contains a newline or double-quote."""
    if "\n" in value or '"' in value:
        raise TeamEditError(f"{label} must not contain a newline or double quote")


def add_agent_block(
    agents_text: str,
    change: dict[str, Any],
    *,
    kind_default: str = "model",
) -> tuple[str, dict[str, str]]:
    """Append a new position block to *agents_text* and return ``(new_text, skill)``.

    Parameters
    ----------
    agents_text:
        The raw contents of an agents.yaml file (a string).
    change:
        A dict with keys ``id``, ``name``, ``model``, ``mandate``,
        ``task_id``, ``task_text``, and optionally ``reports_to``.
    kind_default:
        Fallback for ``kind`` when *change* does not supply it (default
        ``"model"``).

    Returns
    -------
    tuple[str, dict] — ``(new_agents_text, skill_dict)`` where *skill_dict* is
    ``{"path": str, "text": str}``.

    Raises
    ------
    TeamEditError
        If a name, mandate or task_text contains a newline or double-quote.
    """
    # --- extract fields from change ---
    agent_id: str = change["id"]
    display_name: str = change["name"]
    model: str = change.get("model", "")
    mandate: str = change.get("mandate", "")
    task_id: str = change.get("task_id", "")
    task_text: str = change.get("task_text", "")
    reports_to: str = change.get("reports_to", "owner")
    kind: str = change.get("kind", kind_default)

    # --- validate inputs ---
    _validate_no_newline_or_quote(display_name, "name")
    _validate_no_newline_or_quote(mandate, "mandate")
    _validate_no_newline_or_quote(task_text, "task_text")

    # --- build the YAML block (two-space indent under agents:) ---
    # Wrap mandate as a folded block (>-) with 8-space continuation indent.
    mandate_wrapped = textwrap.fill(
        mandate, width=72, initial_indent="        ", subsequent_indent="        "
    )

    lines: list[str] = []
    lines.append(f"  {agent_id}:")
    lines.append(f'    display_name: "{display_name}"')
    lines.append(f'    kind: "{kind}"')
    if model:
        lines.append(f'    model: "{model}"')
    lines.append('    status: "resident"')
    lines.append('    persona_scope: ["nebula", "sparky"]')
    lines.append("    mandate: >-")
    for mline in mandate_wrapped.splitlines():
        lines.append(mline)
    lines.append("    tools: []")

    # skills: convert task_id underscores to hyphens
    skill_name = task_id.replace("_", "-")
    lines.append(f"    skills: [{skill_name}]")
    lines.append(f'    escalation: "{reports_to}"')
    lines.append("    max_attempts: 1")
    lines.append("    tasks:")
    lines.append(f'      - id: "{task_id}"')
    lines.append(f'        trigger: "{task_text}"')
    lines.append("        tools: []")
    lines.append(f'        done_when: "{task_text}"')
    lines.append('        escalate_when: "the request is outside this role"')

    block = "\n".join(lines) + "\n"

    # --- find the agents: section and insert before it ends ---
    # We look for the last line of the agents section (the next top-level key
    # or end-of-file).  The safest approach: find "agents:" then walk forward
    # past all indented lines, then insert after the last indented line.
    raw_lines = agents_text.splitlines(True)
    agents_idx: int | None = None
    for i, line in enumerate(raw_lines):
        if line.rstrip("\n\r") == "agents:":
            agents_idx = i
            break

    if agents_idx is None:
        raise TeamEditError("'agents:' section not found in agents text")

    # Walk forward from agents: to find the last line of the block.
    # The block ends when we hit a non-indented (or less than 2-space) line,
    # or EOF.
    insert_after = agents_idx
    for i in range(agents_idx + 1, len(raw_lines)):
        stripped = raw_lines[i].rstrip("\n\r")
        if not stripped:
            # blank lines within the block are part of it
            insert_after = i
            continue
        if raw_lines[i].startswith("  "):
            insert_after = i
        else:
            break

    # Insert the new block after that line.
    result_lines = (
        raw_lines[: insert_after + 1]
        + [block]
        + raw_lines[insert_after + 1 :]
    )
    new_text = "".join(result_lines)

    # --- build the skill dict ---
    # Frontmatter lines in order.
    fm_lines: list[str] = []
    fm_lines.append("---")
    fm_lines.append(f"skill: {skill_name}")
    fm_lines.append(f"agent: {agent_id}")
    fm_lines.append(f"tasks: [{task_id}]")
    fm_lines.append("tools: []")
    fm_lines.append("max_steps: 3")
    fm_lines.append(f'stop_when: "{task_text}"')
    fm_lines.append(f"escalate: {reports_to}")
    fm_lines.append("---")
    fm_lines.append("")
    # Body: heading + numbered procedure line.
    fm_lines.append(f"# {skill_name.replace('-', ' ').title()}")
    fm_lines.append("")
    fm_lines.append("## Procedure")
    fm_lines.append("")
    fm_lines.append(f"1. {task_text}")

    skill_text = "\n".join(fm_lines) + "\n"

    skill: dict[str, str] = {
        "path": f"skills/{agent_id}/{skill_name}.md",
        "text": skill_text,
    }

    return new_text, skill


def check_draft(
    draft: dict[str, Any],
    *,
    tree: dict[str, Any],
    catalogue: list[str],
    chat_providers: list[str],
    helpers: list[dict[str, Any]],
    image_providers: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Validate and deduplicate *draft* changes against the current tree.

    Parameters
    ----------
    draft:
        ``{"changes": [Change]}`` where each Change is one of the shapes
        described below.
    tree:
        The dict returned by ``team_tree.build`` — contains ``positions``,
        ``root``, ``routes``, ``helpers``.
    catalogue:
        List of valid model names.
    chat_providers:
        List of valid chat-provider ids.
    helpers:
        List of ``{"name": str, "state": str}`` dicts; ``"blocked"`` state
        means the helper cannot be chosen.

    Returns
    -------
    list[dict] — the deduplicated, validated change list (order preserved by
    first appearance).

    Raises
    ------
    TeamEditError
        With a plain sentence explaining why the draft is rejected.
    """
    changes = draft.get("changes", [])

    # Rule 5: empty changes list raises.
    if not changes:
        raise TeamEditError("nothing changed")

    # Build lookups from tree.
    pos_map: dict[str, dict[str, Any]] = {}
    for p in tree.get("positions", []):
        pos_map[p["id"]] = p

    existing_ids: set[str] = set(pos_map.keys())
    helper_names: set[str] = {h["name"] for h in helpers}
    blocked_helpers: set[str] = {
        h["name"] for h in helpers if h.get("state") == "blocked"
    }

    # Collect all position ids that exist (including "owner").
    all_position_ids: set[str] = existing_ids | {"owner"}

    # Image provider ids (for validation of image_order changes).
    valid_image_providers: set[str] = set(image_providers) if image_providers else set()

    # --- Phase 1: validate every change individually ---
    validated: list[dict[str, Any]] = []
    new_ids: set[str] = set()  # ids introduced by add_position changes

    for change in changes:
        op = change.get("op")
        if op is None:
            raise TeamEditError("change missing 'op' field")

        position = change.get("position")

        # Rule 3: "owner" cannot be given a model, moved, or removed.
        if position == "owner":
            raise TeamEditError(
                "cannot modify the owner position"
            )

        # The "images" position is also immutable (like owner).
        if position == "images":
            raise TeamEditError(
                "cannot modify the images position"
            )

        if op not in ("model", "chat", "hands_to", "reports_to", "add_position", "image_order"):
            raise TeamEditError(
                f"unknown op {op!r}"
            )

        if op == "add_position":
            new_id = change.get("id", "")
            # Rule 2: id must match pattern.
            if not re.fullmatch(r"[a-z][a-z0-9_]{1,30}", new_id):
                raise TeamEditError(
                    f"invalid position id {new_id!r}: must match ^[a-z][a-z0-9_]{{1,30}}$"
                )
            # Rule 2: not an existing id.
            if new_id in existing_ids:
                raise TeamEditError(
                    f"position id {new_id!r} already exists"
                )
            # Rule 2: not a duplicate within the draft (checked later).
            new_ids.add(new_id)

            # Validate reports_to for add_position.
            to = change.get("reports_to", "owner")
            if to != "owner" and to not in all_position_ids:
                raise TeamEditError(
                    f"unknown position {to!r} referenced as reports_to"
                )

            # Validate model for add_position.
            model = change.get("model", "")
            if model and model not in catalogue:
                raise TeamEditError(
                    f"model {model!r} not in catalogue"
                )

            validated.append(change)
        elif op == "image_order":
            # image_order does not target a specific position; it validates provider ids.
            providers = change.get("providers", [])
            for pid in providers:
                if valid_image_providers and pid not in valid_image_providers:
                    raise TeamEditError(
                        f"unknown image provider {pid!r}"
                    )
            # Check for duplicates within the same change.
            if len(providers) != len(set(providers)):
                raise TeamEditError(
                    "duplicate provider in image_order list"
                )
            validated.append(change)

        else:
            # For non-add_position ops, position must exist.
            if position not in existing_ids:
                raise TeamEditError(
                    f"unknown position {position!r}"
                )

            if op == "model":
                model = change.get("model", "")
                if model and model not in catalogue:
                    raise TeamEditError(
                        f"model {model!r} not in catalogue"
                    )
                validated.append(change)

            elif op == "chat":
                chat_ids = change.get("chat", [])
                for cid in chat_ids:
                    if cid not in chat_providers:
                        raise TeamEditError(
                            f"unknown chat provider {cid!r}"
                        )
                validated.append(change)

            elif op == "hands_to":
                helper_names_list = change.get("helpers", [])
                # Check for duplicates within the same change.
                if len(helper_names_list) != len(set(helper_names_list)):
                    raise TeamEditError(
                        "duplicate helpers in hands_to list"
                    )
                for hname in helper_names_list:
                    if hname not in helper_names:
                        raise TeamEditError(
                            f"unknown helper {hname!r}"
                        )
                    if hname in blocked_helpers:
                        raise TeamEditError(
                            f"helper {hname!r} is blocked"
                        )
                validated.append(change)

            elif op == "reports_to":
                to = change.get("to", "")
                if to != "owner" and to not in existing_ids:
                    raise TeamEditError(
                        f"unknown position {to!r} referenced as reports_to"
                    )
                validated.append(change)

    # --- Phase 2: deduplicate (Rule 4) ---
    # Two changes with the same op and position keep only the last.
    # Result keeps order of first appearance.
    seen: dict[tuple[str, str], int] = {}  # (op, position) -> index in result
    result: list[dict[str, Any]] = []

    for change in validated:
        op = change.get("op")
        pos = change.get("position", "")
        key = (op, pos)
        if key in seen:
            # Replace the earlier entry.
            idx = seen[key]
            result[idx] = change
        else:
            seen[key] = len(result)
            result.append(change)

    # --- Phase 3: check for duplicate new ids across add_position changes ---
    added_ids: set[str] = set()
    for change in validated:
        if change.get("op") == "add_position":
            nid = change.get("id", "")
            if nid in added_ids:
                raise TeamEditError(
                    f"duplicate new position id {nid!r}"
                )
            added_ids.add(nid)

    # --- Phase 4: check for circular / self-under reports (Rule 1) ---
    # Build the effective reports_to map after applying changes.
    effective_reports: dict[str, str] = {}
    for p in tree.get("positions", []):
        effective_reports[p["id"]] = p.get("reports_to", "owner")

    for change in result:
        if change.get("op") == "reports_to":
            pos = change["position"]
            to = change.get("to", "owner")
            effective_reports[pos] = to
        elif change.get("op") == "add_position":
            nid = change.get("id", "")
            to = change.get("reports_to", "owner")
            effective_reports[nid] = to

    # Check each position: would moving it put it under itself?
    for pos_id, parent in effective_reports.items():
        if parent == "owner":
            continue
        # Walk up from parent; if we reach pos_id, it's a cycle.
        current = parent
        depth = 0
        while current != "owner" and depth < len(effective_reports) + 1:
            if current == pos_id:
                raise TeamEditError(
                    "would put it under itself"
                )
            current = effective_reports.get(current, "owner")
            depth += 1

    return result


def edit_agent_line(agents_text: str, position: str, key: str, value: str) -> str:
    """Replace ``key`` inside the block for *position* and return the full text.

    Parameters
    ----------
    agents_text:
        The raw contents of an agents.yaml file (a string).
    position:
        The agent / position id (e.g. ``"dispatcher"``).
    key:
        One of ``"model"`` or ``"escalation"``.
    value:
        The new value to write.

    Returns
    -------
    str — the full agents text with only the target line changed.

    Raises
    ------
    TeamEditError
        If *position* is not found, or the *key* line within that position's
        block is not found.
    """
    lines = agents_text.splitlines(True)  # keep line endings

    # --- locate the position block start ---
    pos_marker = f"  {position}:"
    pos_idx: int | None = None
    for i, line in enumerate(lines):
        stripped = line.rstrip("\n\r")
        if stripped == pos_marker or stripped == pos_marker + " ":
            pos_idx = i
            break

    if pos_idx is None:
        raise TeamEditError(f"position {position!r} not found in agents text")

    # --- find the key line within this block ---
    target_prefix = f"    {key}: "
    key_line_idx: int | None = None
    for i in range(pos_idx + 1, len(lines)):
        stripped = lines[i].rstrip("\n\r")
        # A new two-space-indented key (or ``agents:`` itself) ends the block.
        if stripped and not lines[i].startswith("    "):
            break
        if stripped.startswith(target_prefix):
            key_line_idx = i
            break

    if key_line_idx is None:
        raise TeamEditError(
            f"key {key!r} not found in position {position!r} block"
        )

    # --- replace the value, preserving quote style and trailing comment ---
    original = lines[key_line_idx].rstrip("\n\r")
    # Split on first ": " to get prefix and rest.
    colon_space = original.index(": ")
    prefix = original[: colon_space + 2]  # e.g. "    model: "

    rest = original[colon_space + 2 :]  # everything after ": "

    # Detect quote style from the *original* value (before any comment).
    # Strip trailing comment first to find the actual quoted value.
    comment_start = rest.find("  #")
    if comment_start == -1:
        comment_start = rest.find(" #")
    if comment_start == -1:
        comment_start = len(rest)

    raw_value = rest[:comment_start]
    trailing_comment = rest[comment_start:]

    quote_char = None
    if raw_value and raw_value[0] in ('"', "'"):
        quote_char = raw_value[0]

    if quote_char:
        new_rest = f"{quote_char}{value}{quote_char}{trailing_comment}"
    else:
        new_rest = value + trailing_comment

    lines[key_line_idx] = prefix + new_rest + ("\n" if lines[key_line_idx].endswith("\n") else "")

    return "".join(lines)


def preview(
    draft: dict[str, Any],
    *,
    agents_text: str,
    config_text: str,
    tree: dict[str, Any],
    catalogue: list[str],
    chat_providers: list[str],
    helpers: list[dict[str, Any]],
    skills_dir: str,
    chat_models: dict[str, str] | None = None,
    image_providers: list[str] | None = None,
) -> dict[str, Any]:
    """Validate *draft* and return a preview of the resulting texts.

    Parameters
    ----------
    draft:
        ``{"changes": [Change]}`` — see ``check_draft`` for the shape.
    agents_text:
        Raw contents of the current ``agents.yaml`` file.
    config_text:
        Raw contents of the current ``config.yaml`` file (the ``seats:`` block).
    tree:
        The dict returned by ``team_tree.build``.
    catalogue:
        List of valid model names.
    chat_providers:
        List of valid chat-provider ids.
    helpers:
        List of ``{"name": str, "state": str}`` dicts.
    skills_dir:
        Path to the real ``skills/`` directory on disk (used for lint).
    chat_models:
        Mapping of chat-provider id → model name (e.g. {"local-dispatcher": "gemma4:12b"}).
        Used to find the right chat provider for new positions.

    Returns
    -------
    dict with keys:
        agents_text, config_text, agents_diff, config_diff, skill_files,
        lint, restart_needed, words.
    """
    # ── 1. validate ────────────────────────────────────────────────────────
    changes = check_draft(
        draft,
        tree=tree,
        catalogue=catalogue,
        chat_providers=chat_providers,
        helpers=helpers,
        image_providers=image_providers,
    )

    new_agents = agents_text
    new_config = config_text
    skill_files: list[dict[str, str]] = []

    # ── helpers for seat editing ───────────────────────────────────────────

    def _seat_error(msg: str) -> None:
        """Raise TeamEditError when the seats block is not one-line-per-seat."""
        raise TeamEditError(
            "config.yaml's team lines are not one line per role, so Faraday cannot edit them safely. "
            "Edit config.yaml by hand or restore the one-line form."
        )

    def _safe_set_seat(text: str, seat: str, *, chat=None, delegate=None) -> str:
        """Call set_seat, converting 'no seats found' to TeamEditError."""
        try:
            return set_seat(text, seat, chat=chat, delegate=delegate)
        except SeatsDraftError as exc:
            if "no seats found" in str(exc):
                _seat_error(str(exc))
            raise

    def _safe_add_seat(text: str, seat: str, *, chat=None, delegate=None) -> str:
        """Call add_seat, converting SeatsDraftError to TeamEditError."""
        try:
            return add_seat(text, seat, chat=chat, delegate=delegate)
        except SeatsDraftError:
            _seat_error("")

    # ── 2. build new texts ─────────────────────────────────────────────────
    for change in changes:
        op = change["op"]

        if op == "model":
            position = change["position"]
            model = change["model"]
            new_agents = edit_agent_line(new_agents, position, "model", model)

        elif op == "reports_to":
            position = change["position"]
            to = change.get("to", "owner")
            new_agents = edit_agent_line(
                new_agents, position, "escalation", to
            )

        elif op == "chat":
            position = change["position"]
            chat_ids = change.get("chat", [])
            try:
                new_config = _safe_set_seat(
                    new_config, position, chat=chat_ids, delegate=None
                )
            except SeatsDraftError:
                # Position has no seat line; add one with empty chat.
                new_config = _safe_add_seat(new_config, position, chat=[], delegate=[])

        elif op == "hands_to":
            position = change["position"]
            helpers_list = change.get("helpers", [])
            try:
                new_config = _safe_set_seat(
                    new_config, position, chat=None, delegate=helpers_list
                )
            except SeatsDraftError:
                # Position has no seat line; add one with the given helpers.
                new_config = _safe_add_seat(new_config, position, chat=[], delegate=[])

        elif op == "image_order":
            providers = change.get("providers", [])
            try:
                new_config = set_images_order(new_config, providers)
            except SeatsDraftError as exc:
                raise TeamEditError(str(exc)) from None

        elif op == "add_position":
            agent_id = change["id"]
            reports_to = change.get("reports_to", "owner")
            model = change.get("model", "")

            # Build the add_position change dict for add_agent_block.
            # Accept both 'name' (canonical) and 'display_name' (legacy) keys.
            display_name = change.get("name") or change.get("display_name", "")
            add_change: dict[str, Any] = {
                "id": agent_id,
                "name": display_name,
                "mandate": change["mandate"],
                "task_id": change["task_id"],
                "task_text": change["task_text"],
                "reports_to": reports_to,
            }
            if model:
                add_change["model"] = model

            new_agents, skill_dict = add_agent_block(new_agents, add_change)
            skill_files.append(skill_dict)

            # Now add the seat for this new position.
            # Find the chat provider whose model matches the new position's model.
            chat_list: list[str] = []
            if model and chat_models:
                for cp_id, cp_model in chat_models.items():
                    if cp_model == model:
                        chat_list.append(cp_id)
                        break
            new_config = _safe_add_seat(
                new_config, agent_id, chat=chat_list if chat_list else None, delegate=[]
            )

    # ── 3. compute diffs ───────────────────────────────────────────────────
    agents_diff_lines = list(
        difflib.unified_diff(
            agents_text.splitlines(True),
            new_agents.splitlines(True),
            fromfile="agents.yaml",
            tofile="agents.yaml",
        )
    )
    agents_diff = "".join(agents_diff_lines) if agents_diff_lines else ""

    config_diff_lines = list(
        difflib.unified_diff(
            config_text.splitlines(True),
            new_config.splitlines(True),
            fromfile="config.yaml",
            tofile="config.yaml",
        )
    )
    config_diff = "".join(config_diff_lines) if config_diff_lines else ""

    # ── 4. lint ────────────────────────────────────────────────────────────
    lint_ok = True
    problems: list[str] = []

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)

        # Copy real agents.yaml into the temp dir.
        (tmp_path / "agents.yaml").write_text(new_agents)

        # Build a temporary skills directory that includes the new skill stubs.
        tmp_skills = tmp_path / "skills"
        tmp_skills.mkdir()

        # Copy existing skills from the real skills_dir.
        real_skills = Path(skills_dir)
        if real_skills.exists():
            for item in real_skills.iterdir():
                if item.is_dir():
                    shutil.copytree(item, tmp_skills / item.name)
                elif item.is_file():
                    shutil.copy2(item, tmp_skills / item.name)

        # Add any new skill stubs.
        for sf in skill_files:
            rel = Path(sf["path"])
            # Strip the leading "skills/" prefix so we write under tmp_skills directly.
            parts = rel.parts
            if len(parts) >= 1 and parts[0] == "skills":
                parts = parts[1:]
            dest = tmp_skills / Path(*parts)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(sf["text"])

        # Load the roster from the temp agents.yaml and lint it.
        try:
            roster = load_roster(str(tmp_path / "agents.yaml"))
            problems = lint(roster, skills_dir=str(tmp_skills))
            lint_ok = len(problems) == 0
        except (RosterError, SeatsDraftError) as exc:
            problems.append(str(exc))
            lint_ok = False

    # ── 5. restart_needed ──────────────────────────────────────────────────
    restart_needed = bool(config_diff)

    # ── 6. words (plain sentences) ─────────────────────────────────────────
    words: list[str] = []
    for change in changes:
        op = change["op"]
        position = change.get("position", "")

        if op == "model":
            model = change["model"]
            words.append(f"{position} runs on {model}.")

        elif op == "reports_to":
            to = change.get("to", "owner")
            if to == "owner":
                words.append(f"{position} reports to owner.")
            else:
                words.append(f"{position} reports to {to}.")

        elif op == "chat":
            chat_ids = change.get("chat", [])
            words.append(
                f"{position} runs on {', '.join(chat_ids)}."
            )

        elif op == "hands_to":
            helpers_list = change.get("helpers", [])
            if not helpers_list:
                words.append(f"{position} works on its own model.")
            else:
                words.append(
                    f"{position} hands work to {', '.join(helpers_list)}."
                )

        elif op == "add_position":
            agent_id = change["id"]
            reports_to = change.get("reports_to", "owner")
            model = change.get("model", "")
            words.append(f"Added {agent_id} which reports to {reports_to}.")

        elif op == "image_order":
            providers = change.get("providers", [])
            words.append(
                f"Images hands work to {', '.join(providers)} in that order." if providers
                else "Image generation is off."
            )

    return {
        "agents_text": new_agents,
        "config_text": new_config,
        "agents_diff": agents_diff,
        "config_diff": config_diff,
        "skill_files": skill_files,
        "lint": {"ok": lint_ok, "problems": problems},
        "restart_needed": restart_needed,
        "words": words,
    }
