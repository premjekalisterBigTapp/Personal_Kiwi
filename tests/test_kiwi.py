"""Kiwi against its real brain, with a scripted local model in place of OpenAI.

No API key, no network, no real mouse or keyboard: input goes to a recorder
and the "screen" is a drawn image.
"""

import asyncio
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PIL import Image

from kiwi import config, launcher, privacy, speak, stuck, usage, voice
from kiwi.brain import Brain
from kiwi.client import ACT, PREVIEW, Shot, TaskRunner


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    """Tests never touch the real usage count, history or blocked-app list."""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setenv("KIWI_USAGE_DB", str(tmp_path / "usage.db"))
    monkeypatch.setenv("KIWI_BLOCKED_APPS", privacy.DEFAULT_BLOCKED)
    monkeypatch.setenv("KIWI_DAILY_LIMIT", "500")
    from kiwi import consent

    consent.grant("screen")  # tests use fake screens and fake models; the permission rules have their own tests
    consent.grant("documents")


class Model:
    """An OpenAI-compatible server that answers with scripted command lines."""

    def __init__(self, replies):
        replies = list(replies)
        bodies = self.bodies = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                bodies.append(self.rfile.read(int(self.headers["content-length"])).decode())
                text = replies.pop(0) if replies else 'done "out of script"'
                body = "data: " + json.dumps({"choices": [{"delta": {"content": text + "\n"}}]}) + "\n\ndata: [DONE]\n\n"
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("content-length", str(len(body.encode())))
                self.end_headers()
                self.wfile.write(body.encode())

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


class ScriptedBrain(Brain):
    def __init__(self, config_path):
        super().__init__(config.Settings("", "openai-compatible:scripted", "local", ""))
        self.config_path = config_path

    def command(self):
        return super().command() + ["--config", str(self.config_path)]


class Input:
    def __init__(self):
        self.events = []

    def post(self, event):
        self.events.append(event)


class Monitor:
    error = None

    def stop(self):
        pass


class Screen:
    """Changes after input is posted, like a real screen reacting to a click."""

    def __init__(self, inputs):
        self.inputs = inputs

    def __call__(self):
        img = Image.new("RGB", (640, 400), "black" if self.inputs.events else "white")
        buf = io.BytesIO()
        img.save(buf, "JPEG")
        return Shot(buf.getvalue(), 640, 400, 0, 0, 1280, 800)


@pytest.fixture
def run_task(tmp_path):
    cleanup = []

    def run(mode, replies, *, on_make=lambda r: None, monitor=lambda *a: Monitor()):
        model = Model(replies)
        cfg = tmp_path / "brain.toml"
        cfg.write_text(
            'risk_check = "off"\ncoordinate_space = "pixels"\nlog_sessions = false\n'
            f'[base_urls]\nopenai-compatible = "http://127.0.0.1:{model.server.server_port}/v1"\n',
            encoding="utf-8",
        )
        brain = ScriptedBrain(cfg)
        cleanup.append((brain, model))
        brain.start()
        inputs, said = Input(), []

        async def confirm(summary, seconds):
            return True

        runner = TaskRunner(
            brain.url, brain.token, mode, lambda kind, text: said.append((kind, text)), confirm,
            backend=inputs if mode == ACT else None, grab=Screen(inputs), monitor_factory=monitor,
        )
        on_make(runner)
        runner.model = model
        asyncio.run(asyncio.wait_for(runner.run("click the button"), 60))
        return inputs.events, said, runner

    yield run
    for brain, model in cleanup:
        brain.stop()
        model.server.shutdown()
        model.server.server_close()


def test_act_clicks_where_the_model_says(run_task):
    events, said, _ = run_task(ACT, ["click 320 200", 'done "clicked it"'])
    down = [e for e in events if e.kind == "mouse_down"]
    assert down, said
    # 320,200 in a 640x400 screenshot is the middle of a 1280x800 screen
    assert abs(down[0].x - 640) < 3 and abs(down[0].y - 400) < 3
    assert any(e.kind == "mouse_up" for e in events)


def test_preview_posts_nothing(run_task):
    events, said, _ = run_task(PREVIEW, ["click 320 200", 'done "planned it"'])
    assert events == []
    assert any(kind == "step" and "click" in text for kind, text in said), said


def test_user_taking_over_stops_the_line(run_task):
    holder = {}

    def keep(runner):
        holder["runner"] = runner

    class Takeover(Input):
        def post(self, event):
            super().post(event)
            holder["runner"].on_user_input("mouse_move", None, 0.0)

    takeover = Takeover()

    def arm(runner):
        keep(runner)
        runner.executor.backend = takeover

    _, said, _ = run_task(ACT, ["drag 10 10 600 300"], on_make=arm)
    assert any("stopped" in text for _, text in said), said
    moves = [e for e in takeover.events if e.kind == "mouse_drag" and e.x > 100]
    assert not moves, "the drag kept going after the user took over"


