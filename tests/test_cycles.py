"""The Cycles view's record: cycles, steps and notes with timestamps. No models, no input."""

from kiwi import cycles


def test_each_brain_turn_is_a_cycle_with_its_steps_and_notes():
    t = cycles.start("open the ledger", "drive")
    t.new_cycle(100.0)
    a = t.start_step("open \"Excel\"", "open", 100.5)
    t.finish_step(a, True, None, 101.0)
    b = t.start_step("click 10 20", "click", 101.2)
    t.finish_step(b, False, "bad_command: no_frame_mapping", 101.4)
    t.note("say", "Opening the ledger, Sir.", 100.6)
    t.new_cycle(102.0)
    c = t.start_step("done \"ok\"", "done", 102.1)
    t.finish_step(c, True, None, 102.2)
    t.finish("done", 102.3)

    assert [cy.n for cy in t.cycles] == [1, 2]
    first, second = t.cycles
    assert first.t_end == 102.0 and second.t_end == 102.3
    assert [s.status for s in first.steps] == ["ok", "failed"]
    assert first.status() == "failed"
    assert second.status() == "ok"
    assert first.notes[0].kind == "say" and first.notes[0].t == 100.6
    assert t.outcome == "done" and t.ended == 102.3


def test_a_step_blocked_by_the_user_list_is_marked_refused():
    t = cycles.start("type something", "drive")
    t.new_cycle(1.0)
    s = t.start_step("type \"hi\"", "type", 1.1)
    t.finish_step(s, False, "that app is on the user's blocked list; do not use it, tell the user instead", 1.2)
    assert s.status == "refused"
    assert t.cycles[0].status() == "refused"


def test_stopping_is_recorded_as_stopped_not_failed():
    t = cycles.start("x", "drive")
    t.new_cycle(1.0)
    s = t.start_step("click 1 1", "click", 1.1)
    t.finish_step(s, False, "interrupted by the user", 1.3)
    assert s.status == "stopped"


def test_a_note_before_any_turn_still_gets_a_cycle():
    t = cycles.start("hello", "preview")
    t.note("say", "Hello, Sir.", 5.0)
    assert len(t.cycles) == 1 and t.cycles[0].status() == "note"


def test_snapshot_lists_newest_first_with_running_flag():
    old = cycles.start("first", "drive")
    old.finish("done", 2.0)
    new = cycles.start("second", "drive")
    new.new_cycle(3.0)
    snap = cycles.snapshot()
    assert snap["tasks"][0]["text"] == "second" and snap["tasks"][0]["running"] is True
    assert snap["tasks"][1]["text"] == "first" and snap["tasks"][1]["running"] is False
    assert snap["tasks"][0]["cycles"][0]["status"] == "running"
    assert "now" in snap
