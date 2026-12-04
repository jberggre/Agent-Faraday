"""Team advice: seven rules that produce plain-English suggestions.

``advise(tree, catalogue, helpers, gpu) -> list[dict]`` walks the team tree
and returns a list of advice items.  Each item is::

    {"position": id, "kind": rule_name, "text": sentence, "change": dict|None}

The result is ordered by position order in the tree, then by rule number (1-7).
No external calls are made — everything comes from the inputs.
"""

from __future__ import annotations

from typing import Any


def _catalogue_model(catalogue: list[dict], model_id_or_name: str) -> dict | None:
    """Find the catalogue row for *model_id_or_name*."""
    for provider in catalogue:
        for m in provider.get("models", []):
            if m.get("id") == model_id_or_name or m.get("model") == model_id_or_name:
                return m
    return None


def _provider_of(catalogue: list[dict], model_id_or_name: str) -> dict | None:
    """Find the provider dict that contains *model_id_or_name*."""
    for provider in catalogue:
        for m in provider.get("models", []):
            if m.get("id") == model_id_or_name or m.get("model") == model_id_or_name:
                return provider
    return None


def _local_models(catalogue: list[dict]) -> list[dict]:
    """All local (hosted==False) models that have size_mb."""
    result: list[dict] = []
    for provider in catalogue:
        if provider.get("hosted"):
            continue
        for m in provider.get("models", []):
            if m.get("size_mb") is not None:
                result.append(m)
    return result


def _gb(mb: float | None) -> str:
    """Convert MB to a GB string with one decimal."""
    if mb is None or mb == 0:
        return "0.0"
    return f"{mb / 1024:.1f}"