def test_no_stop_key_means_no_acting(run_task):
    class Broken(Monitor):
        error = "hook failed"

    with pytest.raises(RuntimeError, match="stop key"):
        run_task(ACT, ["click 320 200"], monitor=lambda *a: Broken())


def test_env_file(tmp_path, monkeypatch):
    for name in ("OPENAI_API_KEY", "KIWI_MODEL"):
        monkeypatch.delenv(name, raising=False)
    env = tmp_path / ".env"
    env.write_text('# comment\nOPENAI_API_KEY="sk-test"\nKIWI_MODEL=openai:other\n', encoding="utf-8")
    settings = config.load(env)
    assert settings.api_key == "sk-test"
    assert settings.planner == "openai:other"
    assert settings.decider == "openai:gpt-6-luna"


def test_wav_header():
    wav = voice.to_wav(b"\x00\x00" * 16000)
    assert wav[:4] == b"RIFF" and wav[8:12] == b"WAVE"


# ---- opening things


def test_open_goes_to_the_launcher(run_task):
    opened = []

    def arm(runner):
        runner.launch = lambda text: opened.append(text) or text

    url = "https://www.youtube.com/results?search_query=claude+101"
    events, said, _ = run_task(ACT, [f'open "{url}"', 'done "opened it"'], on_make=arm)
    assert opened == [url], said
    assert events == [], "a link must open without touching the keyboard"


def test_preview_opens_nothing(run_task):
    opened = []

    def arm(runner):
        runner.launch = lambda text: opened.append(text) or text

    run_task(PREVIEW, ['open "https://example.com"', 'done "planned"'], on_make=arm)
    assert opened == []


APPS = {
    "Notepad": "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App",
    "Google Chrome": "Chrome",
    "Windows PowerShell": "powershell",
    "Command Prompt": "cmd",
}


@pytest.mark.parametrize(
    "text, target",
    [
        ("notepad", "shell:AppsFolder\\Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"),
        ("chrome", "shell:AppsFolder\\Chrome"),
        ("Downloads", "shell:Downloads"),
        ("youtube.com", "https://youtube.com"),
        ("https://example.com/a?b=c", "https://example.com/a?b=c"),
    ],
)
def test_launcher_resolves(text, target):
    assert launcher.resolve(text, apps=lambda: APPS)[0] == target


@pytest.mark.parametrize(
    "text",
    ["powershell", "Windows PowerShell", "cmd", "command prompt", "file:///C:/Windows", "C:\\evil.exe",
     "javascript:alert(1)", "no such app", "ms-settings:"],
)
def test_launcher_refuses(text):
    with pytest.raises(launcher.OpenError):
        launcher.resolve(text, apps=lambda: APPS)


def test_brain_offers_open_to_kiwi():
    from freefall.brain import prompt

    src = prompt._PROMPTS["windows"]
    assert prompt._WINDOWS_START_LINE in src, "the line the open instructions replace has changed"


# ---- typing


def type_with(text, post):
    from freefall.commands import parse_line

    inputs = Input()
    runner = TaskRunner("", "", ACT, lambda *a: None, None, backend=inputs)
    inputs.post = lambda e: (inputs.events.append(e), post(runner, inputs.events))
    error = asyncio.run(runner._post(parse_line(f'type "{text}"'), None))
    return inputs.events, error


def test_types_one_character_per_event():
    text = "youtube.com/results?search_query=claude+101"
    events, error = type_with(text, lambda r, e: None)
    assert error is None
    assert [e.text for e in events] == list(text)


def test_typing_stops_when_the_user_takes_over():
    def post(runner, events):
        if len(events) == 5:
            runner.interrupted.set()

    events, error = type_with("a long line that should not finish", post)
    assert error == "interrupted by the user"
    assert len(events) == 5


def test_typing_waits_after_a_click():
    import time

    from freefall.commands import parse_line

    inputs = Input()
    times = []
    inputs.post = lambda e: times.append((e.kind, time.monotonic()))
    runner = TaskRunner("", "", ACT, lambda *a: None, None, backend=inputs)
    from freefall.act.mapping import Mapping

    async def go():
        await runner._post(parse_line("click 10 10"), Mapping(640, 400, 0, 0, 640, 400))
        await runner._post(parse_line('type "a"'), None)

    asyncio.run(go())
    up = next(t for kind, t in times if kind == "mouse_up")
    typed = next(t for kind, t in times if kind == "unicode")
    assert typed - up > 0.3


# ---- the step log


def test_steps_are_recorded(run_task, tmp_path):
    def arm(runner):
        runner.log_dir = tmp_path / "runs"

    run_task(ACT, ["click 320 200", 'done "clicked it"'], on_make=arm)
    (log,) = (tmp_path / "runs").glob("*.jsonl")
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert rows[0]["event"] == "task"
    assert any(r["event"] == "command" and r["line"].startswith("click") and r["ok"] for r in rows)


