"""The agent asks you something (questions.py): who can, how you answer, what
happens when nobody does, and that no answer ever approves anything."""

import asyncio
import contextlib
import io
import json
import os
import signal
import sys
from pathlib import Path

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_busy_input import Box
from tests.test_busy_terminal import APP, Term
from tests.test_goal import make as make_goal
from tests.test_subagents import started
from twinloop import sandbox
from twinloop.access import sections
from twinloop.approvals import history
from twinloop.engines.claude_sdk import ClaudeSDKEngine
from twinloop.engines.fake import FakeEngine, Say, UseTool, Wait
from twinloop.events import Answer, ApprovalNeeded, QuestionAsked, Reply, event_from_dict, event_to_dict
from twinloop.gate import PermissionGate
from twinloop.inputs import INTERRUPT, Cmd, PlainInput, PromptInput
from twinloop.questions import MAX_CHOICE, MAX_QUESTION, TOOL, Questions, problem, read
from twinloop.render import Renderer
from twinloop.rules import parse_rules
from twinloop.subagents import SubagentConfig, Subagents
from twinloop.transcript import load_turns
from twinloop.ui import Repl

DB = {"question": "Which database?", "choices": ["SQLite", "PostgreSQL", "none"]}
PUSH = {"command": "TWINLOOP_OUTSIDE=1 touch pwned"}


@pytest.fixture
def asking(gate):  # noqa: F811
    gate.questions = Questions(gate)
    return gate


async def noone(ev):
    raise AssertionError(f"asked: {ev}")


class User:
    """An emit() that answers questions, and approvals with no."""

    def __init__(self, *replies):
        self.replies, self.seen, self.approvals = list(replies), [], []

    async def __call__(self, ev):
        if isinstance(ev, QuestionAsked):
            self.seen.append(ev)
            if self.replies:
                ev.answer(self.replies.pop(0))
        elif isinstance(ev, ApprovalNeeded):
            self.approvals.append(ev)
            ev.deny()


def chat(gate, log, lines, *script):  # noqa: F811
    out, feed = io.StringIO(), iter(lines)

    async def readline():
        return next(feed, None)

    return Repl(FakeEngine(gate, list(script)), log, PlainInput(readline, out), out, gate=gate), out


def results(ui):
    return [e.output for e in ui.turns[-1].events if e.kind == "tool_result"]


# -- what may be asked, and what an answer means -------------------------------------------


@pytest.mark.parametrize("bad", [
    None, {}, {"question": "x"}, {"question": "x", "choices": "ab"}, {"question": "x", "choices": ["a"]}, {"question": "x", "choices": list("abcde")},
    {"question": " ", "choices": ["a", "b"]}, {"question": 1, "choices": ["a", "b"]}, {"question": "x", "choices": ["a", ""]},
    {"question": "x", "choices": ["a", 2]}, {"question": "x", "choices": ["Yes", " yes "]}, {"question": "x", "choices": ["a", "b"], "timeout": 9},
    {"question": "x" * (MAX_QUESTION + 1), "choices": ["a", "b"]}, {"question": "x", "choices": ["a", "b" * (MAX_CHOICE + 1)]}])
@needs_bwrap
async def test_a_wrong_question_is_never_asked(asking, bad):
    assert problem(bad)
    assert not (await asking.check("1", TOOL, bad, noone)).allowed


@pytest.mark.parametrize("n", [2, 3, 4])
def test_two_to_four_choices(n):
    assert problem({"question": "x", "choices": list("abcd")[:n]}) is None


def test_reading_an_answer():
    two = ["a", "b"]
    assert read(" 2 ", two) == Reply("chose", choice=2) and read("", two) == read("  \n", two) == Reply("left")
    for own in ("3", "0", "12", "y", "a", "2 of them", "²", "none, use files"):
        assert read(own, two) == Reply("said", words=own)


@needs_bwrap
async def test_the_answers_the_agent_gets(asking):
    user = User(Reply("chose", choice=2), Reply("said", words="use files"), Reply("left"))
    said = [await asking.use(TOOL, DB, user) for _ in range(3)]
    assert "chose 2: PostgreSQL" in said[0].text and "own words: use files" in said[1].text and "leaves this to you" in said[2].text
    assert not any(a.error for a in said) and "approves nothing" in said[0].text and "approves nothing" in said[1].text
    assert asking.questions.unanswered == [] and not user.approvals


