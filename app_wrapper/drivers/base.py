"""Typed contracts and error codes for app_wrapper drivers."""
from __future__ import annotations

from abc import ABC, abstractmethod
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class WrapperErrorCode(str, Enum):
    """Explicit failure classification for circuit breaking and fallback decisions."""

    NONE = "NONE"
    AUTH_REQUIRED = "AUTH_REQUIRED"
    RATE_LIMITED = "RATE_LIMITED"
    CDP_OFFLINE = "CDP_OFFLINE"
    TIMEOUT = "TIMEOUT"
    SELECTOR_ERROR = "SELECTOR_ERROR"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    UNKNOWN = "UNKNOWN"


class WrapperResult(BaseModel):
    """Normalized execution result returned by wrapped app drivers and dispatcher."""

    app: str
    text: str = ""
    artifacts: list[str] = Field(default_factory=list)
    error_code: WrapperErrorCode = WrapperErrorCode.NONE
    error_message: str | None = None
    fallback_used: bool = False
    elapsed_ms: int = 0
    metadata: dict[str, Any] = Field(default_factory=dict)


class BaseAppDriver(ABC):
    """Contract implemented by all wrapped web and native drivers."""

    requires_approval: bool = False

    @abstractmethod
    async def run(
        self,
        prompt: str,
        action: str = "chat",
        session_mode: str = "ephemeral",
    ) -> WrapperResult:
        """Execute a prompt against the target app."""

    @abstractmethod
    async def health_check(self) -> bool:
        """Return True if the driver backend is currently reachable/ready."""
