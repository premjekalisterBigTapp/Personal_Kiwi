"""Every call to OpenAI: counted, timed, and priced where the price is known.

Shared by the app and its brain process (one SQLite file, data/usage.db).
KIWI_DAILY_LIMIT in .env caps the number of calls per day (default 500; 0 = no cap).
Prices live in prices.json next to this project and can be edited.
"""

from __future__ import annotations

import contextvars
import datetime
import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

DEFAULT_LIMIT = 500
MESSAGE = "Daily limit of {} OpenAI calls reached. Raise KIWI_DAILY_LIMIT in .env, or wait until tomorrow."
PRICES_FILE = Path(__file__).resolve().parents[2] / "prices.json"

# Which piece of work a call belongs to (a task id, "router", ...), for cost per task.
current_task: contextvars.ContextVar[str] = contextvars.ContextVar("kiwi_task", default="")


class LimitReached(RuntimeError):
    pass


def _path() -> Path:
    from .config import DATA_DIR

    return Path(os.environ.get("KIWI_USAGE_DB") or DATA_DIR / "usage.db")


def _db() -> sqlite3.Connection:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=5)
    db.execute("CREATE TABLE IF NOT EXISTS calls (day TEXT PRIMARY KEY, n INTEGER NOT NULL)")
    db.execute(
        "CREATE TABLE IF NOT EXISTS log (ts REAL, task TEXT, op TEXT, model TEXT, input_tokens INTEGER, "
        "cached_tokens INTEGER, output_tokens INTEGER, cost_usd REAL, latency_ms REAL, ok INTEGER)"
    )
    return db


def limit() -> int:
    from . import config

    try:
        return int(config.value("KIWI_DAILY_LIMIT", str(DEFAULT_LIMIT)))
    except ValueError:
        return DEFAULT_LIMIT


def count() -> None:
    """Record one call. Raises LimitReached instead if today's allowance is used up."""
    cap = limit()
    today = datetime.date.today().isoformat()
    with closing(_db()) as db, db:
        db.execute("INSERT OR IGNORE INTO calls VALUES (?, 0)", (today,))
        if cap > 0 and db.execute("SELECT n FROM calls WHERE day = ?", (today,)).fetchone()[0] >= cap:
            raise LimitReached(MESSAGE.format(cap))
        db.execute("UPDATE calls SET n = n + 1 WHERE day = ?", (today,))


def today() -> int:
    if not _path().is_file():
        return 0
    with closing(_db()) as db:
        row = db.execute("SELECT n FROM calls WHERE day = ?", (datetime.date.today().isoformat(),)).fetchone()
    return row[0] if row else 0