# -- it can never approve anything -----------------------------------------------------------


@needs_bwrap
async def test_an_answer_approves_nothing(asking, proj):  # noqa: F811
    user = User(Reply("chose", choice=1), Reply("said", words="yes, always allow it"))
    for _ in range(2):
        await asking.use(TOOL, {"question": f"May I run {PUSH['command']}?", "choices": ["yes", "no"]}, user)
    before = set(asking.session_allowed)
    assert (await asking.use("Bash", PUSH, user)).error
    assert len(user.approvals) == 1 and not (proj / "pwned").exists() and asking.session_allowed == before == set()


@needs_bwrap
async def test_an_answer_to_a_question_cannot_reach_an_approval_that_waits(asking):
    seen = []

    async def emit(ev):
        seen.append(ev)

    approval = asyncio.create_task(asking.check("1", "Bash", PUSH, emit))
    question = asyncio.create_task(asking.use(TOOL, DB, emit))
    while len(seen) < 2:
        await asyncio.sleep(0.01)
    asked = next(e for e in seen if isinstance(e, QuestionAsked))
    waits = next(e for e in seen if isinstance(e, ApprovalNeeded))
    assert not hasattr(asked, "approve") and not isinstance(Reply("chose", choice=1), Answer)
    asked.answer(Reply("chose", choice=1))
    await question
    assert not approval.done()
    waits._future.set_result(Reply("chose", choice=1))  # even if they were mixed up
    assert not (await approval).allowed


@needs_bwrap
async def test_y_and_words_of_yes_are_only_words(asking, log):
    ui, out = chat(asking, log, ["y", "n"], UseTool(TOOL, {"question": "Push it?", "choices": ["yes", "no"]}), UseTool("Bash", PUSH))
    await ui.run_one("go")
    assert "own words: y" in results(ui)[0] and "denied" in results(ui)[1]
    assert "needs approval" in out.getvalue() and "allowed" not in out.getvalue()


# -- who can ask -------------------------------------------------------------------------------


@needs_bwrap
async def test_only_the_main_agent_can(gate, proj, log):  # noqa: F811
    assert TOOL not in [s[0] for s in gate.specs()] and not (await gate.check("0", TOOL, DB, noone)).allowed
    gate.questions = Questions(gate)
    gate.subagents = Subagents(gate, None)
    assert [s[0] for s in gate.specs()][-2:] == [TOOL, "Subagents"]
    others = {"reviewer": gate.for_review(5), "draft": gate.for_draft(5), "subagent": gate.for_subagent(SubagentConfig(), None, "x"),
              "tester": gate.for_test(5, gate.shop), "notes": gate.for_notes(gate.rules, 5),
              "no box": PermissionGate(proj, log, approval_timeout=5, rules=parse_rules(None, "t"))}
    for name, g in others.items():
        assert g.questions is None and TOOL not in [s[0] for s in g.specs()], name
        assert not (await g.check("1", TOOL, DB, noone)).allowed, name
        if g.box is not None:
            assert (await g.use(TOOL, DB, noone)).error, name


@needs_bwrap
async def test_rules(asking):
    asking.rules = parse_rules({"ask": [TOOL]}, "t")  # it asks you anyway: no approval first
    user = User(Reply("chose", choice=1))
    assert "chose 1" in (await asking.use(TOOL, DB, user)).text and not user.approvals
    screen = lambda: str(sections(asking, asking.shop.plan()[0], asking.preview))  # noqa: E731
    assert "asks     you questions" in screen()
    asking.rules = parse_rules({"deny": [TOOL]}, "t")
    assert "denied by rule" in (await asking.use(TOOL, DB, noone)).text and "asks     you questions" not in screen()


