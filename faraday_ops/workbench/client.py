"""A small JSON client for the owner-only workbench UDS."""

from __future__ import annotations

import http.client
import json
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .. import paths, sockpath

DEFAULT_TIMEOUT = 10.0
DEFAULT_MAX_BYTES = 1_000_000
# A run stream is idle while a model loads or an approval waits; the server
# sends a keepalive every 10 s, so a stream read waits this long, not `timeout`.
STREAM_IDLE_TIMEOUT = 35.0


class WorkbenchClientError(RuntimeError):
    def __init__(
        self, status: int, message: str, payload: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.payload = payload or {}


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float) -> None:
        super().__init__("localhost", timeout=timeout)
        self.unix_path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix_path)


class WorkbenchClient:
    def __init__(
        self,
        *,
        socket_path: str | Path | None = None,
        token_path: str | Path | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        max_bytes: int = DEFAULT_MAX_BYTES,
    ) -> None:
        self.socket_path = (
            sockpath.fit(Path(socket_path).expanduser())
            if socket_path
            else paths.control_socket_path()
        )
        token_file = (
            Path(token_path).expanduser() if token_path else paths.control_token_path()
        )
        try:
            self.token = token_file.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise WorkbenchClientError(0, f"cannot read control token: {exc}") from exc
        if not self.token:
            raise WorkbenchClientError(0, "control token is empty")
        self.timeout = max(0.1, float(timeout))
        self.max_bytes = max(1024, int(max_bytes))

    def get(self, path: str) -> dict[str, Any]:
        return self._request("GET", path)

    def post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", path, body)

    def _request(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        encoded = (
            json.dumps(body, default=str).encode("utf-8") if body is not None else None
        )
        connection = _UnixConnection(str(self.socket_path), self.timeout)
        headers = {"Authorization": f"Bearer {self.token}"}
        if encoded is not None:
            headers.update(
                {
                    "Content-Type": "application/json",
                    "Content-Length": str(len(encoded)),
                }
            )
        try:
            connection.request(method, path, body=encoded, headers=headers)
            response = connection.getresponse()
            raw = response.read(self.max_bytes + 1)
            status = response.status
        except (OSError, http.client.HTTPException) as exc:
            raise WorkbenchClientError(0, f"workbench request failed: {exc}") from exc
        finally:
            connection.close()
        if len(raw) > self.max_bytes:
            raise WorkbenchClientError(
                status, "workbench response is larger than the limit"
            )
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise WorkbenchClientError(
                status, "workbench returned non-JSON data"
            ) from exc
        if not isinstance(payload, dict):
            raise WorkbenchClientError(status, "workbench returned a non-object")
        if status >= 400 or payload.get("ok") is False:
            error = payload.get("error")
            message = (
                error.get("message")
                if isinstance(error, dict)
                else str(error or f"HTTP {status}")
            )
            raise WorkbenchClientError(status, message, payload)
        return payload

    def stream(self, path: str) -> Iterator[dict[str, Any]]:
        connection = _UnixConnection(str(self.socket_path), self.timeout)
        try:
            connection.request(
                "GET", path, headers={"Authorization": f"Bearer {self.token}"}
            )
            # Held now: a `Connection: close` reply detaches it from `connection`.
            sock = connection.sock
            response = connection.getresponse()
            if response.status != 200:
                raise WorkbenchClientError(
                    response.status, f"stream failed with HTTP {response.status}"
                )
            if sock is not None:
                sock.settimeout(max(self.timeout, STREAM_IDLE_TIMEOUT))
            for line in response:
                try:
                    text = line.decode("utf-8").strip()
                except UnicodeDecodeError as exc:
                    raise WorkbenchClientError(
                        200, "stream returned non-UTF-8 data"
                    ) from exc
                if not text or text.startswith((":", "event:", "id:", "retry:")):
                    continue
                if text.startswith("data:"):
                    text = text[len("data:") :].strip()
                    if not text:
                        continue
                try:
                    event = json.loads(text)
                except json.JSONDecodeError as exc:
                    raise WorkbenchClientError(
                        200, "stream returned non-JSON data"
                    ) from exc
                if isinstance(event, dict):
                    yield event
        except (OSError, http.client.HTTPException) as exc:
            raise WorkbenchClientError(0, f"workbench stream failed: {exc}") from exc
        finally:
            connection.close()
