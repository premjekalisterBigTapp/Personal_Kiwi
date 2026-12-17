"""The AI-employee side of Kiwi: route a request, answer from the role's documents, make documents,
learn from feedback, keep work for review, and run assigned tasks.

Screen work (clicking, typing) stays in client.py; this module never touches the screen.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import catalog, config, consent, docgen, knowledge, llm, usage, verify

FAST_MODEL = "gpt-6-luna"


def text_model() -> str:
    return config.value("KIWI_TEXT_MODEL", "gpt-6.1-terra")


@dataclass
class Reply:
    kind: str  # answer | document | screen | routine | error
    text: str = ""
    sources: list[dict] = field(default_factory=list)
    document: dict | None = None
    warnings: list[str] = field(default_factory=list)
    skill: str = ""
    routine: str = ""
    id: int = 0  # the work item, for feedback


def connect() -> sqlite3.Connection:
    db = knowledge.connect()
    db.executescript("""
        CREATE TABLE IF NOT EXISTS lessons (id INTEGER PRIMARY KEY, role TEXT, skill TEXT, text TEXT, created REAL);
        CREATE TABLE IF NOT EXISTS work (id INTEGER PRIMARY KEY, role TEXT, kind TEXT, skill TEXT, request TEXT,
            title TEXT, output TEXT, path TEXT, status TEXT, warnings TEXT, rating INTEGER, created REAL, version INTEGER,
            parent INTEGER);
        CREATE TABLE IF NOT EXISTS tasks (id INTEGER PRIMARY KEY, role TEXT, request TEXT, due REAL, repeat TEXT,
            status TEXT, last_work INTEGER, last_run REAL, note TEXT, created REAL);
    """)
    return db


# ---------------------------------------------------------------- feedback


def lessons(role: str, skill: str = "") -> list[str]:
    with closing(connect()) as db:
        rows = db.execute("SELECT text FROM lessons WHERE role = ? AND (skill = '' OR skill = ?) ORDER BY id",
                          (role, skill)).fetchall()
    return [r[0] for r in rows][-25:]


def add_lesson(role: str, text: str, skill: str = "") -> None:
    with closing(connect()) as db, db:
        db.execute("INSERT INTO lessons (role, skill, text, created) VALUES (?, ?, ?, ?)",
                   (role, skill, " ".join(text.split())[:500], time.time()))


def all_lessons(role: str) -> list[dict]:
    with closing(connect()) as db:
        return [{"id": i, "skill": s, "text": t} for i, s, t in db.execute(
            "SELECT id, skill, text FROM lessons WHERE role = ? ORDER BY id DESC", (role,))]


def delete_lesson(lesson_id: int) -> None:
    with closing(connect()) as db, db:
        db.execute("DELETE FROM lessons WHERE id = ?", (lesson_id,))


def rate(work_id: int, good: bool, note: str = "") -> str:
    """Thumbs up or down on a piece of work. A note becomes a lesson for the role."""
    with closing(connect()) as db, db:
        row = db.execute("SELECT role, skill FROM work WHERE id = ?", (work_id,)).fetchone()
        db.execute("UPDATE work SET rating = ? WHERE id = ?", (1 if good else -1, work_id))
    if row and note.strip():
        add_lesson(row[0], note, row[1] or "")
        return "Understood, Sir. I'll work that way from now on."
    return "Thank you, Sir." if good else "Noted, Sir. Tell me what to do differently and I'll remember it."


def lessons_block(role: str, skill: str = "") -> str:
    found = lessons(role, skill)
    if not found:
        return ""
    return "\n\nFeedback from your manager on earlier work (follow it):\n" + "\n".join(f"- {t}" for t in found)


# ---------------------------------------------------------------- routing


ROUTE_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["route", "skill"],
    "properties": {"route": {"type": "string", "enum": ["answer", "document", "screen"]}, "skill": {"type": "string"}},
}
SCREEN_WORDS = re.compile(
    r"^\s*(?:please\s+)?(open|launch|start|close|click|play|pause|type|press|scroll|go to|navigate|search youtube|"
    r"switch to|minimi[sz]e|maximi[sz]e|fill (?:in|out) the form|copy .* (?:into|to))\b", re.I)
ROUTINE = re.compile(r"^\s*(?:please\s+)?(?:run|replay|do)\s+(?:the\s+)?routine\s+(?P<name>.+?)"
                     r"(?:\s+for each row (?:in|of)\s+(?P<data>.+?))?[.!\s]*$", re.I)


def route(role: catalog.Role, skills: dict[str, catalog.Skill], text: str,
          classify: Callable[[str], dict] | None = None) -> tuple[str, str]:
    """(route, skill). Code first; a fast model only when the wording leaves it open."""
    if ROUTINE.match(text):
        return "routine", ""
    low = text.casefold()
    available = [s for s in role.skills if s in skills]
    for name in available:
        if any(re.search(rf"(?<!\w){re.escape(t)}(?!\w)", low) for t in skills[name].triggers):
            if re.search(r"\b(draft|write|make|create|prepare|generate|build|produce|do)\b", low):
                return "document", name
    if SCREEN_WORDS.match(text):
        return "screen", ""
    listing = "\n".join(f"- {n}: {skills[n].description}" for n in available) or "(none)"
    instructions = (
        "Classify the user's request to an office assistant.\n"
        "answer: a question, explanation, lookup in documents, or short text written in the chat.\n"
        "document: create a file using exactly one of these skills (put its name in skill):\n" + listing + "\n"
        "screen: needs operating apps on the computer (open, click, type into an app, play, browse, send).\n"
        "skill is \"\" unless route is document.")
    guess = (classify or (lambda t: llm.structured("route", FAST_MODEL, instructions, t, ROUTE_SCHEMA,
                                                   effort="low", max_output_tokens=200)))(text)
    if guess.get("route") == "document" and guess.get("skill") not in available:
        return "answer", ""
    return guess.get("route", "answer"), guess.get("skill", "")


DECIDE_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["role", "route", "skill"],
    "properties": {"role": {"type": "string"}, "route": {"type": "string", "enum": ["answer", "document", "screen"]},
                   "skill": {"type": "string"}},
}
DOC_VERBS = re.compile(r"\b(draft|write|make|create|prepare|generate|build|produce|do)\b")


def _hits(words: tuple[str, ...], low: str) -> int:
    return sum(1 for w in words if w and re.search(rf"(?<!\w){re.escape(w)}(?!\w)", low))


def decide(roles: dict[str, catalog.Role], skills: dict[str, catalog.Skill], text: str, last: str,
           classify: Callable[[str, str], dict] | None = None,
           has_docs: Callable[[str, str], bool] = lambda role, text: False) -> tuple[str, str, str]:
    """(role, route, skill) for a request, from what it says. Rules first; one fast model call only when
    the rules can't tell; a follow-up keeps the role of the request before it."""
    last = last if last in roles else "general"
    low = text.casefold()
    if ROUTINE.match(text):
        return last, "routine", ""
    # A document skill named in the request decides it: the last role if it has the skill, else one that does.
    if DOC_VERBS.search(low):
        for name, skill in skills.items():
            if any(re.search(rf"(?<!\w){re.escape(t)}(?!\w)", low) for t in skill.triggers):
                owners = [r for r in roles.values() if name in r.skills and r.name != "general"]
                if owners:
                    owner = next((r for r in owners if r.name == last), None) or max(
                        owners, key=lambda r: _hits(r.keywords, low))
                    return owner.name, "document", name
    scores = {r.name: _hits(r.keywords, low) * 2 + (2 if has_docs(r.name, text) else 0)
              for r in roles.values() if r.name != "general"}
    best = max(scores.values(), default=0)
    leaders = [n for n, v in scores.items() if v == best]
    if SCREEN_WORDS.match(text):
        return (leaders[0] if best >= 2 and len(leaders) == 1 else last), "screen", ""
    if best >= 2 and len(leaders) == 1:
        role = roles[leaders[0]]
        return role.name, *route(role, skills, text, classify and (lambda t: classify(t, role.name)))
    listing = "\n".join(f"- {r.name}: {r.description} Skills: {', '.join(r.skills) or 'none'}." for r in roles.values())
    instructions = (
        "You route requests inside an office assistant that works in several roles.\n"
        f"Roles:\n{listing}\n"
        "Prefer the specialist role whose work the request is about. Use 'general' only for things no specialist "
        "covers (everyday computer tasks, general knowledge, chit-chat).\n"
        + (f"The previous request was handled by '{last}'. A short follow-up (\"and what about...\", \"is it...\", "
           "\"tell them...\") usually continues it.\n" if last != "general" else "")
        + "route: answer (a question, explanation, lookup or short text), document (make a file with one of the role's "
        "skills; put its name in skill), or screen (operate apps on the computer). skill is \"\" unless route is document.")
    guess = (classify or (lambda t, hint: llm.structured("route", FAST_MODEL, instructions, t, DECIDE_SCHEMA,
                                                         effort="low", max_output_tokens=200)))(text, last)
    role = roles.get(guess.get("role")) or roles[last]
    kind, skill = guess.get("route", "answer"), guess.get("skill", "")
    if kind == "document" and skill not in role.skills:
        kind, skill = "answer", ""
    return role.name, kind, skill


