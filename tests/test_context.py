"""Context between tasks: one long-lived SDK client per conversation."""

import asyncio
import io
from pathlib import Path

from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock

from tests.test_claude_sdk_engine import unpack
from twinloop.engines.claude_sdk import ClaudeSDKEngine
from twinloop.engines.fake import FakeEngine, Say
from twinloop.events import Done, Error, Text
from twinloop.gate import PermissionGate
from twinloop.inputs import PlainInput
from twinloop.session import run_task
from twinloop.ui import Repl


def result(**kw):
    base = dict(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1, session_id="s1")
    base.update(kw)
    return ResultMessage(**base)


class ChatClient:
    """Fake CLI that remembers prompts within one client (= one conversation)."""

    instances: list["ChatClient"] = []

    def __init__(self, options):
        self.options = options
        self.model = options.model
        self.prompts: list[str] = []
        self.model_calls: list[str | None] = []
        self._q: asyncio.Queue = asyncio.Queue()
        self.interrupted = False
        self.closed = False
        ChatClient.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        self.closed = True
        return False

    async def set_model(self, model):
        self.model_calls.append(model)
        self.model = model

    async def interrupt(self):
        self.interrupted = True

    async def query(self, prompt):
        prompt, _ = await unpack(prompt)
        self.prompts.append(prompt)
        asyncio.get_running_loop().create_task(self._play(prompt))

    async def _play(self, prompt):
        if prompt == "slow":
            await self._q.put(AssistantMessage(content=[TextBlock("working")], model=self.model or "m-default"))
            while not self.interrupted:
                await asyncio.sleep(0.01)
            self.interrupted = False
            await self._q.put(result(subtype="error_during_execution", is_error=True))
            return
        if prompt == "die":
            raise_later = RuntimeError("cli died")
            await self._q.put(raise_later)
            return
        seen = " | ".join(self.prompts)
        await self._q.put(AssistantMessage(content=[TextBlock(f"history: {seen}")], model=self.model or "m-default"))
        await self._q.put(result())

    async def receive_response(self):
        while True:
            m = await self._q.get()
            if isinstance(m, Exception):
                raise m
            yield m
            if isinstance(m, ResultMessage):
                return


def engine(project, log, **kw):
    ChatClient.instances = []
    gate = PermissionGate(project, log, approval_timeout=5)
    return ClaudeSDKEngine(gate, project, cli_path=Path("/x"), client_factory=ChatClient, **kw)


async def texts(eng, task, log):
    evs = [e async for e in run_task(eng, task, log)]
    return [e.text for e in evs if isinstance(e, Text)], evs[-1]


async def test_tasks_share_one_conversation(project, log):
    eng = engine(project, log)
    t1, d1 = await texts(eng, "first", log)
    t2, d2 = await texts(eng, "second", log)
    assert t2 == ["history: first | second"]
    assert len(ChatClient.instances) == 1
    assert d1.reason == d2.reason == "completed"
    await eng.close()
    assert ChatClient.instances[0].closed


async def test_reset_starts_fresh_conversation(project, log):
    eng = engine(project, log)
    await texts(eng, "first", log)
    await eng.reset()
    assert ChatClient.instances[0].closed
    t, _ = await texts(eng, "second", log)
    assert t == ["history: second"]
    assert ChatClient.instances[1].options.resume is None  # :new really starts fresh
    assert len(ChatClient.instances) == 2
    await eng.close()


async def test_model_switch_applies_to_live_session(project, log):
    eng = engine(project, log, model="opus")
    _, d1 = await texts(eng, "a", log)
    eng.set_model("haiku")
    _, d2 = await texts(eng, "b", log)
    eng.set_model("haiku")
    await texts(eng, "c", log)
    client = ChatClient.instances[0]
    assert len(ChatClient.instances) == 1  # context kept across the switch
    assert client.model_calls == ["haiku"]  # only called when it changes
    assert d1.model == "opus" and d2.model == "haiku"
    eng.set_model("default")
    _, d3 = await texts(eng, "d", log)
    assert client.model_calls == ["haiku", None] and d3.model == "m-default"
    await eng.close()


async def test_cancel_then_continue_same_conversation(project, log):
    eng = engine(project, log)
    await texts(eng, "first", log)
    evs = []
    async for ev in run_task(eng, "slow", log):
        evs.append(ev)
        if isinstance(ev, Text):
            await eng.cancel()
    assert evs[-1].reason == "cancelled"
    t, d = await texts(eng, "third", log)
    assert d.reason == "completed"
    assert t == ["history: first | slow | third"]
    assert len(ChatClient.instances) == 1
    await eng.close()


async def test_session_crash_reports_error_then_recovers(project, log):
    eng = engine(project, log)
    await texts(eng, "first", log)
    evs = [e async for e in run_task(eng, "die", log)]
    assert any(isinstance(e, Error) and "cli died" in e.message for e in evs)
    assert isinstance(evs[-1], Done) and evs[-1].reason == "error"
    t, d = await texts(eng, "after", log)  # new client resumes the same conversation
    assert d.reason == "completed"
    assert len(ChatClient.instances) == 2
    assert ChatClient.instances[1].options.resume == "s1"
    await eng.close()


async def test_reset_and_close_when_idle_are_safe(project, log):
    eng = engine(project, log)
    await eng.reset()
    await eng.close()
    await eng.close()
    assert ChatClient.instances == []


def scripted(lines):
    it = iter(lines)

    async def readline():
        try:
            return next(it) + "\n"
        except StopIteration:
            return None

    return readline


async def test_repl_new_command_resets_engine_and_counter(project, log):
    eng = FakeEngine(PermissionGate(project, log), [Say("hi")])
    out = io.StringIO()
    repl = Repl(eng, log, PlainInput(scripted(["one", "two"]), out), out)
    await repl.loop()
    assert eng.history == ["one", "two"] and repl.context_tasks == 2
    assert "2 tasks in context" in repl.toolbar()
    repl2 = Repl(eng, log, PlainInput(scripted([":new", "three"]), out), out)
    await repl2.loop()
    assert eng.history == ["three"]
    assert "previous context cleared" in out.getvalue()


async def test_resume_passes_session_id_to_new_client(project, log):
    eng = engine(project, log)
    await eng.resume("old-session")
    await texts(eng, "hi", log)
    assert ChatClient.instances[0].options.resume == "old-session"
    assert eng.conversation_id == "s1"  # whatever the CLI reports
    await eng.close()
    assert eng.conversation_id == "s1"  # close keeps it; reset clears it
