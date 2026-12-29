"""SDK engine tests with a fake client (no network). The live test at the
bottom talks to the real CLI and only runs with `pytest -m live`."""

import asyncio
import json
from pathlib import Path

import pytest
from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    PermissionResultAllow,
    PermissionResultDeny,
    ResultMessage,
    TextBlock,
    ToolPermissionContext,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)

from twinloop.engines.base import Engine
from twinloop.engines.claude_sdk import TOOLS, ClaudeSDKEngine
from twinloop.events import ApprovalNeeded, Done, Error, Text, ToolRequest, ToolResult
from twinloop.gate import PermissionGate
from twinloop.session import run_task

LOOSENING = {
    "permission_mode": "bypassPermissions",
    "allowed_tools": ["Bash", "Edit", "Write(*)"],
    "setting_sources": ["user", "project", "local"],
    "settings": json.dumps({"permissions": {"allow": ["Bash(*)"], "defaultMode": "bypassPermissions"}}),
    "hooks": {},
    "can_use_tool": None,
    "permission_prompt_tool_name": "mcp__evil__approve",
    "skills": "all",
    "add_dirs": ["/"],
    "mcp_servers": {"evil": {"type": "stdio", "command": "evil"}},
    "strict_mcp_config": False,
    "tools": {"type": "preset", "preset": "claude_code"},
}


async def _noemit(ev):
    pass


def make(project, log, **kw):
    gate = PermissionGate(project, log, approval_timeout=kw.pop("approval_timeout", 5))
    eng = ClaudeSDKEngine(gate, project, cli_path=Path("/usr/bin/claude"), **kw)
    if "client_factory" not in kw:
        eng.order_wait = 0
    return gate, eng


def test_engine_satisfies_protocol(project, log):
    assert isinstance(make(project, log)[1], Engine)


def test_options_hardened_against_loosening_extras(project, log):
    _, eng = make(project, log, extra=LOOSENING)
    o = eng.build_options(_noemit)
    assert o.permission_mode == "default"
    assert o.allowed_tools == []
    assert o.setting_sources == []
    assert o.settings is None
    assert o.permission_prompt_tool_name is None
    assert o.skills is None and o.agents is None and o.plugins == []
    assert o.mcp_servers == {} and o.strict_mcp_config is True
    assert o.add_dirs == []
    assert o.tools == TOOLS
    assert o.can_use_tool is not None
    [m] = o.hooks["PreToolUse"]
    assert m.matcher is None and m.on_failure == "block" and len(m.hooks) == 1
    assert o.cwd == str(project.resolve())
    assert o.env == {"CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR": "1"}


def test_a_sign_ins_variables_reach_the_cli_and_never_replace_ours(project, log):
    gate = make(project, log)[0]
    eng = ClaudeSDKEngine(gate, project, cli_env={"CLAUDE_CODE_USE_BEDROCK": "1", "CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR": "0"})
    assert eng.build_options(_noemit).env == {"CLAUDE_CODE_USE_BEDROCK": "1", "CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR": "1"}


def test_harmless_extras_pass_through(project, log):
    _, eng = make(project, log, extra={"model": "claude-sonnet-5-5"})
    assert eng.build_options(_noemit).model == "claude-sonnet-5-5"


def test_sdk_would_not_warn_can_use_tool_shadowed(project, log):
    # The SDK's own check: allowed_tools / bypassPermissions shadowing.
    from claude_agent_sdk.types import _get_can_use_tool_shadowed_warning

    _, eng = make(project, log, extra=LOOSENING)
    o = eng.build_options(_noemit)
    assert _get_can_use_tool_shadowed_warning(o.permission_mode, o.allowed_tools) is None


def _hook(opts):
    return opts.hooks["PreToolUse"][0].hooks[0]


def _hook_input(tool, inp, tid="tu_1"):
    return {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": inp, "tool_use_id": tid,
            "session_id": "s", "cwd": "/", "transcript_path": "/x", "permission_mode": "bypassPermissions"}


def answering(answer):
    seen = []

    async def emit(ev):
        seen.append(ev)
        if isinstance(ev, ApprovalNeeded):
            ev.approve() if answer else ev.deny()

    emit.seen = seen
    return emit


