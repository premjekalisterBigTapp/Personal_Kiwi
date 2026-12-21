"""Cycles: each turn of a task, recorded as events with timestamps, for the Cycles view.

A cycle is one turn of the brain. It plans a batch of commands, Kiwi carries each one out,
and the results go back for the next turn. What Kiwi said, a question it asked, a confirmation
and any error hang off the cycle they happened in.

Kept in memory for the last few tasks only. The full record stays in the task's log file.
Times are epoch seconds (time.time), so the view can show wall-clock stamps.
"""

from __future__ import annotations

import itertools
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, field

KEEP_TASKS = 8
REFUSED_MARK = "blocked list"  # privacy.refusal's wording when a window is on the user's list

_lock = threading.RLock()  # re-entrant: _current() may start a cycle while a step is being recorded
_recent: deque["Trace"] = deque(maxlen=KEEP_TASKS)
_ids = itertools.count(1)


@dataclass
class Step:
    t: float
    line: str
    verb: str
    status: str = "running"  # running | ok | failed | refused | stopped
    error: str | None = None
    t_end: float | None = None


@dataclass
class Note:
    t: float
    kind: str  # say | error | confirm | info
    text: str
    answer: str | None = None


@dataclass
class Cycle:
    n: int
    t: float
    t_end: float | None = None
    steps: list[Step] = field(default_factory=list)
    notes: list[Note] = field(default_factory=list)

    def status(self) -> str:
        states = {s.status for s in self.steps}
        for bad in ("refused", "failed", "stopped", "running"):
            if bad in states:
                return bad
        if self.steps:
            return "ok"
        return "note" if self.notes else "running"


@dataclass
class Trace:
    id: int
    text: str
    mode: str
    started: float
    ended: float | None = None
    outcome: str | None = None
    cycles: list[Cycle] = field(default_factory=list)

    def new_cycle(self, t: float | None = None) -> None:
        """A brain turn began: its commands and notes belong to this cycle from now on."""
        t = time.time() if t is None else t
        with _lock:
            if self.cycles and self.cycles[-1].t_end is None:
                self.cycles[-1].t_end = t
            self.cycles.append(Cycle(n=len(self.cycles) + 1, t=t))

    def _current(self) -> Cycle:
        if not self.cycles:
            self.new_cycle(self.started)
        return self.cycles[-1]

    def start_step(self, line: str, verb: str, t: float | None = None) -> Step:
        step = Step(t=time.time() if t is None else t, line=line, verb=verb)
        with _lock:
            self._current().steps.append(step)
        return step

    def finish_step(self, step: Step, ok: bool, error: str | None = None, t: float | None = None) -> None:
        with _lock:
            step.t_end = time.time() if t is None else t
            if ok:
                step.status = "ok"
            elif error and REFUSED_MARK in error:
                step.status = "refused"
            elif error and (error.endswith("stopped by the user") or error == "interrupted by the user"):
                step.status = "stopped"
            else:
                step.status = "failed"
            step.error = error

    def note(self, kind: str, text: str, t: float | None = None) -> Note:
        item = Note(t=time.time() if t is None else t, kind=kind, text=text)
        with _lock:
            self._current().notes.append(item)
        return item

    def finish(self, outcome: str, t: float | None = None) -> None:
        t = time.time() if t is None else t
        with _lock:
            if self.ended is None:
                self.ended, self.outcome = t, outcome
            if self.cycles and self.cycles[-1].t_end is None:
                self.cycles[-1].t_end = t


def start(text: str, mode: str) -> Trace:
    """A new task begins. It is listed in the view straight away, still running."""
    trace = Trace(id=next(_ids), text=text, mode=mode, started=time.time())
    with _lock:
        _recent.append(trace)
    return trace


def snapshot(limit: int = KEEP_TASKS) -> dict:
    """Newest task first, with every cycle, step and note, for the page to draw."""
    now = time.time()
    with _lock:
        tasks = [asdict(t) for t in reversed(_recent)][:limit]
        for task, trace in zip(tasks, reversed(_recent)):
            task["running"] = trace.ended is None
            task["now"] = now
            for cycle, c in zip(task["cycles"], trace.cycles):
                cycle["status"] = c.status()
    return {"now": now, "tasks": tasks}
