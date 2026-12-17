"""Things Kiwi answers directly, without a model, a screenshot or a click:
reminders, the calendar and finding files. They take milliseconds and cost nothing."""

from __future__ import annotations

import datetime as dt
import os
import re
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path
from typing import Callable

import httpx

from . import config

LEAD = r"^\s*(?:hey kiwi[,.!\s]+)?(?:please\s+)?(?:can you\s+|could you\s+)?"
UNITS = {"second": 1, "minute": 60, "min": 60, "hour": 3600, "hr": 3600}
NUMBERS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
           "nine": 9, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30, "forty five": 45, "half an": 0.5}


# ---- reminders


def parse_reminder(text: str, now: dt.datetime) -> tuple[dt.datetime, str] | None:
    words = "|".join(sorted(NUMBERS, key=len, reverse=True))
    span = rf"in\s+(?P<n>\d+|{words})\s+(?P<unit>seconds?|minutes?|mins?|hours?|hrs?)"
    clock = r"at\s+(?P<h>\d{1,2})(?:[:.](?P<m>\d{2}))?\s*(?P<ap>a\.?m\.?|p\.?m\.?)?"
    for when in (span, clock):
        for pattern in (rf"{LEAD}remind me\s+{when}\s+(?:to|that|about)\s+(?P<what>.+)$",
                        rf"{LEAD}remind me\s+(?:to|that|about)\s+(?P<what>.+?)\s+{when}[.!\s]*$"):
            m = re.match(pattern, text, re.I)
            if not m:
                continue
            what = m["what"].strip().rstrip(".!")
            if when is span:
                raw = m["n"].lower()
                n = float(raw) if raw.isdigit() else NUMBERS[raw]
                unit = next(v for k, v in UNITS.items() if m["unit"].lower().startswith(k))
                return now + dt.timedelta(seconds=n * unit), what
            hour, minute = int(m["h"]), int(m["m"] or 0)
            ap = (m["ap"] or "").lower().replace(".", "")
            if hour > 23 or minute > 59 or (ap and not 1 <= hour <= 12):
                continue
            if ap:
                hour = hour % 12 + (12 if ap == "pm" else 0)
            due = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            step = dt.timedelta(hours=12 if not ap and hour <= 12 else 24)  # "at 4" means the next 4 o'clock
            while due <= now:
                due += step
            return due, what
    return None


class Reminders:
    def __init__(self, path: Path | None = None):
        self.path = path or config.DATA_DIR / "history.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS reminders (id INTEGER PRIMARY KEY, due REAL, text TEXT)")

    def add(self, due: dt.datetime, text: str) -> None:
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("INSERT INTO reminders (due, text) VALUES (?, ?)", (due.timestamp(), text))

    def take_due(self, now: float) -> list[str]:
        """Reminders whose time has come. Each is returned once."""
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            rows = db.execute("SELECT id, text FROM reminders WHERE due <= ? ORDER BY due", (now,)).fetchall()
            db.executemany("DELETE FROM reminders WHERE id = ?", [(r[0],) for r in rows])
        return [r[1] for r in rows]


# ---- calendar (read-only, from the private iCal link of Google Calendar or Outlook)


def calendar_urls() -> list[str]:
    urls = [u.strip() for u in config.value("KIWI_CALENDAR_URL", "").split(",") if u.strip()]
    urls = ["https://" + u[9:] if u.startswith("webcal://") else u for u in urls]
    return [u for u in urls if u.startswith("https://")]


def events_between(ics: bytes, start: dt.datetime, end: dt.datetime) -> list[tuple[dt.datetime, str]]:
    import icalendar
    import recurring_ical_events

    out = []
    for e in recurring_ical_events.of(icalendar.Calendar.from_ical(ics)).between(start, end):
        when = e["DTSTART"].dt
        if not isinstance(when, dt.datetime):
            continue  # all-day entries are not meetings to be on time for
        when = when.astimezone() if when.tzinfo else when.replace(tzinfo=start.tzinfo)
        if str(e.get("STATUS", "")).upper() != "CANCELLED":
            out.append((when.astimezone(start.tzinfo), str(e.get("SUMMARY", "an event"))))
    return sorted(out)


