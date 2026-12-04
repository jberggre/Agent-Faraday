"""A monthly spend ledger that refuses hosted calls it cannot price or afford.

Hosted models cost money, so nothing here defaults to spending: with no
`spend.monthly_cap_usd` configured a hosted call is refused, and a model without
a `spend.prices.<model>` entry is refused rather than guessed. Prices are USD
per million tokens: `input`, `output`, and optionally `cache_read` and
`cache_write`. The month is the UTC calendar month.
"""
from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import config as config_mod
from .. import paths

WARN_AT = 0.8


class SpendRefused(RuntimeError):
    """The call was not made; the message says why and what to change."""


def _month(now: datetime | None = None) -> str:
    return (now or datetime.now(UTC)).strftime("%Y-%m")


class SpendLedger:
    def __init__(self, cfg: dict[str, Any], path: str | Path | None = None, *, clock=None) -> None:
        self.cfg = cfg
        self.path = Path(path) if path else paths.workbench_db()
        self._clock = clock or (lambda: datetime.now(UTC))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS spend (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "month TEXT NOT NULL, model TEXT NOT NULL, usd REAL NOT NULL, "
                "input INTEGER NOT NULL, output INTEGER NOT NULL, at TEXT NOT NULL)"
            )

    def _db(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10)
        db.execute("PRAGMA journal_mode=WAL")
        return db

    @property
    def cap(self) -> float | None:
        raw = config_mod.get(self.cfg, "spend", "monthly_cap_usd", default=None)
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return None
        return value if value > 0 else None

    def price(self, model: str) -> dict[str, float] | None:
        raw = config_mod.get(self.cfg, "spend", "prices", model, default=None)
        if not isinstance(raw, dict) or "input" not in raw or "output" not in raw:
            return None
        try:
            return {k: float(v) for k, v in raw.items()}
        except (TypeError, ValueError):
            return None

    def month_total(self) -> float:
        with self._db() as db:
            row = db.execute("SELECT COALESCE(SUM(usd), 0) FROM spend WHERE month = ?", (_month(self._clock()),)).fetchone()
        return float(row[0])

    def status(self) -> dict[str, Any]:
        used, cap = self.month_total(), self.cap
        return {
            "month": _month(self._clock()),
            "usd": round(used, 6),
            "cap": cap,
            "pct": round(100 * used / cap, 1) if cap else None,
            "warn": bool(cap and used >= WARN_AT * cap),
        }

    def check(self, model: str) -> None:
        cap = self.cap
        if cap is None:
            raise SpendRefused(
                "hosted models are off: set spend.monthly_cap_usd to allow spending"
            )
        if self.price(model) is None:
            raise SpendRefused(f"no price for {model!r}: add spend.prices.{model}.input/output")
        used = self.month_total()
        if used >= cap:
            raise SpendRefused(f"monthly cap reached: ${used:.2f} of ${cap:.2f} spent this month")

    def record_flat(self, model: str, usd: float) -> float:
        """One row for a flat per-item price (an image), with no token counts."""
        with self._db() as db:
            db.execute(
                "INSERT INTO spend (month, model, usd, input, output, at) VALUES (?,?,?,?,?,?)",
                (_month(self._clock()), model, float(usd), 0, 0, self._clock().isoformat()),
            )
        return float(usd)

    def record(self, model: str, usage: dict[str, int]) -> float:
        price = self.price(model)
        if price is None:
            return 0.0
        fresh = max(0, int(usage.get("prompt", 0)) - int(usage.get("cache_read", 0)) - int(usage.get("cache_write", 0)))
        usd = (
            fresh * price["input"]
            + int(usage.get("cache_read", 0)) * price.get("cache_read", price["input"])
            + int(usage.get("cache_write", 0)) * price.get("cache_write", price["input"])
            + int(usage.get("completion", 0)) * price["output"]
        ) / 1_000_000
        with self._db() as db:
            db.execute(
                "INSERT INTO spend (month, model, usd, input, output, at) VALUES (?,?,?,?,?,?)",
                (
                    _month(self._clock()),
                    model,
                    usd,
                    int(usage.get("prompt", 0)),
                    int(usage.get("completion", 0)),
                    self._clock().isoformat(),
                ),
            )
        return usd
