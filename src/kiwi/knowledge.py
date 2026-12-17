"""The document library: each role's folders, read into searchable passages (SQLite FTS5).

Indexing and search run on this computer and cost nothing. Files are read where
they are; nothing is copied.
"""

from __future__ import annotations

import os
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from . import config

EXTENSIONS = {".docx", ".pptx", ".xlsx", ".pdf", ".txt", ".md", ".csv"}
CHUNK_CHARS = 1400
OVERLAP = 200
MAX_FILE_MB = 40
STOP = set("""a an and are as at be but by can could did do does for from had has have how i if in into is it its
me my no not of on or our please should so than that the their them then there these they this those to us was we
were what when where which who why will with would you your sir kiwi tell give show find about""".split())


@dataclass(frozen=True)
class Passage:
    id: int
    doc_id: int
    title: str
    path: str
    where: str
    text: str


def db_path() -> Path:
    return config.DATA_DIR / "suite.db"


def connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS sources (id INTEGER PRIMARY KEY, role TEXT, path TEXT, added REAL, UNIQUE(role, path));
        CREATE TABLE IF NOT EXISTS kdocs (id INTEGER PRIMARY KEY, role TEXT, path TEXT, title TEXT, mtime REAL,
                                          chars INTEGER, UNIQUE(role, path));
        CREATE VIRTUAL TABLE IF NOT EXISTS passages USING fts5(text, doc_id UNINDEXED, role UNINDEXED,
                                                               location UNINDEXED, tokenize = 'porter unicode61');
    """)
    return db


# ---- reading files


def extract(path: Path) -> list[tuple[str, str]]:
    """(location, text) pieces of a document, e.g. ("Page 3", "...")."""
    ext = path.suffix.lower()
    if ext == ".docx":
        import docx

        d = docx.Document(str(path))
        parts = [p.text for p in d.paragraphs if p.text.strip()]
        for t in d.tables:
            for row in t.rows:
                cells = [c.text.strip() for c in row.cells]
                if any(cells):
                    parts.append(" | ".join(dict.fromkeys(cells)))
        return [("", "\n".join(parts))]
    if ext == ".pptx":
        import pptx

        out = []
        for i, slide in enumerate(pptx.Presentation(str(path)).slides, 1):
            texts = [s.text_frame.text for s in slide.shapes if s.has_text_frame and s.text_frame.text.strip()]
            for s in slide.shapes:
                if s.has_table:
                    texts += [" | ".join(c.text for c in r.cells) for r in s.table.rows]
            if texts:
                out.append((f"Slide {i}", "\n".join(texts)))
        return out
    if ext == ".xlsx":
        import openpyxl

        out = []
        wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
        for ws in wb.worksheets:
            rows = []
            for r in ws.iter_rows(values_only=True, max_row=2000):
                cells = ["" if v is None else str(v) for v in r]
                if any(c.strip() for c in cells):
                    rows.append(" | ".join(cells).rstrip(" |"))
            if rows:
                out.append((f"Sheet {ws.title}", "\n".join(rows)))
        wb.close()
        return out
    if ext == ".pdf":
        import pypdf

        reader = pypdf.PdfReader(str(path))
        return [(f"Page {i}", t) for i, page in enumerate(reader.pages, 1) if (t := page.extract_text() or "").strip()]
    return [("", path.read_text(encoding="utf-8", errors="replace"))]


def chunks(text: str) -> list[str]:
    text = re.sub(r"[ \t]+", " ", text).strip()
    if len(text) <= CHUNK_CHARS:
        return [text] if text else []
    out, start = [], 0
    while start < len(text):
        end = min(len(text), start + CHUNK_CHARS)
        if end < len(text):
            cut = max(text.rfind("\n", start + CHUNK_CHARS // 2, end), text.rfind(". ", start + CHUNK_CHARS // 2, end))
            end = cut + 1 if cut > 0 else end
        out.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - OVERLAP, start + 1)
    return [c for c in out if c]


# ---- the library


def add_folder(role: str, folder: str) -> None:
    with closing(connect()) as db, db:
        db.execute("INSERT OR IGNORE INTO sources (role, path, added) VALUES (?, ?, ?)", (role, str(folder), time.time()))


def remove_folder(role: str, folder: str) -> None:
    with closing(connect()) as db, db:
        db.execute("DELETE FROM sources WHERE role = ? AND path = ?", (role, folder))
        ids = [r[0] for r in db.execute("SELECT id FROM kdocs WHERE role = ? AND path LIKE ?",
                                        (role, folder.rstrip("\\/") + "%"))]
        for i in ids:
            db.execute("DELETE FROM passages WHERE doc_id = ?", (i,))
            db.execute("DELETE FROM kdocs WHERE id = ?", (i,))


def folders(role: str) -> list[str]:
    with closing(connect()) as db:
        return [r[0] for r in db.execute("SELECT path FROM sources WHERE role = ? ORDER BY added", (role,))]


def index(role: str, paths: list[Path] | None = None) -> dict:
    """Read new and changed files of the role's folders (or just `paths`). Returns counts."""
    files: list[Path] = []
    if paths is not None:
        files = [Path(p) for p in paths]
    else:
        for folder in folders(role):
            root = Path(folder)
            if root.is_file():
                files.append(root)
                continue
            for base, dirs, names in os.walk(root):
                dirs[:] = [d for d in dirs if not d.startswith((".", "~"))]
                files += [Path(base, n) for n in names if not n.startswith(("~$", "."))]
    done = skipped = failed = 0
    seen: set[str] = set()
    with closing(connect()) as db:
        for f in files:
            if f.suffix.lower() not in EXTENSIONS:
                continue
            try:
                stat = f.stat()
            except OSError:
                continue
            seen.add(str(f))
            if stat.st_size > MAX_FILE_MB * 2**20:
                skipped += 1
                continue
            row = db.execute("SELECT id, mtime FROM kdocs WHERE role = ? AND path = ?", (role, str(f))).fetchone()
            if row and row[1] == stat.st_mtime:
                skipped += 1
                continue
            try:
                pieces = extract(f)
            except Exception:
                failed += 1
                continue
            with db:
                if row:
                    db.execute("DELETE FROM passages WHERE doc_id = ?", (row[0],))
                    db.execute("UPDATE kdocs SET mtime = ?, chars = ? WHERE id = ?",
                               (stat.st_mtime, sum(len(t) for _, t in pieces), row[0]))
                    doc_id = row[0]
                else:
                    doc_id = db.execute("INSERT INTO kdocs (role, path, title, mtime, chars) VALUES (?, ?, ?, ?, ?)",
                                        (role, str(f), f.stem, stat.st_mtime, sum(len(t) for _, t in pieces))).lastrowid
                for where, text in pieces:
                    for c in chunks(text):
                        db.execute("INSERT INTO passages (text, doc_id, role, location) VALUES (?, ?, ?, ?)",
                                   (c, doc_id, role, where))
            done += 1
        if paths is None:  # forget files that were deleted from the folders
            with db:
                for doc_id, p in db.execute("SELECT id, path FROM kdocs WHERE role = ?", (role,)).fetchall():
                    if p not in seen and not Path(p).exists():
                        db.execute("DELETE FROM passages WHERE doc_id = ?", (doc_id,))
                        db.execute("DELETE FROM kdocs WHERE id = ?", (doc_id,))
    return {"indexed": done, "unchanged": skipped, "failed": failed}


