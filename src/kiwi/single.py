"""One Kiwi at a time.

The first Kiwi holds a named mutex. A second launch asks it to come to the
front and exits; a launch with --replace asks it to quit and takes over.
"""

from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes
from typing import Callable

ERROR_ALREADY_EXISTS = 183
EVENT_MODIFY_STATE = 0x0002
WAIT_OBJECT_0 = 0


def _k32():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.argtypes, k.CreateMutexW.restype = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR], wintypes.HANDLE
    k.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    k.CreateEventW.restype = wintypes.HANDLE
    k.OpenEventW.argtypes, k.OpenEventW.restype = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR], wintypes.HANDLE
    k.SetEvent.argtypes = [wintypes.HANDLE]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.WaitForMultipleObjects.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE), wintypes.BOOL, wintypes.DWORD]
    k.WaitForMultipleObjects.restype = wintypes.DWORD
    return k


class Instance:
    def __init__(self, name: str = "KiwiAssistant"):
        self.name = "Local\\" + name
        self.k = _k32()
        self.mutex = None
        self.events: list = []

    def acquire(self) -> bool:
        handle = self.k.CreateMutexW(None, False, self.name + ".lock")
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            self.k.CloseHandle(handle)
            return False
        self.mutex = handle
        self.events = [self.k.CreateEventW(None, False, False, f"{self.name}.{e}") for e in ("show", "quit")]
        return True

    def signal(self, event: str) -> None:
        handle = self.k.OpenEventW(EVENT_MODIFY_STATE, False, f"{self.name}.{event}")
        if handle:
            self.k.SetEvent(handle)
            self.k.CloseHandle(handle)

    def take_over(self, timeout: float = 12.0) -> bool:
        deadline = time.monotonic() + timeout
        while not self.acquire():
            self.signal("quit")
            if time.monotonic() > deadline:
                return False
            time.sleep(0.3)
        return True

    def watch(self, on_show: Callable[[], None], on_quit: Callable[[], None]) -> None:
        handles = (wintypes.HANDLE * 2)(*self.events)

        def loop() -> None:
            while True:
                got = self.k.WaitForMultipleObjects(2, handles, False, 0xFFFFFFFF) - WAIT_OBJECT_0
                if got == 0:
                    on_show()
                elif got == 1:
                    on_quit()
                    return
                else:
                    return

        threading.Thread(target=loop, name="kiwi-single", daemon=True).start()

    def release(self) -> None:
        for handle in [*self.events, self.mutex]:
            if handle:
                self.k.CloseHandle(handle)
        self.events, self.mutex = [], None
