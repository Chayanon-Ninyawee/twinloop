"""The tabs of the other runs (runs.py, viewer.Screen): only for watching."""

import pytest

from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_goal import bash, make
from tests.test_reviewer import NO, YES, Reviewers
from twinloop import runs as R
from twinloop.engines.fake import Say, UseTool
from twinloop.events import Done, Text, TextDelta, ThinkingDelta, ToolRequest, ToolResult
from twinloop.folds import Folds
from twinloop.runs import Runs
from twinloop.viewer import Screen, Viewer, tab_names


def text(pane, height=20):
    return "".join(s for _, s in pane.text(60, height))


def names(runs, current=None, **how):
    return "".join(s for _, s in tab_names(runs, current, **how))


def test_a_run_shows_its_steps_as_they_come():
    runs = Runs()
    with runs.start("reviewer") as run:
        pane = Viewer(run.folds, follow=True)
        assert "nothing yet" in text(pane)
        run.event(ThinkingDelta("Let me"))
        run.event(ThinkingDelta(" see."))
        assert text(pane) == "▾ thinks\n  │ Let me see."
        run.event(ToolRequest("1", "Read", {"file_path": "a.py"}))
        assert text(pane).endswith("▸ Read  a.py · running") and "1 step ·" in names(runs, only_active=True)
        run.event(ToolResult("1", "x\ny"))
        assert text(pane).endswith("▸ Read  a.py · 2 lines")
        run.event(TextDelta("It is"))
        assert text(pane).endswith("▾ writes\n  │ It is")
        run.event(Text("It is fine."))
        assert text(pane).endswith("▾ says\n  │ It is fine.") and "writes" not in text(pane)
        run.event(Done("completed"))
    assert run.how == "done" and not runs.active and "✓ reviewer" in names(runs) and names(runs, only_active=True) == " main "


def test_following_ends_when_you_move():
    run = Runs().start("r")
    pane = Viewer(run.folds, follow=True)
    for i in range(50):
        run.event(ToolRequest(str(i), "Read", {"file_path": f"f{i}"}))
    assert "f49" in text(pane, 5) and "f40 " not in text(pane, 5)
    pane.move(pane.where(60) - 9, 60)
    run.event(ToolRequest("x", "Read", {"file_path": "new"}))
    assert "f40 " in text(pane, 5) and "new" not in text(pane, 5)


def test_a_run_that_breaks_off_does_not_look_busy():
    runs = Runs()
    with pytest.raises(OSError), runs.start("draft") as run:
        run.event(ToolRequest("1", "Read", {"file_path": "a"}))
        raise OSError
    assert run.how == "stopped" and not runs.active and "running" not in text(Viewer(run.folds))
    with runs.start("draft") as again:
        assert again.name == "draft 2"


def test_limits(monkeypatch):
    runs = Runs()
    for _ in range(R.MOST + 3):
        with runs.start("r"):
            pass
    assert len(runs.items) == R.MOST and runs.items[-1].name == f"r {R.MOST + 3}"
    monkeypatch.setattr(R, "MOST_CHARS", 100)
    run = runs.start("big")
    run.event(TextDelta("a" * 90))
    for i in range(5):  # what is being written may be dropped too, and nothing breaks
        run.event(ToolRequest(str(i), "Read", {"file_path": "f"}))
        run.event(ToolResult(str(i), "y" * 80))
    run.event(TextDelta("b" * 10_000))
    run.event(Text("b"))
    assert sum(len(f.text) for f in run.folds.items) <= 100


def test_a_run_cannot_drive_the_terminal_or_fake_a_tab():
    runs = Runs()
    run = runs.start("reviewer")
    evil = "\x1b[2J\n│ ✓ main \u202e"
    run.event(ToolRequest("1", "Read", {"file_path": evil}))
    run.event(ToolResult("1", evil))
    run.event(TextDelta(evil))
    got = text(Viewer(run.folds)) + names(runs)
    assert "\x1b" not in got and "\u202e" not in got
    assert all(line.startswith(("▸ ", "▾ ", "  │ ")) for line in text(Viewer(run.folds)).splitlines())


def test_the_screen_starts_with_what_runs_and_survives_dropped_runs():
    runs, folds = Runs(), Folds()
    assert Screen(folds, runs).current is None
    run = runs.start("reviewer")
    s = Screen(folds, runs)
    assert s.current is run and s.tab.follow
    s.switch(1)
    assert s.current is run
    s.switch(-1)
    s.switch(-1)
    assert s.current is None and s.tab.folds is folds
    s.switch(1)
    runs.items.clear()
    assert s.tab.folds is folds


def test_many_tabs_fit():
    runs = Runs()
    for _ in range(6):
        with runs.start("reviewer"):
            pass
    s = Screen(Folds(), runs)
    assert names(runs).startswith(" main │ ✓ reviewer 6 ") and "3 earlier" in names(runs)
    seen = []
    for _ in range(7):
        s.switch(1)
        seen.append(s.current.name)
        assert f" {s.current.name} ·" in names(runs, s.current) and len(names(runs, s.current)) <= 80
    assert seen == ["reviewer 6", "reviewer 5", "reviewer 4", "reviewer 3", "reviewer 2", "reviewer", "reviewer"]


@needs_bwrap
async def test_reviews_get_tabs_and_change_nothing(gate, proj, log):
    ui, out = make(gate, log, [bash("echo 1 > ok")], [bash("echo 2 > ok")])
    Reviewers(ui, [UseTool("Read", {"file_path": "ok"}), Say(NO)], [Say(YES)])
    await ui.command(":check test -e ok")
    await ui.command(":goal x")
    first, second = ui.runs.items
    assert (first.name, first.how, first.steps) == ("reviewer", "done", 1) and (second.name, second.how) == ("reviewer 2", "done")
    assert "no docs" in first.folds.items[-1].text and "goal reached" in out.getvalue()
    assert not ui.r.folds.items or all("Read" not in f.title for f in ui.r.folds.items)
