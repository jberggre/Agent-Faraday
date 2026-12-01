"""Turning an add-on on can take minutes; the App's host must not give up first."""
from __future__ import annotations

from faraday_ops import connectors
from faraday_ops.workbench import host


def test_only_the_slow_route_waits_long():
    assert host.upstream_timeout("/v1/connectors/enable") > connectors.FIRST_START_S
    assert host.upstream_timeout("/v1/connectors/enable?x=1") > connectors.FIRST_START_S
    for route in ("/v1/connectors", "/v1/connectors/disable", "/v1/addons", "/v1/connectors/enable/more"):
        assert host.upstream_timeout(route) == 30.0
