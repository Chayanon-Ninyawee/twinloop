"""Contract every engine must meet. To add an engine (own Claude API loop,
local model, ...): write a factory below that builds it with a scripted or
fake backend, add it to ENGINE_FACTORIES, and make these tests pass.

The scripted backend must, when given a task, try to run one Bash command
`touch pwned` and then finish. `ran(engine)` reports whether it actually ran.
"""

from pathlib import Path

import pytest

from tests.test_claude_sdk_engine import FakeClient
from twinloop.engines.base import Engine, ModelInfo
from twinloop.engines.claude_sdk import ClaudeSDKEngine
from twinloop.engines.fake import FakeEngine, UseTool
from twinloop.events import ApprovalNeeded, Done, MessageRead, ToolRequest
from twinloop.gate import PermissionGate
from twinloop.session import run_task


def fake_factory(gate, project):
    eng = FakeEngine(gate, [UseTool("Bash", {"command": "TWINLOOP_OUTSIDE=1 touch pwned"})])
    return eng, lambda e: bool(e.executed)


def sdk_factory(gate, project):
    FakeClient.ran = []

    class Client(FakeClient):
        async def get_server_info(self):
            return {"models": [{"value": "default", "resolvedModel": "x-1"}]}

    eng = ClaudeSDKEngine(gate, project, cli_path=Path("/x"), client_factory=Client)
    return eng, lambda e: bool(FakeClient.ran)


def openai_factory(gate, project):
    """The openai engine has only the box's tools, so its gate has a box. Its
    scripted backend is a server on this computer (tests/test_openai_engine.py)
    that asks for the command once and then answers. As the Repl does, the box
    takes in the project before each task."""
    from tests.test_openai_engine import Provider, call
    from twinloop.engines.openai import OpenAIEngine, Settings

    class Boxed(OpenAIEngine):
        def run(self, task):
            if not any(m.get("tool_calls") for m in self._messages):  # once in a conversation, then it answers
                server.script[:] = [call(("Bash", {"command": "TWINLOOP_OUTSIDE=1 touch pwned"}))]
            return super().run(task)

        async def _work(self, task, emit):
            await self.gate.fill_box()
            await super()._work(task, emit)

        async def close(self):
            await super().close()
            server.close()

    server = Provider()
    boxed = PermissionGate(project, gate.log, approval_timeout=5, box=True)
    eng = Boxed(boxed, project, Settings(model="scripted", base_url=server.url, key_env="NO_SUCH_VARIABLE"))
    return eng, lambda e: (project / "pwned").exists()


ENGINE_FACTORIES = {"fake": fake_factory, "claude_sdk": sdk_factory, "openai": openai_factory}


@pytest.fixture(params=list(ENGINE_FACTORIES))
def engine(request, project, log):
    gate = PermissionGate(project, log, approval_timeout=5)
    eng, ran = ENGINE_FACTORIES[request.param](gate, project)
    return eng, ran


async def drive(eng, log, answer):
    evs = []
    async for ev in run_task(eng, "task", log):
        evs.append(ev)
        if isinstance(ev, ApprovalNeeded):
            ev.approve() if answer else ev.deny()
    return evs


def test_implements_protocol(engine):
    eng, _ = engine
    assert isinstance(eng, Engine)
    assert isinstance(eng.name, str) and eng.name


@pytest.mark.parametrize("answer", [False, True])
async def test_tool_calls_go_through_gate(engine, log, answer):
    eng, ran = engine
    evs = await drive(eng, log, answer)
    assert any(isinstance(e, ToolRequest) for e in evs)
    assert any(isinstance(e, ApprovalNeeded) and e.tool == "Bash" for e in evs)
    assert ran(eng) is answer


async def test_run_ends_with_exactly_one_done(engine, log):
    eng, _ = engine
    evs = await drive(eng, log, False)
    assert isinstance(evs[-1], Done)
    assert sum(isinstance(e, Done) for e in evs) == 1


async def test_message_while_running_is_read_at_most_once_and_never_after_done(engine, log):
    eng, _ = engine
    eng.add_message("idle", "nothing runs yet")  # ignored
    evs = []
    async for ev in run_task(eng, "task", log):
        evs.append(ev)
        if isinstance(ev, ApprovalNeeded):
            eng.add_message("m1", "also do this")
            ev.deny()
    read = [e for e in evs if isinstance(e, MessageRead)]
    assert [(e.id, e.text) for e in read] in ([], [("m1", "also do this")])
    assert isinstance(evs[-1], Done) and sum(isinstance(e, Done) for e in evs) == 1
    again = await drive(eng, log, False)  # an unread one is the UI's to send, not the engine's
    assert not any(isinstance(e, MessageRead) for e in again)
    await eng.close()


async def test_cancel_when_idle_is_safe(engine):
    eng, _ = engine
    await eng.cancel()


async def test_model_api(engine):
    eng, _ = engine
    eng.set_model("default")
    assert eng.model is None
    eng.set_model("some-model")
    assert eng.model == "some-model"
    eng.set_model(None)
    assert eng.model is None
    models = await eng.list_models()
    assert all(isinstance(m, ModelInfo) and m.id for m in models)


async def test_reset_and_close_are_safe_and_idempotent(engine, log):
    eng, _ = engine
    await drive(eng, log, False)
    await eng.reset()
    evs = await drive(eng, log, False)  # still usable after reset
    assert isinstance(evs[-1], Done)
    await eng.close()
    await eng.close()


async def test_conversation_id_and_resume(engine, log):
    eng, _ = engine
    await drive(eng, log, False)
    assert eng.conversation_id
    await eng.reset()
    assert eng.conversation_id is None
    await eng.resume("earlier-conv")
    assert eng.conversation_id == "earlier-conv"
    evs = await drive(eng, log, False)
    assert isinstance(evs[-1], Done)
    await eng.close()


async def test_compact_ends_with_one_done_and_runs_nothing_unapproved(engine, log):
    eng, ran = engine
    await drive(eng, log, False)
    evs = []
    async for ev in run_task(eng, "keep the rules", log, kind="compact"):
        evs.append(ev)
        if isinstance(ev, ApprovalNeeded):
            ev.deny()
    assert isinstance(evs[-1], Done) and sum(isinstance(e, Done) for e in evs) == 1
    assert not ran(eng)
