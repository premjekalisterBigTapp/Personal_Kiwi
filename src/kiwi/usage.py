"""A daily cap on calls to OpenAI, shared by the app and its brain process.

KIWI_DAILY_LIMIT in .env (default 500; 0 turns the cap off).
"""

from __future__ import annotations

import datetime
import os
import sqlite3
from contextlib import closing
from pathlib import Path

DEFAULT_LIMIT = 500
MESSAGE = "Daily limit of {} OpenAI calls reached. Raise KIWI_DAILY_LIMIT in .env, or wait until tomorrow."


class LimitReached(RuntimeError):
    pass


def _path() -> Path:
    from .config import DATA_DIR

    return Path(os.environ.get("KIWI_USAGE_DB") or DATA_DIR / "usage.db")


def limit() -> int:
    from . import config

    try:
        return int(config.value("KIWI_DAILY_LIMIT", str(DEFAULT_LIMIT)))
    except ValueError:
        return DEFAULT_LIMIT


def count() -> None:
    """Record one call. Raises LimitReached instead if today's allowance is used up."""
    cap = limit()
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    today = datetime.date.today().isoformat()
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS calls (day TEXT PRIMARY KEY, n INTEGER NOT NULL)")
        db.execute("INSERT OR IGNORE INTO calls VALUES (?, 0)", (today,))
        if cap > 0 and db.execute("SELECT n FROM calls WHERE day = ?", (today,)).fetchone()[0] >= cap:
            raise LimitReached(MESSAGE.format(cap))
        db.execute("UPDATE calls SET n = n + 1 WHERE day = ?", (today,))


def today() -> int:
    path = _path()
    if not path.is_file():
        return 0
    with closing(sqlite3.connect(path, timeout=5)) as db:
        try:
            row = db.execute("SELECT n FROM calls WHERE day = ?", (datetime.date.today().isoformat(),)).fetchone()
        except sqlite3.OperationalError:
            return 0
    return row[0] if row else 0


def install() -> None:
    """Count every request this process's async HTTP clients make to OpenAI (the brain)."""
    import httpx

    original = httpx.AsyncClient.send
    if getattr(original, "_kiwi_counted", False):
        return

    async def send(self, request, *args, **kwargs):
        if request.url.host.endswith("openai.com"):
            count()
        return await original(self, request, *args, **kwargs)

    send._kiwi_counted = True
    httpx.AsyncClient.send = send
