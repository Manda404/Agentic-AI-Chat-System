"""Atomic daily remote-request budget, shared by workers using the same local file.

Reserve before sending, including failed/cancelled attempts. Never reset on a
process restart or silently bypass the guard when storage is unavailable.
"""
import asyncio
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from app.config.settings import settings


class ProviderBudgetError(RuntimeError):
    def __init__(self, reason="provider_daily_limit"):
        self.reason = reason
        super().__init__(reason)


def _reserve(path: str, limit: int, day: str) -> None:
    if limit == 0:
        raise ProviderBudgetError()
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=5)) as db:
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS daily_usage (day TEXT PRIMARY KEY, calls INTEGER NOT NULL)")
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT calls FROM daily_usage WHERE day = ?", (day,)).fetchone()
                if row and row[0] >= limit:
                    raise ProviderBudgetError()
                db.execute("INSERT INTO daily_usage VALUES (?, 1) ON CONFLICT(day) DO UPDATE SET calls = calls + 1", (day,))
    except (OSError, sqlite3.Error) as exc:
        raise ProviderBudgetError("provider_budget_unavailable") from exc


def calls_today() -> int:
    """Remote attempts already counted for the current UTC day."""
    try:
        with closing(sqlite3.connect(f"file:{settings.provider_budget_path}?mode=ro", uri=True, timeout=5)) as db:
            row = db.execute("SELECT calls FROM daily_usage WHERE day = ?", (datetime.now(timezone.utc).date().isoformat(),)).fetchone()
    except sqlite3.Error:
        return 0  # No call has created the counter yet.
    return row[0] if row else 0


async def reserve_provider_call() -> None:
    await asyncio.to_thread(_reserve, settings.provider_budget_path,
                            settings.provider_daily_request_limit,
                            datetime.now(timezone.utc).date().isoformat())