class Calendar:
    def __init__(self, fetch: Callable[[str], bytes] | None = None):
        self.fetch = fetch or self._download
        self._cache: tuple[float, list[bytes]] = (0.0, [])
        self._announced: set[tuple] = set()
        self._lock = threading.Lock()

    @staticmethod
    def _download(url: str) -> bytes:
        res = httpx.get(url, timeout=15, follow_redirects=True)
        if res.status_code != 200:
            raise RuntimeError(f"the calendar link answered HTTP {res.status_code}")
        return res.content

    def _feeds(self) -> list[bytes]:
        with self._lock:
            at, data = self._cache
            if not data or time.monotonic() - at > 300:
                data = [self.fetch(u) for u in calendar_urls()]
                self._cache = (time.monotonic(), data)
            return data

    def between(self, start: dt.datetime, end: dt.datetime) -> list[tuple[dt.datetime, str]]:
        return sorted(e for feed in self._feeds() for e in events_between(feed, start, end))

    def answer(self, text: str, now: dt.datetime) -> str:
        if not calendar_urls():
            return "I don't have your calendar yet, Sir. Paste its private iCal link into .env as KIWI_CALENDAR_URL."
        low = text.lower()
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        label = "today"
        if "tomorrow" in low:
            day, label = day + dt.timedelta(days=1), "tomorrow"
        try:
            events = self.between(max(day, now) if label == "today" else day, day + dt.timedelta(days=1))
        except Exception:
            return "I couldn't reach your calendar just now, Sir."
        if not events:
            return f"Nothing {'left ' if label == 'today' else ''}on the calendar {label}, Sir. A rare victory over late capitalism."
        items = "; ".join(f"{t.strftime('%I:%M %p').lstrip('0')}, {name}" for t, name in events[:8])
        n = len(events)
        return f"You have {n} thing{'s' if n != 1 else ''} {label}, Sir: {items}."

    def due_soon(self, now: dt.datetime) -> list[str]:
        if not calendar_urls():
            return []
        out = []
        for when, name in self.between(now, now + dt.timedelta(minutes=6)):
            key = (when, name)
            minutes = round((when - now).total_seconds() / 60)
            if 0 <= minutes <= 5 and key not in self._announced:
                self._announced.add(key)
                out.append(f"Sir, {name} starts in {minutes} minute{'s' if minutes != 1 else ''}." if minutes
                           else f"Sir, {name} is starting now.")
        return out


CALENDAR_Q = re.compile(
    LEAD + r"(?:what(?:'s| is| does)?\s+(?:on\s+)?my\s+(?:day|calendar|schedule|agenda)(?:\s+look)?(?:\s+like)?|"
    r"what do i have(?:\s+on)?|do i have any (?:meetings|events))(?:\s+(?:for\s+)?(?:today|tomorrow))?[?.!\s]*$", re.I)


# ---- files


FIND = re.compile(LEAD + r"(?:find(?:\s+me)?|where(?:'s| is))\s+(?:my\s+|the\s+|a\s+)?"
                  r"(?:files?\s+(?:called|named|about)\s+(?P<a>.+?)|(?P<b>.+?)\s+files?)[?.!\s]*$", re.I)


def search_roots() -> list[Path]:
    home = Path.home()
    bases = [home, *[Path(p) for k, p in os.environ.items() if k.lower().startswith("onedrive") and p]]
    roots = {b / d for b in bases for d in ("Desktop", "Documents", "Downloads")}
    return [r for r in roots if r.is_dir()]


def find_files(query: str, roots: list[Path], limit: int = 6, seconds: float = 4.0) -> list[Path]:
    words = [w for w in re.split(r"\W+", query.casefold()) if w]
    if not words:
        return []
    deadline = time.monotonic() + seconds
    found: list[tuple[float, Path]] = []
    for root in roots:
        for folder, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in {"node_modules", "__pycache__", "venv"}]
            for name in files:
                if not name.startswith((".", "~$")) and all(w in name.casefold() for w in words):
                    path = Path(folder, name)
                    try:
                        found.append((path.stat().st_mtime, path))
                    except OSError:
                        pass
            if time.monotonic() > deadline:
                break
    unique = {p: t for t, p in found}
    return sorted(unique, key=unique.get, reverse=True)[:limit]


# ---- one entry point


class Assistant:
    def __init__(self, reminders: Reminders | None = None, calendar: Calendar | None = None):
        self.reminders = reminders or Reminders()
        self.calendar = calendar or Calendar()

    def answer(self, text: str, now: dt.datetime | None = None) -> str | None:
        """Kiwi's reply if this is something she handles herself, else None."""
        now = now or dt.datetime.now().astimezone()
        if parsed := parse_reminder(text, now):
            due, what = parsed
            self.reminders.add(due, what)
            return f"It's in the five-year plan, Sir. I'll remind you at {due.strftime('%I:%M %p').lstrip('0')}: {what}."
        if CALENDAR_Q.match(text):
            return self.calendar.answer(text, now)
        if m := FIND.match(text):
            query = m["a"] or m["b"]
            hits = find_files(query, search_roots())
            if not hits:
                return f"I searched your Desktop, Documents and Downloads, Sir, and found nothing called {query}."
            listed = "\n".join(f"{p.name}   ({p.parent})" for p in hits)
            return f"Seized from the archives, Sir. {len(hits)} match{'es' if len(hits) != 1 else ''} for {query}:\n{listed}"
        return None

    def unprompted(self) -> list[str]:
        """Things to say without being asked: reminders that are due, meetings about to start."""
        lines = [f"Sir, you asked me to remind you: {t}." for t in self.reminders.take_due(time.time())]
        try:
            lines += self.calendar.due_soon(dt.datetime.now().astimezone())
        except Exception:
            pass  # calendar unreachable: try again next round
        return lines