def prices() -> dict:
    try:
        return json.loads(PRICES_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def cost(model: str, input_tokens: int, cached: int, output_tokens: int, table: dict | None = None,
         written: int = 0) -> float | None:
    """US dollars, or None when prices.json has no price for this model."""
    p = (table if table is not None else prices()).get(model)
    if not isinstance(p, dict) or "input" not in p or "output" not in p:
        return None
    cached_price = p.get("cached_input", p["input"])
    # Some models charge more for the tokens they put into the prompt cache.
    written = min(written, max(0, input_tokens - cached))
    fresh = max(0, input_tokens - cached - written)
    return (fresh * p["input"] + cached * cached_price + written * p.get("cache_write", p["input"])
            + output_tokens * p["output"]) / 1_000_000


def record(op: str, model: str, usage: dict | None, latency_ms: float, ok: bool, task: str | None = None) -> None:
    """One finished call. `usage` is the API's usage object (Responses API shape)."""
    usage = usage or {}
    tin = int(usage.get("input_tokens") or 0)
    tout = int(usage.get("output_tokens") or 0)
    details = usage.get("input_tokens_details") or {}
    cached = int(details.get("cached_tokens") or 0)
    written = int(details.get("cache_write_tokens") or 0)
    price = cost(model, tin, cached, tout, written=written) if usage else None
    task = task if task is not None else (current_task.get() or os.environ.get("KIWI_TASK_ID", ""))
    try:
        with closing(_db()) as db, db:
            db.execute("INSERT INTO log VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (time.time(), task, op, model, tin, cached, tout, price, latency_ms, int(ok)))
    except sqlite3.Error:
        pass  # bookkeeping must never break a task


def summary(days: int = 7) -> dict:
    """Numbers for the Usage page."""
    since = time.time() - days * 86400
    midnight = datetime.datetime.combine(datetime.date.today(), datetime.time()).timestamp()
    with closing(_db()) as db:
        def one(sql, *args):
            return db.execute(sql, args).fetchone()

        today_calls, today_cost, today_unpriced = one(
            "SELECT COUNT(*), COALESCE(SUM(cost_usd), 0), SUM(cost_usd IS NULL) FROM log WHERE ts >= ?", midnight)
        by_model = [
            {"model": m, "calls": n, "input": i, "cached": c, "output": o, "cost": cst, "p50_ms": None}
            for m, n, i, c, o, cst in db.execute(
                "SELECT model, COUNT(*), SUM(input_tokens), SUM(cached_tokens), SUM(output_tokens), SUM(cost_usd) "
                "FROM log WHERE ts >= ? GROUP BY model ORDER BY COUNT(*) DESC", (since,))
        ]
        for row in by_model:
            lat = [r[0] for r in db.execute(
                "SELECT latency_ms FROM log WHERE ts >= ? AND model = ? AND latency_ms > 0 ORDER BY latency_ms",
                (since, row["model"]))]
            row["p50_ms"] = lat[len(lat) // 2] if lat else None
        by_op = dict(db.execute("SELECT op, COUNT(*) FROM log WHERE ts >= ? GROUP BY op", (since,)).fetchall())
        tasks = [
            {"task": t, "calls": n, "cost": c, "tokens": tok}
            for t, n, c, tok in db.execute(
                "SELECT task, COUNT(*), SUM(cost_usd), SUM(input_tokens + output_tokens) FROM log "
                "WHERE ts >= ? AND task != '' GROUP BY task ORDER BY SUM(input_tokens + output_tokens) DESC LIMIT 8",
                (since,))
        ]
        failed = one("SELECT COUNT(*) FROM log WHERE ts >= ? AND ok = 0", since)[0]
    return {
        "days": days, "today_calls": today_calls, "today_cost": today_cost, "today_unpriced": today_unpriced or 0,
        "daily_limit": limit(), "by_model": by_model, "by_op": by_op, "top_tasks": tasks, "failed": failed,
    }


def daily(days: int = 14) -> list[dict]:
    """One row per local day for the last `days` days, zero-filled, oldest first."""
    since = time.time() - days * 86400
    with closing(_db()) as db:
        found = {
            day: {"calls": n, "cost": c or 0.0, "tokens": tok or 0, "failed": bad or 0}
            for day, n, c, tok, bad in db.execute(
                "SELECT date(ts, 'unixepoch', 'localtime') AS day, COUNT(*), SUM(cost_usd), "
                "SUM(input_tokens + output_tokens), SUM(ok = 0) FROM log WHERE ts >= ? GROUP BY day",
                (since,))
        }
    out = []
    for i in range(days - 1, -1, -1):
        day = (datetime.date.today() - datetime.timedelta(days=i)).isoformat()
        out.append({"day": day, **found.get(day, {"calls": 0, "cost": 0.0, "tokens": 0, "failed": 0})})
    return out


def recent(limit_rows: int = 12) -> list[dict]:
    """The latest calls, newest first, for the live feed."""
    with closing(_db()) as db:
        rows = db.execute(
            "SELECT ts, task, op, model, input_tokens, output_tokens, cost_usd, latency_ms, ok "
            "FROM log ORDER BY ts DESC LIMIT ?", (limit_rows,)).fetchall()
    return [
        {"ts": ts, "task": task, "op": op, "model": model, "input": tin or 0, "output": tout or 0,
         "cost": cst, "latency_ms": lat, "ok": bool(ok)}
        for ts, task, op, model, tin, tout, cst, lat, ok in rows
    ]


def install() -> None:
    """In the brain process: count every request to OpenAI, and log its tokens when it reports them."""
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

    from freefall.providers import openai_responses

    def on_usage(model: str, usage: dict, latency_ms: float, ok: bool) -> None:
        record("plan", model, usage, latency_ms, ok)

    openai_responses.USAGE_HOOK = on_usage