# ---------------------------------------------------------------- answers


ANSWER_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["answer", "sources", "found"],
    "properties": {"answer": {"type": "string"}, "sources": {"type": "array", "items": {"type": "integer"}},
                   "found": {"type": "boolean"}},
}


def source_block(passages: list[knowledge.Passage]) -> str:
    return "\n\n".join(f"[{i}] {p.title}{' - ' + p.where if p.where else ''}\n{p.text}"
                       for i, p in enumerate(passages, 1))


def cite(passages: list[knowledge.Passage], numbers: list[int]) -> list[dict]:
    out = []
    for n in dict.fromkeys(numbers):
        if 1 <= n <= len(passages):
            p = passages[n - 1]
            out.append({"n": n, "title": p.title, "where": p.where, "path": p.path})
    return out


def answer(role: catalog.Role, text: str, memory: str = "", tools=None) -> Reply:
    passages = knowledge.search(role.name, text, k=8)
    if passages or (tools and tools.available(role.name)):
        consent.require("documents")  # document text or connector data is about to be sent
    grounded = role.grounded
    rules = (
        "Use ONLY the numbered sources below for facts. Cite the numbers you used in `sources`. "
        "If the sources do not contain the answer, set found=false and say briefly what is missing."
        if grounded else
        "Use the numbered sources when they are relevant and cite them; otherwise answer from general knowledge "
        "and set found=false.")
    instructions = (
        f"{role.instructions}\n\nYou are Kiwi, an AI employee working as: {role.title}. Address the user as Sir. "
        "Write plain, professional answers; no slang. Put figures exactly as they appear in the sources. "
        f"{rules}{lessons_block(role.name)}")
    user = (f"{memory}\n\n" if memory else "") + f"Question: {text}\n\nSources:\n{source_block(passages) or '(none found)'}"
    if tools and tools.available(role.name):
        data = llm.with_tools("answer", text_model(), instructions, user, tools.specs(role.name), tools.run, ANSWER_SCHEMA)
    else:
        data = llm.structured("answer", text_model(), instructions, user, ANSWER_SCHEMA)
    cited = cite(passages, data.get("sources") or [])
    reply = Reply("answer", data.get("answer", "").strip(), cited)
    pool = [p.text for p in passages]
    if grounded and not cited:
        # Nothing backs this answer. It may only explain what is missing, and must not state figures.
        if not reply.text or verify.unverified(reply.text, pool + [text]):
            reply.text = "I couldn't find that in this role's documents, Sir."
        reply.text += " If it should be there, add the file under Workspace > Knowledge and ask me again."
    elif cited:
        missing = verify.unverified(reply.text, [passages[c["n"] - 1].text for c in cited] + [text])
        if missing:
            reply.warnings.append("Not found in the cited sources, check before using: " + ", ".join(missing))
    reply.id = save_work(role.name, "answer", "", text, text[:80], reply.text, "", "done", reply.warnings)
    return reply


