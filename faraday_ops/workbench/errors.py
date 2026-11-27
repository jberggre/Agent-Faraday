"""One JSON-safe error shape for the workbench service and runtime."""

from __future__ import annotations


class WorkbenchError(RuntimeError):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
