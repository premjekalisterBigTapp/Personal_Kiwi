"""A green pulse where Kiwi clicks.

Runs as its own small process so it can be click-through. One "x y" line on
stdin per click (screen pixels); it closes when stdin does.
"""

from __future__ import annotations

import ctypes
import queue
import sys
import threading
import time
import tkinter as tk
from ctypes import wintypes


def main() -> None:
    from freefall._win32 import ensure_dpi_aware

    ensure_dpi_aware()
    lines: queue.Queue = queue.Queue()

    def read() -> None:
        for raw in sys.stdin.buffer:
            lines.put(raw.decode("ascii", "ignore").split())
        lines.put(None)

    threading.Thread(target=read, daemon=True).start()

    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.attributes("-alpha", 0.0)
    key = "#010203"
    root.attributes("-transparentcolor", key)
    size = int(96 * root.winfo_fpixels("1i") / 96)
    c = tk.Canvas(root, width=size, height=size, bg=key, highlightthickness=0, bd=0)
    c.pack()
    ring = c.create_oval(0, 0, 0, 0, outline="#2fe58a")

    root.update_idletasks()
    u = ctypes.WinDLL("user32")
    u.GetParent.argtypes, u.GetParent.restype = [wintypes.HWND], wintypes.HWND
    u.GetWindowLongW.argtypes, u.GetWindowLongW.restype = [wintypes.HWND, ctypes.c_int], ctypes.c_long
    u.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    u.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    hwnd = u.GetParent(root.winfo_id()) or root.winfo_id()
    u.SetWindowLongW(hwnd, -20, u.GetWindowLongW(hwnd, -20) | 0x80000 | 0x20 | 0x08000000)
    u.SetWindowDisplayAffinity(hwnd, 0x11)  # left out of the screenshots

    started: float | None = None

    def tick() -> None:
        nonlocal started
        while not lines.empty():
            item = lines.get()
            if item is None:
                root.destroy()
                return
            if len(item) == 2:
                x, y = int(float(item[0])), int(float(item[1]))
                root.geometry(f"+{x - size // 2}+{y - size // 2}")
                started = time.monotonic()
        if started is not None:
            t = (time.monotonic() - started) / 0.6
            if t >= 1:
                started = None
                root.attributes("-alpha", 0.0)
                root.geometry("+-20000+-20000")  # out of the way, so nothing reads it as the thing under the cursor
            else:
                r = (10 + (size / 2 - 14) * (1 - (1 - t) ** 3))
                c.coords(ring, size / 2 - r, size / 2 - r, size / 2 + r, size / 2 + r)
                c.itemconfigure(ring, width=max(1.0, 6 * (1 - t)))
                root.attributes("-alpha", 1 - t)
        root.after(16, tick)

    tick()
    root.mainloop()


if __name__ == "__main__":
    main()
