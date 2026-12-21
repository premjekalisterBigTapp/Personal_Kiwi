"""One Kiwi task: a session with the brain, from the user's request to done.

Streams screenshots up, runs the command lines that come back (or only
describes them in Preview), and asks the UI before anything risky.
Protocol: the v1 client-brain protocol used by Freefall.
"""

from __future__ import annotations

import asyncio
import hmac
import io
import json
import secrets
import struct
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

from websockets.asyncio.client import connect

from freefall.act.events import HeldState, plan_events
from freefall.act.executor import INPUT_VERBS, Executor
from freefall.act.mapping import Mapping
from freefall.clock import SessionClock
from freefall.commands import Command, parse_line
from freefall.safety.killswitch import KillSwitch
from freefall.server import OWNER_APP_ROLE, OWNER_BRAIN_ROLE, owner_proof

from . import config, consent, controls, cycles, launcher, privacy, routines, stuck

PREVIEW = "dry-run"
ACT = "drive"

MAX_EDGE = 1024  # scripts/scorecard.py: same hits as 1280 with fewer tokens; 768 started to miss
FRAME_EVERY_S = 0.5
KEEP_FRAMES = 32
# One character per SendInput call: Chrome's address bar and Windows 11
# Notepad drop characters that arrive in a burst.
TYPE_PAUSE_S = 0.015
# A click or shortcut may move focus; give the app time before typing.
SETTLE_S = 0.35
OPEN_SETTLE_S = 1.2
# How long the cursor takes to travel to where Kiwi is about to click.
GLIDE_S = 0.35
GLIDE_STEPS = 21
POINTER_VERBS = {"move", "click", "double", "drag", "scroll"}


def would(line: str) -> str | None:
    """What a command line would have done, in words. None if it does nothing."""
    cmd = parse_line(line)
    if not isinstance(cmd, Command):
        return None
    if cmd.verb == "open":
        return "open " + cmd.args["text"]
    return {"click": "click something", "double": "double-click something", "drag": "drag something",
            "type": "type some text", "press": "press some keys", "scroll": "scroll the page"}.get(cmd.verb)


@dataclass(frozen=True)
class Shot:
    jpeg: bytes
    width: int
    height: int
    left: int
    top: int
    screen_w: int
    screen_h: int


def pick_monitor(rect: tuple[int, int, int, int] | None, monitors: list[dict]) -> dict:
    """The monitor showing most of `rect` (left, top, right, bottom), else the main one."""
    main = next((m for m in monitors if m.get("is_primary")), monitors[0])
    if rect is None:
        return main

    def overlap(m: dict) -> int:
        w = min(rect[2], m["left"] + m["width"]) - max(rect[0], m["left"])
        h = min(rect[3], m["top"] + m["height"]) - max(rect[1], m["top"])
        return max(0, w) * max(0, h)

    best = max(monitors, key=overlap)
    return best if overlap(best) > 0 else main


def front_window_rect() -> tuple[int, int, int, int] | None:
    import ctypes
    from ctypes import wintypes

    u = ctypes.WinDLL("user32")
    u.GetForegroundWindow.restype = wintypes.HWND
    h = u.GetForegroundWindow()
    r = wintypes.RECT()
    if not h or not u.GetWindowRect(wintypes.HWND(h), ctypes.byref(r)):
        return None
    return r.left, r.top, r.right, r.bottom


def crop_to(rect: tuple[int, int, int, int] | None, mon: dict) -> tuple[int, int, int, int] | None:
    """The part of this monitor the front window covers, as (left, top, right, bottom)
    in screen pixels. None when there is too little of it to be worth cropping."""
    if rect is None:
        return None
    box = (max(rect[0], mon["left"]), max(rect[1], mon["top"]),
           min(rect[2], mon["left"] + mon["width"]), min(rect[3], mon["top"] + mon["height"]))
    if box[2] - box[0] < 400 or box[3] - box[1] < 300:
        return None
    return box


def max_edge() -> int:
    try:
        return min(2560, max(640, int(config.value("KIWI_SCREEN_EDGE", str(MAX_EDGE)))))
    except ValueError:
        return MAX_EDGE