def advise(
    tree: dict[str, Any],
    catalogue: list[dict],
    helpers: list[dict],
    gpu: dict[str, float] | None,
) -> list[dict]:
    """Return advice items for *tree* against *catalogue*, *helpers*, *gpu*.

    Parameters
    ----------
    tree:
        The dict returned by ``team_tree.build``.
    catalogue:
        The ``providers`` list from GET /v1/workbench/models.
    helpers:
        ``[{"name": str, "state": str}]`` dicts.
    gpu:
        ``{"total_mb": float, "free_mb": float}`` or ``{}``/``None``.

    Returns
    -------
    list[dict] — each item has keys ``position``, ``kind``, ``text``, ``change``.
    """
    result: list[dict] = []
    positions = tree.get("positions", [])
    helper_map: dict[str, str] = {h["name"]: h["state"] for h in helpers}

    # --- Rule 1: model_too_big (and gpu_unknown) ---------------------------
    gpu_known = gpu is not None and "total_mb" in gpu and gpu["total_mb"] > 0
    if not gpu_known:
        result.append({
            "position": "",
            "kind": "gpu_unknown",
            "text": "Video memory is unknown, so model-size advice is skipped.",
            "change": None,
        })
        return result

    total_mb = gpu["total_mb"]
    threshold = 0.9 * total_mb
    local_models = _local_models(catalogue)

    for pos in positions:
        if pos.get("kind") == "images" or pos["id"] == tree.get("root", "owner"):
            continue
        model_str = pos.get("model", "")
        row = _catalogue_model(catalogue, model_str)
        provider = _provider_of(catalogue, model_str)
        if row is None or (provider and provider.get("hosted")) or row.get("size_mb") is None:
            continue
        size_mb = row["size_mb"]
        if size_mb > threshold:
            # Find largest local model that fits.
            fitting = [m for m in local_models if m.get("size_mb") is not None and m["size_mb"] <= threshold]
            if fitting:
                smaller = max(fitting, key=lambda m: m["size_mb"])
                result.append({
                    "position": pos["id"],
                    "kind": "model_too_big",
                    "text": (
                        f"{pos['name']}'s model {model_str} ({_gb(size_mb)} GB) "
                        f"may not fit in {_gb(threshold)} GB of video memory; "
                        f"try {smaller['model']}"
                    ),
                    "change": {"op": "model", "position": pos["id"], "model": smaller["model"]},
                })
            else:
                result.append({
                    "position": pos["id"],
                    "kind": "model_too_big",
                    "text": (
                        f"{pos['name']}'s model {model_str} ({_gb(size_mb)} GB) "
                        f"may not fit in {_gb(threshold)} GB of video memory; "
                        f"no smaller model fits."
                    ),
                    "change": None,
                })

    # --- Rule 2: helper_resting --------------------------------------------
    for pos in positions:
        if pos.get("kind") == "images" or pos["id"] == tree.get("root", "owner"):
            continue
        hands = pos.get("hands_to", [])
        if not hands:
            continue
        first_bad_idx: int | None = None
        for i, hname in enumerate(hands):
            state = helper_map.get(hname, "")
            if state in ("resting", "needs_sign_in"):
                first_bad_idx = i
                break
        if first_bad_idx is None:
            continue
        first_name = hands[first_bad_idx]
        first_state = helper_map.get(first_name, "")
        # Look for a ready helper after first_bad_idx.
        ready_after: str | None = None
        for hname in hands[first_bad_idx + 1:]:
            if helper_map.get(hname, "") == "ready":
                ready_after = hname
                break
        if ready_after is None:
            continue
        paren = "resting" if first_state == "resting" else "needs a sign-in"
        result.append({
            "position": pos["id"],
            "kind": "helper_resting",
            "text": f"move {ready_after} ahead of {first_name} (FIRST is {paren})",
            "change": {
                "op": "hands_to",
                "position": pos["id"],
                "helpers": [ready_after] + [h for h in hands if h != ready_after],
            },
        })

    # --- Rule 3: no_ready_helper -------------------------------------------
    for pos in positions:
        if pos.get("kind") == "images" or pos["id"] == tree.get("root", "owner"):
            continue
        hands = pos.get("hands_to", [])
        if not hands:
            continue
        has_ready = any(helper_map.get(h, "") == "ready" for h in hands)
        if has_ready:
            continue
        # Find first ready helper not in hands_to.
        ready_name: str | None = None
        for h in helpers:
            if h["state"] == "ready" and h["name"] not in hands:
                ready_name = h["name"]
                break
        if ready_name is None:
            result.append({
                "position": pos["id"],
                "kind": "no_ready_helper",
                "text": f"no ready helper available for {pos['name']}",
                "change": None,
            })
        else:
            result.append({
                "position": pos["id"],
                "kind": "no_ready_helper",
                "text": f"add {ready_name} to {pos['name']}'s helpers",
                "change": {
                    "op": "hands_to",
                    "position": pos["id"],
                    "helpers": list(hands) + [ready_name],
                },
            })

    # --- Rule 4: vision_model ----------------------------------------------
    vision_pos = None
    for pos in positions:
        if pos.get("vision") and pos["id"] != tree.get("root", "owner"):
            vision_pos = pos
            break
    if vision_pos is not None:
        model_str = vision_pos.get("model", "")
        row = _catalogue_model(catalogue, model_str)
        if row is None or not row.get("vision"):
            # Find first available vision-capable model.
            suggestion: str | None = None
            for provider in catalogue:
                for m in provider.get("models", []):
                    if m.get("available") and m.get("vision") and m.get("model"):
                        suggestion = m["model"]
                        break
                if suggestion:
                    break
            if suggestion:
                result.append({
                    "position": vision_pos["id"],
                    "kind": "vision_model",
                    "text": f"{vision_pos['name']} needs a vision-capable model; try {suggestion}",
                    "change": {"op": "model", "position": vision_pos["id"], "model": suggestion},
                })

    # --- Rule 5: builder_tools ---------------------------------------------
    builder_pos = None
    for pos in positions:
        if pos["id"] == "builder" and pos.get("kind") != "images":
            builder_pos = pos
            break
    if builder_pos is not None:
        model_str = builder_pos.get("model", "")
        row = _catalogue_model(catalogue, model_str)
        if row is None or not row.get("tools_measured"):
            suggestion: str | None = None
            for provider in catalogue:
                for m in provider.get("models", []):
                    if m.get("available") and m.get("tools_measured") and m.get("model"):
                        suggestion = m["model"]
                        break
                if suggestion:
                    break
            if suggestion:
                result.append({
                    "position": builder_pos["id"],
                    "kind": "builder_tools",
                    "text": f"builder should use a tools-measured model; try {suggestion}",
                    "change": {"op": "model", "position": builder_pos["id"], "model": suggestion},
                })

    # --- Rule 6: key_missing -----------------------------------------------
    for pos in positions:
        if pos.get("kind") == "images" or pos["id"] == tree.get("root", "owner"):
            continue
        model_str = pos.get("model", "")
        row = _catalogue_model(catalogue, model_str)
        provider = _provider_of(catalogue, model_str)
        if row is None or not (provider and provider.get("hosted")) or row.get("key_set") is not False:
            continue
        key_env = row.get("key_env", "UNKNOWN_KEY")
        # Find first available local model.
        alt: str | None = None
        for provider in catalogue:
            if provider.get("hosted"):
                continue
            for m in provider.get("models", []):
                if m.get("available") and not m.get("hosted") and m.get("model"):
                    alt = m["model"]
                    break
            if alt:
                break
        if alt:
            result.append({
                "position": pos["id"],
                "kind": "key_missing",
                "text": f"{model_str} needs {key_env}, which is not set. Set it on Connections, or pick {alt}",
                "change": {"op": "model", "position": pos["id"], "model": alt},
            })
        else:
            result.append({
                "position": pos["id"],
                "kind": "key_missing",
                "text": f"{model_str} needs {key_env}, which is not set. Set it on Connections.",
                "change": None,
            })

    # --- Rule 7: one_at_a_time ---------------------------------------------
    # Collect positions with local models that have size_mb.
    local_pos_models: list[tuple[str, str, float]] = []  # (pos_id, model_name, size_mb)
    for pos in positions:
        if pos.get("kind") == "images" or pos["id"] == tree.get("root", "owner"):
            continue
        model_str = pos.get("model", "")
        row = _catalogue_model(catalogue, model_str)
        provider = _provider_of(catalogue, model_str)
        if row is None or (provider and provider.get("hosted")) or row.get("size_mb") is None:
            continue
        local_pos_models.append((pos["id"], model_str, row["size_mb"]))

    # Check pairs of different positions on different models.
    found_pair: tuple[str, str] | None = None
    for i in range(len(local_pos_models)):
        for j in range(i + 1, len(local_pos_models)):
            pid_a, model_a, size_a = local_pos_models[i]
            pid_b, model_b, size_b = local_pos_models[j]
            if model_a != model_b and (size_a + size_b) > total_mb:
                found_pair = (pid_a, pid_b)
                break
        if found_pair:
            break

    if found_pair:
        pid_a, pid_b = found_pair
        result.append({
            "position": pid_a,
            "kind": "one_at_a_time",
            "text": (
                f"{pid_a} and {pid_b} run different large models that cannot both fit; "
                f"only one loads at a time (the others wait), so expect a pause when "
                f"work moves between them"
            ),
            "change": None,
        })

    return result


