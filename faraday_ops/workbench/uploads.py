"""Routes whose body is a picture, a document or a recording.

The control service and the app's web host both limit request bodies; they share
this list so a route cannot be allowed by one and refused by the other.
"""
from __future__ import annotations

UPLOAD_ROUTES = frozenset(
    {"/v1/workbench/projects/attach", "/v1/workbench/projects/attach-file", "/v1/voice/transcribe"}
)
UPLOAD_BODY_BYTES = 9 * 1024 * 1024


def body_limit(route: str, ordinary: int) -> int:
    path = route.split("?", 1)[0]
    return max(ordinary, UPLOAD_BODY_BYTES) if path in UPLOAD_ROUTES else ordinary