# ---------------------------------------------------------------- documents


def outputs_dir() -> Path:
    return config.DATA_DIR / "outputs"


PATH_IN_TEXT = re.compile(r"[A-Za-z]:\\[^\"<>|\n]+?\.(?:docx|pptx|xlsx|pdf|txt|md|csv)\b", re.I)


def gather(role: str, request: str) -> tuple[list[knowledge.Passage], str]:
    """Sources for a document: passages that match, plus the full text of any file the request names."""
    passages = knowledge.search(role, request, k=10)
    named = []
    for doc in knowledge.mentioned(role, request)[:2]:
        named.append(f"=== Full text of {doc['title']} ===\n{knowledge.full_text(role, doc['id'], 40_000)}")
    for raw in PATH_IN_TEXT.findall(request)[:2]:
        p = Path(raw)
        if p.is_file():
            pieces = knowledge.extract(p)
            named.append(f"=== Full text of {p.name} ===\n" + "\n".join(f"[{w}] {t}" if w else t for w, t in pieces)[:40_000])
    return passages, "\n\n".join(named)


def generate(role: catalog.Role, skill: catalog.Skill, request: str, memory: str = "",
             previous: dict | None = None, feedback: str = "", parent: int | None = None) -> Reply:
    passages, named = gather(role.name, request)
    if passages or named:
        consent.require("documents")
    instructions = (
        f"{skill.instructions}\n\nYou are Kiwi, working as: {role.title}.\n{role.instructions}\n\n"
        "General rules: facts only from the request and the sources below; never invent names, figures, dates, "
        "certifications or commitments; write [to confirm] where information is missing. Cite sources as [n] where "
        "the format has a source field." + lessons_block(role.name, skill.name))
    parts = [f"Request: {request}"]
    if memory:
        parts.append(memory)
    if named:
        parts.append(named)
    parts.append("Sources:\n" + (source_block(passages) or "(none found)"))
    if previous is not None:
        parts.append("Your previous draft (JSON):\n" + json.dumps(previous)[:30_000]
                     + f"\n\nRevise it according to this feedback: {feedback}")
    data = llm.structured("document", text_model(), instructions, "\n\n".join(parts), skill.schema,
                          max_output_tokens=16000)
    warnings = []
    if skill.renderer != "xlsx-quote":
        missing = verify.unverified(verify.flatten(data), [p.text for p in passages] + [named, request])
        if missing:
            warnings.append("Figures not found in the sources, check before using: " + ", ".join(missing[:15]))
    render, ext = docgen.RENDERERS[skill.renderer]
    folder = outputs_dir() / role.name
    folder.mkdir(parents=True, exist_ok=True)
    title = data.get("title") or skill.name
    path = folder / f"{dt.datetime.now():%Y%m%d-%H%M%S}-{docgen.safe_name(title)}{ext}"
    render(data, path, f"Draft prepared by Kiwi ({role.title}). Review before use.")
    version = 1
    if parent:
        with closing(connect()) as db:
            row = db.execute("SELECT version FROM work WHERE id = ?", (parent,)).fetchone()
            version = (row[0] if row else 0) + 1
    work_id = save_work(role.name, "document", skill.name, request, title, json.dumps(data), str(path), "review",
                        warnings, version=version, parent=parent)
    note = f" (version {version})" if version > 1 else ""
    text = f"Draft ready for your review, Sir: {title}{note}. It's under Workspace > Review."
    return Reply("document", text, cite(passages, list(range(1, len(passages) + 1)))[:5],
                 {"id": work_id, "title": title, "path": str(path)}, warnings, skill.name, id=work_id)


