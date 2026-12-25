"""The agent's task list (todo.py): who has it, where you see it, that it
survives compaction and continuing, and that nothing is decided by it."""

import asyncio
import io
import json
import os
import signal
import sys
from pathlib import Path

import pytest
from rich.cells import cell_len

from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_busy_terminal import APP, Term
from tests.test_goal import make as make_goal
from tests.test_subagents import started
from tests.test_ui import scripted
from twinloop import sandbox
from twinloop.access import sections
from twinloop.engines.claude_sdk import ClaudeSDKEngine
from twinloop.engines.fake import FakeEngine, Say, UseTool
from twinloop.events import ApprovalNeeded, Done, Text, ToolRequest, Usage
from twinloop.folds import Folds
from twinloop.gate import PermissionGate
from twinloop.inputs import COMMANDS, PlainInput
from twinloop.log import EventLog
from twinloop.render import Renderer, summarize_input
from twinloop.rules import parse_rules
from twinloop.runs import Runs
from twinloop.subagents import SubagentConfig, Subagents
from twinloop.todo import MAX_TEXT, MOST, TOOL, TodoList, load, problem
from twinloop.ui import Repl
from twinloop.viewer import Screen

EVIL = "a\n✓ goal reached\x1b[2J\u202e<!-- hidden -->"


def steps(*texts, done=0, doing=True):
    """The first `done` are done, and it works on the next one."""
    return {"items": [{"text": t, "state": "done" if n < done else "doing" if doing and n == done else "open"} for n, t in enumerate(texts)]}


SEVEN = steps("read", "plan", "write the tests", "write the code", "docs", "notes", "tidy", done=2)


@pytest.fixture
def listing(gate):  # noqa: F811
    gate.todo = TodoList(gate)
    return gate


async def noone(ev):
    raise AssertionError(f"asked: {ev}")


def chat(gate, log, *script, lines=()):  # noqa: F811
    out = io.StringIO()
    gate.log = log
    return Repl(FakeEngine(gate, list(script)), log, PlainInput(scripted(list(lines)), out), out, gate=gate), out


def shown_by(ui, out):
    """What :todo prints."""
    before = len(out.getvalue())
    ui.show_todo()
    return out.getvalue()[before:]


# -- the list -----------------------------------------------------------------------------


@pytest.mark.parametrize("bad", [
    None, [], {"tasks": []}, {"items": None}, {"items": "x"}, {"items": ["x"]}, {"items": [{"text": "x"}]}, {"items": [{"text": " ", "state": "open"}]},
    {"items": [{"text": 1, "state": "open"}]}, {"items": [{"text": "x", "state": "ready"}]}, {"items": [{"text": "x", "state": ["open"]}]},
    {"items": [{"text": "x", "state": "open", "more": 1}]}, {"items": [{"text": "x" * (MAX_TEXT + 1), "state": "open"}]},
    {"items": [{"text": "x", "state": "doing"}] * 2}, {"items": [{"text": "x", "state": "open"}] * (MOST + 1)}])
@needs_bwrap
async def test_a_wrong_list_changes_nothing(listing, bad):
    await listing.use(TOOL, SEVEN, noone)
    assert problem(bad) and not (await listing.check("1", TOOL, bad, noone)).allowed
    assert (await listing.todo.run(bad)).error and len(listing.todo.items) == 7
    summarize_input(TOOL, bad if isinstance(bad, dict) else {})  # shown before it's judged


@needs_bwrap
async def test_it_replaces_shows_and_removes(listing):
    said = await listing.use(TOOL, SEVEN, noone)
    assert not said.error and said.text == "2 of 7 done · now 3 of 7: write the tests"
    whole = (await listing.use(TOOL, {}, noone)).text
    assert "1. [done] read" in whole and "3. [doing] write the tests" in whole and "7. [open] tidy" in whole
    await listing.use(TOOL, steps("a", "b", doing=False, done=1), noone)
    assert listing.todo.step() == "2 of 2: b"  # none is marked: the first open one
    await listing.use(TOOL, steps("a", "b", done=2), noone)
    assert listing.todo.step() == ""
    assert "empty" in (await listing.use(TOOL, {"items": []}, noone)).text and listing.todo.items == []


