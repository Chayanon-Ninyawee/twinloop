"""Live progress and typing while a task runs."""

import asyncio
import contextlib
import io
from pathlib import Path

import pytest
from claude_agent_sdk import (AssistantMessage, ResultMessage, StreamEvent, TextBlock, ToolResultBlock, ToolUseBlock,
                              UserMessage)
from prompt_toolkit.application import create_app_session, get_app
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from tests.test_claude_sdk_engine import _hook_input, unpack
from twinloop.engines.claude_sdk import ClaudeSDKEngine
from twinloop.engines.fake import FakeEngine, Say, Think, UseTool, Wait
from twinloop.events import ApprovalNeeded, MessageRead, ThinkingDelta, ToolRequest, ToolResult, Usage
from twinloop.folds import Folds
from twinloop.gate import PermissionGate
from twinloop.inputs import INTERRUPT, Cmd, PromptInput
from twinloop.render import Renderer
from twinloop.runs import Runs
from twinloop.session import run_task
from twinloop.ui import Repl
from twinloop.viewer import Screen

ASKS = {"command": "git commit -qm hi"}


# -- the SDK engine ------------------------------------------------------------------

def _res(**kw):
    base = dict(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1, session_id="s1",
                usage={"input_tokens": 10, "output_tokens": 1})
    return ResultMessage(**{**base, **kw})


class LoopClient:
    """Acts like the CLI: messages that arrive during a tool step are read
    with its results; ones that arrive later start another turn."""

    reports = True       # says which messages a turn covers
    miss = False         # the message misses the turn it was sent in
    silent = False       # ... and no other turn ever starts
    late = False         # names messages taken in partway only on the result
    all: list["LoopClient"] = []

    def __init__(self, options):
        self.options, self.inbox, self.got = options, [], []
        self._q: asyncio.Queue = asyncio.Queue()
        self.interrupted = asyncio.Event()
        self.closed = False
        self.all.append(self)

    async def __aenter__(self):
        self.loop_task = asyncio.create_task(self._main())
        return self

    async def __aexit__(self, *a):
        self.closed = True
        self.loop_task.cancel()
        return False

    async def interrupt(self):
        self.interrupted.set()

    async def query(self, prompt):
        msg = await unpack(prompt)
        self.got.append(msg[0])
        self.inbox.append(msg)

    async def _main(self):
        while True:
            while not self.inbox:
                await asyncio.sleep(0.005)
            await self._turn()
            if self.silent:
                return

    def _uuids(self, ids):
        return dict(user_message_uuid=ids[-1], user_message_uuids=list(ids)) if self.reports else {}

    async def _turn(self):
        text, uid = self.inbox.pop(0)
        ids = [uid]
        if text == "follow":
            await self._q.put(AssistantMessage(content=[TextBlock("followed")], model="m", **self._uuids(ids)))
            await self._q.put(_res(**self._uuids(ids)))
            return
        inp = {"command": "ls"}
        await self._q.put(AssistantMessage(content=[ToolUseBlock("tu_1", "Bash", inp)], model="m", **self._uuids(ids)))
        await self.options.hooks["PreToolUse"][0].hooks[0](_hook_input("Bash", inp), "tu_1", None)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.interrupted.wait(), LoopClient.tool_seconds)
        if self.interrupted.is_set():
            self.interrupted.clear()
            await self._q.put(_res(subtype="error_during_execution", is_error=True, user_message_uuids=[]))
            return
        await self._q.put(UserMessage(content=[ToolResultBlock("tu_1", "out", False)]))
        if not self.miss:
            ids += [u for _, u in self.inbox]
            self.inbox.clear()
        if self.late:
            await self._q.put(StreamEvent(uuid="u", session_id="s1", event={"type": "message_start"}))
        await self._q.put(AssistantMessage(content=[TextBlock("ok")], model="m",
                                           **({} if self.late else self._uuids(ids))))
        await self._q.put(_res(**self._uuids(ids)))

    tool_seconds = 0.05

    async def receive_response(self):
        while True:
            m = await self._q.get()
            yield m
            if isinstance(m, ResultMessage):
                return