def save_work(role, kind, skill, request, title, output, path, status, warnings, version=1, parent=None) -> int:
    with closing(connect()) as db, db:
        return db.execute(
            "INSERT INTO work (role, kind, skill, request, title, output, path, status, warnings, created, version, parent) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (role, kind, skill, request, title, output, path, status, json.dumps(warnings), time.time(), version, parent),
        ).lastrowid


def review_list(role: str | None = None, limit: int = 60) -> list[dict]:
    sql = "SELECT id, role, skill, title, path, status, warnings, created, version, rating FROM work WHERE kind = 'document'"
    args: list = []
    if role:
        sql += " AND role = ?"
        args.append(role)
    with closing(connect()) as db:
        rows = db.execute(sql + " ORDER BY id DESC LIMIT ?", (*args, limit)).fetchall()
    return [{"id": i, "role": r, "skill": s, "title": t, "path": p, "status": st, "warnings": json.loads(w or "[]"),
             "created": c, "version": v, "rating": rt} for i, r, s, t, p, st, w, c, v, rt in rows]


def set_status(work_id: int, status: str) -> None:
    if status not in {"review", "approved", "rejected"}:
        raise ValueError(status)
    with closing(connect()) as db, db:
        db.execute("UPDATE work SET status = ? WHERE id = ?", (status, work_id))