def test_kiwi_says_what_it_did(run_task):
    _, said, _ = run_task(ACT, ["click 320 200", 'done "Clicked the button."'])
    assert ("kiwi", "Clicked the button.") in said, said


def test_status_words():
    from kiwi.app import describe

    assert describe('open "https://www.youtube.com/results?search_query=x"') == "Opening youtube.com…"
    assert describe('open "Notepad"') == "Opening Notepad…"
    assert describe('type "secret"') == "Typing…"


# ---- stuck mode


def shot_of(colour):
    buf = io.BytesIO()
    Image.new("RGB", (320, 180), colour).save(buf, "JPEG")
    return stuck.fingerprint(buf.getvalue())


def test_detects_the_same_action_repeated():
    d = stuck.Detector()
    assert d.check("click 10 10", True, shot_of("white")) is None
    assert d.check("click 10 10", True, shot_of("black")) is None
    assert "repeating" in d.check("click 10 10", True, shot_of("white"))


def test_scrolling_a_lot_is_not_stuck():
    d = stuck.Detector()
    for _ in range(12):
        assert d.check("scroll 100 100 0 400", True, shot_of("white")) is None


def test_detects_failures_in_a_row():
    d = stuck.Detector()
    assert d.check("click 1 1", False, None) is None
    assert "failed" in d.check("click 2 2", False, None)


def test_detects_a_screen_that_never_changes():
    d, white = stuck.Detector(), shot_of("white")
    results = [d.check(f"click {i} {i}", True, white) for i in range(4)]
    assert results[:3] == [None] * 3 and "nothing on the screen" in results[3]


def test_a_changing_screen_is_not_stuck():
    d = stuck.Detector()
    for i in range(10):
        assert d.check(f"click {i} {i}", True, shot_of("white" if i % 2 else "black")) is None


def test_model_saying_it_is_stuck_ends_the_task_as_stuck(run_task):
    events, said, runner = run_task(ACT, ['say "STUCK: a login box is in the way"'])
    assert runner.outcome == "stuck"
    assert "login box" in runner.stuck_reason
    assert events == []


def test_finished_task_is_done(run_task):
    _, _, runner = run_task(ACT, ["click 320 200", 'done "clicked"'])
    assert runner.outcome == "done"


class FakeRunner:
    def __init__(self, outcome, calls):
        self._outcome, self.calls = outcome, calls
        self.outcome = None
        self.stuck_reason = "a dialog is in the way"
        self.history = ["click 1 1"]

    async def run(self, text, replay=False):
        self.calls.append((text, replay))
        self.outcome = self._outcome


def help_with(outcomes, advice="Close the dialog with the X.", replies=()):
    calls, asked, replies = [], [], list(replies)
    remaining = list(outcomes)

    def advisor(task, history, reason):
        if isinstance(advice, Exception):
            raise advice
        return advice

    async def ask(question):
        asked.append(question)
        return replies.pop(0) if replies else None

    out = asyncio.run(stuck.run_with_help(
        "play a video", lambda: FakeRunner(remaining.pop(0), calls), advisor, ask, lambda *a: None
    ))
    return out, calls, asked


def test_no_help_needed():
    out, calls, asked = help_with(["done"])
    assert out == "done" and calls == [("play a video", False)] and asked == []


def test_first_stuck_gets_a_closer_look():
    out, calls, asked = help_with(["stuck", "done"])
    assert out == "done" and asked == []
    text, replay = calls[1]
    assert "Close the dialog with the X." in text
    assert replay, "model-written text must not be sent as the user's own words"


def test_second_stuck_asks_the_user():
    out, calls, asked = help_with(["stuck", "stuck", "done"], replies=["click Skip"])
    assert out == "done" and len(asked) == 1
    assert "click Skip" in calls[2][0]


def test_advisor_can_hand_straight_to_the_user():
    out, calls, asked = help_with(["stuck", "done"], advice="ASK: Which account should I use?", replies=["work"])
    assert asked == ["Which account should I use?"] and out == "done"


def test_advisor_failing_asks_the_user():
    out, _, asked = help_with(["stuck", "done"], advice=RuntimeError("offline"), replies=["try again"])
    assert out == "done" and len(asked) == 1


def test_user_can_call_it_off():
    out, calls, asked = help_with(["stuck", "stuck"])
    assert out == "stopped" and len(calls) == 2


def test_it_gives_up_eventually():
    out, calls, asked = help_with(["stuck"] * 5, replies=["a", "b", "c", "d"])
    assert out == "stuck" and len(asked) == stuck.MAX_QUESTIONS


@pytest.mark.parametrize("outcome", ["stopped", "interrupted", "denied", "fatal"])
def test_only_stuck_escalates(outcome):
    out, calls, asked = help_with([outcome])
    assert out == outcome and len(calls) == 1 and asked == []


