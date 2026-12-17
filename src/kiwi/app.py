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
from freefall.act.windows import WindowsBackend
from freefall.safety.killswitch import KillSwitch

from . import config, controls, launcher, privacy, single, speak, stuck, usage, voice, wake
from .assistant import Assistant
from .history import History, memory_command
from .brain import Brain
from .client import ACT, PREVIEW, TaskRunner, front_window_rect, pick_monitor
from .hotkey import TalkKey

UI_FILE = Path(__file__).parent / "ui" / "index.html"
PIP_FILE = UI_FILE.with_name("pip.html")
POSITION_FILE = config.DATA_DIR / "window.json"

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

    def ask_reply(self, text):
        self._app.resolve(str(text or "").strip() or None)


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
        try:
            from System.Drawing import Icon  # .NET, loaded by pywebview

            self.window.native.Icon = Icon(str(UI_FILE.with_name("kiwi.ico")))
        except Exception:
            pass  # the default icon is fine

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

    def _speech_level(self, level: float) -> None:
        if not self.recording:
            self.js("level", round(level, 2))

    def say(self, kind: str, text: str) -> None:
        self._js(self.window, "say", (kind, text))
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
        if reply := memory_command(text, self.history) or self.assistant.answer(text):
            self.busy = False
            self.say("kiwi", reply)
            return
        if spoken:  # an answer right away, while the model is still thinking
            self.speaker.say(random.choice(ACK_LINES), cache=True)
        self.js("state", "working")
        threading.Thread(target=self._work, args=(settings, text, self.mode), daemon=True).start()

    def _make_runner(self, mode: str) -> TaskRunner:
        self.runner = TaskRunner(
            url=self.brain.url, token=self.brain.token, mode=mode, say=self.say, confirm=self.confirm,
            backend=WindowsBackend() if mode == ACT else None,
            monitor_factory=start_monitor, log_dir=config.DATA_DIR / "runs",
            cursor=cursor_position, before_pointer=self._dodge, on_click=self.ring.pulse, refusal=privacy.refusal,
            memory=self.memory, read_controls=controls.read,
        )
        self.runner.history = self.done_so_far
        return self.runner

    def _stop(self) -> None:
        self.cancelled.set()
        self._answer_correction(None)
        self.speaker.hush()
        runner = self.runner
        if runner is not None:
            runner.stop("Esc pressed twice")

    def _work(self, settings: config.Settings, text: str, mode: str) -> None:
        monitor = None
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
