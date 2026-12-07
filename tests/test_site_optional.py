"""Tests for making operator.site optional on public paths."""
from __future__ import annotations

import sys
from argparse import Namespace
from unittest.mock import MagicMock, patch

import pytest

from faraday_ops import config as config_mod


def test_site_config_or_none_is_none_without_operator_site():
    """site_config_or_none returns None when operator.site is absent."""
    # Empty config
    assert config_mod.site_config_or_none({}) is None
    # operator section but no site key
    assert config_mod.site_config_or_none({"operator": {}}) is None
    # With a valid site config (must include command to pass SiteConfig validation)
    cfg = {"operator": {"site": {"url": "http://127.0.0.1:9000/", "command": ["node", "server.js"]}}}
    result = config_mod.site_config_or_none(cfg)
    assert result is not None
    assert isinstance(result, config_mod.SiteConfig)
    assert result.url == "http://127.0.0.1:9000/"
    # Non-dict operator.site raises ConfigError
    with pytest.raises(config_mod.ConfigError, match="operator.site must be a mapping"):
        config_mod.site_config_or_none({"operator": {"site": "not-a-dict"}})


def test_strict_site_config_error_names_the_setting():
    """site_config raises ConfigError with a helpful message when operator.site is missing."""
    with pytest.raises(config_mod.ConfigError) as exc_info:
        config_mod.site_config({})
    assert "no site configured: add operator.site to ~/.faraday/config.yaml" in str(exc_info.value)


def test_control_view_without_a_site_says_no_site_configured():
    """control.view.snapshot returns 'no site configured' in site detail when operator.site is absent."""
    from faraday_ops.control import view as view_mod
    from datetime import datetime, UTC

    cfg = {}
    # Stub out slow probes that would otherwise hang or fail
    with patch.object(view_mod, "_slow", return_value=({"ok": False, "available": False, "detail": "stubbed"}, datetime.now(UTC), False)):
        with patch("faraday_ops.units.load", return_value=[]):
            with patch("faraday_ops.units.runtime", return_value=[]):
                with patch("faraday_ops.units.drift", return_value={"ok": True}):
                    with patch("faraday_ops.control.hostinfo.read", return_value={"cpu": {}, "memory": {}, "disk": [], "load": {}, "uptime_s": 0}):
                        with patch("faraday_ops.sensors.snapshot", return_value={}):
                            with patch("faraday_ops.control.netinfo.snapshot", return_value={"tunnel": {"active": False}}):
                                with patch("faraday_ops.state_view.snapshot") as mock_state:
                                    mock_state.return_value.as_dict.return_value = {}
                                    snap = view_mod.snapshot(cfg, force=True)
                                    assert snap["site"]["detail"] == "no site configured"
                                    assert snap["site"]["http"]["detail"] == "no site configured"


def test_site_hub_without_a_site_says_no_site_configured():
    """site_hub.collect_sites and collect_telemetry do not raise when operator.site is absent."""
    from faraday_ops.workbench import site_hub

    cfg = {}
    store = MagicMock()
    store.list_projects.return_value = []

    # collect_sites should not raise
    cards = site_hub.collect_sites(cfg, store, home=__import__("pathlib").Path("/tmp"), snapshot=None, probe_http=False)
    assert isinstance(cards, list)

    # collect_telemetry with snapshot=None should include "no site configured" in activity detail
    telemetry = site_hub.collect_telemetry(cfg, snapshot=None)
    assert "no site configured" in telemetry["activity"].get("detail", "")

    # collect_telemetry with a snapshot that has no site configured
    snapshot = {"site": {"configured": False, "detail": "no site configured"}}
    telemetry2 = site_hub.collect_telemetry(cfg, snapshot=snapshot)
    assert "no site configured" in telemetry2["activity"].get("detail", "")


def test_supervisor_without_a_site_exits_1_with_one_sentence():
    """cli.cmd_supervise exits 1 and prints a clean message when operator.site is absent."""
    from faraday_ops import cli

    cfg = {}
    args = Namespace(once=True)

    # Mock SiteSupervisor so the function doesn't return early
    mock_supervisor_cls = MagicMock()
    with patch.object(cli, "SiteSupervisor", mock_supervisor_cls):
        # Capture stderr
        import io
        stderr_capture = io.StringIO()
        old_stderr = sys.stderr
        sys.stderr = stderr_capture
        try:
            exit_code = cli.cmd_supervise(cfg, args)
        finally:
            sys.stderr = old_stderr

    assert exit_code == 1
    stderr_text = stderr_capture.getvalue()
    assert "no site configured: add operator.site to ~/.faraday/config.yaml" in stderr_text
    # Should not contain a traceback
    assert "Traceback" not in stderr_text