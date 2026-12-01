from __future__ import annotations

from faraday_ops.workbench import host
from faraday_ops.workbench.uploads import body_limit


def test_a_five_megabyte_picture_fits_both_servers():
    needed = 5 * 1024 * 1024 * 4 // 3 + 1000
    assert body_limit("/v1/workbench/projects/attach?x=1", host.MAX_BODY) > needed


def test_every_other_route_keeps_its_limit():
    for route in ("/v1/workbench/runs", "/v1/workbench/projects", "/v1/voice/transcribe/x", "/v1/chat"):
        assert body_limit(route, 1000) == 1000


def test_a_larger_configured_limit_is_kept():
    assert body_limit("/v1/voice/transcribe", 50_000_000) == 50_000_000


def test_the_web_host_uses_the_shared_limit():
    import inspect

    assert "body_limit(upstream" in inspect.getsource(host)