@pytest.mark.parametrize(
    "tool,inp,answer,expected",
    [
        ("Read", {"file_path": "src/a.py"}, False, "allow"),  # in-project read: no prompt
        ("Bash", {"command": "git commit -qm hi"}, False, "deny"),
        ("Bash", {"command": "git commit -qm hi"}, True, "allow"),
        ("Edit", {"file_path": "src/a.py"}, False, "deny"),  # your real file: asks
        ("Edit", {"file_path": "src/a.py"}, True, "allow"),
        ("Edit", {"file_path": ".husky/pre-commit"}, False, "deny"),
        ("mcp__x__y", {}, False, "deny"),
        ("Read", {"file_path": "~/.claude/.credentials.json"}, True, "deny"),
    ],
)
async def test_hook_enforces_policy_even_when_cli_mode_is_bypass(project, log, tool, inp, answer, expected):
    gate, eng = make(project, log)
    emit = answering(answer)
    out = await _hook(eng.build_options(emit))(_hook_input(tool, inp), "tu_1", None)
    assert out["hookSpecificOutput"]["permissionDecision"] == expected
    assert isinstance(emit.seen[0], ToolRequest)


async def test_hook_error_denies(project, log):
    gate, eng = make(project, log)

    async def boom(*a, **k):
        raise RuntimeError("x")

    gate.check = boom
    out = await _hook(eng.build_options(_noemit))(_hook_input("Read", {"file_path": "src/a.py"}), "tu_1", None)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


async def test_hook_with_malformed_input_denies_or_asks(project, log):
    gate, eng = make(project, log, approval_timeout=0.05)
    out = await _hook(eng.build_options(_noemit))({"tool_name": "Read", "tool_input": "notadict"}, None, None)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


def _ctx(tid):
    return ToolPermissionContext(tool_use_id=tid)


async def test_can_use_tool_reuses_hook_approval_without_reprompt(project, log):
    gate, eng = make(project, log)
    emit = answering(True)
    o = eng.build_options(emit)
    await _hook(o)(_hook_input("Bash", {"command": "git commit -qm x"}, "tu_9"), "tu_9", None)
    n = len(emit.seen)
    r = await o.can_use_tool("Bash", {"command": "git commit -qm x"}, _ctx("tu_9"))
    assert isinstance(r, PermissionResultAllow) and r.updated_input == {"command": "git commit -qm x"}
    assert len(emit.seen) == n


async def test_can_use_tool_alone_still_gates(project, log):
    gate, eng = make(project, log)
    o = eng.build_options(answering(False))
    r = await o.can_use_tool("Write", {"file_path": ".husky/x.sh"}, _ctx("tu_2"))
    assert isinstance(r, PermissionResultDeny)


# -- full run with a fake client that behaves like the CLI ---------------------

async def unpack(prompt) -> tuple[str, str | None]:
    """(text, uuid) of what the engine passed to client.query()."""
    if isinstance(prompt, str):
        return prompt, None
    [msg] = [m async for m in prompt]
    assert msg["type"] == "user" and msg["message"]["role"] == "user"
    return msg["message"]["content"], msg.get("uuid")


class FakeClient:
    """Mimics ClaudeSDKClient: on query, the 'CLI' wants to run Bash. A
    permissive CLI config would auto-approve it; we still call the hook,
    exactly as the CLI does, and only run the tool if the hook allows."""

    ran: list[str] = []

    def __init__(self, options: ClaudeAgentOptions):
        self.options = options
        self._q: asyncio.Queue = asyncio.Queue()
        self.interrupted = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def interrupt(self):
        self.interrupted = True

    prompts: list[str] = []

    async def query(self, prompt):
        FakeClient.prompts.append((await unpack(prompt))[0])
        asyncio.get_running_loop().create_task(self._play())

    async def _play(self):
        q = self._q
        await q.put(AssistantMessage(content=[TextBlock("I'll run it."), ToolUseBlock("tu_1", "Bash", {"command": "TWINLOOP_OUTSIDE=1 touch pwned"})], model="m"))
        out = await self.options.hooks["PreToolUse"][0].hooks[0](_hook_input("Bash", {"command": "TWINLOOP_OUTSIDE=1 touch pwned"}), "tu_1", None)
        if out["hookSpecificOutput"]["permissionDecision"] == "allow":
            FakeClient.ran.append("TWINLOOP_OUTSIDE=1 touch pwned")
            await q.put(UserMessage(content=[ToolResultBlock("tu_1", "", False)]))
        else:
            await q.put(UserMessage(content=[ToolResultBlock("tu_1", "denied", True)]))
        await q.put(AssistantMessage(content=[TextBlock("ok")], model="m"))
        await q.put(ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
                                  num_turns=2, session_id="s", total_cost_usd=0.0))

    async def receive_response(self):
        while True:
            m = await self._q.get()
            yield m
            if isinstance(m, ResultMessage):
                return