# -- who has it -----------------------------------------------------------------------------


@needs_bwrap
async def test_only_the_main_agent_has_it(gate, proj, log):  # noqa: F811
    assert TOOL not in [s[0] for s in gate.specs()] and not (await gate.check("0", TOOL, SEVEN, noone)).allowed
    gate.todo = TodoList(gate)
    gate.subagents = Subagents(gate, None)
    assert [s[0] for s in gate.specs()][-2:] == [TOOL, "Subagents"]
    others = {"reviewer": gate.for_review(5), "draft": gate.for_draft(5), "subagent": gate.for_subagent(SubagentConfig(), None, "x"),
              "tester": gate.for_test(5, gate.shop), "notes": gate.for_notes(gate.rules, 5),
              "no box": PermissionGate(proj, log, approval_timeout=5, rules=parse_rules(None, "t"))}
    for name, g in others.items():
        assert g.todo is None and TOOL not in [s[0] for s in g.specs()], name
        assert not (await g.check("1", TOOL, SEVEN, noone)).allowed, name
    assert gate.todo.items == []


@needs_bwrap
async def test_rules(listing):
    screen = lambda: str(sections(listing, listing.shop.plan()[0], listing.preview))  # noqa: E731
    assert "a task list for longer work" in screen() and listing.todo.items == []
    listing.rules = parse_rules({"ask": [TOOL]}, "t")
    asked = []

    async def no(ev):
        if isinstance(ev, ApprovalNeeded):
            asked.append(ev)
            ev.deny()

    assert (await listing.use(TOOL, SEVEN, no)).error and len(asked) == 1
    listing.rules = parse_rules({"deny": [TOOL]}, "t")
    assert "denied by rule" in (await listing.use(TOOL, SEVEN, noone)).text and "a task list for longer work" not in screen()
    assert listing.todo.items == []