def revise(work_id: int, feedback: str, roles: dict, skills: dict, memory: str = "") -> Reply:
    with closing(connect()) as db:
        row = db.execute("SELECT role, skill, request, output FROM work WHERE id = ?", (work_id,)).fetchone()
    if not row:
        return Reply("error", "I can't find that draft, Sir.")
    role_name, skill_name, request, output = row
    add_lesson(role_name, feedback, skill_name)
    set_status(work_id, "rejected")
    return generate(roles[role_name], skills[skill_name], request, memory, json.loads(output), feedback, parent=work_id)


# ---------------------------------------------------------------- tasks


REPEATS = {"none", "daily", "weekdays", "weekly"}
DAYS = "monday tuesday wednesday thursday friday saturday sunday".split()
SCHEDULE = re.compile(
    r"^\s*(?:please\s+)?every\s+(?P<when>day|weekday|" + "|".join(DAYS) + r")s?\s+at\s+(?P<h>\d{1,2})(?:[:.](?P<m>\d{2}))?\s*"
    r"(?P<ap>am|pm)?\s*[,:]?\s+(?P<what>.+)$", re.I)


def next_due(after: dt.datetime, repeat: str, hour: int, minute: int, weekday: int | None = None) -> dt.datetime:
    due = after.replace(hour=hour, minute=minute, second=0, microsecond=0)
    while True:
        if due > after and (repeat == "daily" or (repeat == "weekdays" and due.weekday() < 5)
                            or (repeat == "weekly" and due.weekday() == weekday)):
            return due
        due += dt.timedelta(days=1)


def parse_schedule(text: str, now: dt.datetime) -> tuple[dt.datetime, str, str] | None:
    m = SCHEDULE.match(text)
    if not m:
        return None
    hour, minute = int(m["h"]), int(m["m"] or 0)
    if m["ap"]:
        hour = hour % 12 + (12 if m["ap"].lower() == "pm" else 0)
    if hour > 23 or minute > 59:
        return None
    when = m["when"].lower()
    repeat = {"day": "daily", "weekday": "weekdays"}.get(when, "weekly")
    weekday = DAYS.index(when) if repeat == "weekly" else None
    return next_due(now, repeat, hour, minute, weekday), repeat, m["what"].strip().rstrip(".")


def add_task(role: str, request: str, due: float, repeat: str = "none") -> int:
    if repeat not in REPEATS:
        raise ValueError(repeat)
    with closing(connect()) as db, db:
        return db.execute("INSERT INTO tasks (role, request, due, repeat, status, created) VALUES (?, ?, ?, ?, ?, ?)",
                          (role, request, due, repeat, "scheduled", time.time())).lastrowid


def task_list() -> list[dict]:
    with closing(connect()) as db:
        return [{"id": i, "role": r, "request": q, "due": d, "repeat": rp, "status": s, "last_work": w,
                 "last_run": lr, "note": n}
                for i, r, q, d, rp, s, w, lr, n in db.execute(
                    "SELECT id, role, request, due, repeat, status, last_work, last_run, note FROM tasks "
                    "WHERE status != 'deleted' ORDER BY due")]


def delete_task(task_id: int) -> None:
    with closing(connect()) as db, db:
        db.execute("UPDATE tasks SET status = 'deleted' WHERE id = ?", (task_id,))


def due_tasks(now: float) -> list[dict]:
    return [t for t in task_list() if t["status"] == "scheduled" and t["due"] <= now]