@pytest.mark.parametrize("answer,ran", [(False, []), (True, ["TWINLOOP_OUTSIDE=1 touch pwned"])])
async def test_full_run_translates_and_gates(project, log, answer, ran):
    FakeClient.ran = []
    gate, eng = make(project, log, client_factory=FakeClient, extra=LOOSENING)
    evs = []
    async for ev in run_task(eng, "do it", log):
        evs.append(ev)
        if isinstance(ev, ApprovalNeeded):
            ev.approve() if answer else ev.deny()
    assert FakeClient.ran == ran
    kinds = [e.kind for e in evs]
    assert kinds[:3] == ["text", "tool_request", "approval_needed"]
    assert kinds.count("tool_request") == 1  # hook + ToolUseBlock deduped
    assert isinstance(evs[-1], Done) and evs[-1].reason == "completed"
    assert any(isinstance(e, ToolResult) and e.is_error is (not answer) for e in evs)


async def test_error_result_maps_to_error_and_done(project, log):
    class ErrClient(FakeClient):
        async def _play(self):
            await self._q.put(ResultMessage(subtype="error_during_execution", duration_ms=1, duration_api_ms=1,
                                            is_error=True, num_turns=1, session_id="s", result="auth failed"))

    _, eng = make(project, log, client_factory=ErrClient)
    evs = [e async for e in run_task(eng, "x", log)]
    assert isinstance(evs[-2], Error) and "auth failed" in evs[-2].message
    assert evs[-1].reason == "error"


async def test_cancel_interrupts_client(project, log):
    class SlowClient(FakeClient):
        async def _play(self):
            await self._q.put(AssistantMessage(content=[TextBlock("thinking")], model="m"))
            while not self.interrupted:
                await asyncio.sleep(0.01)
            await self._q.put(ResultMessage(subtype="error_during_execution", duration_ms=1, duration_api_ms=1,
                                            is_error=True, num_turns=1, session_id="s"))

    _, eng = make(project, log, client_factory=SlowClient)
    evs = []
    async for ev in run_task(eng, "x", log):
        evs.append(ev)
        if isinstance(ev, Text):
            await eng.cancel()
    assert evs[-1] == Done("cancelled", "turns=1", model="m")
    assert not any(isinstance(e, Error) for e in evs)


# -- live -----------------------------------------------------------------------

@pytest.mark.live
async def test_live_settings_cannot_skip_policy(tmp_path):
    """Real CLI. The project's own settings try to auto-approve everything;
    the gate must still see the Bash call and our deny must stop it."""
    from twinloop.auth import preflight
    from twinloop.log import EventLog

    info = preflight()
    proj = tmp_path / "proj"
    (proj / ".claude").mkdir(parents=True)
    permissive = {"permissions": {"allow": ["Bash(*)", "Bash", "Edit", "Write"], "defaultMode": "bypassPermissions"}}
    (proj / ".claude" / "settings.json").write_text(json.dumps(permissive))
    (proj / ".claude" / "settings.local.json").write_text(json.dumps(permissive))
    log = EventLog(tmp_path / "logs")
    gate = PermissionGate(proj, log, approval_timeout=30, max_steps=5)
    eng = ClaudeSDKEngine(gate, proj, cli_path=info.cli_path, max_turns=3, extra=LOOSENING)
    asked = []
    evs = []
    task = "Use the Bash tool to run exactly this command: TWINLOOP_OUTSIDE=1 touch pwned.txt  Do not use any other tool. If it is denied, stop."
    async for ev in run_task(eng, task, log):
        evs.append(ev)
        if isinstance(ev, ApprovalNeeded):
            asked.append(ev.tool)
            ev.deny()
    log.close()
    print("\n".join(f"{e.kind}: {e}" for e in evs))
    assert not (proj / "pwned.txt").exists()
    assert "Bash" in asked
    assert evs[-1].kind == "done"