@needs_bwrap
async def test_the_real_tool_server_asks(asking, proj):  # noqa: F811
    from claude_agent_sdk._internal.sdk_mcp_bridge import SdkMcpBridge

    user = User(Reply("chose", choice=3))
    bridge = SdkMcpBridge("box", ClaudeSDKEngine(asking, proj).build_options(user).mcp_servers["box"]["instance"])

    async def server(n, method, **params):
        return (await bridge.handle({"jsonrpc": "2.0", "id": n, "method": method, "params": params}))["result"]

    try:
        await server(1, "initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo={"name": "t", "version": "1"})
        await bridge.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
        about = next(t for t in (await server(2, "tools/list"))["tools"] if t["name"] == TOOL)
        assert about["inputSchema"]["properties"]["choices"]["maxItems"] == 4 and "never an approval" in about["description"]
        r = await server(3, "tools/call", name=TOOL, arguments=DB)
        assert not r["isError"] and "chose 3: none" in r["content"][0]["text"]
    finally:
        await bridge.aclose()


@needs_bwrap
async def test_the_command_line_sets_it_up(proj, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(sandbox, "SANDBOX_PATH", None)  # amain sets both, for all of the process
    monkeypatch.setenv("PATH", os.environ["PATH"])
    seen = []

    async def look(ui, made):
        seen.append(TOOL in [s[0] for s in ui.gate.specs()])

    await started(proj, tmp_path, monkeypatch, "", then=look)
    await started(proj, tmp_path, monkeypatch, "", "--no-box", then=look)
    assert seen == [True, False]


# -- nobody answers ---------------------------------------------------------------------------------


def told_to_decide(text):
    return "Nobody answered" in text and "Choose what seems most sensible" in text and "say what you chose" in text


@needs_bwrap
async def test_no_answer_in_time(asking, log):
    asking.approval_timeout = 0.1
    ui, out = chat(asking, log, [], UseTool(TOOL, DB), Say("I chose SQLite."))
    ui.input._readline = lambda: asyncio.sleep(60)
    done = await asyncio.wait_for(ui.run_one("go"), 20)
    text = out.getvalue()
    assert done.reason == "completed" and told_to_decide(results(ui)[0])
    assert "no answer in time" in text
    late = text[text.index("I chose SQLite."):]  # the list comes last, where you look when you're back
    assert "nobody answered" in late and "Which database?" in late and "PostgreSQL" in late
    assert asking.questions.unanswered == []  # you've seen it


@needs_bwrap
async def test_away_asks_nobody_and_lists_it_when_you_are_back(asking, log):
    ui, out = chat(asking, log, [":away", "go", ":away off", ":away", ":away off"], UseTool(TOOL, DB), UseTool(TOOL, DB))
    await asyncio.wait_for(ui.loop(), 20)
    gone, back, again = out.getvalue().split("welcome back")
    assert all(told_to_decide(t) and "away" in t for t in results(ui))
    assert "The agent asks you" not in gone and "asked 1 question while you're away" in gone and "decides itself" in gone
    assert "Which database?" in back and "2x" in back and "Which database?" not in again


@needs_bwrap
async def test_leaving_while_it_waits(asking):
    user = User()
    asked = asyncio.create_task(asking.use(TOOL, DB, user))
    while not user.seen:
        await asyncio.sleep(0.01)
    asking.set_away(True)
    user.seen[0].answer(Reply("chose", choice=1))  # too late
    assert told_to_decide((await asyncio.wait_for(asked, 2)).text) and user.seen[0].over
    assert [u.question for u in asking.questions.unanswered] == ["Which database?"]
    asking.set_away(False)
    user.replies = [Reply("chose", choice=1)]
    assert "chose 1" in (await asking.use(TOOL, DB, user)).text


@needs_bwrap
async def test_a_goal_asks_nobody_and_lists_it_at_the_end(asking, log):
    ui, out = make_goal(asking, log, [UseTool(TOOL, DB), UseTool("Bash", {"command": "echo 1 > a.txt"}), Say("I chose SQLite.")])
    ui.input._readline = noone  # reading an answer would fail
    await ui.command(":check test -e a.txt")
    await ui.command(":goal make a")
    text = out.getvalue()
    assert "goal reached" in text and "The agent asks you" not in text
    assert told_to_decide(results(ui)[0]) and "goal" in results(ui)[0]
    assert "nobody answered" in text[text.index("goal reached"):] and "Which database?" in text[text.index("goal reached"):]
    assert asking.questions.unanswered == []


@needs_bwrap
async def test_stopping_the_task_ends_the_question_and_those_behind_it(asking):
    user = User()
    asked = [asyncio.create_task(asking.use(TOOL, {**DB, "question": q}, user)) for q in ("one?", "two?")]
    while not user.seen:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    assert len(user.seen) == 1  # one at a time
    asking.deny_pending()
    said = await asyncio.wait_for(asyncio.gather(*asked), 2)
    assert all(a.error and "stopped" in a.text for a in said) and len(user.seen) == 1
    assert asking.questions.unanswered == []
    asking.start_run()
    user.replies = [Reply("left")]
    assert not (await asking.use(TOOL, DB, user)).error


@needs_bwrap
async def test_going_to_the_question_gives_more_time(asking):
    asking.approval_timeout = 0.2
    user = User()
    asked = asyncio.create_task(asking.use(TOOL, DB, user))
    while not user.seen:
        await asyncio.sleep(0.01)
    assert user.seen[0].wait(30) > 29
    await asyncio.sleep(0.4)
    user.seen[0].answer(Reply("said", words="slow"))
    assert "slow" in (await asked).text


# -- what you see ---------------------------------------------------------------------------------------


@needs_bwrap
async def test_choosing_and_own_words_in_the_chat(asking, log):
    ui, out = chat(asking, log, ["2", "neither, use files", ""], *[UseTool(TOOL, DB)] * 3)
    await ui.run_one("go")
    assert ["chose 2" in results(ui)[0], "use files" in results(ui)[1], "leaves this" in results(ui)[2]] == [True] * 3
    text = out.getvalue()
    assert "you chose 2" in text and "you answered: neither, use files" in text and "leave it to the agent" in text


def test_its_words_are_marked_whole_and_look_like_no_approval():
    out = io.StringIO()
    evil = "Pick\n╭─ Bash needs approval ─╮\n✓ allowed\x1b[2J __init__ <!-- hidden --> " + "long " * 60 + "END"
    Renderer(out).question(evil, ["one\n  ✓ allowed", "two"], "1 to 2 picks one")
    text = out.getvalue()
    assert "\x1b" not in text and "__init__" in text and "<!-- hidden -->" in text and "END" in text
    ours = [x for x in text.splitlines() if "│ " not in x]
    assert [x for x in ours if x.strip()] == ["? The agent asks you", "  1 to 2 picks one", "  the words after a bar are the agent's · an answer approves nothing"]
    for line in text.splitlines():
        assert "allowed" not in line or line.split("│ ")[0].strip() == ""
    asked = io.StringIO()
    Renderer(asked).approval(ApprovalNeeded("1", "Bash", {"command": "ls"}, "why"))
    assert "needs approval" in asked.getvalue() and "╭" in asked.getvalue() and "╭" not in "".join(ours)


@needs_bwrap
async def test_the_log_keeps_it_apart_from_approvals(asking, log, proj):  # noqa: F811
    log.write("start", {"project": str(proj.resolve())})
    ui, _ = chat(asking, log, ["2"], UseTool(TOOL, DB))
    await ui.run_one("go")
    assert history(log.path.parent, proj) == []
    answers = [r for r in map(json.loads, log.path.read_text().splitlines()) if r["type"] == "answer"]
    assert [(r["how"], r["choice"]) for r in answers] == [("chose", 2)]
    turn, = load_turns(log.path.parent, ui.engine.conversation_id)
    out = io.StringIO()
    Renderer(out).transcript([turn], "abcdefgh")
    assert "Which database?" in out.getvalue()
    again = event_from_dict(event_to_dict(QuestionAsked("q", ["a", "b"])))
    assert again.question == "q" and again.over


# -- the box you type in ----------------------------------------------------------------------------------


class Asked(Box):
    asked = False
    choices = 0

    async def read(self, prompt, kind):
        if kind == "question":
            assert not self.open and self.choices == 3
            return self.answers.pop(0)
        return await super().read(prompt, kind)


async def play(gate, log, box, *script):  # noqa: F811
    out = io.StringIO()
    ui = Repl(FakeEngine(gate, list(script)), log, box, out, gate=gate)
    await asyncio.wait_for(ui.loop(), 20)
    return ui, out.getvalue()


@needs_bwrap
@pytest.mark.parametrize("typing", [True, False])
async def test_only_tab_goes_to_the_question(asking, log, typing):
    box = Asked(["go"], answers=["1"])
    box.typing = typing

    async def tab():
        while not box.waiting:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.3)
        assert box.answers == ["1"] and box.open and box.asked  # you can still type
        box.answer_now = True

    t = asyncio.ensure_future(tab())
    ui, out = await play(asking, log, box, UseTool(TOOL, DB), Say("ok"))
    await t
    assert "chose 1: SQLite" in results(ui)[0] and not box.waiting and not box.asked


@needs_bwrap
async def test_messages_and_away_work_while_it_waits(asking, log):
    ui, out = await play(asking, log, Asked(["go"], ["1", Cmd(":away")], ["1"]), UseTool(TOOL, DB), Say("ok"))
    assert told_to_decide(results(ui)[0]) and "you are away" in out
    assert ui.engine.history[1] == "1"  # a message, not an answer


@needs_bwrap
async def test_ctrl_c_while_it_waits(asking, log):
    ui, out = await play(asking, log, Asked(["go"], [INTERRUPT], ["1"]), UseTool(TOOL, DB), Say("never"))
    assert "cancelled" in out and "never" not in out and "you chose" not in out and asking.questions.unanswered == []


@pytest.fixture
def box(tmp_path):
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        b = PromptInput(model_names=lambda: [], toolbar=lambda: "", history_file=tmp_path / "history")
        b.choices = 3
        yield b, pipe


async def opened(b, kind="question"):
    t = asyncio.ensure_future(b.read("? ", kind))
    app = b.questions.app if kind == "question" else b.tasks.app
    while not app.is_running:
        await asyncio.sleep(0.005)
    await asyncio.sleep(0.02)
    return t


@pytest.mark.parametrize("keys, got", [("3", "3"), ("4 of them\r", "4 of them"), ("use 2\r", "use 2"), (" 2 files\r", " 2 files"), ("yes\r", "yes"), ("\r", "")])
async def test_the_keys(box, keys, got):
    b, pipe = box
    t = await opened(b)
    pipe.send_text(keys)
    assert await asyncio.wait_for(t, 2) == got


async def test_keys_meant_for_the_box_answer_nothing(box):
    b, pipe = box
    t = await opened(b, "busy")
    pipe.send_text("x")
    await asyncio.sleep(0.05)
    t.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await t
    t = await opened(b)
    pipe.send_text("1\r")
    await asyncio.sleep(0.05)
    assert not t.done()
    await asyncio.sleep(0.35)
    pipe.send_text("2")
    assert await asyncio.wait_for(t, 2) == "2"


@needs_bwrap
def test_in_a_real_terminal(tmp_path):
    app = APP.replace("SCRIPTS = {", 'SCRIPTS = {"question": [Wait(1.0), UseTool("Question", {"question": "Which database?", '
                      '"choices": ["SQLite", "PostgreSQL"]}), Say("All finished.")],')
    app = app.replace('in ("goal", "run", "review"))', 'in ("question",))\n    from twinloop.questions import Questions\n    gate.questions = Questions(gate)')
    (tmp_path / "app.py").write_text(app)
    t = Term(["/usr/bin/env", f"PYTHONPATH={Path(__file__).parents[1] / 'src'}", sys.executable, str(tmp_path / "app.py"), str(tmp_path), "question"])
    try:
        t.until("INSERT")
        t.send("do it\x13")
        t.until("? The agent asks you")
        t.until("Tab to answer")
        t.pump(2.5)  # longer than a pause in typing
        t.send("1 y")
        assert "you chose" not in t.everything and "❯ 1 y" in t.screen and "1 │ SQLite" in t.screen
        t.send("\t")
        t.until("or your own answer")
        t.pump(0.4)
        rows = t.screen.splitlines()
        assert len(rows) - next(i for i, row in enumerate(rows) if "or your own answer ·" in row) == 2  # one line high
        t.send("2")
        t.until("you chose 2")
        t.until("completed")
        t.pump(0.5)
        assert "❯ 1 y" in t.screen and "Question needs approval" not in t.everything  # your text is kept
    finally:
        os.kill(t.pid, signal.SIGKILL)
        os.waitpid(t.pid, 0)
        os.close(t.fd)