# ---- voice


def test_loudness():
    assert voice.loudness(b"\x00\x00" * 800) == 0
    assert voice.loudness((12000).to_bytes(2, "little", signed=True) * 800) == 1


def test_running_out_of_turns_is_stuck_not_fatal(run_task, monkeypatch):
    env = Brain.env
    monkeypatch.setattr(Brain, "env", lambda self: {**env(self), "FREEFALL_MAX_TURNS": "2"})
    _, said, runner = run_task(ACT, ["wait 10"] * 10)
    assert runner.outcome == "stuck", said
    assert not [text for kind, text in said if kind == "error"]


def test_a_playing_video_cannot_cut_every_turn_short():
    """The stale-plan check says "replan" forever while a video plays."""
    from types import SimpleNamespace

    from freefall.brain import loop

    brain = next(v for v in vars(loop).values() if isinstance(v, type) and "_replan_watch" in vars(v))
    b = brain.__new__(brain)
    b.replans = 0
    b.ring = SimpleNamespace(newest=lambda: SimpleNamespace(changed=True, t=10.0, seq=b.seq))
    b._last_dispatch_t = None
    b._small_change = lambda f, base: False
    b._already_changing = lambda f: False
    b.confirmed, b.feedback, b.task = [], [], "play a video"
    b.print = lambda *a: None
    b.interrupt = lambda reason: None

    async def always_stale(*a, **k):
        return [SimpleNamespace(probability=1.0)]

    b._decide = always_stale
    assert loop.MAX_REPLANS == 0, "each stale-plan check uploads a screenshot; Kiwi keeps it off"

    import inspect

    assert "self.replans < MAX_REPLANS" in inspect.getsource(brain)


# ---- her voice


class FakeOutput:
    def __init__(self, on_write=lambda: None):
        self.written, self.aborted, self.closed, self.on_write = b"", False, False, on_write

    def write(self, data):
        self.written += data
        self.on_write()

    def stop(self):
        pass

    def abort(self):
        self.aborted = True

    def close(self):
        self.closed = True


@pytest.fixture
def speaker(monkeypatch):
    monkeypatch.setattr(config, "load", lambda: config.Settings("sk-test", "", "", ""))
    out, asked = FakeOutput(), []

    def source(text, settings):
        asked.append(text)
        yield b"\x01" * 4801  # odd on purpose: samples must not be split
        yield b"\x01" * 4799

    return speak.Speaker(source=source, output=lambda: out), out, asked


def test_kiwi_speaks(speaker):
    s, out, asked = speaker
    s.say("Done, Sir.")
    s.wait()
    assert asked == ["Done, Sir."]
    assert len(out.written) == 9600 and out.closed and not out.aborted


def test_muted_kiwi_sends_nothing_to_openai(speaker):
    s, out, asked = speaker
    s.enabled = False
    s.say("Done, Sir.")
    s.wait()
    assert asked == [] and out.written == b""


def test_kiwi_can_be_cut_off(speaker):
    s, out, _ = speaker
    out.on_write = s.hush
    s.say("A very long speech about the history of the labour movement.")
    s.wait()
    assert out.aborted and len(out.written) == speak.CHUNK


def test_a_voice_failure_does_not_break_anything(monkeypatch):
    monkeypatch.setattr(config, "load", lambda: config.Settings("sk-test", "", "", ""))
    errors = []

    def source(text, settings):
        raise RuntimeError("offline")
        yield

    s = speak.Speaker(on_error=errors.append, source=source)
    s.say("hello")
    s.wait()
    assert errors and "offline" in errors[0]


def test_persona_is_in_kiwis_prompt_only():
    import inspect

    from freefall.brain import prompt

    assert "address the user as Sir" in prompt._KIWI_PERSONA
    assert "never appears in your work" in prompt._KIWI_PERSONA
    assert not any("as Sir" in p for p in prompt._PROMPTS.values())
    assert "prompt += _KIWI_PERSONA" in inspect.getsource(prompt)


def test_the_same_reply_is_not_said_twice(run_task):
    _, said, _ = run_task(ACT, ['say "Hello, Sir."\ndone "Hello, Sir."'])
    assert [text for kind, text in said if kind == "kiwi"] == ["Hello, Sir."]


def test_preview_never_claims_it_did_something(run_task):
    _, said, _ = run_task(PREVIEW, ['open "Notepad"', 'say "Notepad is open, Sir."\ndone "Opened Notepad."'])
    spoken = [text for kind, text in said if kind == "kiwi"]
    assert len(spoken) == 1, said
    assert "didn't actually do that" in spoken[0] and "open Notepad" in spoken[0]


def test_preview_can_still_answer_a_question(run_task):
    _, said, _ = run_task(PREVIEW, ['say "I am Kiwi, Sir."\ndone "I am Kiwi, Sir."'])
    assert [text for kind, text in said if kind == "kiwi"] == ["I am Kiwi, Sir."]


