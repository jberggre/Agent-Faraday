"""Validate and merge plugin config sections.

A plugin registers a `ConfigSectionEntry` (schema and defaults) through the host. Here the
user's values from `cfg["plugin_config"][name]` are laid over the defaults and checked
against a small JSON-Schema subset. Problems come back as strings and are never raised:
the doctor reports them, and a bad value falls back to the default.
"""
from __future__ import annotations

import copy
from typing import Any

from .plugin_api import Registry

_TYPES: dict[str, tuple[type, ...]] = {
    "object": (dict,),
    "string": (str,),
    "number": (int, float),
    "integer": (int,),
    "boolean": (bool,),
    "array": (list,),
}


def _json_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _join(path: str, key: str) -> str:
    return f"{path}.{key}" if path else key


def validate(schema: dict[str, Any], value: Any, path: str = "") -> list[str]:
    """Check `value` against `schema` (`type`, `properties`, `required`, `enum`, `items`).

    A schema that is not a dict, or a keyword written wrongly, checks nothing rather than raising.
    """
    if not isinstance(schema, dict):
        return []
    where = path or "value"
    expected = schema.get("type")
    accepted = _TYPES.get(expected) if isinstance(expected, str) else None
    if accepted is not None:
        wrong = not isinstance(value, accepted) or (isinstance(value, bool) and expected in ("integer", "number"))
        if wrong:
            return [f"{where}: expected {expected}, got {_json_type(value)}"]
    errors: list[str] = []
    allowed = schema.get("enum")
    if isinstance(allowed, list) and value not in allowed:
        errors.append(f"{where}: must be one of {allowed}")
    if isinstance(value, dict):
        for key in schema.get("required") or []:
            if key not in value:
                errors.append(f"{_join(path, str(key))}: required key missing")
        properties = schema.get("properties")
        for key, child in (properties.items() if isinstance(properties, dict) else []):
            if key in value:
                errors.extend(validate(child, value[key], _join(path, key)))
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for index, item in enumerate(value):
            errors.extend(validate(schema["items"], item, f"{path}[{index}]"))
    return errors


def apply(cfg: dict[str, Any], registry: Registry) -> tuple[dict[str, Any], list[str]]:
    """Return a copy of `cfg` with every registered section merged, and the errors found.

    The user's keys go over the defaults. A key whose value is invalid falls back to its
    default (or is left out when it has none) and is reported; every other key is kept.
    """
    merged = copy.deepcopy(cfg)
    errors: list[str] = []
    user = cfg.get("plugin_config")
    if not isinstance(user, dict):
        if user is not None:
            errors.append(f"plugin_config: expected object, got {_json_type(user)}")
        user = {}
    sections = merged["plugin_config"] = copy.deepcopy(user)

    for name, entry in registry.config_sections.items():
        base = f"plugin_config.{name}"
        section = copy.deepcopy(entry.defaults)
        given = user.get(name)
        if given is None and name not in user:
            sections[name] = section
            continue
        if not isinstance(given, dict):
            errors.append(f"{base}: expected object, got {_json_type(given)}")
            sections[name] = section
            continue
        errors.extend(validate(entry.schema, given, base))
        properties = entry.schema.get("properties") if isinstance(entry.schema, dict) else None
        properties = properties if isinstance(properties, dict) else {}
        for key, value in given.items():
            if key in properties and validate(properties[key], value, _join(base, key)):
                continue  # invalid: the default (if any) stays
            section[key] = copy.deepcopy(value)
        sections[name] = section
    return merged, errors
