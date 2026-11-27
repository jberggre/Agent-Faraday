"""Text embeddings: the two Ollama routes, and every refusal named.

No HTTP here. `urlopen` is replaced by a recorder, so these tests can assert the
exact route, payload and error the caller sees - which matters because `embed`
retries the pre-0.4 route whenever the new one fails, and a caller cannot tell
those two failures apart from the outside.
"""
from __future__ import annotations

import io
import json
import urllib.error

import pytest

from faraday_ops import embed as embed_mod
from faraday_ops.embed import EmbedError

TEXT = "duck soap dish with a drainage slot"


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args: object) -> None:
        return None


def serve(monkeypatch, responses: dict[str, object]) -> list[dict[str, object]]:
    """Answer /api/embed and /api/embeddings from `responses`; record the calls.

    A value may be bytes for a body or an exception to raise.
    """
    calls: list[dict[str, object]] = []

    def urlopen(request, timeout=None):
        route = request.full_url.rsplit("/", 1)[-1]
        calls.append(
            {
                "url": request.full_url,
                "payload": json.loads(request.data.decode("utf-8")),
                "timeout": timeout,
            }
        )
        answer = responses[route]
        if isinstance(answer, BaseException):
            raise answer
        return Response(answer)  # type: ignore[arg-type]

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    return calls


def http_error(url: str, code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, "boom", None, None)


# -- the routes ------------------------------------------------------------
def test_the_current_route_returns_its_vector(monkeypatch):
    calls = serve(monkeypatch, {"embed": b'{"embeddings": [[0.5, 0.25, -1.0]]}'})

    assert embed_mod.embed(TEXT) == [0.5, 0.25, -1.0]
    assert len(calls) == 1
    assert calls[0]["url"] == f"{embed_mod.DEFAULT_HOST}/api/embed"
    assert calls[0]["payload"] == {"model": embed_mod.DEFAULT_MODEL, "input": TEXT}


def test_the_older_route_is_the_fallback(monkeypatch):
    calls = serve(
        monkeypatch,
        {
            "embed": http_error(f"{embed_mod.DEFAULT_HOST}/api/embed", 404),
            "embeddings": b'{"embedding": [0.1, 0.2]}',
        },
    )

    assert embed_mod.embed(TEXT) == [0.1, 0.2]
    assert [call["payload"] for call in calls] == [
        {"model": embed_mod.DEFAULT_MODEL, "input": TEXT},
        {"model": embed_mod.DEFAULT_MODEL, "prompt": TEXT},
    ]


def test_a_short_vector_is_returned_as_is_not_padded(monkeypatch):
    serve(monkeypatch, {"embed": b'{"embeddings": [[1.0]]}'})

    assert embed_mod.embed(TEXT) == [1.0]


def test_model_and_host_can_be_chosen(monkeypatch):
    calls = serve(monkeypatch, {"embed": b'{"embeddings": [[0.0]]}'})
    monkeypatch.setenv(embed_mod.HOST_ENV, "http://gpu-box:11434/")

    embed_mod.embed(TEXT, model="mxbai-embed-large")

    assert calls[0]["payload"]["model"] == "mxbai-embed-large"
    assert calls[0]["url"] == "http://gpu-box:11434/api/embed"  # trailing slash dropped

    embed_mod.embed(TEXT, host="http://127.0.0.1:9999")
    assert calls[1]["url"] == "http://127.0.0.1:9999/api/embed"  # argument beats env


def test_an_empty_text_is_refused_before_any_request(monkeypatch):
    def never(*args: object, **kwargs: object):
        raise AssertionError("embed called the network for empty text")

    monkeypatch.setattr("urllib.request.urlopen", never)

    for blank in ("", "   \n"):
        with pytest.raises(EmbedError, match="empty text"):
            embed_mod.embed(blank)


# -- refusals --------------------------------------------------------------
def test_an_unreachable_service_is_one_named_error(monkeypatch):
    serve(
        monkeypatch,
        {
            "embed": urllib.error.URLError("connection refused"),
            "embeddings": urllib.error.URLError("connection refused"),
        },
    )

    with pytest.raises(EmbedError, match="unreachable at http://127.0.0.1:11434/api/embeddings"):
        embed_mod.embed(TEXT)


def test_an_http_status_is_reported_with_its_code(monkeypatch):
    serve(
        monkeypatch,
        {
            "embed": http_error(f"{embed_mod.DEFAULT_HOST}/api/embed", 404),
            "embeddings": http_error(f"{embed_mod.DEFAULT_HOST}/api/embeddings", 503),
        },
    )

    with pytest.raises(EmbedError, match="HTTP 503"):
        embed_mod.embed(TEXT)


def test_a_non_json_body_is_named(monkeypatch):
    serve(monkeypatch, {"embed": b"<html>nope</html>", "embeddings": b"not json"})

    with pytest.raises(EmbedError, match="non-JSON body"):
        embed_mod.embed(TEXT)


def test_json_that_is_not_an_object_is_named(monkeypatch):
    serve(monkeypatch, {"embed": b"[1, 2]", "embeddings": b"[]"})

    with pytest.raises(EmbedError, match="returned list, expected an object"):
        embed_mod.embed(TEXT)


def test_a_missing_vector_is_refused_not_guessed(monkeypatch):
    serve(monkeypatch, {"embed": b'{"embeddings": []}', "embeddings": b"{}"})

    with pytest.raises(EmbedError, match="no vector"):
        embed_mod.embed(TEXT)


def test_a_non_numeric_vector_is_refused(monkeypatch):
    serve(
        monkeypatch,
        {
            "embed": b'{"embeddings": []}',  # falls through to the older route
            "embeddings": b'{"embedding": [0.1, "wide"]}',
        },
    )

    with pytest.raises(EmbedError, match="not numeric"):
        embed_mod.embed(TEXT)