def documents(role: str) -> list[dict]:
    with closing(connect()) as db:
        return [{"id": i, "title": t, "path": p, "chars": c} for i, t, p, c in db.execute(
            "SELECT id, title, path, chars FROM kdocs WHERE role = ? ORDER BY title", (role,))]


def terms(query: str) -> list[str]:
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9.\-]*", query.lower())
    return list(dict.fromkeys(w.strip(".-") for w in words if w.strip(".-") and w not in STOP and len(w) > 1))


def search(role: str, query: str, k: int = 8) -> list[Passage]:
    words = terms(query)
    if not words:
        return []
    match = " OR ".join('"' + w.replace('"', "") + '"' for w in words)
    with closing(connect()) as db:
        rows = db.execute(
            "SELECT p.rowid, p.doc_id, d.title, d.path, p.location, p.text FROM passages p "
            "JOIN kdocs d ON d.id = p.doc_id WHERE passages MATCH ? AND p.role = ? ORDER BY bm25(passages) LIMIT ?",
            (match, role, k)).fetchall()
    return [Passage(*r) for r in rows]


def full_text(role: str, doc_id: int, limit: int = 60_000) -> str:
    with closing(connect()) as db:
        rows = db.execute("SELECT location, text FROM passages WHERE doc_id = ? AND role = ? ORDER BY rowid",
                          (doc_id, role)).fetchall()
    out, last = [], None
    for where, text in rows:
        if where != last and where:
            out.append(f"[{where}]")
            last = where
        out.append(text)
    return "\n".join(out)[:limit]


def mentioned(role: str, text: str) -> list[dict]:
    """Library documents the request names, by title (e.g. "the Acme RFI")."""
    low = text.casefold()
    hits = []
    for d in documents(role):
        words = [w for w in terms(d["title"]) if len(w) > 2]
        if words and sum(w in low for w in words) >= max(1, (len(words) + 1) // 2):
            hits.append(d)
    return hits