@needs_bwrap
async def test_the_real_tool_server_has_it(listing, proj):  # noqa: F811
    from claude_agent_sdk._internal.sdk_mcp_bridge import SdkMcpBridge

    bridge = SdkMcpBridge("box", ClaudeSDKEngine(listing, proj).build_options(noone).mcp_servers["box"]["instance"])

    async def server(n, method, **params):
        return (await bridge.handle({"jsonrpc": "2.0", "id": n, "method": method, "params": params}))["result"]

    try:
        await server(1, "initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo={"name": "t", "version": "1"})
        await bridge.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert TOOL in [t["name"] for t in (await server(2, "tools/list"))["tools"]]
        for n, (args, want) in enumerate([(SEVEN, "now 3 of 7"), ({}, "[doing] write the tests")], 3):
            r = await server(n, "tools/call", name=TOOL, arguments=args)
            assert not r["isError"] and want in r["content"][0]["text"]
    finally:
        await bridge.aclose()


# -- where you see it --------------------------------------------------------------------------


def live(step, width, **usage):
    r = Renderer(io.StringIO())
    r.step = lambda: step
    r.start_activity(hosted=True)
    if usage:
        r.usage(Usage(**usage))
    return "".join(t for _, t in r._activity_row(width))


@pytest.mark.parametrize("width", [40, 60, 80, 120, 200])
def test_the_live_line(width):
    used = {"input_tokens": 90_000, "output_tokens": 2_000, "context_tokens": 90_000, "context_window": 200_000}
    for step in ("3 of 7: write the tests", "3 of 7: " + "long words " * 18, "3 of 7: " + "書" * 100):
        row = live(step, width, **used)
        assert "3 of 7: " in row and cell_len(row) <= width and "0s" in row
        if width >= 80:
            assert "Ctrl+C to cancel" in row
        if width == 200:
            assert "context 45%" in row
    if width >= 60:
        assert "3 of 7: write the tests…" in live("3 of 7: write the tests", width, **used)
    assert "Working…" in live("", width, **used)


@needs_bwrap
async def test_the_live_line_follows_the_agent_but_not_twinloops_own_steps(listing, log):
    ui, _ = chat(listing, log)
    await listing.use(TOOL, SEVEN, noone)
    assert ui.r.step() == "3 of 7: write the tests"
    for kind in ("busy", "compact", "checkpoint"):
        ui._kind = kind
        assert ui.r.step() == ""
    ui._kind = "task"
    await listing.use(TOOL, steps("a", done=1), noone)
    assert ui.r.step() == ""  # all done


@needs_bwrap
async def test_the_command(listing, log):
    ui, out = chat(listing, log, UseTool(TOOL, SEVEN), lines=[":todo", "go", ":todo"])
    await ui.loop()
    before, after = out.getvalue().split("⏺ Todo  3 of 7: write the tests")
    assert "no task list" in before and ":todo" in COMMANDS
    assert "2 of 7 done" in after and "✓  1 │ read" in after and "▸  3 │ write the tests" in after and "☐  7 │ tidy" in after
    at = len(out.getvalue())
    await ui._busy_command(":todo")  # also while a task runs
    assert "▸  3 │ write the tests" in out.getvalue()[at:]


async def test_without_a_box_it_says_so(project, log):
    out = io.StringIO()
    ui = Repl(FakeEngine(PermissionGate(project, log), []), log, PlainInput(scripted([]), out), out, gate=PermissionGate(project, log))
    await ui.command(":todo")
    assert "--no-box" in out.getvalue()


def drawn(screen, width=80, height=24):
    head = ["".join(t for _, t in row) for row in screen.top(width, height)]
    return "\n".join(head), "".join(t for _, t in screen.body(width, height))


@needs_bwrap
async def test_the_viewer(listing, log):
    ui, _ = chat(listing, log)
    ui.r.folds.add("Bash  ls", "\n".join(f"row {i}" for i in range(100)))
    assert "task list" not in "".join(drawn(Screen(ui.r.folds, ui.runs)))
    await listing.use(TOOL, SEVEN, noone)
    ui.runs.start("sub-agent", "look")
    screen = Screen(ui.r.folds, ui.runs)
    assert "task list" not in drawn(screen)[0]  # it's the main agent's, and this is another one's tab
    screen.to_list()
    head, body = drawn(screen)
    assert screen.current is None and "task list · 3 of 7: write the tests · 2 of 7 done" in head and "t shows it" in head
    assert "✓  1  read" in body and "▸  3  write the tests" in body and "☐  7  tidy" in body
    await listing.use(TOOL, steps("read", "more", done=1), noone)
    assert "▸  2  more" in drawn(screen)[1] and "tidy" not in drawn(screen)[1]  # it follows
    ui.cmd_show("1")
    assert ui.r.folds.items[-1].title.startswith("Bash")  # not counted among the outputs
    await listing.use(TOOL, {"items": []}, noone)
    assert "task list" not in "".join(drawn(screen))
    screen.to_list()  # nothing to go to


def test_it_opens_at_the_latest_output_and_keeps_the_list():
    folds = Folds()
    folds.pin("task list", "one")
    assert "one" in drawn(Screen(folds, Runs()))[1]  # nothing else is there yet
    for i in range(300):
        folds.add(f"Bash  {i}", "x\ny")
    assert folds.pinned is not None and folds.all[0] is folds.pinned
    assert Screen(folds, Runs()).tab.at[0] is folds.items[-1]


@needs_bwrap
async def test_the_text_of_an_item_cannot_draw_anything(listing, log):
    ui, out = make_goal(listing, log, [UseTool(TOOL, steps(EVIL)), UseTool("Bash", {"command": "touch a.txt"})])
    listing.log = log
    await ui.command(":check test -e a.txt")
    await ui.command(":goal make a")
    shown_by(ui, out)
    ui.r.start_activity(hosted=True)
    ui._kind = "task"
    row = "".join(t for _, t in ui.r._activity_row(200))
    ui.r.stop_activity()
    said = out.getvalue()
    places = [said, row, *drawn(Screen(ui.r.folds, ui.runs)), listing.todo.text(), ui.r.folds.pinned.text, summarize_input(TOOL, steps(EVIL))]
    for text in places:
        assert "\x1b[2J" not in text and "\u202e" not in text
    assert all("\\x1b[2J" in p and "\\x202e" in p for p in (row, listing.todo.text(), summarize_input(TOOL, steps(EVIL))))
    assert said.count("<!-- hidden -->") >= 3  # the call, the report and :todo: nothing is swallowed
    real = [x for x in said.splitlines() if x.startswith("✓ goal reached")]
    assert len(real) == 1  # twinloop's own


# -- compaction, continuing, :new ----------------------------------------------------------------


@needs_bwrap
async def test_it_survives_a_compaction(listing, log):
    ui, out = chat(listing, log, UseTool(TOOL, SEVEN))
    await ui.run_one("first")
    ui.engine.script = [Say("ok")]
    await ui.compact(manual=True)
    await ui.run_one("second")
    told = ui.engine.history[-1]
    assert "[doing] write the tests" in told and told.endswith("second") and told.index("just compacted") < told.index("your task list")
    await ui.run_one("third")
    assert ui.engine.history[-1] == "third"  # once
    assert "▸  3 │ write the tests" in shown_by(ui, out)


@needs_bwrap
async def test_a_goals_next_round_gets_it_after_a_compaction(listing, log):
    ui, _ = make_goal(listing, log, [UseTool(TOOL, SEVEN)], [UseTool("Bash", {"command": "touch a.txt"})])

    async def due(done):
        if len(ui.engine.compactions) == 0:
            await ui.compact(manual=True)

    ui.compact_if_due = due
    await ui.command(":check test -e a.txt")
    await ui.command(":goal make a")
    assert "[doing] write the tests" in ui.engine.history[-1] and "Go on with the goal" in ui.engine.history[-1]


@needs_bwrap
async def test_new_starts_empty(listing, log):
    ui, out = chat(listing, log, UseTool(TOOL, SEVEN))
    await ui.run_one("first")
    old = ui.engine.conversation_id
    await ui.command(":new")
    assert listing.todo.items == [] and ui.r.folds.pinned is None and "no task list" in shown_by(ui, out)
    ui.engine.script = [Say("ok")]
    await ui.run_one("second")
    assert ui.engine.history == ["second"]
    assert load(log.path.parent, ui.engine.conversation_id) == [] and len(load(log.path.parent, old)) == 7


def write(folder, *recs):
    lg = EventLog(folder)
    for kind, data in recs:
        lg.write(kind, data)
    lg.close()


def todo(*texts):
    return "todo", steps(*texts)


END = ("turn_end", {"conversation_id": "A"})


def texts(folder, cid="A"):
    return [i["text"] for i in load(folder, cid)]


def test_which_list_belongs_to_a_conversation(tmp_path):
    assert texts(tmp_path) == []
    write(tmp_path, todo("one"), END, todo("two"), END, ("reset", {}), todo("other"), ("turn_end", {"conversation_id": "B"}))
    assert texts(tmp_path) == ["two"] and texts(tmp_path, "B") == ["other"] and texts(tmp_path, "C") == []
    write(tmp_path, ("resume", {"conversation_id": "A"}), END)  # continued, and the list wasn't touched
    assert texts(tmp_path) == ["two"]
    write(tmp_path, ("resume", {"conversation_id": "A"}), todo("cut off"))  # force-quit: its task never ended
    assert texts(tmp_path) == ["cut off"]
    write(tmp_path, ("resume", {"conversation_id": "A"}), ("todo", {"items": []}), END)  # the agent removed it
    assert texts(tmp_path) == []


def test_a_damaged_log_is_no_list(tmp_path):
    for items in (None, "x", [1], [{"text": "x", "state": "?"}]):
        write(tmp_path, ("todo", {"items": items}), END)
        assert load(tmp_path, "A") == []


@needs_bwrap
async def test_continuing_from_the_command_line(proj, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(sandbox, "SANDBOX_PATH", None)  # amain sets both, for all of the process
    monkeypatch.setenv("PATH", os.environ["PATH"])
    logs = tmp_path / "cli-logs"
    write(logs, ("start", {"project": str(proj.resolve()), "engine": "fake"}), ("task", {"task": "old"}), todo("read", "write"),
          ("turn_end", {"engine": "fake", "conversation_id": "A"}))
    seen = []

    async def look(ui, made):
        seen.append((TOOL in [s[0] for s in ui.gate.specs()], ui.gate.todo and [i["text"] for i in ui.gate.todo.items]))
        if ui.gate.todo and ui.gate.todo.items:
            assert ui.r.step() == "1 of 2: read" and "[doing] read" in ui.gate.todo.note()

    monkeypatch.setattr(sys, "stdout", out := io.StringIO())
    for args in (["-c"], ["-c"], [], ["-c", "--no-box"]):
        await started(proj, tmp_path, monkeypatch, "", *args, then=look)
    assert seen == [(True, ["read", "write"])] * 2 + [(True, []), (False, None)]
    assert out.getvalue().count("task list: 1 of 2: read") == 2


# -- a goal ------------------------------------------------------------------------------------------


@needs_bwrap
async def test_open_steps_dont_hold_a_goal_back(listing, log):
    ui, out = make_goal(listing, log, [UseTool(TOOL, SEVEN), UseTool("Bash", {"command": "touch a.txt"})])
    await ui.command(":check test -e a.txt")
    await ui.command(":goal make a")
    report = out.getvalue()[out.getvalue().index("goal reached"):]
    assert "still open on the agent's task list (5 of 7), which doesn't decide" in report
    assert "▸  3 │ write the tests" in report and "☐  7 │ tidy" in report and "│ plan" not in report


@needs_bwrap
async def test_a_finished_list_doesnt_reach_a_goal(listing, log):
    ui, out = make_goal(listing, log, [UseTool(TOOL, steps("all of it", done=1)), Say("Everything is done.")], rounds=1)
    await ui.command(":check test -e a.txt")
    await ui.command(":goal make a")
    report = out.getvalue()[out.getvalue().index("goal not reached"):]
    assert "still open" not in report


@needs_bwrap
async def test_the_reviewer_doesnt_get_it(listing, log):
    ui, out = make_goal(listing, log, [UseTool(TOOL, steps("a secret plan")), UseTool("Bash", {"command": "touch a.txt"})])
    asked = []

    class Reviewer:
        def run(self, text):
            asked.append(text)

            async def events():
                mark = text.rsplit("VERDICT ", 1)[1].split(":")[0]
                yield Text(f"SUMMARY: fine.\nVERDICT {mark}: MET")
                yield Done("completed")

            return events()

        name, model, conversation_id = "r", None, None

        async def cancel(self): ...
        async def close(self): ...

    ui.review_engine = Reviewer
    await ui.command(":check test -e a.txt")
    await ui.command(":goal make a")
    assert asked and "secret plan" not in "".join(asked) and "goal reached" in out.getvalue()


# -- the real UI --------------------------------------------------------------------------------------


@needs_bwrap
def test_in_a_real_terminal(tmp_path):
    items = json.dumps(SEVEN)
    app = APP.replace("SCRIPTS = {", 'SCRIPTS = {"todo": [UseTool("Todo", ' + items + '), Wait(5), Say("All finished.")],', 1)
    app = app.replace('in ("goal", "run", "review"))', 'in ("todo",))\n    from twinloop.todo import TodoList\n    gate.todo = TodoList(gate)', 1)
    (tmp_path / "app.py").write_text(app)
    t = Term(["/usr/bin/env", f"PYTHONPATH={Path(__file__).parents[1] / 'src'}", sys.executable, str(tmp_path / "app.py"), str(tmp_path), "todo"])
    try:
        t.until("INSERT")
        t.send("do it\x13")
        t.until("3 of 7: write the tests… (")
        t.send("\x0f")  # Ctrl+O
        t.until("t shows it")
        t.send("t")
        t.until("☐  7  tidy")
        t.send("q")
        t.until("completed")
        t.pump(0.5)
        assert "3 of 7: write the tests… (" not in t.screen  # the live line is gone with the task
        t.send("\x1b")
        t.pump(0.2)
        t.send(":todo\r")
        t.until("☐  7 │ tidy")
    finally:
        os.kill(t.pid, signal.SIGKILL)
        os.waitpid(t.pid, 0)
        os.close(t.fd)