def sdk(project, log, **attrs):
    client = type("Client", (LoopClient,), {"all": [], **attrs})
    eng = ClaudeSDKEngine(PermissionGate(project, log, approval_timeout=5), project, cli_path=Path("/x"),
                          client_factory=client)
    eng.order_wait = 0
    return eng, client


async def go(eng, log, *, when=ToolRequest, text="follow", act=None):
    """Run a task; at the first `when` event, send a message (and act)."""
    evs, sent = [], False
    async for ev in run_task(eng, "work", log):
        evs.append(ev)
        if isinstance(ev, when) and not sent:
            sent = True
            await asyncio.sleep(0.02)
            eng.add_message("id-1", text)
            if act:
                await act()
    return evs


async def test_message_is_read_with_the_tool_results_and_interrupts_nothing(project, log):
    eng, client = sdk(project, log)
    evs = await go(eng, log)
    kinds = [e.kind for e in evs if e.kind != "usage"]
    assert kinds == ["tool_request", "tool_result", "message_read", "text", "done"]
    assert [e.text for e in evs if isinstance(e, MessageRead)] == ["follow"]
    assert evs[-1].reason == "completed" and client.all[0].got == ["work", "follow"]
    assert not client.all[0].interrupted.is_set()
    await eng.close()


async def test_message_named_only_on_the_result_still_comes_before_the_reply(project, log):
    eng, client = sdk(project, log, late=True)
    evs = await go(eng, log)
    kinds = [e.kind for e in evs if e.kind != "usage"]
    assert kinds == ["tool_request", "tool_result", "message_read", "text", "done"]
    assert not eng._sent and not client.all[0].closed
    await eng.close()


async def test_message_shown_as_read_but_never_confirmed_is_given_back(project, log):
    eng, client = sdk(project, log, late=True, miss=True, silent=True)
    eng.follow_up_wait = 0.1
    evs = await asyncio.wait_for(go(eng, log), 5)
    kinds = [e.kind for e in evs if e.kind != "usage"]
    assert kinds == ["tool_request", "tool_result", "message_read", "text", "message_unread", "done"]
    repl = Repl(eng, log, Box([]), io.StringIO())
    repl._queue = [("id-1", "follow")]
    for ev in evs:
        if ev.kind in ("message_read", "message_unread"):
            await repl.handle(ev)
    repl._last_done = evs[-1]
    assert repl.take_queued() == "follow"  # it becomes the next task
    await eng.close()


async def test_message_that_missed_the_turn_gets_its_own_before_done(project, log):
    eng, client = sdk(project, log, miss=True)
    evs = await go(eng, log)
    assert [e.kind for e in evs].count("done") == 1 and evs[-1].reason == "completed"
    assert "followed" in [getattr(e, "text", "") for e in evs] and any(isinstance(e, MessageRead) for e in evs)
    assert [e for e in evs if isinstance(e, Usage)][-1].input_tokens == 20  # both turns count
    assert len(client.all) == 1 and not client.all[0].closed
    await eng.close()


async def test_message_the_cli_never_answers_doesnt_hang(project, log):
    eng, client = sdk(project, log, miss=True, silent=True)
    eng.follow_up_wait = 0.1
    evs = await asyncio.wait_for(go(eng, log), 5)
    assert evs[-1].reason == "completed" and not any(isinstance(e, MessageRead) for e in evs)
    client.silent = client.miss = False
    evs = await asyncio.wait_for(go(eng, log, when=ThinkingDelta), 5)  # works again, in a new client
    assert evs[-1].reason == "completed" and client.all[0].closed and len(client.all) == 2
    assert client.all[1].options.resume == "s1"
    await eng.close()