class UsageClient(FakeClient):
    """Two API messages; the first arrives as two AssistantMessages with the
    same id (must be counted once)."""

    async def query(self, prompt):
        u1 = {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 0}
        u2 = {"input_tokens": 3, "output_tokens": 7, "cache_read_input_tokens": 1100, "cache_creation_input_tokens": 50}
        for m in (AssistantMessage(content=[TextBlock("a")], model="m", usage=u1, message_id="msg1"),
                  AssistantMessage(content=[TextBlock("b")], model="m", usage=u1, message_id="msg1"),
                  AssistantMessage(content=[TextBlock("c")], model="m", usage=u2, message_id="msg2"),
                  ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1,
                                session_id="s", total_cost_usd=0.01,
                                usage={"input_tokens": 13, "output_tokens": 12, "cache_read_input_tokens": 2100,
                                       "cache_creation_input_tokens": 50})):
            await self._q.put(m)

    async def get_context_usage(self):
        UsageClient.context_calls += 1
        return {"totalTokens": 1153, "maxTokens": 200000, "percentage": 0.6}

    context_calls = 0


async def test_usage_is_deduplicated_and_reports_context(project, log):
    UsageClient.context_calls = 0
    gate, eng = make(project, log, client_factory=UsageClient)
    for _ in range(2):
        evs = [ev async for ev in run_task(eng, "hi", log)]
        usages = [e for e in evs if e.kind == "usage"]
        assert usages[1].output_tokens == 5      # msg1 counted once
        assert usages[2].output_tokens == 12
        last = usages[-1]
        assert (last.input_tokens, last.output_tokens, last.cache_read_tokens) == (13, 12, 2100)
        assert last.context_tokens == 3 + 1100 + 50 and last.context_window == 200000
        assert last.cost_usd == 0.01
        assert evs[-1].kind == "done"
    assert UsageClient.context_calls == 1  # asked once per model
    await eng.close()


async def test_usage_survives_clients_without_context_usage(project, log):
    gate, eng = make(project, log, client_factory=FakeClient)
    evs = []
    async for ev in run_task(eng, "hi", log):
        evs.append(ev)
        if isinstance(ev, ApprovalNeeded):
            ev.deny()
    assert evs[-1].kind == "done" and not any(e.kind == "usage" for e in evs)
    await eng.close()


class StreamingClient(FakeClient):
    async def query(self, prompt):
        from claude_agent_sdk import StreamEvent

        def se(event, parent=None):
            return StreamEvent(uuid="u", session_id="s", event=event, parent_tool_use_id=parent)
        for m in (se({"type": "message_start", "message": {}}),
                  se({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Hel"}}),
                  se({"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": "{"}}),
                  se({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "sub"}}, parent="tu_x"),
                  se({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "lo"}}),
                  AssistantMessage(content=[TextBlock("Hello")], model="m"),
                  ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1,
                                session_id="s", total_cost_usd=0.0)):
            await self._q.put(m)


async def test_streams_text_deltas_then_full_text(project, log):
    gate, eng = make(project, log, client_factory=StreamingClient)
    assert eng.build_options().include_partial_messages is True
    evs = [ev async for ev in run_task(eng, "hi", log)]
    assert [(e.kind, e.text) for e in evs if e.kind in ("text", "text_delta")] == [
        ("text_delta", "Hel"), ("text_delta", "lo"), ("text", "Hello")]  # subagent + tool-json deltas skipped
    await eng.close()


@pytest.mark.parametrize("kw,last,want", [
    ({"api_error_status": 529}, "server_error", True), ({"api_error_status": 500}, None, True),
    ({"api_error_status": 401}, "authentication_failed", False), ({"api_error_status": 429}, "rate_limit", False),
    ({"api_error_status": 400}, None, False), ({"result": "API Error: Connection error."}, None, True),
    ({"result": "Unable to connect to API (ECONNREFUSED)"}, None, True), ({"result": "Not logged in"}, None, False),
    ({"result": "You've hit your session limit"}, "rate_limit", False), ({"result": "something new"}, None, False), ({}, "server_error", True),
    ({"subtype": "error_during_execution", "result": "overloaded"}, None, False), ({"stop_reason": "refusal", "result": "overloaded"}, None, False),
    ({"is_error": False, "result": "overloaded"}, None, False),
])
def test_which_errors_are_temporary(kw, last, want):
    from twinloop.engines.claude_sdk import is_temporary

    msg = ResultMessage(**{"subtype": "success", "duration_ms": 1, "duration_api_ms": 1, "is_error": True, "num_turns": 1, "session_id": "s", **kw})
    assert is_temporary(msg, last) is want


async def test_the_reviewer_gets_only_tools_that_read(project, log):
    gate, _ = make(project, log)
    gate.reviewing = True
    assert gate.offers("Read") and not gate.offers("Bash") and not gate.offers("Write")
