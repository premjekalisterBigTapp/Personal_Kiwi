"""Hold Ctrl+Space anywhere in Windows to talk to Kiwi."""

from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes
from typing import Callable

MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
VK_SPACE = 0x20
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012


class TalkKey:
    def __init__(self, on_down: Callable[[], None], on_up: Callable[[], None]):
        self.on_down, self.on_up = on_down, on_up
        self.error: str | None = None
        self._ready = threading.Event()
        self._tid = 0
        self._thread = threading.Thread(target=self._run, name="kiwi-talk-key", daemon=True)

    def start(self) -> "TalkKey":
        self._thread.start()
        if not self._ready.wait(3):
            self.error = "the shortcut took too long to register"
        return self

    def stop(self) -> None:
        if self._tid:
            ctypes.WinDLL("user32").PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            self._thread.join(timeout=2)

    def _run(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetAsyncKeyState.restype = ctypes.c_short
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)  # create the message queue
        if not user32.RegisterHotKey(None, 1, MOD_CONTROL | MOD_NOREPEAT, VK_SPACE):
            self.error = "Ctrl+Space is taken by another app, so use the mic button"
            self._ready.set()
            return
        self._tid = ctypes.WinDLL("kernel32").GetCurrentThreadId()
        self._ready.set()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message != WM_HOTKEY:
                    continue
                self.on_down()
                while user32.GetAsyncKeyState(VK_SPACE) & 0x8000:
                    time.sleep(0.03)
                self.on_up()
        finally:
            user32.UnregisterHotKey(None, 1)
            self._tid = 0
