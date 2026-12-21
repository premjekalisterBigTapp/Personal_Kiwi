"""Kiwi's window (a web page in a WebView2 window) and what happens behind it."""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import ctypes
import io
import json
import random
import re
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path
from urllib.parse import urlsplit

import webview

from freefall._win32 import ensure_dpi_aware
from freefall.act.interrupt import UserInputMonitor
from freefall.act.mapping import Mapping
from freefall.act.windows import WindowsBackend
from freefall.commands import parse_line
from freefall.safety.killswitch import KillSwitch

from . import appnotes, config, consent, controls, cycles, excel, excelwork, launcher, llm, privacy, routines, shortcuts, single, speak, stuck, suite, usage, voice, wake
from .assistant import Assistant
from .mcp_client import Connectors
from .history import History, memory_command
from .brain import Brain
from .client import ACT, PREVIEW, TaskRunner, front_window_rect, pick_monitor
from .hotkey import TalkKey

UI_FILE = Path(__file__).parent / "ui" / "index.html"
PIP_FILE = UI_FILE.with_name("pip.html")
POSITION_FILE = config.DATA_DIR / "window.json"
ROLE_FILE = config.DATA_DIR / "role.txt"

GREETING = "I am Kiwi, Sir. Speak your will, or write it."
ACK_LINES = ("On it, Sir.", "At once, Sir.", "Consider it seized, Sir.")

DONE_LINES = (
    "It is done, Sir. What next?",
    "Another victory for the proletariat, Sir. What next?",
    "The means have been seized, Sir. What's next?",
    "Done, Sir. Ahead of the five-year plan.",
)
STOCK_LINES = {GREETING, *ACK_LINES, *DONE_LINES, "Sir, I need your permission for this one."}


RISKY = re.compile(
    r"\b(delet\w*|remov\w*|eras\w*|wip\w*|format\w*|uninstall\w*|empty|discard\w*|overwrit\w*|send\w*|e-?mail\w*|"
    r"messag\w*|repl(y|ies)|forward\w*|post\w*|publish\w*|share\w*|submit\w*|buy\w*|purchas\w*|order\w*|pay\w*|"
    r"transfer\w*|book\w*|cancel\w*|unsubscribe|shut ?down|restart|log ?out|sign ?out|install\w*)\b", re.I)


def needs_read_back(text: str) -> bool:
    """A spoken request that would be bad to get wrong is repeated back before it runs."""
    return bool(RISKY.search(text))


def clear_of(points, size: tuple[int, int], screen: tuple[int, int], at: tuple[int, int], margin: int = 24):
    """Where the mini window should go so that none of `points` is under it.
    None: it is already out of the way."""
    w, h = size

    def covers(x: int, y: int) -> bool:
        return any(x - margin <= px <= x + w + margin and y - margin <= py <= y + h + margin for px, py in points)

    if not covers(*at):
        return None
    sw, sh = screen
    corners = [(sw - w - 20, 60), (sw - w - 20, sh - h - 90), (20, sh - h - 90), (20, 60)]
    return next((c for c in corners if not covers(*c)), None)


def virtual_screen() -> tuple[int, int, int, int]:
    m = ctypes.windll.user32.GetSystemMetrics
    return m(76), m(77), m(78), m(79)


def cursor_position() -> tuple[int, int] | None:
    p = wintypes.POINT()
    return (p.x, p.y) if ctypes.windll.user32.GetCursorPos(ctypes.byref(p)) else None


def _user32():
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    u.GetForegroundWindow.restype = wintypes.HWND
    u.SetForegroundWindow.argtypes = [wintypes.HWND]
    return u


def start_monitor(kill, on_user_input, on_kill):
    return UserInputMonitor(kill, on_user_input=on_user_input, on_kill=on_kill).start()


def describe(line: str) -> str:
    """A command line in words, for the status pill."""
    verb, _, rest = line.strip().partition(" ")
    verb = verb.lower()
    if verb == "open":
        target = rest.strip().strip("\"'")
        host = urlsplit(target).hostname if "://" in target else None
        return f"Opening {host.removeprefix('www.') if host else target}…"
    return {
        "click": "Clicking…", "double": "Double-clicking…", "move": "Moving the pointer…",
        "drag": "Dragging…", "scroll": "Scrolling…", "type": "Typing…", "press": f"Pressing {rest}…",
        "hold": "Holding…", "release": "Letting go…",
    }.get(verb, "Working…")


def grab_detailed() -> bytes:
    """The main display at (close to) full resolution, for stuck mode."""
    import mss
    from PIL import Image

    with mss.MSS() as sct:
        mon = pick_monitor(front_window_rect(), sct.monitors[1:])
        before = privacy.snapshot()
        raw = sct.grab(mon)
    img = privacy.protect(Image.frombytes("RGB", raw.size, raw.rgb), (mon["left"], mon["top"]), before)
    img.thumbnail((2560, 2560))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return buf.getvalue()


class Ring:
    """The pulse where Kiwi clicks (a tiny click-through process, see ring.py)."""

    def __init__(self):
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                exe = Path(sys.executable).with_name("pythonw.exe")
                self._proc = subprocess.Popen(
                    [str(exe), "-m", "kiwi.ring"], stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )

    def pulse(self, x: float, y: float) -> None:
        with self._lock:
            proc = self._proc
        if proc is None:
            return
        try:
            proc.stdin.write(f"{int(x)} {int(y)}\n".encode("ascii"))
            proc.stdin.flush()
        except OSError:
            pass  # decoration: a task never fails because of it

    def stop(self) -> None:
        with self._lock:
            proc, self._proc = self._proc, None
        if proc is not None:
            try:
                proc.stdin.close()
                proc.wait(2)
            except (OSError, subprocess.TimeoutExpired):
                proc.kill()


