"""Kiwi's history and memory, in one SQLite file on this computer (data/history.db)."""

from __future__ import annotations

import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from . import config

# How much of the past goes to the model with a request. Small on purpose: it is paid for every time.
RECENT_MESSAGES = 8
RECENT_SECONDS = 3 * 3600
CONTEXT_CHARS = 1900  # the brain accepts up to 2000


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


class History:
    def __init__(self, path: Path | None = None):
        self.path = path or config.DATA_DIR / "history.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._db()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, ts REAL, role TEXT, text TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS facts (id INTEGER PRIMARY KEY, ts REAL, text TEXT)")

    def _db(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=5)

    def add(self, role: str, text: str, ts: float | None = None) -> None:
        with closing(self._db()) as db, db:
            db.execute("INSERT INTO messages (ts, role, text) VALUES (?, ?, ?)", (ts or time.time(), role, text))

    def search(self, query: str = "", limit: int = 200) -> list[dict]:
        sql = "SELECT ts, role, text FROM messages"
        args: list = []
        if query.strip():
            sql += " WHERE text LIKE ? ESCAPE '\\'"
            args.append(_like(query.strip()))
        with closing(self._db()) as db:
            rows = db.execute(sql + " ORDER BY id DESC LIMIT ?", (*args, limit)).fetchall()
        return [{"ts": ts, "role": role, "text": text} for ts, role, text in reversed(rows)]

    def remember(self, fact: str) -> None:
        with closing(self._db()) as db, db:
            db.execute("INSERT INTO facts (ts, text) VALUES (?, ?)", (time.time(), fact))

    def facts(self) -> list[str]:
        with closing(self._db()) as db:
            return [r[0] for r in db.execute("SELECT text FROM facts ORDER BY id")]

    def forget(self, about: str) -> int:
        with closing(self._db()) as db, db:
            return db.execute("DELETE FROM facts WHERE text LIKE ? ESCAPE '\\'", (_like(about),)).rowcount

    def context(self, now: float | None = None) -> str:
        """What the model is told about the past: remembered facts and the last few messages."""
        now = now or time.time()
        with closing(self._db()) as db:
            rows = db.execute(
                "SELECT role, text FROM messages WHERE ts > ? ORDER BY id DESC LIMIT ?",
                (now - RECENT_SECONDS, RECENT_MESSAGES),
            ).fetchall()
        parts = []
        facts = self.facts()
        if facts:
            parts.append(("Things the user asked you to remember:\n" + "\n".join(f"- {f}" for f in facts))[:700])
        lines: list[str] = []
        room = CONTEXT_CHARS - sum(len(p) for p in parts) - 80
        for role, text in rows:  # newest first, so the newest survive the cap
            line = f"{'User' if role == 'you' else 'Kiwi'}: {' '.join(text.split())[:280]}"
            if len(line) + 1 > room:
                break
            room -= len(line) + 1
            lines.append(line)
        if lines:
            parts.append("The conversation so far (oldest first):\n" + "\n".join(reversed(lines)))
        return "\n\n".join(parts)


REMEMBER = re.compile(r"^\s*(?:hey kiwi[,\s]+)?(?:please\s+)?remember(?:\s+that)?[,:\s]+(.{3,300})$", re.I | re.S)
FORGET = re.compile(r"^\s*(?:hey kiwi[,\s]+)?(?:please\s+)?forget(?:\s+(?:that|about))?[,:\s]+(.{3,200}?)[.!]*$", re.I)


def memory_command(text: str, history: History) -> str | None:
    """Handle "remember that ..." and "forget ..." without a model. Returns Kiwi's reply, or None."""
    if m := REMEMBER.match(text):
        fact = " ".join(m.group(1).split()).rstrip(".!")
        history.remember(fact)
        return f"Noted for the archives of the revolution, Sir: {fact}."
    if m := FORGET.match(text):
        n = history.forget(" ".join(m.group(1).split()))
        return "Purged from the records, Sir." if n else "I had nothing on file about that, Sir."
    return None
