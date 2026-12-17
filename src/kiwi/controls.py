"""The real buttons and fields of the window in front, read from Windows UI Automation.

The model gets their names and positions next to the screenshot, so it can
click "Save" where Save actually is instead of estimating from the picture.
"""

from __future__ import annotations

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


def lines(controls: Sequence[Control], shot) -> list[str]:
    """One line per control, positioned in the screenshot's pixels. Controls off this monitor are left out."""
    out = []
    for c in controls:
        x = (c.x - shot.left) * shot.width / shot.screen_w
        y = (c.y - shot.top) * shot.height / shot.screen_h
        if 0 <= x < shot.width and 0 <= y < shot.height:
            out.append(f'{c.kind} "{c.name}" at {round(x)} {round(y)}')
    return out
