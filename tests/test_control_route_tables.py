"""Tests for the route tables in faraday_ops.control.server."""

from faraday_ops.control import server


class _FakeServer:
    """Minimal stub so ControlHandler can be inspected without a real socket."""


def _get_tables():
    """Return (name, table) pairs for the two route dicts on ControlHandler."""
    tables = []
    for name in ("_GET_ROUTES", "_POST_ROUTES"):
        attr = getattr(server.ControlHandler, name)
        assert isinstance(attr, dict), f"{name} is not a dict"
        tables.append((name, attr))
    return tables


class TestEveryRouteNamesAMethod:
    def test_every_route_names_a_method(self):
        for table_name, routes in _get_tables():
            for path, method_name in routes.items():
                assert hasattr(server.ControlHandler, method_name), (
                    f"{table_name}[{path}] names {method_name!r} which is not "
                    f"a method on ControlHandler"
                )
                attr = getattr(server.ControlHandler, method_name)
                assert callable(attr), (
                    f"{table_name}[{path}] -> {method_name!r} is not callable"
                )


class TestPathsLookLikeV1Paths:
    def test_paths_look_like_v1_paths(self):
        for table_name, routes in _get_tables():
            for path in routes:
                assert path.startswith("/v1/"), (
                    f"{table_name}[{path!r}] does not start with /v1/"
                )
                assert not path.endswith("/") or path == "/", (
                    f"{table_name}[{path!r}] has a trailing slash"
                )


class TestGetAndPostMethodsUseTheirOwnPrefix:
    def test_get_and_post_methods_use_their_own_prefix(self):
        get_routes = server.ControlHandler._GET_ROUTES
        post_routes = server.ControlHandler._POST_ROUTES

        for path, method_name in get_routes.items():
            assert method_name.startswith("_get_"), (
                f"_GET_ROUTES[{path!r}] -> {method_name!r} does not start with _get_"
            )

        for path, method_name in post_routes.items():
            assert method_name.startswith("_post_"), (
                f"_POST_ROUTES[{path!r}] -> {method_name!r} does not start with _post_"
            )