async def test_cancel_drops_a_sent_message_for_good(project, log):
    eng, client = sdk(project, log, tool_seconds=5)
    LoopClient.tool_seconds, before = 5, LoopClient.tool_seconds
    try:
        evs = await asyncio.wait_for(go(eng, log, act=lambda: _later(eng.cancel)), 5)
    finally:
        LoopClient.tool_seconds = before
    assert evs[-1].reason == "cancelled" and not any(isinstance(e, MessageRead) for e in evs)
    # The CLI would still start a turn for it: that client is gone.
    evs = await go(eng, log, when=ThinkingDelta)
    assert client.all[0].closed and client.all[1].got == ["work"] and evs[-1].reason == "completed"
    await eng.close()


async def _later(fn):
    await asyncio.sleep(0.03)
    await fn()


async def test_nothing_is_sent_when_the_cli_doesnt_report_uuids(project, log):
    eng, client = sdk(project, log, reports=False)
    evs = await go(eng, log)
    assert client.all[0].got == ["work"] and not any(isinstance(e, MessageRead) for e in evs)
    assert evs[-1].reason == "completed" and not client.all[0].closed
    await eng.close()


async def test_broken_send_never_changes_the_permission_decision(project, log):
    eng, client = sdk(project, log)
    eng._reports_uuids = True

    class Broken:
        async def query(self, prompt):
            raise RuntimeError("pipe closed")

    eng._client = Broken()
    eng._held = [("a", "x")]
    hook = eng.build_options(lambda ev: asyncio.sleep(0)).hooks["PreToolUse"][0].hooks[0]
    out = await hook(_hook_input("Read", {"file_path": "/etc/shadow/../../root/.ssh/id_rsa"}), "tu_1", None)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert eng._sent == {}


