"""Routines: a task Kiwi did once with AI, replayed with no AI.

Each step remembers the real control it used (name and type, from Windows UI Automation),
so replay finds the button wherever it is now. If it is gone, `heal` (AI) finds it once,
the user approves, and the routine is updated. Typed text becomes inputs that can be
filled from a spreadsheet, one run per row.
"""

from __future__ import annotations

import asyncio
import csv
import json
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

from freefall.act.mapping import Mapping
from freefall.commands import parse_line

from . import knowledge

POINTER = {"click", "double", "scroll"}


def connect() -> sqlite3.Connection:
    db = knowledge.connect()
    db.execute("CREATE TABLE IF NOT EXISTS routines (id INTEGER PRIMARY KEY, name TEXT UNIQUE, role TEXT, request TEXT, "
               "steps TEXT, inputs TEXT, created REAL, runs INTEGER DEFAULT 0, last_run REAL, heals INTEGER DEFAULT 0)")
    return db


def slug(name: str) -> str:
    return " ".join(re.sub(r"[^\w\- ]+", "", name).split()).strip()[:60]


def make_inputs(steps: list[dict]) -> list[dict]:
    """One input per typed text, named after the field it went into."""
    out, seen = [], set()
    for i, s in enumerate(steps):
        if s["verb"] != "type":
            continue
        base = (s.get("field") or "").strip() or f"Text {len(out) + 1}"
        name = base
        n = 2
        while name.casefold() in seen:
            name, n = f"{base} {n}", n + 1
        seen.add(name.casefold())
        s["input"] = name
        out.append({"name": name, "default": s.get("text", "")})
    return out


def save(name: str, role: str, request: str, steps: list[dict]) -> dict:
    name = slug(name)
    if not name or not steps:
        raise ValueError("a routine needs a name and at least one step")
    steps = [dict(s) for s in steps]
    inputs = make_inputs(steps)
    with closing(connect()) as db, db:
        db.execute("INSERT INTO routines (name, role, request, steps, inputs, created) VALUES (?, ?, ?, ?, ?, ?) "
                   "ON CONFLICT(name) DO UPDATE SET role=excluded.role, request=excluded.request, steps=excluded.steps, "
                   "inputs=excluded.inputs", (name, role, request, json.dumps(steps), json.dumps(inputs), time.time()))
    return get(name)


def get(name: str) -> dict | None:
    with closing(connect()) as db:
        row = db.execute("SELECT name, role, request, steps, inputs, runs, last_run, heals FROM routines "
                         "WHERE lower(name) = lower(?)", (slug(name),)).fetchone()
    if not row:
        return None
    n, role, req, steps, inputs, runs, last, heals = row
    return {"name": n, "role": role, "request": req, "steps": json.loads(steps), "inputs": json.loads(inputs),
            "runs": runs, "last_run": last, "heals": heals}


def find(spoken: str) -> dict | None:
    """The routine a spoken name means: exact, else the only one that contains it."""
    if r := get(spoken):
        return r
    words = slug(spoken).casefold()
    hits = [r for r in all_routines() if words and (words in r["name"].casefold() or r["name"].casefold() in words)]
    return hits[0] if len(hits) == 1 else None


def all_routines() -> list[dict]:
    with closing(connect()) as db:
        names = [r[0] for r in db.execute("SELECT name FROM routines ORDER BY name")]
    return [get(n) for n in names]


def delete(name: str) -> None:
    with closing(connect()) as db, db:
        db.execute("DELETE FROM routines WHERE lower(name) = lower(?)", (name,))


def update_steps(name: str, steps: list[dict]) -> None:
    with closing(connect()) as db, db:
        db.execute("UPDATE routines SET steps = ?, heals = heals + 1 WHERE lower(name) = lower(?)",
                   (json.dumps(steps), name))


def mark_run(name: str) -> None:
    with closing(connect()) as db, db:
        db.execute("UPDATE routines SET runs = runs + 1, last_run = ? WHERE lower(name) = lower(?)", (time.time(), name))


def rows_from(path: str) -> list[dict]:
    """Rows of a spreadsheet or CSV, as {column header: value}."""
    p = Path(path.strip().strip('"'))
    if p.suffix.lower() == ".csv":
        with p.open(newline="", encoding="utf-8-sig") as f:
            return [{k.strip(): (v or "").strip() for k, v in row.items() if k} for row in csv.DictReader(f)]
    import openpyxl

    wb = openpyxl.load_workbook(str(p), read_only=True, data_only=True)
    rows = list(wb.active.iter_rows(values_only=True))
    wb.close()
    if not rows:
        return []
    head = [str(h).strip() if h is not None else f"Column {i + 1}" for i, h in enumerate(rows[0])]
    out = []
    for r in rows[1:]:
        if any(v not in (None, "") for v in r):
            out.append({head[i]: ("" if v is None else (f"{v:g}" if isinstance(v, float) else str(v)))
                        for i, v in enumerate(r) if i < len(head)})
    return out


