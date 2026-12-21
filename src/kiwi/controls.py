"""The real buttons and fields of the window in front, read from Windows UI Automation.

The model gets their names and positions next to the screenshot, so it can
click "Save" where Save actually is instead of estimating from the picture.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Sequence

from . import privacy

KINDS = {
    "ButtonControl": "button", "SplitButtonControl": "button", "EditControl": "field", "HyperlinkControl": "link",
    "ListItemControl": "item", "MenuItemControl": "menu", "TabItemControl": "tab", "CheckBoxControl": "checkbox",
    "ComboBoxControl": "dropdown", "RadioButtonControl": "option", "TreeItemControl": "item",
}
MAX_CONTROLS = 70
TIME_BUDGET_S = 0.6


@dataclass(frozen=True)
class Control:
    kind: str
    name: str
    x: int  # centre, in screen pixels
    y: int


def read() -> list[Control]:
    """Named, enabled, on-screen controls of the foreground window. Empty on any trouble."""
    try:
        if privacy.refusal(None):
            return []  # nothing is read out of a blocked app
        import uiautomation as auto

        with auto.UIAutomationInitializerInThread():
            root = auto.GetForegroundControl()
            if root is None:
                return []
            out: list[Control] = []
            deadline = time.monotonic() + TIME_BUDGET_S
            stack = [(root, 0)]
            while stack and len(out) < MAX_CONTROLS and time.monotonic() < deadline:
                node, depth = stack.pop()
                kind = KINDS.get(node.ControlTypeName)
                if kind and node.IsEnabled and not node.IsOffscreen:
                    name = " ".join((node.Name or "").split())[:70]
                    r = node.BoundingRectangle
                    secret = kind == "field" and node.GetPropertyValue(auto.PropertyId.IsPasswordProperty)
                    if name and not secret and r.width() > 2 and r.height() > 2:
                        out.append(Control(kind, name, (r.left + r.right) // 2, (r.top + r.bottom) // 2))
                if depth < 30:
                    child, children = node.GetFirstChildControl(), []
                    while child is not None and len(children) < 250 and time.monotonic() < deadline:
                        children.append(child)
                        child = child.GetNextSiblingControl()
                    stack.extend((c, depth + 1) for c in reversed(children))
            return out
    except Exception:
        return []


def front_app() -> str:
    """Program name of the window in front, without ".exe". Empty if unknown."""
    import ctypes
    from ctypes import wintypes

    try:
        u = ctypes.WinDLL("user32")
        u.GetForegroundWindow.restype = wintypes.HWND
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(wintypes.HWND(u.GetForegroundWindow()), ctypes.byref(pid))
        return _exe(pid.value).casefold().removesuffix(".exe") if pid.value else ""
    except Exception:
        return ""


def front_is_kiwi() -> bool:
    """One of Kiwi's own windows is in front, so keystrokes would land in Kiwi."""
    import ctypes
    from ctypes import wintypes

    try:
        u = ctypes.WinDLL("user32")
        u.GetForegroundWindow.restype = wintypes.HWND
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(wintypes.HWND(u.GetForegroundWindow()), ctypes.byref(pid))
        return pid.value == os.getpid()
    except Exception:
        return True


def lines(controls: Sequence[Control], shot) -> list[str]:
    """One line per control, positioned in the screenshot's pixels. Controls off this monitor are left out."""
    out = []
    for c in controls:
        x = (c.x - shot.left) * shot.width / shot.screen_w
        y = (c.y - shot.top) * shot.height / shot.screen_h
        if 0 <= x < shot.width and 0 <= y < shot.height:
            out.append(f'{c.kind} "{c.name}" at {round(x)} {round(y)}')
    return out


# ---- for routines: what is under a point, and finding it again later


def _window_of(control):
    """The top-level window a control belongs to (the child of the desktop)."""
    node = control
    while True:
        parent = node.GetParentControl()
        if parent is None or parent.GetParentControl() is None:
            return node
        node = parent


def _exe(pid: int) -> str:
    import psutil

    try:
        return psutil.Process(pid).name()
    except psutil.Error:
        return ""


def at(x: float, y: float) -> dict | None:
    """The named control at a screen point, and its window: enough to find it again later."""
    try:
        import uiautomation as auto

        with auto.UIAutomationInitializerInThread():
            c = auto.ControlFromPoint(int(x), int(y))
            if c is None:
                return None
            win = _window_of(c)
            if win.ProcessId == os.getpid():
                return None  # Kiwi's own window: not something a routine should click
            r = win.BoundingRectangle
            named = c
            hops = 0
            while named is not None and not (named.Name or "").strip() and hops < 3:
                named = named.GetParentControl()
                hops += 1
            named = named if named is not None and (named.Name or "").strip() else c
            return {
                "name": " ".join((named.Name or "").split())[:120],
                "type": named.ControlType,
                "kind": KINDS.get(named.ControlTypeName, named.ControlTypeName.replace("Control", "").lower()),
                # Numeric ids are window handles in many apps (WinForms): new every launch, useless later.
                "automation_id": "" if (named.AutomationId or "").isdigit() else (named.AutomationId or ""),
                "exe": _exe(win.ProcessId),
                "window": win.Name or "",
                "rel": [int(x) - r.left, int(y) - r.top],
            }
    except Exception:
        return None


def focused() -> dict | None:
    try:
        import uiautomation as auto

        with auto.UIAutomationInitializerInThread():
            c = auto.GetFocusedControl()
            if c is None:
                return None
            return {"name": " ".join((c.Name or "").split())[:120], "kind": KINDS.get(c.ControlTypeName, ""),
                    "exe": _exe(c.ProcessId)}
    except Exception:
        return None


def bring_forward(exe: str, title_hint: str = "") -> bool:
    """Put a window of `exe` in front. True if one is in front afterwards."""
    try:
        import uiautomation as auto

        with auto.UIAutomationInitializerInThread():
            fg = auto.GetForegroundControl()
            if fg is not None and _exe(fg.ProcessId).casefold() == exe.casefold():
                return True
            best = None
            for w in auto.GetRootControl().GetChildren():
                if _exe(w.ProcessId).casefold() == exe.casefold() and not w.IsOffscreen:
                    if best is None or (title_hint and title_hint.split(" - ")[-1] in (w.Name or "")):
                        best = w
            if best is None:
                return False
            best.SetActive()
            best.SetFocus()
            return True
    except Exception:
        return False


def locate(step: dict, wait_s: float = 5.0) -> tuple[int, int] | None:
    """Where the control a step recorded is now, in screen pixels. None if it is not there."""
    try:
        import uiautomation as auto

        with auto.UIAutomationInitializerInThread():
            root = auto.GetForegroundControl()
            if root is None:
                return None
            query = {"searchFromControl": root, "searchDepth": 40}
            if step.get("automation_id"):
                query["AutomationId"] = step["automation_id"]
            if step.get("name"):
                query["Name"] = step["name"]
            if step.get("type"):
                query["ControlType"] = step["type"]
            if len(query) == 2:
                return None
            c = auto.Control(**query)
            if not c.Exists(maxSearchSeconds=wait_s, searchIntervalSeconds=0.25):
                return None
            r = c.BoundingRectangle
            if r.width() <= 0 or r.height() <= 0:
                return None
            return (r.left + r.right) // 2, (r.top + r.bottom) // 2
    except Exception:
        return None