# ---- visible cursor


def click_with_cursor(on_post):
    from freefall.act.mapping import Mapping
    from freefall.commands import parse_line

    inputs, pulses, dodged = Input(), [], []
    runner = TaskRunner("", "", ACT, lambda *a: None, None, backend=inputs, cursor=lambda: (0, 0),
                        before_pointer=dodged.append, on_click=lambda x, y: pulses.append((x, y)))
    inputs.post = lambda e: (inputs.events.append(e), on_post(runner, inputs.events))
    error = asyncio.run(runner._post(parse_line("click 500 300"), Mapping(640, 400, 0, 0, 640, 400)))
    return inputs.events, error, pulses, dodged


def test_the_cursor_glides_to_the_target_before_clicking():
    events, error, pulses, dodged = click_with_cursor(lambda r, e: None)
    assert error is None
    down = next(i for i, e in enumerate(events) if e.kind == "mouse_down")
    path = [e.x for e in events[:down] if e.kind == "mouse_move"]
    assert len(path) > 15 and path == sorted(path)
    assert len(pulses) == 1 and len(dodged) == 1


def test_grabbing_the_mouse_mid_glide_means_no_click():
    def post(runner, events):
        if len(events) == 6:
            runner.interrupted.set()

    events, error, pulses, _ = click_with_cursor(post)
    assert error == "interrupted by the user"
    assert not [e for e in events if e.kind == "mouse_down"] and pulses == []


# ---- mini window


def test_mini_window_stays_put_when_it_is_not_in_the_way():
    from kiwi.app import clear_of

    assert clear_of([(100, 900)], (290, 116), (1920, 1080), (1600, 60)) is None


@pytest.mark.parametrize("point", [(1700, 100), (1700, 950), (100, 950), (100, 100)])
def test_mini_window_moves_off_the_click_target(point):
    from kiwi.app import clear_of

    w, h = 290, 116
    at = (point[0] - 100, point[1] - 40)
    x, y = clear_of([point], (w, h), (1920, 1080), at)
    assert not (x <= point[0] <= x + w and y <= point[1] <= y + h)


# ---- one window


def test_only_one_kiwi_at_a_time():
    import os
    import time as clock

    from kiwi.single import Instance

    name = f"KiwiTest{os.getpid()}"
    first, second = Instance(name), Instance(name)
    assert first.acquire()
    shown, quit_ = threading.Event(), threading.Event()
    first.watch(shown.set, lambda: (quit_.set(), first.release()))
    assert not second.acquire()
    second.signal("show")
    assert shown.wait(3) and not quit_.is_set()
    assert second.take_over(timeout=6)
    assert quit_.is_set()
    second.release()


# ---- stock lines


def test_stock_lines_are_generated_once(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "load", lambda: config.Settings("sk-test", "", "", ""))
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    asked = []

    def source(text, settings):
        asked.append(text)
        yield b"\x01" * 4800

    out = FakeOutput()
    s = speak.Speaker(source=source, output=lambda: out)
    for _ in range(3):
        s.say("On it, Sir.", cache=True)
        s.wait()
    assert asked == ["On it, Sir."] and len(out.written) == 3 * 4800


# ---- blocked apps


def win(exe, title, rect=(0, 0, 100, 100)):
    return privacy.Window(exe, title, rect)


@pytest.mark.parametrize("exe, title", [
    ("ms-teams.exe", "Chat | Microsoft Teams"), ("olk.exe", "Mail"), ("chrome.exe", "Inbox - Outlook - Google Chrome"),
    ("Bitwarden.exe", "Bitwarden"), ("mstsc.exe", "server01"), ("Code.exe", ".env - Kiwi - Visual Studio Code"),
])
def test_these_are_blocked(exe, title):
    assert privacy.matches(win(exe, title), privacy.blocked_names())


@pytest.mark.parametrize("exe, title", [
    ("chrome.exe", "claude 101 - YouTube"), ("notepad.exe", "Untitled - Notepad"), ("steam.exe", "Steam"),
    ("Code.exe", "environment.py - Visual Studio Code"),
])
def test_these_are_not_blocked(exe, title):
    assert not privacy.matches(win(exe, title), privacy.blocked_names())


def test_a_blocked_window_is_black_in_the_screenshot():
    img = Image.new("RGB", (400, 300), "white")
    stack = [win("ms-teams.exe", "Teams", (100, 100, 300, 250))]
    privacy.black_out(img, (0, 0), stack, ["Teams"])
    assert img.getpixel((200, 180)) == (0, 0, 0) and img.getpixel((50, 50)) == (255, 255, 255)


def test_a_window_in_front_of_a_blocked_one_stays_visible():
    img = Image.new("RGB", (400, 300), "white")
    stack = [win("notepad.exe", "Notepad", (150, 120, 220, 200)), win("ms-teams.exe", "Teams", (100, 100, 300, 250))]
    privacy.black_out(img, (0, 0), stack, ["Teams"])
    assert img.getpixel((180, 150)) == (255, 255, 255) and img.getpixel((280, 230)) == (0, 0, 0)


