"""Stop waiting for a local model server that is saying nothing.

A server that is working out a tool call can send no line for a minute, and a check made once per line is not
made at all in that time. A thread makes it instead, and hangs up; the server then stops working on the call.
Only plain http is handled: that is a server on this computer. Anything else is opened as before.
"""
from __future__ import annotations

import contextlib
import functools
import http.client
import socket
import threading
import urllib.request
from collections.abc import Callable, Iterator
from typing import Any

POLL_S = 0.25


class Held:
    """The connection of one call, and whether it was hung up on purpose."""

    def __init__(self) -> None:
        self.sock: socket.socket | None = None
        self.fired = False

    def hang_up(self) -> None:
        self.fired = True
        if self.sock is not None:
            with contextlib.suppress(OSError):
                self.sock.shutdown(socket.SHUT_RDWR)


class _Connection(http.client.HTTPConnection):
    def __init__(self, held: Held, host: str, **kwargs: Any) -> None:
        super().__init__(host, **kwargs)
        self._held = held

    def connect(self) -> None:
        super().connect()
        self._held.sock = self.sock
        if self._held.fired:  # asked to stop while it was connecting
            self._held.hang_up()


class _Handler(urllib.request.HTTPHandler):
    def __init__(self, held: Held) -> None:
        super().__init__()
        self._held = held

    def http_open(self, req: urllib.request.Request) -> Any:
        return self.do_open(functools.partial(_Connection, self._held), req)


@contextlib.contextmanager
def opened(
    request: urllib.request.Request, timeout: float, should_cancel: Callable[[], bool] | None
) -> Iterator[tuple[Any, Held]]:
    """`urlopen`, watched. The caller asks `held.fired` whether an error or an early end was the hang-up."""
    held = Held()
    if should_cancel is None or request.type != "http":
        with urllib.request.urlopen(request, timeout=timeout) as response:
            yield response, held
        return
    over = threading.Event()

    def watch() -> None:
        while not over.wait(POLL_S):
            if should_cancel():
                held.hang_up()
                return

    watcher = threading.Thread(target=watch, name="model-call-watch", daemon=True)
    watcher.start()
    try:
        with urllib.request.build_opener(_Handler(held)).open(request, timeout=timeout) as response:
            yield response, held
    except (OSError, http.client.HTTPException, ValueError) as exc:
        if held.fired:
            raise HungUp from exc
        if isinstance(exc, http.client.HTTPException):
            raise OSError(f"the connection ended early ({type(exc).__name__})") from exc
        raise
    finally:
        over.set()
    if held.fired:
        raise HungUp


class HungUp(Exception):
    """The call was ended because it was asked to."""
