"""Apps Kiwi must not look at or touch.

KIWI_BLOCKED_APPS in .env is a comma-separated list. A window is blocked when
an entry appears as a whole word in its program name or its title. Blocked
windows are painted black in every screenshot before it leaves the computer,
and Kiwi refuses to click or type into them.
"""

from __future__ import annotations

import ctypes
import re
import sys
from ctypes import wintypes
from dataclasses import dataclass
from typing import Sequence

from . import config

DEFAULT_BLOCKED = (
    "1Password, Bitwarden, KeePass, KeePassXC, LastPass, Teams, Outlook, olk, WhatsApp, Signal, "
    "Remote Desktop, mstsc, msrdc, Windows Security, .env"
)


@dataclass(frozen=True)
class Window:
    exe: str
    title: str
    rect: tuple[int, int, int, int]  # left, top, right, bottom, in screen pixels


def parse_list(value: str) -> tuple[str, ...]:
    return tuple(x.strip() for x in value.split(",") if x.strip())


def blocked_names() -> tuple[str, ...]:
    return parse_list(config.value("KIWI_BLOCKED_APPS", DEFAULT_BLOCKED))


def matches(window: Window, names: Sequence[str]) -> bool:
    text = f"{window.exe.removesuffix('.exe')} | {window.title}".casefold()
    return any(re.search(rf"(?<![a-z0-9]){re.escape(n.casefold())}(?![a-z0-9])", text) for n in names)


def visible_windows() -> list[Window]:
    """Visible top-level windows, front to back. Raises if Windows won't say."""
    import psutil

    u = ctypes.WinDLL("user32", use_last_error=True)
    dwm = ctypes.WinDLL("dwmapi")
    out: list[Window] = []
    names: dict[int, str] = {}
    proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def each(hwnd, _):
        h = wintypes.HWND(hwnd)
        if not u.IsWindowVisible(h) or u.IsIconic(h):
            return True
        cloaked = ctypes.c_int()
        dwm.DwmGetWindowAttribute(h, 14, ctypes.byref(cloaked), 4)
        if cloaked.value:
            return True
        affinity = wintypes.DWORD()
        if u.GetWindowDisplayAffinity(h, ctypes.byref(affinity)) and affinity.value == 0x11:
            return True  # already absent from screenshots (Kiwi's own windows)
        if u.GetWindowLongW(h, -20) & 0x20:
            return True  # click-through overlays cover nothing
        r = wintypes.RECT()
        if dwm.DwmGetWindowAttribute(h, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:
            u.GetWindowRect(h, ctypes.byref(r))
        if r.right - r.left < 2 or r.bottom - r.top < 2:
            return True
        title = ctypes.create_unicode_buffer(512)
        u.GetWindowTextW(h, title, 512)
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value not in names:
            try:
                names[pid.value] = psutil.Process(pid.value).name()
            except psutil.Error:
                names[pid.value] = ""
        out.append(Window(names[pid.value], title.value, (r.left, r.top, r.right, r.bottom)))
        return True

    if not u.EnumWindows(proc_type(each), 0):
        raise OSError("could not list windows")
    return out


def black_out(image, origin: tuple[int, int], windows: Sequence[Window], names: Sequence[str]):
    """Paint the visible parts of blocked windows black on `image`, a PIL screenshot
    whose top-left corner is at screen position `origin`."""
    from PIL import Image, ImageDraw

    if not any(matches(w, names) for w in windows):
        return image
    mask = Image.new("1", image.size, 0)
    draw = ImageDraw.Draw(mask)
    ox, oy = origin
    for w in reversed(windows):  # back to front, so a window on top uncovers what it hides
        left, top, right, bottom = w.rect
        draw.rectangle((left - ox, top - oy, right - ox - 1, bottom - oy - 1), fill=int(matches(w, names)))
    image.paste((0, 0, 0), (0, 0), mask)
    return image


def protect(image, origin: tuple[int, int], before: Sequence[Window] | None):
    """`before` is visible_windows() from just before the grab. The check runs again
    after it, so a window that appeared or moved during the grab is covered too."""
    names = blocked_names()
    if not names:
        return image
    black_out(image, origin, before or [], names)
    return black_out(image, origin, visible_windows(), names)


def snapshot() -> list[Window] | None:
    return visible_windows() if blocked_names() else None


def refusal(point: tuple[float, float] | None, windows=visible_windows) -> str | None:
    """Why Kiwi may not act here, or None. `point` is where a click would land;
    without one, the question is about the window that would receive keys."""
    if sys.platform != "win32":
        return None
    names = blocked_names()
    if not names:
        return None
    stack = windows()
    if point is None:
        front = foreground()
        target = front if front is not None else (stack[0] if stack else None)
    else:
        x, y = point
        target = next((w for w in stack if w.rect[0] <= x < w.rect[2] and w.rect[1] <= y < w.rect[3]), None)
    if target is not None and matches(target, names):
        return "that app is on the user's blocked list; do not use it, tell the user instead"
    return None


def foreground() -> Window | None:
    import psutil

    u = ctypes.WinDLL("user32")
    u.GetForegroundWindow.restype = wintypes.HWND
    h = u.GetForegroundWindow()
    if not h:
        return None
    title = ctypes.create_unicode_buffer(512)
    u.GetWindowTextW(wintypes.HWND(h), title, 512)
    pid = wintypes.DWORD()
    u.GetWindowThreadProcessId(wintypes.HWND(h), ctypes.byref(pid))
    try:
        exe = psutil.Process(pid.value).name()
    except psutil.Error:
        exe = ""
    return Window(exe, title.value, (0, 0, 0, 0))