def test_masking_works_on_a_monitor_above_the_main_one():
    img = Image.new("RGB", (400, 300), "white")
    privacy.black_out(img, (0, -1080), [win("ms-teams.exe", "Teams", (100, -980, 300, -830))], ["Teams"])
    assert img.getpixel((200, 180)) == (0, 0, 0)


def test_no_screenshot_at_all_if_the_check_fails(monkeypatch):
    def broken():
        raise OSError("could not list windows")

    monkeypatch.setattr(privacy, "visible_windows", broken)
    with pytest.raises(OSError):
        privacy.protect(Image.new("RGB", (10, 10)), (0, 0), [])


def test_clicking_a_blocked_window_is_refused():
    stack = lambda: [win("ms-teams.exe", "Teams", (0, 0, 500, 500)), win("notepad.exe", "Notepad", (0, 0, 2000, 2000))]
    assert privacy.refusal((100, 100), stack)
    assert privacy.refusal((900, 900), stack) is None


@pytest.mark.parametrize("line", ["click 100 100", 'type "hello"', "press return"])
def test_a_refused_line_posts_nothing(line):
    from freefall.act.mapping import Mapping
    from freefall.commands import parse_line

    inputs = Input()
    runner = TaskRunner("", "", ACT, lambda *a: None, None, backend=inputs, refusal=lambda point: "blocked")
    error = asyncio.run(runner._post(parse_line(line), Mapping(640, 400, 0, 0, 640, 400)))
    assert error == "blocked" and inputs.events == []


def test_the_list_is_editable(monkeypatch):
    monkeypatch.setenv("KIWI_BLOCKED_APPS", "Excel")
    assert privacy.matches(win("EXCEL.EXE", "Book1 - Excel"), privacy.blocked_names())
    assert not privacy.matches(win("ms-teams.exe", "Teams"), privacy.blocked_names())
    monkeypatch.setenv("KIWI_BLOCKED_APPS", "")
    assert privacy.blocked_names() == ()


# ---- spending cap


def test_the_daily_limit_stops_calls(monkeypatch):
    monkeypatch.setenv("KIWI_DAILY_LIMIT", "3")
    for _ in range(3):
        usage.count()
    with pytest.raises(usage.LimitReached):
        usage.count()
    assert usage.today() == 3


def test_the_limit_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("KIWI_DAILY_LIMIT", "0")
    for _ in range(20):
        usage.count()


def test_the_brains_calls_are_counted(monkeypatch):
    import httpx

    async def fake(self, request, *a, **k):
        return httpx.Response(200)

    monkeypatch.setattr(httpx.AsyncClient, "send", fake)
    usage.install()

    async def go():
        async with httpx.AsyncClient() as c:
            await c.get("https://api.openai.com/v1/models")
            await c.get("http://127.0.0.1:9/")

    asyncio.run(go())
    assert usage.today() == 1


# ---- misheard commands


@pytest.mark.parametrize("text", ["Delete the draft", "send this to Ravi", "buy that laptop", "email my boss", "empty the recycle bin"])
def test_risky_requests_are_read_back(text):
    from kiwi.app import needs_read_back

    assert needs_read_back(text)


@pytest.mark.parametrize("text", ["open notepad", "play lo-fi music", "search YouTube for Claude", "what time is it"])
def test_harmless_requests_are_not(text):
    from kiwi.app import needs_read_back

    assert not needs_read_back(text)


# ---- history and memory


@pytest.fixture
def past(tmp_path):
    from kiwi.history import History

    return History(tmp_path / "history.db")


def test_history_is_saved_and_searchable(past):
    past.add("you", "open notepad")
    past.add("kiwi", "Notepad is open, Sir.")
    assert [m["role"] for m in past.search()] == ["you", "kiwi"]
    assert [m["text"] for m in past.search("NOTEPAD is")] == ["Notepad is open, Sir."]
    assert past.search("100%") == []


def test_context_has_the_recent_conversation_only(past):
    past.add("you", "something from last week", ts=1000.0)
    past.add("you", "play that video", ts=900_000.0)
    past.add("kiwi", "It is playing, Sir.", ts=900_010.0)
    text = past.context(now=900_020.0)
    assert "play that video" in text and "It is playing" in text and "last week" not in text


def test_context_stays_small(past):
    for i in range(200):
        past.add("you", f"message {i} " + "x" * 500, ts=1000.0 + i)
    text = past.context(now=1300.0)
    assert len(text) <= 2000 and "message 199" in text


def test_remember_and_forget(past):
    from kiwi.history import memory_command

    assert "I use Chrome" in memory_command("Remember that I use Chrome.", past)
    assert past.facts() == ["I use Chrome"]
    assert "I use Chrome" in past.context()
    assert "Purged" in memory_command("forget Chrome", past)
    assert past.facts() == []
    assert memory_command("open notepad", past) is None