def grab_screen() -> Shot:
    """A screenshot of the monitor the user is working on: the one with the front window."""
    import mss
    from PIL import Image

    with mss.MSS() as sct:
        front = front_window_rect()
        mon = pick_monitor(front, sct.monitors[1:])
        before = privacy.snapshot()
        raw = sct.grab(mon)
    img = privacy.protect(Image.frombytes("RGB", raw.size, raw.rgb), (mon["left"], mon["top"]), before)
    left, top, width, height = mon["left"], mon["top"], mon["width"], mon["height"]
    if config.value("KIWI_SCREEN_CROP", "") == "window" and (box := crop_to(front, mon)):
        img = img.crop((box[0] - left, box[1] - top, box[2] - left, box[3] - top))
        left, top, width, height = box[0], box[1], box[2] - box[0], box[3] - box[1]
    edge = max_edge()
    img.thumbnail((edge, edge))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=70)
    return Shot(buf.getvalue(), img.width, img.height, left, top, width, height)


class TaskRunner:
    """Runs one task. Callbacks:

    say(kind, text)           show a line in the UI
    confirm(summary, secs)    awaitable -> True only if the user approved
    """

    def __init__(
        self,
        url: str,
        token: str,
        mode: str,
        say: Callable[[str, str], None],
        confirm: Callable[[str, float], Awaitable[bool]],
        backend=None,
        grab: Callable[[], Shot] = grab_screen,
        monitor_factory=None,
        log_dir: Path | None = None,
        launch: Callable[[str], str] = launcher.launch,
        cursor: Callable[[], tuple[int, int] | None] = lambda: None,
        before_pointer: Callable[[list[tuple[float, float]]], None] = lambda points: None,
        on_click: Callable[[float, float], None] = lambda x, y: None,
        refusal: Callable[[tuple[float, float] | None], str | None] = lambda point: None,
        memory: str = "",
        read_controls: Callable[[], list] = lambda: [],
        describe_point: Callable[[float, float], dict | None] = lambda x, y: None,
        describe_focus: Callable[[], dict | None] = lambda: None,
        front_app: Callable[[], str] = lambda: "",
    ):
        self.front_app = front_app
        # Routines: what each successful step did, and the control it used (None: could not tell).
        self.describe_point, self.describe_focus = describe_point, describe_focus
        self.recorded: list[dict | None] = []
        self.read_controls = read_controls
        self.refusal, self.memory = refusal, memory
        self.url, self.token, self.mode = url, token, mode
        self.cursor, self.before_pointer, self.on_click = cursor, before_pointer, on_click
        self.log_dir, self.launch = log_dir, launch
        self.log_file = None
        self.settle_until = 0.0
        self.say, self.confirm, self.grab = say, confirm, grab
        self.kill = KillSwitch()
        self.clock = SessionClock()
        self.started = time.monotonic()
        self.executor = Executor(backend, self.clock, self.kill, live=True) if mode == ACT else None
        self.held = HeldState()
        self.monitor_factory = monitor_factory
        self.monitor = None
        self.frames: OrderedDict[int, Shot] = OrderedDict()
        self.seq = 0
        self.session: str | None = None
        self.ws = None
        self.ids = 0
        self.queue: asyncio.Queue = asyncio.Queue()
        self.running: str | None = None  # cmd_id being executed now
        self.interrupted = threading.Event()
        self.first_frame = asyncio.Event()
        self.finished = asyncio.Event()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.user_events = 0
        self.last_error: str | None = None
        self.summary: str | None = None  # the model's own `done "..."`
        # How the task ended: done, stuck, stopped, fatal, interrupted or denied.
        self.outcome: str | None = None
        self.stuck_reason: str | None = None
        self.history: list[str] = []
        self.detector = stuck.Detector()
        self.denied = False
        self.last_said: str | None = None
        # Preview: what the model wanted to do. Once there is anything here, its
        # own "it's done" replies are untrue and Kiwi says this instead.
        self.pretended: list[str] = []
        self.trace: cycles.Trace | None = None  # the Cycles view's record of this task

    def end(self, outcome: str, reason: str | None = None) -> None:
        """The first ending wins."""
        if self.outcome is None:
            self.outcome, self.stuck_reason = outcome, reason
        self.finished.set()

    def now(self) -> float:
        return time.monotonic() - self.started

    def record(self, event: str, **fields) -> None:
        """One line in this task's local log. Never leaves the computer."""
        if self.log_file is None:
            return
        line = {"t": round(self.now(), 2), "event": event, **fields}
        self.log_file.write(json.dumps(line, ensure_ascii=False) + "\n")
        self.log_file.flush()

    async def send(self, kind: str, data: dict) -> None:
        self.ids += 1
        env = {"type": kind, "id": f"k{self.ids}", "session": self.session, "ts": self.now(), "data": data}
        await self.ws.send(json.dumps(env))

    # ---- stopping

    def stop(self, reason: str = "Stopped") -> None:
        """Safe to call from any thread."""
        self.kill.trigger(reason)
        if self.loop is not None and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self.finished.set)

    def on_user_input(self, kind: str, keycode, at: float) -> None:
        # Only while a command is being posted: the user took over.
        self.user_events += 1
        if self.running is not None:
            self.interrupted.set()

    # ---- commands

    async def run_line(self, wire: dict) -> dict:
        cmd_id = wire["cmd_id"]

        def result(ok: bool, error: str | None = None, **observed) -> dict:
            out = {"cmd_id": cmd_id, "ok": ok, "at": self.now()}
            if error:
                out["error"] = error
            if observed:
                out["observed"] = observed
            return out

        if self.kill.stopped:
            return result(False, "bad_command: stopped by the user")
        shot = self.frames.get(wire.get("frame_seq", wire.get("seq", -1)))
        parsed = parse_line(wire["line"], width=shot.width if shot else None, height=shot.height if shot else None)
        if not isinstance(parsed, Command):
            return result(False, f"bad_command: {getattr(parsed, 'reason', 'not a command')}")
        if parsed.verb == "open":
            return await self._open(wire, parsed, result)
        if parsed.verb not in INPUT_VERBS:
            if parsed.verb == "done":
                self.summary = parsed.args.get("text") or self.summary
            if parsed.verb == "copy" or parsed.verb.startswith("el_"):
                return result(False, f"bad_command: Kiwi does not support {parsed.verb}")
            return result(True, via="noop")
        if parsed.verb == "wait":
            await asyncio.sleep(parsed.args["ms"] / 1000)
            return result(True, via="noop")
        needs_frame = parsed.verb in {"move", "click", "double", "drag", "scroll"}
        if needs_frame and shot is None:
            return result(False, "no_frame_mapping")
        mapping = None
        if shot is not None:
            mapping = Mapping(shot.width, shot.height, shot.left, shot.top, shot.screen_w, shot.screen_h)

        if self.mode != ACT:
            events = plan_events(parsed, mapping, self.held)
            self.say("step", f"would do: {wire['line']}")
            return result(True, via="dry-run", planned=[e.describe() for e in events])
        if wire.get("mode", ACT) != ACT:
            return result(False, "bad_command: the brain sent this line for another mode")

        self.say("step", wire["line"])
        self.interrupted.clear()
        self.running = cmd_id
        try:
            error = await self._post(parsed, mapping)
        finally:
            self.running = None
        if error:
            return result(False, f"bad_command: {error}")
        return result(True, via="hid-events")

    async def _open(self, wire: dict, cmd: Command, result) -> dict:
        if self.mode != ACT:
            self.say("step", f"would do: {wire['line']}")
            return result(True, via="dry-run", planned=[wire["line"]])
        if wire.get("mode", ACT) != ACT:
            return result(False, "bad_command: the brain sent this line for another mode")
        if not await self._allowed(cmd, None):
            return result(False, "bad_command: the owner said no")
        self.say("step", wire["line"])
        try:
            opened = await asyncio.to_thread(self.launch, cmd.args["text"])
        except launcher.OpenError as exc:
            return result(False, str(exc))
        except Exception as exc:
            return result(False, f"bad_command: could not open it ({type(exc).__name__})")
        self.settle_until = time.monotonic() + OPEN_SETTLE_S
        self.recorded.append(routines.recorded_step(wire["line"], cmd, None, None))
        return result(True, via="noop", opened_app=opened)

    async def _allowed(self, cmd: Command, target: dict | None) -> bool:
        """KIWI_ASK=every: nothing is clicked, typed or opened without a yes."""
        if config.value("KIWI_ASK", "").strip().lower() != "every":
            return True
        if cmd.verb not in {"click", "double", "drag", "type", "press", "hold", "open"}:
            return True
        name = (target or {}).get("name")
        what = {"click": "click", "double": "double-click", "drag": "drag"}.get(cmd.verb, cmd.verb)
        if cmd.verb in {"type", "open"}:
            what += f" '{cmd.args['text'][:200]}'"
        elif cmd.verb in {"press", "hold"}:
            what += " " + "+".join(cmd.args.get("keys") or [str(cmd.args.get("key", ""))])
        elif name:
            what += f" '{name}'"
        # The click on Allow is the owner answering, not the owner taking over.
        was, self.running = self.running, None
        try:
            approved = await self.confirm(f"Allow me to {what}?", 60)
        finally:
            self.running = was
        self.interrupted.clear()
        if not approved:
            self.denied = True
            self.end("denied")
        return bool(approved)

    async def _post(self, cmd: Command, mapping: Mapping | None) -> str | None:
        ex = self.executor
        try:
            events = plan_events(cmd, mapping, HeldState(list(ex.held.keys), ex.held.button))
        except Exception as exc:
            return str(exc)
        if cmd.verb in {"click", "double", "drag", "scroll"}:
            for e in events:
                if e.x is not None and e.y is not None and (why := self.refusal((e.x, e.y))):
                    return why
        elif cmd.verb in {"type", "press", "hold"} and (why := self.refusal(None)):
            return why
        target = focus = None
        if cmd.verb in {"click", "double", "scroll"}:
            first = next(((e.x, e.y) for e in events if e.x is not None and e.y is not None), None)
            if first:
                target = await asyncio.to_thread(self.describe_point, *first)
        elif cmd.verb in {"type", "press"}:
            focus = await asyncio.to_thread(self.describe_focus)
        if not await self._allowed(cmd, target):
            return "the owner said no"
        if cmd.verb in POINTER_VERBS:
            points = [(e.x, e.y) for e in events if e.x is not None and e.y is not None]
            if points:
                await asyncio.to_thread(self.before_pointer, points)
                await self._glide(type(events[0]), points[0], ex)
        if cmd.verb == "type":
            wait = self.settle_until - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            events = [type(ev)("unicode", text=ch) for ev in events for ch in (ev.text or "")]
        for ev in events:
            if self.kill.stopped or self.interrupted.is_set():
                ex.release_all()
                return "interrupted by the user"
            if cmd.verb == "type" and (why := self.refusal(None)):
                return why  # focus moved into a blocked app while typing
            if ev.kind == "sleep":
                await asyncio.sleep(ev.ms / 1000)
                continue
            try:
                ex.backend.post(ev)
            except Exception as exc:
                ex.release_all()
                return str(exc)
            if ev.kind == "key_down" and ev.key not in ex.held.keys:
                ex.held.keys.append(ev.key)
            elif ev.kind == "key_up" and ev.key in ex.held.keys:
                ex.held.keys.remove(ev.key)
            elif ev.kind == "mouse_down":
                ex.held.button = ev.button
                if ev.x is not None and ev.y is not None:
                    self.on_click(ev.x, ev.y)
            elif ev.kind == "mouse_up":
                ex.held.button = None
            # Lets the input hook, frames and stop requests run between events.
            await asyncio.sleep(TYPE_PAUSE_S)
        if cmd.verb in {"click", "double", "press"}:
            self.settle_until = time.monotonic() + SETTLE_S
        if cmd.verb != "move":
            self.recorded.append(routines.recorded_step("", cmd, target, focus))
        return None

    async def _glide(self, event, to: tuple[float, float], ex: Executor) -> None:
        """Move the cursor to `to` the way a person would, so you can see it
        coming. Ends early if the user takes over; the caller then never clicks."""
        start = self.cursor()
        if start is None:
            return
        (x0, y0), (x1, y1) = start, to
        if abs(x1 - x0) + abs(y1 - y0) < 8:
            return
        for i in range(1, GLIDE_STEPS):
            if self.kill.stopped or self.interrupted.is_set():
                return
            t = i / GLIDE_STEPS
            t = t * t * (3 - 2 * t)  # ease in and out
            x, y = x0 + (x1 - x0) * t, y0 + (y1 - y0) * t
            if ex.held.button:
                ex.backend.post(event("mouse_drag", x, y, button=ex.held.button))
            else:
                ex.backend.post(event("mouse_move", x, y))
            await asyncio.sleep(GLIDE_S / GLIDE_STEPS)

    async def worker(self) -> None:
        while True:
            wire = await self.queue.get()
            before = None
            if self.mode == ACT and self.frames:
                before = stuck.fingerprint(next(reversed(self.frames.values())).jpeg)
            step = self.trace.start_step(wire["line"], wire["line"].split(" ", 1)[0]) if self.trace else None
            res = await self.run_line(wire)
            if step is not None:
                self.trace.finish_step(step, res["ok"], res.get("error"))
            if res["ok"] and not wire["line"].startswith(("done", "wait", "say", "note")):
                self.history.append(wire["line"])
            self.record("command", line=wire.get("line"), ok=res["ok"], error=res.get("error"))
            if self.interrupted.is_set() and not self.kill.stopped:
                self.say("info", "You seized the means of control, Sir, so I stopped.")
                await self.send("computer.input.nack", {"scope": "user-input", "cmd_ids": [wire["cmd_id"]], "released": []})
                await self.send("computer.command.results", {"results": [res]})
                self.end("interrupted")
                return
            await self.send("computer.command.results", {"results": [res]})
            if self.mode == ACT and not self.kill.stopped:
                why = self.detector.check(wire["line"], res["ok"], before)
                if why:
                    self.record("stuck", reason=why)
                    self.end("stuck", why)
                    return

    # ---- session

    async def capture_loop(self) -> None:
        while not self.finished.is_set():
            captured = self.now()
            shot = await asyncio.to_thread(self.grab)
            self.seq += 1
            self.frames[self.seq] = shot
            while len(self.frames) > KEEP_FRAMES:
                self.frames.popitem(last=False)
            await self.ws.send(struct.pack(">BdI", 1, self.now(), self.seq) + shot.jpeg)
            await self.send(
                "media.frame.meta",
                {"seq": self.seq, "width": shot.width, "height": shot.height, "display": 1,
                 "scale": shot.width / shot.screen_w, "captured": captured},
            )
            self.first_frame.set()
            await asyncio.sleep(FRAME_EVERY_S)

    async def controls_loop(self) -> None:
        sent: tuple[list[str], str] | None = None
        while not self.finished.is_set():
            found = await asyncio.to_thread(self.read_controls)
            app = await asyncio.to_thread(self.front_app)
            shot = next(reversed(self.frames.values()), None)
            listed = controls.lines(found, shot) if shot else []
            if (listed, app) != sent and (listed or app or sent):
                sent = (listed, app)
                await self.send("client.state", {"held": [], "pointer": {"x": 0, "y": 0},
                                                 "kiwi_controls": listed, "kiwi_app": app})
            await asyncio.sleep(1.0)

    async def handle(self, msg: dict) -> None:
        kind, d = msg.get("type"), msg.get("data", {})
        if kind in {"say", "error", "task.updated", "confirm.request", "computer.safety.finished"}:
            self.record(kind, **{k: v for k, v in d.items() if k != "routine"})
        if kind == "computer.commands":
            if self.trace:
                self.trace.new_cycle()
            for wire in d["cmds"]:
                what = would(wire["line"]) if self.mode == PREVIEW else None
                if what and what not in self.pretended:
                    self.pretended.append(what)
                await self.queue.put(wire)
        elif kind == "confirm.request":
            approved = False
            if not self.kill.stopped:
                approved = await self.confirm(d["summary"], float(d.get("countdown_s", 60)))
            self.denied = self.denied or not approved
            if self.trace:
                self.trace.note("confirm", d["summary"]).answer = "approved" if approved else "declined"
            await self.send("confirm.reply", {"confirm_id": d["confirm_id"], "approved": bool(approved)})
        elif kind == "say":
            text = d["text"]
            if self.trace:
                self.trace.note("say", text)
            if self.mode == ACT and text.lstrip().upper().startswith("STUCK"):
                self.end("stuck", text.lstrip()[5:].lstrip(" :") or "I am not sure what to do")
            elif text != self.last_said and not self.pretended:
                self.last_said = text
                self.say("kiwi", text)
        elif kind == "error":
            message = d.get("message", "Something went wrong")
            if d.get("code") in {"max_turns", "timeout", "no_commands"}:
                # Not a failure of anything: the task went nowhere. Stuck mode takes it.
                self.record("limit", message=message)
                return
            self.last_error = message
            if self.trace:
                self.trace.note("error", message)
            self.say("error", self.last_error)
            if d.get("code") in {"missing_key", "dry_run_only"} or "Model call failed" in self.last_error:
                self.end("fatal")
        elif kind == "task.updated" and d.get("state") in {"done", "stopped"}:
            notes = d.get("notes") or []
            last = notes if isinstance(notes, str) else (notes[-1] if notes else "")
            if d["state"] == "done" and self.pretended:
                self.say("kiwi", "I'm in Preview, Sir, so I didn't actually do that. I would "
                         + ", then ".join(self.pretended[:4]) + ". Flip the switch to Act and ask me again.")
            elif d["state"] == "done" and self.summary and self.summary != self.last_said:
                self.say("kiwi", self.summary)
            elif d["state"] == "stopped" and last and last != self.last_error:
                self.say("info", last)
            if d["state"] == "done":
                self.end("done")
            elif self.kill.stopped:
                self.end("stopped")
            elif self.denied:
                self.end("denied")
            elif self.last_error:
                self.end("fatal")
            else:
                self.end("stuck", last or "the task stopped before it was finished")
        elif kind == "computer.label.updated":
            label = d.get("label")
            if label == "Paused" or (label == "Listening" and d.get("detail")):
                if d.get("detail"):
                    self.say("info", d["detail"])
                self.finished.set()

    async def reader(self) -> None:
        async for raw in self.ws:
            if isinstance(raw, str):
                await self.handle(json.loads(raw))
        self.finished.set()

    async def create_session(self, shot: Shot) -> None:
        nonce = secrets.token_hex(32)
        modes = [PREVIEW] if self.mode == PREVIEW else [PREVIEW, ACT]
        data = {
            "client": "kiwi-windows/0.1",
            "displays": [{"id": 1, "width_pt": shot.screen_w, "height_pt": shot.screen_h, "scale": 1,
                          "origin": [shot.left, shot.top]}],
            "modes": modes,
            "mode": self.mode,
            "input_backend": "sendinput" if self.mode == ACT else "dry-run",
            "capture": "screen",
            "capabilities": [],
            "confirmations": True,
            "platform": "windows",
            "owner_nonce": nonce,
            "owner_proof": owner_proof(self.token, OWNER_APP_ROLE, nonce),
        }
        if self.mode == ACT:
            data["drive_consent"] = True
        await self.send("session.create", data)
        async with asyncio.timeout(15):
            reply = json.loads(await self.ws.recv())
        d = reply.get("data", {})
        expected = owner_proof(self.token, OWNER_BRAIN_ROLE, nonce)
        if reply.get("type") != "session.created" or not hmac.compare_digest(str(d.get("owner_proof", "")), expected):
            raise RuntimeError("That is not the brain Kiwi started, so Kiwi sent it nothing.")
        self.session = d["session"]

    async def run(self, text: str, replay: bool = False) -> None:
        consent.require("screen")  # nothing is captured or sent before the owner allows it
        self.loop = asyncio.get_running_loop()
        if self.mode == ACT:
            if self.monitor_factory is None:
                raise RuntimeError("Act mode needs the input monitor")
            self.monitor = self.monitor_factory(self.kill, self.on_user_input, lambda: self.stop("Esc pressed twice"))
            if self.monitor.error:
                # Without Esc-twice there is no kill switch, so no acting.
                raise RuntimeError(f"Kiwi will not act without its stop key: {self.monitor.error}")
        tasks: list[asyncio.Task] = []
        tasks_extra: list[asyncio.Task] = []  # helpers whose ending does not end the task
        if self.log_dir is not None:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            name = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2) + ".jsonl"
            self.log_file = open(self.log_dir / name, "w", encoding="utf-8")
            self.record("task", text=text, mode=self.mode)
        self.trace = cycles.start(text, self.mode)
        try:
            async with connect(self.url, max_size=8 << 20, proxy=None) as ws:
                self.ws = ws
                await self.create_session(await asyncio.to_thread(self.grab))
                tasks = [asyncio.create_task(c) for c in (self.reader(), self.capture_loop(), self.worker())]
                async with asyncio.timeout(15):
                    await self.first_frame.wait()
                if self.mode == ACT:
                    looker = asyncio.create_task(self.controls_loop())
                    tasks_extra.append(looker)
                if self.memory:
                    await self.send("memory.set", {"text": self.memory[:2000]})
                await self.send("input.text.append", {"text": text, "replay": True} if replay else {"text": text})
                done = asyncio.create_task(self.finished.wait())
                tasks.append(done)
                ended, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for t in ended:
                    if not t.cancelled() and t.exception():
                        raise t.exception()
                if not self.finished.is_set():
                    await done
                if self.kill.stopped:
                    self.outcome = "stopped"
                    self.say("info", self.kill.reason or "Stopped")
                    try:
                        await self.send("computer.input.nack", {"scope": "escape", "cmd_ids": [], "released": []})
                    except Exception:
                        pass
        finally:
            for t in tasks + tasks_extra:
                t.cancel()
            await asyncio.gather(*tasks, *tasks_extra, return_exceptions=True)
            if self.executor is not None:
                self.executor.release_all()
            if self.monitor is not None:
                self.monitor.stop()
            if self.trace is not None:
                self.trace.finish(self.outcome or "ended")
            if self.log_file is not None:
                self.log_file.close()
                self.log_file = None
