"""Fixed-schema owner preferences; no arbitrary markup or widget code."""

from __future__ import annotations

from typing import Any

from .store import PREFERENCE_DEFAULTS, WorkbenchStore, validate_preferences


class PreferencesService:
    def __init__(self, store: WorkbenchStore) -> None:
        self.store = store

    @staticmethod
    def defaults() -> dict[str, Any]:
        return {
            key: list(value) if isinstance(value, list) else value
            for key, value in PREFERENCE_DEFAULTS.items()
        }

    @staticmethod
    def validate(patch: dict[str, Any]) -> dict[str, Any]:
        return validate_preferences(patch)

    def read(self) -> dict[str, Any]:
        return self.store.preferences()

    def save(self, patch: dict[str, Any]) -> dict[str, Any]:
        return self.store.save_preferences(patch)

    def reset(self) -> dict[str, Any]:
        return self.store.reset_preferences()
