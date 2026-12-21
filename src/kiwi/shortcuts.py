"""Simple requests done by code, with no AI: "scroll down", "open calculator", "click Refresh".

The whole sentence has to match; anything longer goes to the planner as before.
Nothing that can send, delete, buy or submit is here (no Enter, no Delete, no
"click Send"): those keep going through the planner and its safety gate.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Shortcut:
    kind: str  # line (a ready command) | scroll | open | click
    value: str = ""
    dy: int = 0


KEYS = {
    "press escape": "escape", "press esc": "escape", "press tab": "tab",
    "page down": "pagedown", "press page down": "pagedown", "page up": "pageup", "press page up": "pageup",
    "press home": "home", "press end": "end",
    "press up": "up", "press down": "down", "press left": "left", "press right": "right",
    "scroll to the top": "ctrl+home", "scroll to top": "ctrl+home", "go to the top": "ctrl+home",
    "scroll to the bottom": "ctrl+end", "scroll to bottom": "ctrl+end", "go to the bottom": "ctrl+end",
    "new tab": "ctrl+t", "open a new tab": "ctrl+t", "next tab": "ctrl+tab", "previous tab": "ctrl+shift+tab",
    "find on page": "ctrl+f", "select all": "ctrl+a", "copy": "ctrl+c", "copy that": "ctrl+c",
    "copy the selection": "ctrl+c", "zoom in": "ctrl+plus", "zoom out": "ctrl+minus",
    "go back": "alt+left", "go forward": "alt+right", "refresh": "f5", "refresh the page": "f5",
}
# A control whose name has one of these words is left to the planner, whose safety gate asks first.
RISKY = re.compile(
    r"\b(send|delete|remove|discard|erase|pay|buy|purchase|order|book|checkout|post|publish|share|submit|"
    r"confirm|approve|reject|accept|agree|install|uninstall|transfer|sign|run|execute|reset|format|"
    r"yes|ok|okay|continue|proceed|finish|overwrite|replace|log ?out)\b", re.I)

_FILLER = re.compile(r"^(?:(?:hey|hi|ok|okay)\s+)?(?:kiwi[,\s]+)?(?:(?:can|could|would) you\s+)?(?:please\s+)?", re.I)
_SCROLL = re.compile(r"scroll (up|down)( a little| a bit| a lot)?")
_OPEN = re.compile(r"(?:open|launch|start)(?: up)?(?: the| my)? (.+)", re.I)
_CLICK = re.compile(r"(?:click|tap)(?: on)?(?: the)? (.+?)(?: (?:button|link|tab|menu|checkbox))?", re.I)
# Quoted, or after a colon. "type a polite reply" is work for the planner, not text to type.
_TYPE = re.compile(r"type(?::\s*(.+)|\s+[\"“](.+)[\"”])", re.I)


def parse(text: str) -> Shortcut | None:
    text = _FILLER.sub("", text.strip()).strip()
    typed = _TYPE.fullmatch(text)
    if typed:
        words = typed[1] or typed[2]
        if "\n" in words or len(words) > 500:
            return None
        return Shortcut("line", "type " + json.dumps(words, ensure_ascii=False))
    text = re.sub(r"(?:[\s,]+please)?[\s.!]*$", "", text)
    low = " ".join(text.casefold().split())
    if low in KEYS:
        return Shortcut("line", "press " + KEYS[low])
    if m := _SCROLL.fullmatch(low):
        size = {None: 500, " a little": 200, " a bit": 200, " a lot": 1200}[m[2]]
        return Shortcut("scroll", low, size if m[1] == "down" else -size)
    if m := _OPEN.fullmatch(text):
        name = m[1]
        # Short names and links only; "open excel and add a row" is a task.
        if len(name.split()) <= 3 and not re.search(r"\b(and|then|for|with|in|file|document)\b", name, re.I):
            return Shortcut("open", name)
    if m := _CLICK.fullmatch(text):
        name = m[1].strip("\"'“”")
        if name and len(name.split()) <= 6 and not RISKY.search(name):
            return Shortcut("click", name)
    return None


def find_control(name: str, found: list, limit: int):
    """The one control with exactly this name, else None. A list that was cut
    off at `limit` could hide a second one, so it settles nothing."""
    if len(found) >= limit:
        return None
    hits = [c for c in found if c.name.casefold() == name.casefold()]
    if len(hits) != 1 or RISKY.search(hits[0].name):
        return None
    return hits[0]