def finish_task(task: dict, status: str, work_id: int | None, note: str, now: dt.datetime) -> None:
    due, repeat = dt.datetime.fromtimestamp(task["due"]).astimezone(), task["repeat"]
    nxt = None
    if repeat != "none":
        nxt = next_due(max(now, due), repeat, due.hour, due.minute, due.weekday()).timestamp()
    with closing(connect()) as db, db:
        db.execute("UPDATE tasks SET status = ?, due = COALESCE(?, due), last_work = ?, last_run = ?, note = ? WHERE id = ?",
                   ("scheduled" if nxt else status, nxt, work_id, time.time(), note, task["id"]))


# ---------------------------------------------------------------- one entry point


class Suite:
    def __init__(self, tools=None):
        self.tools = tools
        self.reload()

    def reload(self) -> None:
        self.roles = catalog.load_roles()
        self.skills = catalog.load_skills()

    def role(self, name: str) -> catalog.Role:
        return self.roles.get(name) or self.roles.get("general") or next(iter(self.roles.values()))

    def route(self, role_name: str, text: str) -> tuple[str, str]:
        token = usage.current_task.set("router")
        try:
            return route(self.role(role_name), self.skills, text)
        finally:
            usage.current_task.reset(token)

    def decide(self, text: str, last: str) -> tuple[str, str, str]:
        token = usage.current_task.set("router")
        try:
            return decide(self.roles, self.skills, text, last, has_docs=self._has_docs)
        finally:
            usage.current_task.reset(token)

    @staticmethod
    def _has_docs(role: str, text: str) -> bool:
        """The role's own documents are about this: a passage holds most of the request's words."""
        words = knowledge.terms(text)
        if not words:
            return False
        for p in knowledge.search(role, text, k=3):
            low = p.text.casefold()
            if sum(w in low for w in words) >= min(2, len(words)):
                return True
        return False

    def handle(self, role_name: str, text: str, kind: str, skill: str = "", memory: str = "") -> Reply:
        role = self.role(role_name)
        token = usage.current_task.set(f"{kind}: {' '.join(text.split())[:48]}")
        try:
            if kind == "document":
                return generate(role, self.skills[skill], text, memory)
            return answer(role, text, memory, self.tools)
        except consent.ConsentRequired:
            raise  # the app turns this into a button
        except (llm.LLMError, usage.LimitReached) as exc:
            return Reply("error", str(exc))
        finally:
            usage.current_task.reset(token)

    def revise(self, work_id: int, feedback: str, memory: str = "") -> Reply:
        try:
            return revise(work_id, feedback, self.roles, self.skills, memory)
        except (llm.LLMError, usage.LimitReached) as exc:
            return Reply("error", str(exc))

    def run_due_tasks(self, announce: Callable[[str], None], now: dt.datetime | None = None) -> None:
        """Assigned work whose time has come. Documents and answers run unattended and wait for review;
        anything that needs the screen is only announced."""
        now = now or dt.datetime.now().astimezone()
        for task in due_tasks(now.timestamp()):
            with closing(connect()) as db, db:
                db.execute("UPDATE tasks SET status = 'running' WHERE id = ?", (task["id"],))
            try:
                kind, skill = self.route(task["role"], task["request"])
                if kind in {"screen", "routine"}:
                    finish_task(task, "waiting", None, "needs the screen", now)
                    announce(f"Sir, it's time for: {task['request']}. Say it to me when you're ready, as it needs the screen.")
                    continue
                reply = self.handle(task["role"], task["request"], kind, skill)
                ok = reply.kind != "error"
                finish_task(task, "done" if ok else "failed", reply.id or None, reply.text[:300], now)
                announce(f"Sir, your scheduled task is {'ready' if ok else 'stuck'}: {task['request']}. "
                         + (reply.text if ok else reply.text[:200]))
            except Exception as exc:
                finish_task(task, "failed", None, f"{type(exc).__name__}: {exc}"[:300], now)
                announce(f"Sir, a scheduled task failed: {task['request']}.")


def open_path(path: str) -> None:
    os.startfile(path)  # noqa: S606 - only paths Kiwi itself wrote or indexed
