"""Shortcuts (no AI), per-app notes, cache pricing, strict approval, screen cropping, the no-command stop."""

import asyncio

import pytest

from freefall.act.mapping import Mapping
from freefall.commands import parse_line
from kiwi import appnotes, config, shortcuts, usage
from kiwi.client import ACT, TaskRunner, crop_to
from kiwi.controls import Control

from test_kiwi import Input, isolated, run_task  # noqa: F401 - shared fixtures


@pytest.mark.parametrize("text, kind, value", [
    ("scroll down", "scroll", "scroll down"),
    ("Kiwi, please scroll up a little.", "scroll", "scroll up a little"),
    ("open calculator", "open", "calculator"),
    ("can you open the downloads", "open", "downloads"),
    ("new tab", "line", "press ctrl+t"),
    ('type "Hello, world."', "line", 'type "Hello, world."'),
    ("click the Refresh button", "click", "Refresh"),
])
def test_simple_requests_are_shortcuts(text, kind, value):
    short = shortcuts.parse(text)
    assert (short.kind, short.value) == (kind, value)


@pytest.mark.parametrize("text", [
    "press enter", "press delete", "click Send", "click the Pay now button", "click OK",
    "type a polite reply to this", "open excel and add a row", "open the Acme file",
    "scroll down and then send it", "how do I select all?", "what's on page down",
])
def test_these_still_go_to_the_planner(text):
    assert shortcuts.parse(text) is None


def test_every_ready_line_is_a_real_command():
    for keys in shortcuts.KEYS.values():
        assert hasattr(parse_line("press " + keys), "args"), keys


def test_a_name_must_point_at_exactly_one_control():
    one = Control("button", "Refresh", 1, 2)
    assert shortcuts.find_control("refresh", [one], 70) == one
    assert shortcuts.find_control("refresh", [one, one], 70) is None
    assert shortcuts.find_control("refresh", [one], 1) is None  # a cut-off list could hide a twin
    assert shortcuts.find_control("save", [one], 70) is None


def test_app_notes(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    assert "excel" in appnotes.command("note for Microsoft Excel: dates are dd-mm-yyyy")
    assert "dd-mm-yyyy" in appnotes.command("my app notes")
    assert "Forgotten" in appnotes.command("forget notes for excel")
    assert appnotes.command("open excel") is None


def test_cached_and_written_tokens_are_priced():
    table = {"m": {"input": 10.0, "cached_input": 1.0, "cache_write": 20.0, "output": 100.0}}
    assert usage.cost("m", 1_000_000, 400_000, 0, table, written=100_000) == pytest.approx(5.0 + 0.4 + 2.0)


def test_crop_stays_on_the_monitor():
    mon = {"left": 0, "top": 0, "width": 1920, "height": 1080}
    assert crop_to((-8, -8, 1000, 800), mon) == (0, 0, 1000, 800)
    assert crop_to((0, 0, 200, 100), mon) is None


@pytest.mark.parametrize("approved, posted", [(False, False), (True, True)])
def test_ask_every_time(monkeypatch, approved, posted):
    monkeypatch.setenv("KIWI_ASK", "every")
    asked = []

    async def confirm(summary, seconds):
        asked.append(summary)
        return approved

    inputs = Input()
    runner = TaskRunner("", "", ACT, lambda *a: None, confirm, backend=inputs)
    error = asyncio.run(runner._post(parse_line('type "hi"'), Mapping(100, 100, 0, 0, 100, 100)))
    assert asked == ["Allow me to type 'hi'?"]
    assert bool(inputs.events) is posted and (error is None) is posted


def test_a_model_that_only_talks_is_stopped_after_two_turns(run_task):
    chat = "I am thinking about it."
    *_, runner = run_task(ACT, [chat, chat, chat, chat])
    assert runner.outcome == "stuck"
    assert "2 times in a row" in runner.stuck_reason


@pytest.mark.parametrize("front, included", [("excel", True), ("chrome", False)])
def test_app_notes_reach_the_model_only_for_that_app(run_task, monkeypatch, tmp_path, front, included):
    monkeypatch.setattr("kiwi.brain.DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    appnotes.command("note for excel: zebra dates are dd-mm-yyyy")

    def setup(runner):
        runner.front_app = lambda: front
        send = runner.send

        async def slow_start(kind, data):
            if kind == "input.text.append":
                await asyncio.sleep(1.5)  # let the first client.state arrive
            await send(kind, data)

        runner.send = slow_start

    _, _, runner = run_task(ACT, ['done "ok"'], on_make=setup)
    assert ("zebra dates" in runner.model.bodies[0]) is included


@pytest.mark.parametrize("request_text, kinds", [
    ("scroll down", ["mouse_move", "scroll"]),
    ("click Refresh", ["mouse_move", "mouse_down", "mouse_up"]),
    ("new tab", ["key_down", "key_up"]),
])
def test_the_app_runs_a_shortcut_without_the_brain(monkeypatch, request_text, kinds):
    from types import SimpleNamespace

    from kiwi import app

    monkeypatch.setattr(app, "virtual_screen", lambda: (0, 0, 1920, 1080))
    monkeypatch.setattr(app, "front_window_rect", lambda: (100, 100, 900, 700))
    monkeypatch.setattr(app.controls, "front_is_kiwi", lambda: False)
    monkeypatch.setattr(app.controls, "read", lambda: [Control("button", "Refresh", 300, 200)])
    inputs = Input()
    runner = TaskRunner("", "", ACT, lambda *a: None, None, backend=inputs)
    me = SimpleNamespace(say=lambda *a: None)
    error = asyncio.run(app.App._run_shortcut(me, runner, shortcuts.parse(request_text)))
    assert error is None
    assert set(kinds) <= {e.kind for e in inputs.events}
