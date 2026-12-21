"""Notes for one app only: "note for Tally: Save is called Accept".

Stored by Freefall's own per-app notes (data/app-notes.json); the brain adds
them to the planner's prompt only while that app is in front.
"""

from __future__ import annotations

import re

from freefall.app_notes import AppNotes, AppNotesError

from . import config

# What people call an app -> its program name.
PROGRAMS = {"word": "winword", "powerpoint": "powerpnt", "edge": "msedge", "google chrome": "chrome",
            "microsoft excel": "excel", "vs code": "code", "tallyprime": "tally"}

_ADD = re.compile(r"\s*(?:add a )?note for ([^:]{2,40}?)\s*:\s*(.+)", re.I | re.S)
_FORGET = re.compile(r"\s*forget (?:the |my )?notes for (.{2,40}?)[\s.!]*", re.I)
_LIST = re.compile(r"\s*(?:show |list )?(?:my )?app notes[\s.?!]*", re.I)


def program(name: str) -> str:
    key = name.strip().casefold().removesuffix(".exe")
    return PROGRAMS.get(key, key)


def command(text: str) -> str | None:
    """Kiwi's reply if `text` is about app notes, else None."""
    store = AppNotes.in_data_dir(config.DATA_DIR)
    try:
        if m := _ADD.fullmatch(text):
            app, line = program(m[1]), " ".join(m[2].split())
            store.add(app, line)
            return f"Noted for {app}, Sir. I'll only use it while that app is in front."
        if m := _FORGET.fullmatch(text):
            app = program(m[1])
            return f"Forgotten, Sir: notes for {app}." if store.remove(app) else f"I had no notes for {app}, Sir."
        if _LIST.fullmatch(text):
            notes = store.all()
            if not notes:
                return 'No app notes yet, Sir. Say "note for Excel: ..." to add one.'
            return "\n".join(f"{app}: " + "; ".join(lines) for app, lines in notes.items())
    except AppNotesError as exc:
        return f"I couldn't do that, Sir: {exc}."
    return None