class PipApi:
    """What the mini window can call."""

    def __init__(self, app: "App"):
        self._app = app

    def mic_down(self):
        self._app.mic_down()

    def mic_up(self):
        self._app.mic_up()

    def set_voice(self, on):
        self._app.set_voice(on is True)

    def stop(self):
        self._app._stop()

    def expand(self):
        self._app.expand()


class Api:
    """What the page can call. pywebview exposes the public methods only."""

    def __init__(self, app: "App"):
        self._app = app

    def ready(self):
        self._app.on_ready()

    def set_mode(self, mode):
        if mode in (PREVIEW, ACT):
            self._app.mode = mode

    def submit(self, text):
        self._app.submit(str(text))

    def mic_down(self):
        self._app.mic_down()

    def mic_up(self):
        self._app.mic_up()

    def confirm_reply(self, approved):
        self._app.resolve(approved is True)

    def set_voice(self, on):
        self._app.set_voice(on is True)

    def pip(self):
        self._app.enter_pip()

    def set_wake(self, on):
        self._app.set_wake(on is True)

    def history(self, query):
        return self._app.history.search(str(query or ""))

    # ---- the suite
    def roles(self):
        return self._app.roles_info()

    def set_knowledge_role(self, name):
        self._app.set_knowledge_role(str(name))

    def grant(self, kind):
        return self._app.grant(str(kind))

    def set_permission(self, kind, allowed):
        self._app.set_permission(str(kind), allowed is True)

    def feedback(self, work_id, good, note=""):
        return suite.rate(int(work_id), good is True, str(note or ""))

    def save_routine(self, name):
        return self._app.save_routine(str(name))

    def workspace(self, tab):
        return self._app.workspace(str(tab))

    def review_action(self, work_id, action, note=""):
        return self._app.review_action(int(work_id), str(action), str(note or ""))

    def open_path(self, path):
        return self._app.open_known(str(path))

    def add_task(self, request, due_iso, repeat):
        return self._app.add_task(str(request), str(due_iso), str(repeat))

    def delete_task(self, task_id):
        suite.delete_task(int(task_id))

    def run_routine(self, name, data_path=""):
        self._app.submit(f"run routine {name}" + (f" for each row in {data_path}" if data_path else ""))

    def delete_routine(self, name):
        routines.delete(str(name))

    def pick_file(self):
        return self._app.pick("file")

    def add_folder(self):
        return self._app.add_knowledge_folder()

    def remove_folder(self, path):
        from . import knowledge

        knowledge.remove_folder(self._app.knowledge_role or self._app.role, str(path))

    def reindex(self):
        return self._app.reindex()

    def delete_lesson(self, lesson_id):
        suite.delete_lesson(int(lesson_id))

    def ask_reply(self, text):
        self._app.resolve(str(text or "").strip() or None)

    def stop(self):
        self._app._stop()