def test_memory_reaches_the_model(run_task, monkeypatch):
    bodies = []
    original = Model.__init__

    def spy(self, replies):
        original(self, replies)
        handler = self.server.RequestHandlerClass
        post = handler.do_POST

        def do_POST(h):
            n = int(h.headers["content-length"])
            body = h.rfile.read(n)
            bodies.append(body.decode("utf-8", "replace"))
            real, h.rfile = h.rfile, io.BytesIO(body)
            try:
                post(h)
            finally:
                h.rfile = real

        handler.do_POST = do_POST

    monkeypatch.setattr(Model, "__init__", spy)

    def arm(runner):
        runner.memory = "The conversation so far:\nUser: play the Zanzibar documentary"

    run_task(ACT, ["click 320 200", 'done "paused"'], on_make=arm)
    assert bodies and "Zanzibar documentary" in bodies[0]


# ---- changing course


def bare_app(tmp_path):
    import concurrent.futures

    from kiwi.app import App

    a = App.__new__(App)
    a.lock, a.cancelled, a.correction = threading.Lock(), threading.Event(), None
    return a, concurrent.futures.Future


def test_a_correction_is_handed_to_the_waiting_task(tmp_path):
    a, Future = bare_app(tmp_path)
    assert a._take_correction() is None
    a.correction = Future()
    assert a._answer_correction("no, the second one")
    assert a._take_correction() == "no, the second one"
    assert a.correction is None


def test_esc_beats_a_correction(tmp_path):
    a, Future = bare_app(tmp_path)
    a.correction = Future()
    a._answer_correction("no, the second one")
    a.cancelled.set()
    assert a._take_correction() is None


# ---- two monitors


MAIN = {"left": 0, "top": 0, "width": 1920, "height": 1200, "is_primary": True}
ABOVE = {"left": 0, "top": -1080, "width": 1920, "height": 1080, "is_primary": False}


@pytest.mark.parametrize("rect, expected", [
    ((100, 100, 900, 700), MAIN), ((100, -900, 900, -200), ABOVE), ((100, -900, 900, 100), ABOVE),
    (None, MAIN), ((-9000, -9000, -8000, -8000), MAIN),
])
def test_she_looks_at_the_monitor_with_the_front_window(rect, expected):
    from kiwi.client import pick_monitor

    assert pick_monitor(rect, [MAIN, ABOVE]) is expected


def test_a_click_on_the_upper_monitor_lands_there():
    from freefall.act.mapping import Mapping
    from freefall.commands import parse_line

    inputs = Input()
    runner = TaskRunner("", "", ACT, lambda *a: None, None, backend=inputs)
    asyncio.run(runner._post(parse_line("click 640 360"), Mapping(1280, 720, 0, -1080, 1920, 1080)))
    down = next(e for e in inputs.events if e.kind == "mouse_down")
    assert abs(down.x - 960) < 3 and abs(down.y + 540) < 3


# ---- real controls


def test_controls_are_placed_in_screenshot_pixels():
    from kiwi import controls

    shot = Shot(b"", 1280, 720, 0, -1080, 1920, 1080)
    found = [controls.Control("button", "Save", 960, -540), controls.Control("button", "Elsewhere", 500, 500)]
    assert controls.lines(found, shot) == ['button "Save" at 640 360']


def test_controls_reach_the_model(run_task, monkeypatch):
    from kiwi import controls

    bodies = []
    original = Model.__init__

    def spy(self, replies):
        original(self, ["wait 2500", *replies])
        handler = self.server.RequestHandlerClass
        post = handler.do_POST

        def do_POST(h):
            body = h.rfile.read(int(h.headers["content-length"]))
            bodies.append(body.decode("utf-8", "replace"))
            real, h.rfile = h.rfile, io.BytesIO(body)
            try:
                post(h)
            finally:
                h.rfile = real

        handler.do_POST = do_POST

    monkeypatch.setattr(Model, "__init__", spy)

    def arm(runner):
        runner.read_controls = lambda: [controls.Control("button", "Nationalise", 640, 400)]

    run_task(ACT, ["click 320 200", 'done "clicked"'], on_make=arm)
    assert any("Nationalise" in b for b in bodies[1:]), bodies


# ---- hey kiwi


@pytest.mark.parametrize("text, woke", [
    ("hey kiwi", True), ("[unk] hey kiwi [unk]", True), ("kiwi [unk] [unk]", False),
    ("[unk] kiwi [unk] [unk]", False), ("hey [unk] [unk]", False), ("[unk]", False),
])
def test_wake_phrase(text, woke):
    from kiwi.wake import is_wake

    assert is_wake(text) is woke


