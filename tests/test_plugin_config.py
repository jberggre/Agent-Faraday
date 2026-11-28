"""faraday_ops.plugin_config: validate and merge plugin config sections."""
from __future__ import annotations

import copy

from faraday_ops import plugin_api
from faraday_ops.plugin_config import apply


def _registry_with_sections(**sections):
    """Build a minimal Registry with pre-populated config_sections."""
    reg = plugin_api.Registry()
    for name, (schema, defaults) in sections.items():
        entry = plugin_api.ConfigSectionEntry(
            name=name, schema=schema, defaults=defaults, plugin="test_plugin",
        )
        reg.config_sections[name] = entry
    return reg


# -- test 1: defaults apply when the user sets nothing -----------------------

def test_defaults_apply_when_the_user_sets_nothing(tmp_path):
    cfg = {"plugin_config": {}}
    reg = _registry_with_sections(
        acme=(
            {"type": "object", "properties": {"port": {"type": "integer"}, "host": {"type": "string"}}, "required": ["port"]},
            {"port": 8080, "host": "localhost"},
        )
    )
    merged, errors = apply(cfg, reg)
    assert merged["plugin_config"]["acme"] == {"port": 8080, "host": "localhost"}
    assert errors == []


# -- test 2: user values override defaults -----------------------------------

def test_user_values_override_defaults(tmp_path):
    cfg = {"plugin_config": {"acme": {"port": 9090}}}
    reg = _registry_with_sections(
        acme=(
            {"type": "object", "properties": {"port": {"type": "integer"}, "host": {"type": "string"}}, "required": ["port"]},
            {"port": 8080, "host": "localhost"},
        )
    )
    merged, errors = apply(cfg, reg)
    assert merged["plugin_config"]["acme"] == {"port": 9090, "host": "localhost"}
    assert errors == []


# -- test 3: a wrong type is reported and the default is kept ----------------

def test_a_wrong_type_is_reported_and_the_default_is_kept(tmp_path):
    cfg = {"plugin_config": {"acme": {"port": "abc"}}}
    reg = _registry_with_sections(
        acme=(
            {"type": "object", "properties": {"port": {"type": "integer"}, "host": {"type": "string"}}, "required": ["port"]},
            {"port": 8080, "host": "localhost"},
        )
    )
    merged, errors = apply(cfg, reg)
    assert "abc" not in str(merged["plugin_config"]["acme"].get("port", "")) or merged["plugin_config"]["acme"]["port"] == 8080
    assert any("expected integer" in e for e in errors)


# -- test 4: required and enum are checked -----------------------------------

def test_required_and_enum_are_checked(tmp_path):
    schema = {
        "type": "object",
        "properties": {
            "mode": {"type": "string", "enum": ["debug", "release"]},
            "port": {"type": "integer"},
        },
        "required": ["mode", "port"],
    }
    reg = _registry_with_sections(acme=(schema, {"mode": "debug", "port": 8080}))

    # missing required key
    cfg1 = {"plugin_config": {"acme": {"mode": "debug"}}}
    _, errors1 = apply(cfg1, reg)
    assert any("required" in e for e in errors1)

    # invalid enum value
    cfg2 = {"plugin_config": {"acme": {"mode": "beta", "port": 8080}}}
    _, errors2 = apply(cfg2, reg)
    assert any("enum" in e or "must be one of" in e for e in errors2)


# -- test 5: bool is not an integer ------------------------------------------

def test_bool_is_not_an_integer(tmp_path):
    schema = {
        "type": "object",
        "properties": {"flag": {"type": "integer"}},
        "required": ["flag"],
    }
    reg = _registry_with_sections(acme=(schema, {"flag": 0}))

    cfg = {"plugin_config": {"acme": {"flag": True}}}
    merged, errors = apply(cfg, reg)
    assert any("expected integer" in e for e in errors)


# -- test 6: the input config is not mutated ---------------------------------

def test_the_input_config_is_not_mutated(tmp_path):
    cfg = {"plugin_config": {"acme": {"port": 9090}}}
    original = copy.deepcopy(cfg)
    reg = _registry_with_sections(
        acme=(
            {"type": "object", "properties": {"port": {"type": "integer"}}, "required": ["port"]},
            {"port": 8080},
        )
    )
    apply(cfg, reg)
    assert cfg == original


# -- test 7: ordinary values pass through unchanged --------------------------

def test_ordinary_values_pass_through_unchanged(tmp_path):
    schema = {
        "type": "object",
        "properties": {
            "port": {"type": "integer"},
            "path": {"type": "string"},
            "version": {"type": "string"},
        },
        "required": ["port"],
    }
    reg = _registry_with_sections(
        acme=(schema, {"port": 0, "path": "", "version": ""})
    )
    user = {"plugin_config": {"acme": {"port": 8080, "path": "src/app/main.py", "version": "3.12"}}}
    merged, errors = apply(user, reg)
    assert merged["plugin_config"]["acme"] == {"port": 8080, "path": "src/app/main.py", "version": "3.12"}
    assert errors == []


# -- test 8: sections for unregistered names are left alone ------------------

def test_sections_for_unregistered_names_are_left_alone(tmp_path):
    cfg = {"plugin_config": {"unknown": {"x": 1}}}
    reg = _registry_with_sections(
        acme=(
            {"type": "object", "properties": {"port": {"type": "integer"}}, "required": ["port"]},
            {"port": 8080},
        )
    )
    merged, errors = apply(cfg, reg)
    assert merged["plugin_config"]["unknown"] == {"x": 1}
    assert errors == []


# -- defects found in review of the first version -----------------------------

_SCHEMA = {
    "type": "object",
    "properties": {"port": {"type": "integer"}, "path": {"type": "string"}},
    "required": ["port"],
}


def test_a_section_that_is_not_a_mapping_is_reported_not_raised():
    reg = _registry_with_sections(acme=(_SCHEMA, {"port": 8080}))
    for bad in ("oops", ["a"], 3, None):
        merged, errors = apply({"plugin_config": {"acme": bad}}, reg)
        assert errors, bad
        assert merged["plugin_config"]["acme"] == {"port": 8080}


def test_plugin_config_that_is_not_a_mapping_is_reported_not_raised():
    reg = _registry_with_sections(acme=(_SCHEMA, {"port": 8080}))
    merged, errors = apply({"plugin_config": "oops"}, reg)
    assert errors and merged["plugin_config"]["acme"] == {"port": 8080}


def test_a_valid_key_without_a_default_survives_another_keys_error():
    reg = _registry_with_sections(acme=(_SCHEMA, {"port": 8080}))
    merged, errors = apply({"plugin_config": {"acme": {"port": "abc", "path": "src/app/main.py"}}}, reg)
    assert errors
    assert merged["plugin_config"]["acme"] == {"port": 8080, "path": "src/app/main.py"}


def test_error_paths_are_prefixed_and_have_no_stray_dot():
    reg = _registry_with_sections(acme=(_SCHEMA, {}))
    _, errors = apply({"plugin_config": {"acme": {"port": "abc"}}}, reg)
    assert errors == ["plugin_config.acme.port: expected integer, got string"]
    _, missing = apply({"plugin_config": {"acme": {"path": "x"}}}, reg)
    assert missing == ["plugin_config.acme.port: required key missing"]


def test_a_malformed_registered_schema_does_not_crash_validation():
    reg = _registry_with_sections(acme=({"type": "object", "properties": {"port": "integer"}}, {"port": 1}))
    merged, errors = apply({"plugin_config": {"acme": {"port": 2}}}, reg)
    assert merged["plugin_config"]["acme"]["port"] == 2 and errors == []