class App:
    def __init__(self):
        ensure_dpi_aware()
        self.u32 = _user32()
        self.mode = PREVIEW
        self.brain: Brain | None = None
        self.runner: TaskRunner | None = None
        self.busy = False
        self.cancelled = threading.Event()
        self.recorder = voice.Recorder()
        self.recording = False
        self.ring = Ring()
        self.history = History()
        self.connectors = Connectors(confirm=self._confirm_sync)
        self.suite = suite.Suite(tools=self.connectors)
        self.role = self._saved_role()
        self.knowledge_role = ""
        self.recorded_all: list = []
        self.last_recording: tuple | None = None
        self.assistant = Assistant()
        self.closed = threading.Event()
        self.speaking = False
        self.listener = wake.Listener(
            on_wake=lambda: threading.Thread(target=self._woken, daemon=True).start(),
            paused=lambda: self.recording or self.speaking,
            on_status=lambda m: self.say("info", m),
        )
        self.memory = ""  # what the model is told about the past, for the task in hand
        self.correction: concurrent.futures.Future | None = None  # set while the user is changing course
        self.done_so_far: list[str] = []
        self.pinned = False  # the user chose the mini window
        self.brain_lock = threading.Lock()
        self.spoke = False  # has Kiwi said something of her own during this task?
        self.speaker = speak.Speaker(
            on_state=self._speaking, on_level=self._speech_level, on_error=lambda m: self.js("say", "info", m)
        )
        self.pending: concurrent.futures.Future | None = None
        self.lock = threading.Lock()
        self.talk_key: TalkKey | None = None
        self.confirm_override = None  # tests
        self.window = webview.create_window(
            "Kiwi", url=str(UI_FILE), js_api=Api(self),
            width=470, height=720, min_size=(400, 560), background_color="#040706", **self._saved_position(),
        )
        self.window.events.shown += self._on_shown
        self.window.events.closing += self._save_position
        self.window.events.closed += self.shutdown
        self.pip = None  # made once the main window is up: creating both at once deadlocks

    def _create_pip(self) -> None:
        if self.pip is not None:
            return
        pip = webview.create_window(
            "Kiwi mini", url=str(PIP_FILE), js_api=PipApi(self), width=290, height=116, min_size=(200, 100),
            frameless=True, easy_drag=True, on_top=True, hidden=True, resizable=False, background_color="#040706",
        )
        pip.events.shown += self._on_pip_shown
        self.pip = pip

    def _saved_position(self) -> dict:
        try:
            d = json.loads(POSITION_FILE.read_text(encoding="utf-8"))
            x, y = int(d["x"]), int(d["y"])
        except (OSError, ValueError, KeyError, TypeError):
            return {}
        return {"x": x, "y": y} if -100 < x < 6000 and -20 < y < 4000 else {}

    def _save_position(self) -> None:
        try:
            config.DATA_DIR.mkdir(exist_ok=True)
            POSITION_FILE.write_text(json.dumps({"x": self.window.x, "y": self.window.y}), encoding="utf-8")
        except Exception:
            pass  # only a nicety

    # ---- window

    def _hwnd(self):
        return int(self.window.native.Handle.ToInt64())

    def _on_shown(self) -> None:
        hwnd = self._hwnd()
        on = ctypes.c_int(1)
        ctypes.WinDLL("dwmapi").DwmSetWindowAttribute(
            wintypes.HWND(hwnd), wintypes.DWORD(20), ctypes.byref(on), ctypes.sizeof(on)
        )
        # Kiwi's own window is left out of the screenshots that go to the model.
        self.u32.SetWindowDisplayAffinity(hwnd, 0x11)

    def js(self, call: str, *args) -> None:
        self._js(self.window, call, args)
        if call in {"state", "speaking", "level"}:
            self._js(self.pip, call, args)

    def pip_js(self, call: str, *args) -> None:
        self._js(self.pip, call, args)

    def _js(self, window, call: str, args) -> None:
        if window is None:
            return
        try:
            window.evaluate_js(f"kiwi.{call}({', '.join(json.dumps(a) for a in args)})")
        except Exception:
            pass  # the window is closing, or not loaded yet

    # ---- full window <-> mini window

    def _on_pip_shown(self) -> None:
        hwnd = int(self.pip.native.Handle.ToInt64())
        u = ctypes.windll.user32
        # Clicking it must not take focus from the app Kiwi is typing into,
        # and it stays out of the screenshots.
        u.SetWindowLongW(wintypes.HWND(hwnd), -20, u.GetWindowLongW(wintypes.HWND(hwnd), -20) | 0x08000000)
        self.u32.SetWindowDisplayAffinity(hwnd, 0x11)

    def show_pip(self) -> None:
        self._create_pip()
        self.window.hide()
        self.pip.show()
        self.pip_js("voice", self.speaker.enabled)

    def show_full(self) -> None:
        if self.pip is not None:
            self.pip.hide()
        self.window.show()
        self.window.restore()

    def enter_pip(self) -> None:
        self.pinned = True
        self.show_pip()

    def expand(self) -> None:
        if self.busy:
            return
        self.pinned = False
        self.show_full()

    def bring_to_front(self) -> None:
        """Someone launched Kiwi while she was already open."""
        if self.busy:
            return
        self.pinned = False
        self.show_full()
        self.window.on_top = True
        time.sleep(0.3)
        self.window.on_top = False

    def quit(self) -> None:
        """A newer Kiwi is taking over."""
        self._save_position()
        self.cancelled.set()
        for w in (self.pip, self.window):
            if w is None:
                continue
            try:
                w.destroy()
            except Exception:
                pass

    def _dodge(self, points) -> None:
        """Move the mini window if Kiwi is about to click where it is."""
        try:
            hwnd = int(self.pip.native.Handle.ToInt64())
        except Exception:
            return
        u = ctypes.windll.user32
        if not u.IsWindowVisible(wintypes.HWND(hwnd)):
            return
        r = wintypes.RECT()
        u.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r))
        to = clear_of(points, (r.right - r.left, r.bottom - r.top), (u.GetSystemMetrics(0), u.GetSystemMetrics(1)),
                      (r.left, r.top))
        if to is not None:
            u.SetWindowPos(wintypes.HWND(hwnd), None, to[0], to[1], 0, 0, 0x0001 | 0x0004 | 0x0010)
            time.sleep(0.12)

    def set_voice(self, on: bool) -> None:
        self.speaker.enabled = on
        if not on:
            self.speaker.hush()
        self.pip_js("voice", on)
        self._js(self.window, "voice", (on,))

    def _speaking(self, on: bool) -> None:
        self.speaking = on  # she must not wake herself up
        self.js("speaking", on)

    def set_wake(self, on: bool) -> None:
        if on:
            self.listener.start()
        else:
            self.listener.stop()
        self._js(self.window, "wake", (on,))

    def _woken(self) -> None:
        """"Hey Kiwi" was heard: record until the user stops talking."""
        if self.recording or self.pending is not None:
            return
        self.mic_down(background=True)
        if not self.recording:
            return
        end = wake.EndOfSpeech()
        t0 = time.monotonic()
        while self.recording and not end.done(time.monotonic() - t0, self.recorder.level):
            time.sleep(0.05)
        self.mic_up()
        if not self.busy and not self.pinned:
            self.show_full()

    def _speak_up(self) -> None:
        """Reminders and meetings: the things she says without being asked."""
        while not self.closed.wait(15):
            if self.busy or self.recording:
                continue
            for line in self.assistant.unprompted():
                if not self.pinned:
                    self.show_full()
                self.say("kiwi", line)
            try:
                self.suite.run_due_tasks(lambda line: self.say("kiwi", line))
            except Exception as exc:
                self.say("error", f"Scheduled work failed: {exc}")

    def _speech_level(self, level: float) -> None:
        if not self.recording:
            self.js("level", round(level, 2))

    def say(self, kind: str, text: str, meta: dict | None = None) -> None:
        self._js(self.window, "say", (kind, text, meta or {}))
        if kind in {"kiwi", "you"} and text != GREETING:
            self.history.add(kind, text)
        if kind == "kiwi":
            self.spoke = True
            self.speaker.say(text, cache=text in STOCK_LINES)
            self.pip_js("status", text)
        elif kind == "step" and self.busy:
            self.pip_js("status", describe(text))
        elif kind == "error":
            self.pip_js("status", text)

    def on_ready(self) -> None:
        self.say("kiwi", GREETING)
        self.say("info", "Preview shows what I would do. Act uses your mouse and keyboard.")
        if not config.load().api_key:
            self.say("error", f"I need an OpenAI key first. Paste it into {config.ENV_FILE} and try again.")
        self._create_pip()
        if self.talk_key is None:
            threading.Thread(target=self._warm_up, daemon=True).start()
            threading.Thread(target=self._speak_up, daemon=True).start()
            if config.value("KIWI_WAKE_WORD", "off").strip().lower() in {"on", "true", "1", "yes"}:
                self.set_wake(True)
            self.recorder.warm_up()
            self.talk_key = TalkKey(lambda: self.mic_down(background=True), self.mic_up).start()
            if self.talk_key.error:
                self.js("hint", self.talk_key.error)

    # ---- roles and the workspace

    def _saved_role(self) -> str:
        try:
            name = ROLE_FILE.read_text(encoding="utf-8").strip()
        except OSError:
            name = ""
        return name if name in self.suite.roles else "general"

    def roles_info(self) -> dict:
        self.suite.reload()
        return {"current": self.role, "roles": [
            {"name": r.name, "title": r.title, "description": r.description, "skills": list(r.skills),
             "grounded": r.grounded} for r in self.suite.roles.values()]}

    def set_role(self, name: str, announce: bool = True) -> None:
        """The role Kiwi is working in, chosen from each request (never picked by hand)."""
        if name in self.suite.roles and name != self.role:
            self.role = name
            config.DATA_DIR.mkdir(exist_ok=True)
            ROLE_FILE.write_text(name, encoding="utf-8")
            r = self.suite.roles[name]
            self.js("role", r.title)
            if announce:
                self.say("info", f"Working as {r.title}.")

    def set_knowledge_role(self, name: str) -> None:
        """Only for setting up documents: which role's library the Knowledge tab shows."""
        if name in self.suite.roles:
            self.knowledge_role = name

    def workspace(self, tab: str):
        from . import knowledge

        if tab == "review":
            return suite.review_list()
        if tab == "tasks":
            return suite.task_list()
        if tab == "routines":
            return routines.all_routines()
        if tab == "knowledge":
            role = self.knowledge_role or self.role
            return {"role": role, "roles": [{"name": r.name, "title": r.title} for r in self.suite.roles.values()],
                    "permissions": consent.status(),
                    "folders": knowledge.folders(role), "documents": knowledge.documents(role),
                    "lessons": suite.all_lessons(role), "connectors": self.connectors.status()}
        if tab == "connectors":
            return self.connectors.status()
        if tab == "llmops":
            return self._llmops()
        if tab == "cycles":
            return cycles.snapshot()
        return None

    def _llmops(self) -> dict:
        """Everything the LLMOps page shows: who is using Kiwi, which models run each job, and the numbers."""
        import getpass
        import os
        import socket

        try:
            account = getpass.getuser()
        except Exception:
            account = os.environ.get("USERNAME", "operator")
        role = self.suite.roles.get(self.role)
        settings = config.load()
        return {
            "operator": {
                "account": account,
                "machine": socket.gethostname(),
                "role": role.title if role else self.role,
                "role_description": role.description if role else "",
            },
            "models": {
                "planner": settings.planner,
                "safety": settings.decider,
                "speech": settings.stt_model,
                "stuck": settings.stuck_model,
                "voice": settings.tts_model,
            },
            "usage": usage.summary(7),
            "daily": usage.daily(14),
            "recent": usage.recent(12),
        }

    def review_action(self, work_id: int, action: str, note: str):
        if action in {"approved", "rejected"}:
            suite.set_status(work_id, action)
            if note.strip():
                suite.rate(work_id, action == "approved", note)
            return True
        if action == "revise" and note.strip():
            threading.Thread(target=self._revise, args=(work_id, note), daemon=True).start()
            return True
        return False

    def _revise(self, work_id: int, note: str) -> None:
        self.say("you", f"Revise: {note}")
        self.js("state", "working")
        try:
            reply = self.suite.revise(work_id, note, self.history.context())
        finally:
            self.js("state", "idle")
        self._show_reply(reply)

    def open_known(self, path: str) -> bool:
        """Open a file Kiwi made or indexed, never an arbitrary path from the page."""
        from . import knowledge

        known = {w["path"] for w in suite.review_list(limit=500)} | {
            d["path"] for r in self.suite.roles for d in knowledge.documents(r)}
        p = Path(path)
        if path in known and p.exists():
            suite.open_path(path)
            return True
        if p.is_dir() and any(k.startswith(str(p)) for k in known):
            suite.open_path(path)
            return True
        return False

    def add_task(self, request: str, due_iso: str, repeat: str):
        import datetime as dt

        due = dt.datetime.fromisoformat(due_iso).astimezone().timestamp()
        suite.add_task(self.role, request.strip(), due, repeat)
        return True

    def pick(self, what: str):
        kind = getattr(getattr(webview, "FileDialog", None), "FOLDER" if what == "folder" else "OPEN", None)
        if kind is None:
            kind = webview.FOLDER_DIALOG if what == "folder" else webview.OPEN_DIALOG
        got = self.window.create_file_dialog(kind)
        return got[0] if got else ""

    def add_knowledge_folder(self):
        from . import knowledge

        folder = self.pick("folder")
        if not folder:
            return None
        knowledge.add_folder(self.knowledge_role or self.role, folder)
        return self.reindex()

    def reindex(self):
        from . import knowledge

        role = self.knowledge_role or self.role
        counts = knowledge.index(role)
        self.say("info", f"Knowledge for {self.suite.role(role).title}: {counts['indexed']} files read, "
                         f"{counts['unchanged']} unchanged" + (f", {counts['failed']} could not be read" if counts["failed"] else "") + ".")
        return counts

    def _confirm_sync(self, summary: str) -> bool:
        return asyncio.run(self.confirm(summary, 120))

    def _ask_permission(self, kind: str, request: str) -> None:
        """Explain what needs allowing, with a button that allows it and carries on with the same request."""
        from .consent import KINDS

        self.pending_request = request
        what = KINDS.get(kind, kind)
        self.say("kiwi", f"I need your permission before I send {what} to an AI, Sir. Nothing has been sent yet. "
                         "You can take this back at any time in Workspace > Knowledge.",
                 {"action": "grant", "kind": kind})

    def grant(self, kind: str) -> bool:
        consent.grant(kind)
        self.say("info", f"Allowed, Sir. You can take it back in Workspace > Knowledge.")
        request = getattr(self, "pending_request", "")
        if request:
            self.pending_request = ""
            self.submit(request)
        return True

    def permissions(self) -> dict:
        return consent.status()

    def set_permission(self, kind: str, allowed: bool) -> None:
        (consent.grant if allowed else consent.revoke)(kind)

    def _show_reply(self, reply) -> None:
        meta = {"id": reply.id, "sources": reply.sources, "warnings": reply.warnings, "document": reply.document}
        kind = "error" if reply.kind == "error" else "kiwi"
        self.say(kind, reply.text, meta)

    def save_routine(self, name: str):
        if not self.last_recording:
            return "Nothing to save, Sir."
        role, request, steps = self.last_recording
        try:
            saved = routines.save(name, role, request, steps)
        except ValueError as exc:
            return str(exc)
        self.last_recording = None
        inputs = ", ".join(i["name"] for i in saved["inputs"]) or "none"
        self.say("kiwi", f"Routine saved, Sir: {saved['name']}. {len(saved['steps'])} steps; inputs: {inputs}. "
                         f"Say \"run routine {saved['name']}\" and it runs without AI.")
        return True

    def _warm_up(self) -> None:
        """The slow first-use steps, done while the user is still reading the greeting.
        Neither calls a model."""
        settings = config.load()
        try:
            if settings.api_key:
                self._ensure_brain(settings)
            launcher.start_apps()
        except Exception:
            pass  # the first task will try again, and report the problem

    def _ensure_brain(self, settings: config.Settings) -> None:
        with self.brain_lock:
            brain = self.brain
            if brain is None or brain.settings != settings or brain.proc is None or brain.proc.poll() is not None:
                if brain is not None:
                    brain.stop()
                self.brain = Brain(settings)
                self.brain.start()

    # ---- questions for the user (confirmations, stuck mode)

    def resolve(self, value) -> None:
        with self.lock:
            fut, self.pending = self.pending, None
        if fut is not None and not fut.done():
            fut.set_result(value)

    async def _question(self, show, seconds: float):
        """Bring Kiwi forward, show a dialog, wait, then give focus back."""
        previous = self.u32.GetForegroundWindow()
        fut: concurrent.futures.Future = concurrent.futures.Future()
        with self.lock:
            self.pending = fut
        self.show_full()
        show()
        deadline = time.monotonic() + seconds
        value = None
        while time.monotonic() < deadline and not self.cancelled.is_set():
            if fut.done():
                value = fut.result()
                break
            await asyncio.sleep(0.1)
        with self.lock:
            self.pending = None
        self.js("closeDialogs")
        if self.busy and self.mode == ACT and not self.cancelled.is_set():
            self.show_pip()
            if previous:
                self.u32.SetForegroundWindow(previous)  # keys must go back to the app being worked in
            await asyncio.sleep(0.6)  # let Windows move focus, and the dialog leave the screen
        return value

    async def confirm(self, summary: str, seconds: float) -> bool:
        if self.confirm_override is not None:
            return await self.confirm_override(summary, seconds)
        self.speaker.say("Sir, I need your permission for this one.", cache=True)
        return await self._question(lambda: self.js("confirm", summary), seconds) is True

    async def ask(self, question: str) -> str | None:
        image = base64.b64encode(await asyncio.to_thread(grab_detailed)).decode()
        self.speaker.say(question)
        value = await self._question(lambda: self.js("ask", question, image), 600)
        self.speaker.hush()
        return value if isinstance(value, str) else None

    # ---- tasks

    def submit(self, text: str, spoken: bool = False) -> None:
        text = text.strip()
        with self.lock:
            if not text or self.busy:
                return
            settings = config.load()
            if settings.api_key:
                self.busy = True
        if not settings.api_key:
            self.say("error", f"No OpenAI key yet. Paste it into {config.ENV_FILE}, save, and try again.")
            return
        self.cancelled.clear()
        self.speaker.hush()
        self.memory = self.history.context()  # before this request is added to it
        self.spoke = False
        self.say("you", text)
        if reply := (appnotes.command(text) or memory_command(text, self.history) or self.assistant.answer(text)
                     or self._schedule(text)):
            self.busy = False
            self.say("kiwi", reply)
            return
        if spoken:  # an answer right away, while the model is still thinking
            self.speaker.say(random.choice(ACK_LINES), cache=True)
        self.js("state", "working")
        threading.Thread(target=self._work, args=(settings, text, self.mode), daemon=True).start()

    def _schedule(self, text: str) -> str | None:
        import datetime as dt

        parsed = suite.parse_schedule(text, dt.datetime.now().astimezone())
        if not parsed:
            return None
        due, repeat, what = parsed
        try:
            role = self.suite.decide(what, self.role)[0]
        except Exception:
            role = self.role
        suite.add_task(role, what, due.timestamp(), repeat)
        return (f"Added to the five-year plan, Sir: {what}, {repeat}, next on "
                f"{due.strftime('%a %d %b at %I:%M %p').replace(' 0', ' ')}. It's under Workspace > Tasks.")

    def _make_runner(self, mode: str) -> TaskRunner:
        self.runner = TaskRunner(
            url=self.brain.url, token=self.brain.token, mode=mode, say=self.say, confirm=self.confirm,
            backend=WindowsBackend() if mode == ACT else None,
            monitor_factory=start_monitor, log_dir=config.DATA_DIR / "runs",
            cursor=cursor_position, before_pointer=self._dodge, on_click=self.ring.pulse, refusal=privacy.refusal,
            memory=self.memory + suite.lessons_block(self.role), read_controls=controls.read,
            describe_point=controls.at, describe_focus=controls.focused, front_app=controls.front_app,
        )
        self.runner.history = self.done_so_far
        self.runner.recorded = self.recorded_all
        return self.runner

    def _stop(self) -> None:
        self.cancelled.set()
        self._answer_correction(None)
        self.speaker.hush()
        runner = self.runner
        if runner is not None:
            runner.stop("Esc pressed twice")

    def _shortcut_work(self, short: shortcuts.Shortcut, text: str, mode: str) -> bool:
        """A simple request done with no AI. False: it was not so simple after all."""
        if short.kind == "open":
            try:
                launcher.resolve(short.value)
            except Exception:
                return False  # not an app, folder or link: the planner may know what was meant
        if mode != ACT:
            self.say("kiwi", f"I'm in Preview, Sir, so I didn't actually do that. In Act I would: {text}.")
            self.busy = False
            self.js("state", "idle")
            return True
        monitor, handled = None, True
        try:
            runner = TaskRunner(url="", token="", mode=ACT, say=self.say, confirm=self.confirm,
                                backend=WindowsBackend(), cursor=cursor_position, before_pointer=self._dodge,
                                on_click=self.ring.pulse, refusal=privacy.refusal,
                                describe_point=controls.at, describe_focus=controls.focused)
            self.runner = runner
            monitor = start_monitor(runner.kill, runner.on_user_input, self._stop)
            if monitor.error:
                self.say("error", f"I won't act without my stop key: {monitor.error}")
                return True
            self.show_pip()  # the window behind Kiwi comes to the front
            self.ring.start()
            time.sleep(0.3)
            runner.running = "shortcut"
            error = asyncio.run(self._run_shortcut(runner, short))
            if error == "not found":
                handled = False
            elif error:
                self.say("error", error)
            else:
                self.say("kiwi", random.choice(DONE_LINES))
        except Exception as exc:
            self.say("error", f"{type(exc).__name__}: {exc}")
        finally:
            if monitor is not None:
                monitor.stop()
            self.runner = None
            self.ring.stop()
            if not self.pinned:
                self.show_full()
            if handled:
                self.busy = False
                self.js("state", "idle")
        return handled

    async def _run_shortcut(self, runner: TaskRunner, short: shortcuts.Shortcut) -> str | None:
        left, top, width, height = virtual_screen()
        mapping = Mapping(width, height, left, top, width, height)
        if short.kind == "open":
            wire = f'open "{short.value}"'
            res = await runner._open({"line": wire, "cmd_id": "shortcut"}, parse_line(wire),
                                     lambda ok, error=None, **seen: {"ok": ok, "error": error})
            return None if res["ok"] else f"I couldn't open {short.value}, Sir: {res['error']}"
        if controls.front_is_kiwi():
            return "not found"  # the planner looks first and clicks into the right app
        if short.kind == "click":
            found = await asyncio.to_thread(controls.read)
            target = shortcuts.find_control(short.value, found, controls.MAX_CONTROLS)
            if target is None:
                return "not found"
            line = f"click {target.x - left} {target.y - top}"
        elif short.kind == "scroll":
            rect = front_window_rect()
            if rect is None:
                return "not found"
            line = f"scroll {(rect[0] + rect[2]) // 2 - left} {(rect[1] + rect[3]) // 2 - top} 0 {short.dy}"
        else:
            line = short.value
        self.say("step", line)
        return await runner._post(parse_line(line), mapping)

    def _work(self, settings: config.Settings, text: str, mode: str) -> None:
        short = shortcuts.parse(text)
        if short is not None and self._shortcut_work(short, text, mode):
            return
        try:
            role, kind, skill = self.suite.decide(text, self.role)
        except Exception:
            role, kind, skill = self.role, "screen", ""
        self.set_role(role)
        if kind == "routine":
            return self._routine_work(text, mode)
        # A named document skill (a GST quote, a deck) wins unless the request names a workbook file.
        if (kind != "document" or excelwork.NAMED.search(text)) and self._excel_work(text, mode):
            return
        if kind in {"answer", "document"}:
            try:
                if kind == "document":
                    self.say("info", f"Working on it with the {skill.replace('-', ' ')} skill…")
                reply = self.suite.handle(role, text, kind, skill, self.memory)
                self._show_reply(reply)
            except consent.ConsentRequired as exc:
                self._ask_permission(exc.kind, text)
            except Exception as exc:
                self.say("error", f"{type(exc).__name__}: {exc}")
            finally:
                self.busy = False
                self.js("state", "idle")
            return
        self._screen_work(settings, text, mode)

    def _excel_work(self, text: str, mode: str) -> bool:
        """Work on a workbook file. False: it was not that after all, carry on."""
        front = controls.front_app()
        # Typed into Kiwi, so Kiwi is in front: "sort column B" still means the workbook open in Excel.
        if controls.front_is_kiwi() and excelwork.IN_EXCEL.search(text) and excelwork.open_workbook():
            front = "excel"
        if not excelwork.wants(text, front):
            return False
        handled = True
        token = usage.current_task.set(f"excel: {' '.join(text.split())[:48]}")
        try:
            handled = excelwork.run(
                text, act=mode == ACT, model=suite.text_model(), say=self.say, front=front,
                confirm=self._confirm_sync, ask=lambda q: asyncio.run(self.ask(q)),
            )
        except consent.ConsentRequired as exc:
            self._ask_permission(exc.kind, text)
        except (excel.ExcelError, llm.LLMError, usage.LimitReached) as exc:
            self.say("error", f"{str(exc).rstrip('.')}. Nothing was changed.")
        except Exception as exc:
            self.say("error", f"{type(exc).__name__}: {exc}")
        finally:
            usage.current_task.reset(token)
            if handled:
                self.busy = False
                self.js("state", "idle")
        return handled

    def _screen_work(self, settings: config.Settings, text: str, mode: str) -> None:
        monitor = None
        self.recorded_all = []
        outcome = None
        try:
            self._ensure_brain(settings)
            if mode == ACT:
                self.show_pip()
                self.ring.start()
                # Esc twice for the whole job, including while stuck mode is thinking.
                monitor = start_monitor(KillSwitch(), None, self._stop)

            def advisor(task, history, reason):
                self.pip_js("status", "Taking a closer look…")
                return stuck.advise(settings.api_key, settings.stuck_model, task, history, reason, grab_detailed())

            request = text
            while True:
                self.done_so_far = []
                outcome = asyncio.run(stuck.run_with_help(
                    request, lambda: self._make_runner(mode), advisor, self.ask, self.say,
                    lambda: self.cancelled.is_set() or self.correction is not None,
                ))
                change = self._take_correction()
                if not change:
                    break
                self.say("you", change)
                self.speaker.say(random.choice(ACK_LINES), cache=True)
                self.js("state", "working")
                request = stuck.retry_text(text, self.done_so_far, "The user interrupted to say", change)
        except consent.ConsentRequired as exc:
            self._ask_permission(exc.kind, text)
        except Exception as exc:
            self.say("error", f"{type(exc).__name__}: {exc}")
        finally:
            if monitor is not None:
                monitor.stop()
            self.runner = None
            self.busy = False
            self.ring.stop()
            if not self.pinned:
                self.show_full()
            self.js("closeDialogs")
            self.js("state", "idle")
            if outcome == "done" and not self.spoke:
                self.say("kiwi", random.choice(DONE_LINES))
            if outcome:
                work = suite.save_work(self.role, "screen", "", text, text[:80], outcome, "", outcome, [])
                self.js("rateLast", work)
            if outcome == "done" and mode == ACT and routines.replayable(self.recorded_all):
                self.last_recording = (self.role, text, [s for s in self.recorded_all if s])
                self.say("info", "I can save what I just did as a routine, so next time it runs without AI.",
                         {"action": "save_routine"})

    def _routine_work(self, text: str, mode: str) -> None:
        m = suite.ROUTINE.match(text)
        name, data = m["name"], m["data"]
        routine = routines.find(name)
        monitor = runner = None
        try:
            if routine is None:
                known = ", ".join(r["name"] for r in routines.all_routines()) or "none yet"
                self.say("kiwi", f"I don't have a routine called {name}, Sir. Saved routines: {known}.")
                return
            rows = [{}]
            if data:
                try:
                    rows = routines.rows_from(data)
                except Exception as exc:
                    self.say("error", f"I couldn't read {data}: {type(exc).__name__}")
                    return
            if mode != ACT:
                steps = "; ".join(routines.line_for(s, (0, 0) if s["verb"] in routines.POINTER else None, None)
                                  .split(" 0 0")[0] + (f" '{s.get('name')}'" if s.get("name") else "")
                                  if s["verb"] != "open" else f"open {s['target']}" for s in routine["steps"])
                self.say("kiwi", f"I'm in Preview, Sir. Routine {routine['name']} would run {len(rows)} time(s): {steps}. "
                                 "Switch to Act to run it.")
                return
            settings = config.load()
            calls_before = usage.today()
            self.show_pip()
            self.ring.start()
            runner = TaskRunner(url="", token="", mode=ACT, say=self.say, confirm=self.confirm, backend=WindowsBackend(),
                                cursor=cursor_position, before_pointer=self._dodge, on_click=self.ring.pulse,
                                refusal=privacy.refusal)
            self.runner = runner
            monitor = start_monitor(runner.kill, runner.on_user_input, self._stop)
            if monitor.error:
                self.say("error", f"I won't act without my stop key: {monitor.error}")
                return
            runner.running = "routine"

            async def heal(step):
                self._ensure_brain(settings)
                self.recorded_all = []
                where = f"the {step.get('exe', '')} window" + (f" titled '{step['window']}'" if step.get("window") else "")
                ask = (f"Do exactly one step and then write done: in {where}, click the {step.get('kind') or 'control'} "
                       f"named '{step.get('name')}'. If it was renamed or moved, click the control that does the same job. "
                       "Do nothing else.")
                helper = self._make_runner(ACT)
                await helper.run(ask)
                clicks = [s for s in self.recorded_all if s and s["verb"] in routines.POINTER]
                if helper.outcome != "done" or not clicks:
                    return None
                fixed = {k: clicks[-1].get(k) for k in ("name", "type", "kind", "automation_id", "exe", "window", "rel")}
                return {**fixed, "_done": True}

            player = routines.Player(post=runner._post, launch=launcher.launch, locate=controls.locate,
                                     bring_forward=controls.bring_forward, screen=virtual_screen, heal=heal,
                                     say=lambda t: self.say("info", t),
                                     stopped=lambda: self.cancelled.is_set() or runner.kill.stopped)
            t0 = time.monotonic()
            done = 0
            for n, row in enumerate(rows, 1):
                values = routines.values_for(routine["inputs"], row) if row else {}
                if len(rows) > 1:
                    self.pip_js("status", f"Row {n} of {len(rows)}…")
                ok, why = asyncio.run(player.run(routine, values))
                if not ok:
                    self.say("error", f"Routine {routine['name']} stopped at row {n}: {why}.")
                    break
                done += 1
                routines.mark_run(routine["name"])
            if player.healed:
                change = "; ".join(f"step {i + 1} now uses '{s.get('name')}'" for i, s in player.healed)
                if asyncio.run(self.confirm(f"The app changed, so I fixed routine {routine['name']}: {change}. Keep the fix?", 120)):
                    routines.update_steps(routine["name"], routine["steps"])
                    self.say("info", "Routine updated, Sir.")
            ai_calls = usage.today() - calls_before
            took = time.monotonic() - t0
            self.say("kiwi", f"Routine {routine['name']} done, Sir: {done} of {len(rows)} run(s) in {took:.0f} seconds, "
                             + ("with no AI calls." if ai_calls == 0 else f"with {ai_calls} AI call(s) to fix a changed step."))
        except consent.ConsentRequired as exc:
            self._ask_permission(exc.kind, f"run routine {routine['name']}" + (f" for each row in {data}" if data else ""))
        except Exception as exc:
            self.say("error", f"{type(exc).__name__}: {exc}")
        finally:
            if monitor is not None:
                monitor.stop()
            self.runner = None
            self.busy = False
            self.ring.stop()
            if not self.pinned:
                self.show_full()
            self.js("state", "idle")

    def _take_correction(self) -> str | None:
        """If the user started talking over the task, wait for what they said."""
        with self.lock:
            pending = self.correction
        if pending is None:
            return None
        try:
            said = pending.result(timeout=60)
        except concurrent.futures.TimeoutError:
            said = None
        with self.lock:
            self.correction = None
        return None if self.cancelled.is_set() else said

    def _interrupt_for_correction(self) -> None:
        runner = self.runner
        if runner is not None:
            runner.stop("Listening, Sir")

    # ---- voice

    def mic_down(self, background: bool = False) -> None:
        with self.lock:
            if self.recording:
                return
            changing = self.busy
            if changing:
                if self.mode != ACT or self.correction is not None or self.pending is not None:
                    return
                self.correction = concurrent.futures.Future()
            self.recording = True
        if changing:
            self._interrupt_for_correction()
        self.speaker.hush()  # she stops talking the moment you start
        try:
            self.recorder.start()
        except Exception as exc:
            self.recording = False
            self._answer_correction(None)
            self.say("error", f"I can't reach the microphone: {exc}")
            return
        self.js("state", "listening")
        if background and self.pip is not None:
            self.pip.show()
        threading.Thread(target=self._meter, daemon=True).start()

    def _answer_correction(self, text: str | None) -> bool:
        """Hand `text` to a task waiting for a correction. False if none is waiting."""
        with self.lock:
            pending = self.correction
        if pending is None or pending.done():
            return False
        pending.set_result(text)
        return True

    def _meter(self) -> None:
        while self.recording:
            self.js("level", round(self.recorder.level, 2))
            time.sleep(0.06)
        self.js("level", 0)

    def mic_up(self) -> None:
        with self.lock:
            if not self.recording:
                return
            self.recording = False
        wav = self.recorder.stop()
        settings = config.load()
        if wav is None or not settings.api_key:
            self._answer_correction(None)
            self.js("state", "idle")
            self.say("info" if wav is None else "error",
                     "Hold it down while you talk." if wav is None else f"No OpenAI key yet. Paste it into {config.ENV_FILE}.")
            return
        self.js("state", "thinking")

        def work():
            try:
                text = voice.transcribe(wav, settings.api_key, settings.stt_model)
            except Exception as exc:
                self._answer_correction(None)
                self.js("state", "idle")
                self.say("error", str(exc))
                return
            self.js("state", "idle")
            if self._answer_correction(text or None):
                return
            if text:
                self.heard(text)
            else:
                self.say("info", "I didn't catch anything.")

        threading.Thread(target=work, daemon=True).start()

    def heard(self, text: str) -> None:
        """A transcribed request. Risky ones in Act are confirmed first."""
        local = text.strip().lower().startswith(("remind me", "remember", "forget", "find", "where", "what"))
        if self.mode != ACT or local or not needs_read_back(text):
            self.submit(text, spoken=True)
            return

        async def check() -> None:
            was_pip = self.pinned
            self.speaker.say(f"I heard: {text}. Shall I, Sir?")
            ok = await self._question(lambda: self.js("confirm", f'I heard: "{text}"'), 30) is True
            self.speaker.hush()
            if was_pip:
                self.show_pip()
            if ok:
                self.submit(text, spoken=True)
            else:
                self.say("kiwi", "Very well, Sir. I won't.")

        self.cancelled.clear()
        asyncio.run(check())

    def shutdown(self) -> None:
        self.cancelled.set()
        self.closed.set()
        self.listener.stop()
        self.connectors.close()
        self.speaker.hush()
        if self.runner is not None:
            self.runner.stop("Kiwi was closed")
        if self.talk_key is not None:
            self.talk_key.stop()
        self.ring.stop()
        try:
            self.pip.destroy()
        except Exception:
            pass
        if self.brain is not None:
            self.brain.stop()


def main() -> None:
    instance = single.Instance()
    if "--replace" in sys.argv:
        if not instance.take_over():
            return
    elif not instance.acquire():
        instance.signal("show")
        return
    # Its own taskbar entry and icon, instead of being grouped under Python.
    ctypes.WinDLL("shell32").SetCurrentProcessExplicitAppUserModelID("Kiwi.Assistant")
    app = App()
    instance.watch(app.bring_to_front, app.quit)
    try:
        webview.start()
    finally:
        instance.release()


if __name__ == "__main__":
    main()