def test_listening_ends_after_a_pause():
    from kiwi.wake import EndOfSpeech

    e = EndOfSpeech()
    assert not e.done(0.5, 0.0)
    assert not e.done(1.0, 0.4)
    assert not e.done(2.0, 0.0)
    assert e.done(2.4, 0.0)


def test_listening_gives_up_if_nothing_is_said():
    from kiwi.wake import EndOfSpeech

    e = EndOfSpeech()
    assert not e.done(5.0, 0.0)
    assert e.done(6.1, 0.0)


# ---- reminders, calendar, files


import datetime as _dt

IST = _dt.timezone(_dt.timedelta(hours=5, minutes=30))
NOW = _dt.datetime(2026, 12, 17, 14, 30, tzinfo=IST)


@pytest.mark.parametrize("text, due, what", [
    ("Remind me in 10 minutes to call Ravi", (14, 40), "call Ravi"),
    ("remind me to stretch in half an hour", (15, 0), "stretch"),
    ("Remind me at 5 pm to submit the timesheet.", (17, 0), "submit the timesheet"),
    ("Remind me to leave at 4:15", (16, 15), "leave"),
    ("Hey Kiwi, remind me in two hours about the demo", (16, 30), "the demo"),
])
def test_reminders_are_understood(text, due, what):
    from kiwi.assistant import parse_reminder

    when, said = parse_reminder(text, NOW)
    assert (when.hour, when.minute) == due and said == what


@pytest.mark.parametrize("text", ["open notepad", "remind me how to use excel", "play that video"])
def test_not_reminders(text):
    from kiwi.assistant import parse_reminder

    assert parse_reminder(text, NOW) is None


def test_a_reminder_fires_once(tmp_path):
    from kiwi.assistant import Reminders

    r = Reminders(tmp_path / "r.db")
    r.add(NOW, "call Ravi")
    assert r.take_due(NOW.timestamp() - 1) == []
    assert r.take_due(NOW.timestamp() + 1) == ["call Ravi"]
    assert r.take_due(NOW.timestamp() + 1) == []


ICS = b"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:test
BEGIN:VEVENT
UID:1
DTSTART:20261217T093400Z
DTEND:20261217T100000Z
SUMMARY:Standup
END:VEVENT
BEGIN:VEVENT
UID:2
DTSTART:20261210T113000Z
DTEND:20261210T120000Z
RRULE:FREQ=WEEKLY
SUMMARY:Demo
END:VEVENT
END:VCALENDAR
"""


def test_whats_my_day_like(monkeypatch, tmp_path):
    from kiwi.assistant import Assistant, Calendar, Reminders

    monkeypatch.setenv("KIWI_CALENDAR_URL", "https://example.test/cal.ics")
    a = Assistant(Reminders(tmp_path / "r.db"), Calendar(fetch=lambda url: ICS))
    reply = a.answer("What's my day like?", now=NOW)
    assert "2 things today" in reply and "3:04 PM, Standup" in reply and "5:00 PM, Demo" in reply


def test_she_mentions_a_meeting_once_when_it_is_close(monkeypatch):
    from kiwi.assistant import Calendar

    monkeypatch.setenv("KIWI_CALENDAR_URL", "https://example.test/cal.ics")
    c = Calendar(fetch=lambda url: ICS)
    assert c.due_soon(NOW) == []
    close = NOW.replace(hour=14, minute=59)
    assert c.due_soon(close) == ["Sir, Standup starts in 5 minutes."]
    assert c.due_soon(close) == []


def test_no_calendar_link_is_explained(monkeypatch, tmp_path):
    from kiwi.assistant import Assistant, Reminders

    monkeypatch.setenv("KIWI_CALENDAR_URL", "")
    assert "KIWI_CALENDAR_URL" in Assistant(Reminders(tmp_path / "r.db")).answer("what's on my calendar today", now=NOW)


def test_calendar_links_must_be_https(monkeypatch):
    from kiwi.assistant import calendar_urls

    monkeypatch.setenv("KIWI_CALENDAR_URL", "file:///C:/x.ics, http://plain/x.ics, webcal://ok.test/a.ics")
    assert calendar_urls() == ["https://ok.test/a.ics"]


def test_finding_files(tmp_path):
    from kiwi.assistant import find_files

    (tmp_path / "work").mkdir()
    (tmp_path / "work" / "Q3 budget final.xlsx").write_text("x")
    (tmp_path / "holiday.jpg").write_text("x")
    assert [p.name for p in find_files("budget", [tmp_path])] == ["Q3 budget final.xlsx"]
    assert find_files("unicorn", [tmp_path]) == []


@pytest.mark.parametrize("text", ["open notepad", "play lo-fi music", "find a good restaurant on google maps"])
def test_ordinary_requests_go_to_the_model(text, tmp_path):
    from kiwi.assistant import Assistant, Reminders

    assert Assistant(Reminders(tmp_path / "r.db")).answer(text, now=NOW) is None