def values_for(inputs: list[dict], row: dict) -> dict:
    """Map a data row to the routine's inputs: by name (case-insensitive), else column order."""
    lowered = {k.casefold(): v for k, v in row.items()}
    out, unmatched = {}, []
    for inp in inputs:
        if inp["name"].casefold() in lowered:
            out[inp["name"]] = lowered[inp["name"].casefold()]
        else:
            unmatched.append(inp)
    leftover = [v for k, v in row.items() if k.casefold() not in {i["name"].casefold() for i in inputs}]
    for inp, v in zip(unmatched, leftover):
        out[inp["name"]] = v
    return out


def line_for(step: dict, at: tuple[float, float] | None, value: str | None) -> str:
    v = step["verb"]
    if v in POINTER:
        x, y = at
        if v == "scroll":
            return f"scroll {round(x)} {round(y)} {step.get('dx', 0)} {step.get('dy', 0)}"
        return f"{'double' if v == 'double' else 'click'} {round(x)} {round(y)}" + (
            f" {step['button']}" if step.get("button", "left") != "left" else "")
    if v == "type":
        return "type " + json.dumps(value if value is not None else step.get("text", ""))
    if v == "press":
        return "press " + "+".join(step["keys"])
    if v == "wait":
        return f"wait {min(int(step.get('ms', 500)), 10000)}"
    raise ValueError(f"cannot replay {v}")


@dataclass
class Player:
    """Replays steps through the same safe input path as AI tasks (blocked apps, Esc twice, takeover)."""

    post: Callable[[object, Mapping], Awaitable[str | None]]  # TaskRunner._post: a parsed command line
    launch: Callable[[str], str]
    locate: Callable[[dict], tuple[int, int] | None]
    bring_forward: Callable[[str, str], bool]
    screen: Callable[[], tuple[int, int, int, int]]  # virtual screen left, top, width, height
    heal: Callable[[dict], Awaitable[dict | None]] | None = None
    say: Callable[[str], None] = lambda text: None
    stopped: Callable[[], bool] = lambda: False
    healed: list[tuple[int, dict]] = field(default_factory=list)

    async def run(self, routine: dict, values: dict) -> tuple[bool, str]:
        steps = routine["steps"]
        for i, step in enumerate(steps):
            if self.stopped():
                return False, "stopped"
            v = step["verb"]
            if v == "open":
                await asyncio.to_thread(self.launch, step["target"])
                await asyncio.sleep(1.5)
                continue
            if step.get("exe") and v in POINTER | {"type", "press"}:
                await asyncio.to_thread(self.bring_forward, step["exe"], step.get("window", ""))
            at = None
            if v in POINTER:
                at = await asyncio.to_thread(self.locate, step)
                if at is None and self.heal is not None:
                    self.say(f"Step {i + 1} changed: I can't find '{step.get('name') or 'the target'}'. Taking a look.")
                    fixed = await self.heal(step)
                    if fixed:
                        done = fixed.pop("_done", False)
                        steps[i] = step = {**step, **fixed}
                        self.healed.append((i, step))
                        if done:  # the AI already did this step while finding it
                            await asyncio.sleep(0.4)
                            continue
                        at = await asyncio.to_thread(self.locate, step)
                if at is None:
                    return False, f"step {i + 1}: '{step.get('name') or v}' is not on the screen"
            left, top, w, h = self.screen()
            mapping = Mapping(w, h, left, top, w, h)
            if at is not None:
                at = (at[0] - left, at[1] - top)
            value = values.get(step.get("input", ""), None) if v == "type" else None
            cmd = parse_line(line_for(step, at, value))
            if cmd is None or not hasattr(cmd, "args"):
                return False, f"step {i + 1}: could not build the command"
            error = await self.post(cmd, mapping)
            if error:
                return False, f"step {i + 1}: {error}"
            await asyncio.sleep(0.25 if v != "type" else 0.4)
        return True, "done"


def recorded_step(line: str, cmd, target: dict | None, field_info: dict | None) -> dict | None:
    """What to remember about one command that ran successfully in an AI task."""
    v = cmd.verb
    if v in POINTER:
        if not target or not target.get("exe"):
            return None
        step = {"verb": v, **{k: target.get(k) for k in ("name", "type", "kind", "automation_id", "exe", "window", "rel")}}
        if v == "click" and cmd.args.get("button", "left") != "left":
            step["button"] = cmd.args["button"]
        if v == "scroll":
            step.update(dx=cmd.args.get("dx", 0), dy=cmd.args.get("dy", 0))
        return step
    if v == "type":
        return {"verb": "type", "text": cmd.args["text"], "field": (field_info or {}).get("name", ""),
                "exe": (field_info or {}).get("exe", "")}
    if v == "press":
        return {"verb": "press", "keys": list(cmd.args["keys"]), "exe": (field_info or {}).get("exe", "")}
    if v == "open":
        return {"verb": "open", "target": cmd.args["text"]}
    if v == "wait":
        return {"verb": "wait", "ms": cmd.args["ms"]}
    return None


def replayable(steps: list[dict | None]) -> bool:
    """Every input step was captured with enough to find it again."""
    return bool(steps) and all(s is not None for s in steps) and any(s["verb"] != "wait" for s in steps)


__all__ = ["Player", "all_routines", "delete", "find", "get", "line_for", "make_inputs", "parse_line",
           "recorded_step", "replayable", "rows_from", "save", "update_steps", "values_for"]