# ---------------------------------------------------------------------------
# enrich_catalogue — pure enrichment of the providers list
# ---------------------------------------------------------------------------

def enrich_catalogue(
    cfg: dict[str, Any],
    providers: list[dict],
    tag_sizes: dict[str, float],
    key_names_set: set[str],
    has_vision: bool = False,
) -> list[dict]:
    """Enrich each model row in *providers* with extra fields.

    For every model row across all provider dicts:
      - size_mb: from tag_sizes[model_name] for non-hosted models; leave None for hosted.
      - tools_measured, key_env: from the matching entry of cfg["seats"]["chat_providers"]
        (match on the entry's "model" field). The entry's api_key_env is key_env.
      - key_set: True if key_env in key_names_set; only for hosted rows.
      - vision: True when some seat in cfg["seats"]["seats"] has vision:true and lists a
        chat provider whose model equals the row's model.

    Returns the same list (mutated in place).
    """
    seats_cfg = cfg.get("seats") or {}
    chat_providers_raw = seats_cfg.get("chat_providers") or {}
    seats_list = seats_cfg.get("seats") or {}

    # Build a lookup: model_name -> chat_provider entry.
    model_to_cp: dict[str, dict] = {}
    for cp_id, spec in chat_providers_raw.items():
        if not isinstance(spec, dict):
            continue
        cp_model = str(spec.get("model") or "").strip()
        if cp_model:
            model_to_cp[cp_model] = spec

    # Build set of models that are vision-capable (from seats).
    vision_models: set[str] = set()
    for seat_name, seat in seats_list.items():
        if not isinstance(seat, dict):
            continue
        if not seat.get("vision"):
            continue
        chat_list = seat.get("chat") or []
        for member in chat_list:
            key = str(member)[5:] if str(member).startswith("chat:") else ""
            cp_spec = chat_providers_raw.get(key)
            if isinstance(cp_spec, dict):
                cp_model = str(cp_spec.get("model") or "").strip()
                if cp_model:
                    vision_models.add(cp_model)

    for provider in providers:
        for model_row in provider.get("models", []):
            model_name = str(model_row.get("model") or "")
            if not model_name:
                continue

            # size_mb: only for non-hosted models.
            if not provider.get("hosted"):
                size = tag_sizes.get(model_name)
                if size is not None:
                    model_row["size_mb"] = float(size)

            # tools_measured and key_env from chat_providers match.
            cp_spec = model_to_cp.get(model_name)
            if cp_spec is not None and isinstance(cp_spec, dict):
                model_row["tools_measured"] = True
                key_env = str(cp_spec.get("api_key_env") or "")
                if key_env:
                    model_row["key_env"] = key_env

            # key_set: only for hosted rows.
            if provider.get("hosted"):
                key_env = model_row.get("key_env", "")
                if key_env and key_env in key_names_set:
                    model_row["key_set"] = True
                elif key_env:
                    model_row["key_set"] = False

            # vision flag: True when some seat in cfg["seats"]["seats"] has
            # vision:true and lists a chat provider whose model equals the row's
            # model, or when has_vision is True.
            if model_name in vision_models:
                model_row["vision"] = True
            elif has_vision:
                model_row["vision"] = True

    return providers