async def test_thinking_is_shown_but_never_logged(project, log):
    eng, _ = sdk(project, log)
    assert eng.build_options().thinking == {"type": "adaptive", "display": "summarized"}
    got = []

    async def emit(ev):
        got.append(ev)

    def delta(parent=None):
        return StreamEvent(uuid="u", session_id="s", parent_tool_use_id=parent, event={
            "type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "hmm"}})

    await eng._translate(delta(), emit)
    await eng._translate(delta("tu_sub"), emit)
    assert got == [ThinkingDelta("hmm")]
    fake = FakeEngine(PermissionGate(project, log), [Think("secret plan"), Say("done")])
    evs = [e async for e in run_task(fake, "x", log)]
    assert any(isinstance(e, ThinkingDelta) for e in evs)
    assert "thinking_delta" not in log.path.read_text() and "secret" not in log.path.read_text()


@pytest.mark.live
async def test_live_message_reaches_a_running_task(tmp_path):
    """Real CLI: a message sent during a tool call is read in the same task,
    the CLI reports its uuid, and the conversation goes on afterwards."""
    from twinloop.auth import preflight
    from twinloop.log import EventLog

    proj = tmp_path / "proj"
    proj.mkdir()
    log = EventLog(tmp_path / "logs")
    gate = PermissionGate(proj, log, approval_timeout=30, max_steps=5)
    eng = ClaudeSDKEngine(gate, proj, cli_path=preflight().cli_path, max_turns=5)
    evs, sent = [], False
    try:
        async for ev in run_task(eng, "Use the Bash tool once to run exactly: sleep 4  Then reply with one word: done", log):
            evs.append(ev)
            if isinstance(ev, ApprovalNeeded):
                ev.approve()
            if isinstance(ev, ToolRequest) and not sent:
                sent = True
                await asyncio.sleep(1)
                eng.add_message("5b0c3f5e-6a53-4a39-9d0e-2f0a8f1c7d11", "Also put the word PINEAPPLE in your reply.")
        print("\n".join(f"{e.kind}: {e}" for e in evs))
        kinds = [e.kind for e in evs]
        assert sent and kinds.count("message_read") == 1 and "message_unread" not in kinds
        reply = next(i for i, e in enumerate(evs) if e.kind == "text" and "PINEAPPLE" in e.text)
        assert kinds.index("tool_result") < kinds.index("message_read") < reply  # your message, then the answer
        assert evs[-1].kind == "done" and evs[-1].reason == "completed"
        assert "PINEAPPLE" in " ".join(getattr(e, "text", "") for e in evs if e.kind == "text")
        after = [e async for e in run_task(eng, "Reply with one word: ok", log)]
        assert after[-1].reason == "completed" and not any(e.kind == "message_read" for e in after)
    finally:
        await eng.close()
        log.close()


@pytest.mark.live
async def test_live_thinking_text_arrives(tmp_path):
    """Real CLI: with our options the model's thinking comes as text."""
    from twinloop.auth import preflight
    from twinloop.log import EventLog

    log = EventLog(tmp_path / "logs")
    proj = tmp_path / "proj"
    proj.mkdir()
    eng = ClaudeSDKEngine(PermissionGate(proj, log), proj, cli_path=preflight().cli_path, max_turns=2)
    try:
        # Hard enough that the model does think (it skips that for easy ones).
        evs = [e async for e in run_task(
            eng, "Without tools: a 5x5 grid is tiled with 1x2 dominoes leaving exactly one cell empty. Which cells can "
                 "be the empty one, and how many tilings are there when it is a corner? Check your count a second way "
                 "before answering.", log)]
    finally:
        await eng.close()
        log.close()
    thought = "".join(e.text for e in evs if isinstance(e, ThinkingDelta))
    print(repr(thought[:300]), evs[-1])
    assert evs[-1].reason == "completed" and thought.strip()


# -- the live rows -------------------------------------------------------------------

def rows(r, w=60, h=20):
    return ["".join(t for _, t in row) for row in r.live_rows(w, h)]


def test_live_rows_show_thinking_tool_and_queue():
    r = Renderer(io.StringIO())
    assert rows(r) == []
    r.start_activity(hosted=True)
    assert "Working…" in rows(r)[-1]
    r.thinking_delta("")  # the CLI's "still thinking"
    assert "Thinking…" in rows(r)[-1] and len(rows(r)) == 2
    r.thinking_delta("one\ntwo\n**three** \x1b[2J\n\nfour\nfive\nsix\n")
    got = rows(r)
    assert got[1:6] == ["│ two", "│ three \\x1b[2J", "│ four", "│ five", "│ six"] and "Thinking…" in got[6]
    r.tool_request(ToolRequest("1", "Bash", {"command": "pytest -q"}))
    assert "│ four" in rows(r) and "Running Bash pytest -q…" in rows(r)[-1]  # it stays readable meanwhile
    r.tool_result(ToolResult("1", "ok"))
    r.thinking_delta("")
    assert "│ four" in rows(r) and "Thinking…" in rows(r)[-1]  # until there's new text
    r.thinking_delta("new")
    assert "│ new" in rows(r) and "│ four" not in rows(r)
    r.text_delta("Hello")
    assert "│ new" in rows(r) and "│ Hello" in rows(r) and "Working…" in rows(r)[-1]
    r.text("Hello")
    assert "│ new" in rows(r) and "│ Hello" not in rows(r)
    r.queued = ["first\nline", "b", "c", "d"]
    assert [x.strip() for x in rows(r)[-5:]] == ["you ↳ queued 1 of 4: first", "line", "you ↳ queued 2 of 4: b",
                                                   "you ↳ queued 3 of 4: c", "you ↳ queued 4 of 4: d"]
    r.text_delta("reply " * 200)
    assert len(rows(r, h=12)) <= 12 and all(len(x) <= 60 for x in rows(r))
    r.stop_activity()
    assert rows(r) == []


def test_queued_messages_are_shown_in_full():
    r = Renderer(io.StringIO())
    r.start_activity(hosted=True)
    words = [f"word{i}" for i in range(60)]
    r.queued = [" ".join(words), "short"]
    got = rows(r, w=50, h=30)
    assert " ".join(got).split()[-73:] == ["you", "↳", "queued", "1", "of", "2:", *words, "you", "↳", "queued", "2", "of", "2:", "short"] and all(len(x) <= 50 for x in got)
    small = rows(r, w=50, h=8)  # doesn't fit: says so, and the activity line stays
    assert len(small) <= 8 and "more lines (the agent" in small[-1] and any("Working…" in x for x in small)


def live(events):
    out = io.StringIO()
    r = Renderer(out)
    r.start_activity(hosted=True)
    for ev in events:
        (r.tool_request if isinstance(ev, ToolRequest) else r.tool_result)(ev)
    return r, out


def edit(i, path="a.md"):
    return ToolRequest(str(i), "Edit", {"file_path": path, "old_string": str(i), "new_string": "x"})


@pytest.mark.parametrize("parallel", [True, False])
def test_repeated_edits_become_one_line_with_a_count(parallel):
    asks, results = [edit(i) for i in range(3)], [ToolResult(str(i), f"updated, snippet {i}") for i in range(3)]
    evs = asks + results if parallel else [e for pair in zip(asks, results) for e in pair]
    r, out = live(evs)
    assert out.getvalue() == "" and rows(r)[0] == "⏺ Edit  a.md  ×3"
    r.tool_request(edit(9, "b.md"))  # another file: the first line is final
    assert out.getvalue() == "⏺ Edit  a.md  ×3\n" and rows(r)[0] == "⏺ Edit  b.md"
    r.text("Done.")
    assert out.getvalue().split() == "⏺ Edit a.md ×3 ⏺ Edit b.md │ Done.".split()


def test_a_failed_edit_is_never_hidden_in_a_count():
    r, out = live([edit(0), ToolResult("0", "ok"), edit(1), ToolResult("1", "no match", is_error=True),
                   edit(2), ToolResult("2", "fine")])
    r.stop_activity()
    assert out.getvalue().splitlines() == ["⏺ Edit  a.md", "  │ ok", "⏺ Edit  a.md", "✗ │ no match",
                                           "⏺ Edit  a.md", "  │ fine"]


def test_repeated_commands_count_only_with_the_same_output():
    def sh(i, text):
        return [ToolRequest(str(i), "Bash", {"command": "make"}), ToolResult(str(i), text)]

    r, out = live(sh(0, "busy") + sh(1, "busy") + sh(2, "ready"))
    assert out.getvalue() == "⏺ Bash  make  ×2\n  │ busy\n"
    assert rows(r)[:2] == ["⏺ Bash  make", "  │ ready"]  # its output is on the screen right away
    r.line("next")
    assert out.getvalue().endswith("⏺ Bash  make\n  │ ready\nnext\n")


def test_repeats_in_a_continued_conversation_are_counted_too():
    from twinloop.transcript import Turn

    out = io.StringIO()
    evs = [edit(0), ToolResult("0", "ok"), edit(1), edit(2, "b.md"), edit(3, "b.md")]
    Renderer(out).transcript([Turn("t", evs, {"3": False})], "abcdefgh")
    assert [x for x in out.getvalue().splitlines() if "⏺" in x] == [
        "⏺ Edit  a.md  ×2", "⏺ Edit  b.md", "⏺ Edit  b.md  denied"]


# -- the Repl ------------------------------------------------------------------------

class Box:
    """A scripted input box: `during` is typed while a task runs."""

    commands_in_text = False
    busy_box = True

    def __init__(self, tasks, during=(), answers=()):
        self.tasks, self.during, self.answers = list(tasks), list(during), list(answers)
        self.back, self.typing, self.seen_waiting = [], False, False
        self.live, self.answer_now, self.open = None, False, False
        self._waiting = False

    waiting = property(lambda self: self._waiting)

    @waiting.setter
    def waiting(self, v):
        self._waiting = v
        self.seen_waiting |= v

    def composing(self):
        return self.typing

    def put_back(self, text):
        self.back.append(text)

    def print_above(self, put):
        return False

    async def read(self, prompt, kind):
        if kind == "task":
            return self.tasks.pop(0) if self.tasks else None
        if kind == "approval":
            assert not self.open  # one owner of the keyboard at a time
            return self.answers.pop(0)
        assert kind == "busy" and not self.open
        self.open = True
        try:
            await asyncio.sleep(0.02)
            if self.during:
                return self.during.pop(0)
            await asyncio.Event().wait()
        finally:
            self.open = False


async def play(project, log, box, script):
    gate = PermissionGate(project, log, approval_timeout=1)
    eng = FakeEngine(gate, script)
    out = io.StringIO()
    repl = Repl(eng, log, box, out, gate=gate)
    await asyncio.wait_for(repl.loop(), 10)
    return eng, out.getvalue(), repl


async def test_message_typed_during_a_task_reaches_it(project, log):
    eng, out, repl = await play(project, log, Box(["go"], ["also this"]),
                                [Wait(0.1), UseTool("Read", {"file_path": "a.py"}), Say("ok")])
    assert eng.history == ["go", "also this"] and len(repl.turns) == 1
    assert out.index("❯ also this") < out.index("completed")


async def test_unread_messages_become_the_next_task(project, log):
    eng, out, repl = await play(project, log, Box(["go"], ["one", "two"]), [Wait(0.15), Say("ok")])
    assert eng.history == ["go", "one\n\ntwo"] and [t.task for t in repl.turns] == ["go", "one\n\ntwo"]
    assert repl.r.queued == []


async def test_cancel_puts_queued_messages_back_in_the_box(project, log):
    box = Box(["go"], ["one", INTERRUPT])
    eng, out, _ = await play(project, log, box, [Wait(5), Say("ok")])
    assert eng.history == ["go"] and box.back == ["one"] and "back in the box" in out


async def test_commands_while_running(project, log):
    box = Box(["go"], [Cmd(":undo"), Cmd(":new"), Cmd(":perms"), Cmd(":q"), None])
    eng, out, _ = await play(project, log, box, [Wait(0.4), Say("ok")])
    assert ":undo: not while a task is running" in out and ":new: not while" in out
    assert "this session" in out and "cancels it and quits" in out and "completed" in out
    eng, out, repl = await play(project, log, Box(["go", "never"], [Cmd(":q!")]), [Wait(5)])
    assert eng.history == ["go"] and "bye" in out


async def test_approval_waits_until_the_user_stops_typing(project, log):
    box = Box(["go"], answers=["y"])
    box.typing = True

    async def tab():
        while not box.waiting:
            await asyncio.sleep(0.01)
        assert box.answers == ["y"]  # not answered while typing
        box.answer_now = True

    t = asyncio.ensure_future(tab())
    eng, out, _ = await play(project, log, box, [UseTool("Bash", dict(ASKS)), Say("ok")])
    await t
    assert eng.executed and box.seen_waiting and not box.waiting


async def test_approval_nobody_hands_the_keyboard_to_is_denied(project, log):
    box = Box(["go"], answers=["y"])
    box.typing = True  # and never stops
    eng, out, _ = await play(project, log, box, [UseTool("Bash", dict(ASKS)), Say("ok")])
    assert not eng.executed and "denied" in out


# -- the real box --------------------------------------------------------------------

@pytest.fixture
def box(tmp_path):
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        yield PromptInput(model_names=lambda: [], toolbar=lambda: "", history_file=tmp_path / "history"), pipe


async def opened(b, kind):
    t = asyncio.ensure_future(b.read("❯ ", kind))
    app = b.approvals.app if kind == "approval" else b.tasks.app
    while not app.is_running:
        await asyncio.sleep(0.005)
    await asyncio.sleep(0.02)
    return t


async def closed(t):
    t.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await t


async def test_draft_survives_the_box_closing(box):
    b, pipe = box
    t = await opened(b, "busy")
    pipe.send_text("half a thou")
    await asyncio.sleep(0.05)
    assert b.composing()
    await closed(t)
    t = await opened(b, "task")
    pipe.send_text("ght\x13")  # Ctrl+S
    assert await asyncio.wait_for(t, 2) == "half a thought"


async def test_put_back_goes_before_the_draft(box):
    b, pipe = box
    t = await opened(b, "busy")
    pipe.send_text("draft")
    await asyncio.sleep(0.05)
    await closed(t)
    b.put_back("queued")
    t = await opened(b, "task")
    pipe.send_text("\x13")
    assert await asyncio.wait_for(t, 2) == "queued\n\ndraft"


async def test_tab_answers_only_while_an_approval_waits(box):
    b, pipe = box
    t = await opened(b, "busy")
    pipe.send_text("yes a\t")
    await asyncio.sleep(0.05)
    assert not b.answer_now
    b.waiting = True
    pipe.send_text("\t")
    await asyncio.sleep(0.05)
    assert b.answer_now and b.tasks.default_buffer.text.startswith("yes a")
    await closed(t)


async def test_keys_meant_for_the_box_dont_answer_an_approval(box):
    b, pipe = box
    t = await opened(b, "busy")
    pipe.send_text("x")
    await asyncio.sleep(0.05)
    await closed(t)
    t = await opened(b, "approval")
    pipe.send_text("y")  # typed right as the question appeared
    await asyncio.sleep(0.05)
    assert not t.done()
    await asyncio.sleep(0.3)
    pipe.send_text("n")
    assert await asyncio.wait_for(t, 2) == "n"


async def test_output_goes_above_an_open_box_only(box):
    b, pipe = box
    ran = []
    assert b.print_above(lambda: ran.append(1)) is False and ran == []
    b.live = lambda w, h: [[("activity", "Working")], [("queued", "x")]]
    t = await opened(b, "busy")
    assert b.print_above(lambda: ran.append(1)) is True and ran == [1]
    assert "".join(x for _, x in b._live_text()) == "Working\nx"
    pipe.send_text("\x03")
    assert await asyncio.wait_for(t, 2) is INTERRUPT


@pytest.mark.parametrize("first", ["approval", "reason", "question", "drop", "viewer"])
async def test_a_prompt_that_ends_leaves_the_other_its_app(box, first):
    """prompt_toolkit has one slot for the running app. If it's emptied while
    the box is open, each redraw builds a DummyApplication: 100% CPU."""
    b, _ = box
    if first == "viewer":
        b.view(Screen(Folds(), Runs()))
        one = asyncio.ensure_future(b._view())
        await asyncio.sleep(0.05)
        assert b._view_open and not one.done()
    else:
        session = {"approval": b.approvals, "reason": b.reasons, "question": b.questions, "drop": b.drops}[first]
        one = asyncio.ensure_future(b.read("? ", first))
        while not session.app.is_running:
            await asyncio.sleep(0.005)
    seen = []
    b.live = lambda w, h: seen.append(get_app()) or [[("activity", "Working")]]
    b._viewer = None
    two = await opened(b, "busy")
    assert seen and all(app is b.tasks.app for app in seen)
    await closed(one)
    assert not two.done() and b.tasks.app.is_running
    seen.clear()
    await asyncio.sleep(0.3)  # it redraws every 0.1 s
    assert seen and all(app is b.tasks.app for app in seen)
    assert b.tasks.app.context.copy().run(get_app) is b.tasks.app
    await closed(two)


async def test_the_box_has_the_keyboard_after_an_approval_ran_out_of_time(project, log, tmp_path):
    """The approval's prompt waits for the terminal's answer before it lets go
    of the keyboard. A box opened before that would lose its keys."""
    class Terminal(DummyOutput):
        responds_to_cpr = True

        def get_rows_below_cursor_position(self):
            raise NotImplementedError  # as on Linux: it has to ask the terminal

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=Terminal()):
        b = PromptInput(model_names=lambda: [], toolbar=lambda: "", history_file=tmp_path / "history")
        repl = Repl(FakeEngine(PermissionGate(project, log), []), log, b, io.StringIO())
        over = asyncio.get_running_loop().create_future()
        asking = asyncio.ensure_future(repl.read_line("? ", "approval", abort=over))
        while not b.approvals.app.is_running:
            await asyncio.sleep(0.005)
        over.set_result(None)
        assert await asyncio.wait_for(asking, 5) is None
        t = await opened(b, "busy")
        await asyncio.sleep(1.2)  # longer than prompt_toolkit waits for that answer
        pipe.send_text("still here")
        await asyncio.sleep(0.1)
        assert b.tasks.default_buffer.text == "still here"
        await closed(t)
