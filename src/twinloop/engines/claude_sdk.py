"""Engine backed by the Claude Agent SDK driving the official `claude` CLI.

This is the only module that imports claude_agent_sdk.

Permission hardening (see CLAUDE.md):
- A PreToolUse hook with matcher=None calls the shared PermissionGate for
  EVERY tool call. Per the SDK docs, hooks run before settings rules and
  permission modes, and a hook deny wins even under bypassPermissions.
- No settings sources (user/project/local) are loaded, so no allow rules,
  hooks, plugins or MCP servers from settings files can pre-approve anything.
- allowed_tools=[], permission_mode="default", no permission prompt tool,
  no skills/agents/plugins, and no MCP server but twinloop's own, which offers
  the box's tools (and then the CLI's file and shell tools are off). These are forced in harden(); caller extras
  cannot override them.
- can_use_tool is a second gate: allows only calls the gate already approved
  (or re-runs the gate).
- Hook failures/timeouts block the call (on_failure="block").
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import re
import uuid
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ClaudeSDKError,
    HookMatcher,
    PermissionResultAllow,
    PermissionResultDeny,
    RateLimitEvent,
    ResultMessage,
    StreamEvent,
    SystemMessage,
    TextBlock,
    ToolAnnotations,
    ToolPermissionContext,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
    create_sdk_mcp_server,
    tool,
)

from twinloop.engines._stream import stream
from twinloop.engines.base import ModelInfo
from twinloop.events import (Done, Error, Event, MessageRead, MessageUnread, Text, TextDelta, ThinkingDelta, ToolRequest, ToolResult,
                             Usage)
from twinloop.gate import Emit, PermissionGate
from twinloop.pictures import Picture
from twinloop.policy_paths import shown

# The built-in tools twinloop exposes. Everything else is unavailable.
TOOLS = ["Read", "Glob", "Grep", "Write", "Edit", "NotebookEdit", "Bash", "WebFetch", "WebSearch"]
# In the box, files and commands go through twinloop's own tools (gate.specs()),
# offered by the one MCP server there is: in this process, made in box_server().
WEB_TOOLS = ["WebFetch", "WebSearch"]
SERVER = "box"
PREFIX = f"mcp__{SERVER}__"

from twinloop.gate import AGENT_GUIDANCE

SYSTEM_APPEND = AGENT_GUIDANCE


def harden(opts: ClaudeAgentOptions, *, gate_hook, after_edit, can_use_tool, project_root: Path, cli_path: Path | None,
           hook_timeout: float, compact_window: int | None = None, box_server: Any = None, web: bool = True,
           no_notes: bool = False) -> ClaudeAgentOptions:
    """Force every permission-relevant option. Applied last, so nothing a
    caller passed in can loosen the policy. web=False: not even the web
    tools (an engine that only reads). no_notes: nor Claude Code's own notes
    about the project, which the main agent can write."""
    return dataclasses.replace(
        opts,
        cwd=str(project_root),
        cli_path=str(cli_path) if cli_path else None,
        tools=list(TOOLS if box_server is None else WEB_TOOLS if web else ()),
        allowed_tools=[],
        permission_mode="default",
        permission_prompt_tool_name=None,
        setting_sources=[],
        settings=None,
        add_dirs=[],
        mcp_servers={} if box_server is None else {SERVER: box_server},
        strict_mcp_config=True,
        plugins=[],
        skills=None,
        agents=None,
        can_use_tool=can_use_tool,
        hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[gate_hook], timeout=hook_timeout, on_failure="block")],
               # After an edit ran: completes its undo record. Decides nothing.
               **{ev: [HookMatcher(matcher="Write|Edit|NotebookEdit", hooks=[after_edit], timeout=30)]
                  for ev in ("PostToolUse", "PostToolUseFailure")}},
        # Inherit the environment; never inject credentials. Make every Bash
        # call start in the project root, so the read-only checker's relative
        # paths mean what it thinks they mean.
        # CLAUDE_CODE_AUTO_COMPACT_WINDOW: the CLI's own mid-task backstop,
        # set above twinloop's between-task compaction (compaction.py).
        # GIT_DIR: the CLI tells the model what git says where it works. With
        # the box that is your project, not the agent's copy, so: nothing.
        # ENABLE_TOOL_SEARCH: offer our tools from the start, not in a search.
        # CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS: a long call of ours is waited for, not moved to the background.
        # CLAUDE_CODE_DISABLE_FILE_MENTIONS: or the CLI puts the file of an `@path` in your message into the
        # conversation itself, from your project: past the gate, and a .env too.
        env={"CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR": "1",
             **({"GIT_DIR": "/dev/null", "ENABLE_TOOL_SEARCH": "false", "CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS": "0",
                 "CLAUDE_CODE_DISABLE_FILE_MENTIONS": "1"} if box_server is not None else {}),
             **({"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"} if no_notes else {}),
             **({"CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(compact_window)} if compact_window else {})},
    )


def _result_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
            elif isinstance(item, dict) and item.get("type") == "image":
                parts.append("[picture]")
            else:
                parts.append(str(item))
        return "\n".join(parts)
    return str(content)


def _results_dir(hook_input: dict[str, Any]) -> str | None:
    """Where the CLI saves this conversation's results that are too long to
    show: <session id>/tool-results next to <session id>.jsonl (seen with the
    real CLI, not documented; if it moves, reading them just asks again).
    Built from the CLI's own hook fields, never from the model's text."""
    sid, transcript = hook_input.get("session_id"), hook_input.get("transcript_path")
    if not isinstance(sid, str) or not isinstance(transcript, str):
        return None
    path = Path(transcript)
    if not sid or not path.is_absolute() or ".." in path.parts or path.name != f"{sid}.jsonl":
        return None
    return str(path.parent / sid / "tool-results")


# Errors of the service or the connection: a goal tries again later. The CLI
# has already retried by then. Limits, logins and what we don't know aren't
# among them. The texts are the CLI's own (its error reference): it reports
# them in place of a reply, so they never come from the model.
TEMPORARY_STATUS = frozenset({408, 500, 502, 503, 504, 529})
TEMPORARY_TEXT = re.compile(
    r"overloaded|high load|internal server error|request timed out|no response from api|stream idle timeout|server error mid-response|"
    r"(?:connection|socket) (?:lost|closed|is closed|dropped|refused|error|reset)|unable to connect to api|can't reach the api|"
    r"no internet route|response stalled|stopped arriving", re.IGNORECASE)
LASTING = frozenset({"authentication_failed", "billing_error", "rate_limit", "invalid_request"})


def limit_reset(info: Any) -> float | None:
    """When the limit the CLI reported as hit resets, if it says so. `info`:
    the SDK's RateLimitInfo of the latest RateLimitEvent, or None."""
    at = getattr(info, "resets_at", None)
    if getattr(info, "status", None) != "rejected" or isinstance(at, bool) or not isinstance(at, (int, float)) or at <= 0:
        return None
    return float(at)


GONE = "resume_target_not_found"  # the CLI's own reason in its result, when --resume names a conversation it doesn't have
GONE_TEXT = "No conversation found with session ID"  # and what it says, for a CLI that gives no reason


def conversation_gone(err: Any) -> bool:
    """The CLI doesn't have the conversation it was told to continue (it
    deletes old ones). err: the SDK's error for a CLI that ended, or its
    result message. Only from what the CLI itself reports at its start,
    before any model spoke: never from ~/.claude."""
    data = getattr(err, "data", None)
    if isinstance(data, dict) and data.get("startup_failure_reason") == GONE:
        return True
    errors = getattr(err, "errors", None)
    return isinstance(errors, (list, tuple)) and any(isinstance(e, str) and e.strip().startswith(GONE_TEXT) for e in errors)


def hit_limit(msg: ResultMessage, last_error: str | None, info: Any) -> bool:
    """The run ended at the usage limit: the reply failed on it
    (AssistantMessage.error), or the API refused (429) while the CLI's
    latest RateLimitEvent says "rejected". Never from text."""
    if not msg.is_error or msg.subtype != "success" or msg.stop_reason == "refusal":
        return False
    return last_error == "rate_limit" or (msg.api_error_status == 429 and getattr(info, "status", None) == "rejected")


def is_temporary(msg: ResultMessage, last_error: str | None) -> bool:
    if not msg.is_error or msg.subtype != "success" or msg.stop_reason == "refusal" or last_error in LASTING:
        return False
    if msg.api_error_status is not None:
        return msg.api_error_status in TEMPORARY_STATUS
    return last_error == "server_error" or bool(TEMPORARY_TEXT.search((msg.result or "")[:500]))


MAX_LISTED_UUIDS = 64 # a result names at most this many of the messages it covers (SDK docs)


def _content(text: str, pictures: Sequence[Picture]) -> str | list[dict[str, Any]]:
    """Pictures come before the text and with their names, as the vision docs
    advise. (Checked 2026-12-25: a block needs `source`, or it becomes text.)"""
    if not pictures:
        return text
    blocks: list[dict[str, Any]] = []
    for n, p in enumerate(pictures, 1):
        blocks += [{"type": "text", "text": f"Picture {n}: {shown(p.name)}"},
                   {"type": "image", "source": {"type": "base64", "media_type": p.media_type,
                                                "data": base64.b64encode(p.data).decode("ascii")}}]
    return [*blocks, {"type": "text", "text": text}]


async def _as_message(text: str, msg_id: str, pictures: Sequence[Picture] = ()) -> AsyncIterator[dict[str, Any]]:
    """One user message with our own uuid, so results can say they cover it."""
    yield {"type": "user", "message": {"role": "user", "content": _content(text, pictures)}, "parent_tool_use_id": None, "uuid": msg_id}


class ClaudeSDKEngine:
    """Messages sent while a task runs (add_message) go to the CLI only at a
    tool step: from the PreToolUse hook, or at once while a tool is running.
    The CLI then hands them to the model together with the tool results. Held
    ones that never got such a moment are simply not sent. The CLI says which
    messages a turn covers by uuid; without that (older CLIs) nothing is sent
    mid-task, because we couldn't tell when the task is over."""

    name = "claude-agent-sdk"
    takes_pictures = True
    order_wait = 1.0  # max seconds the hook waits for its ToolUseBlock to stream
    follow_up_wait = 15.0  # max seconds for the extra turn of a message that missed the last one to begin

    def __init__(
        self,
        gate: PermissionGate,
        project_root: Path,
        *,
        cli_path: Path | None = None,
        max_turns: int | None = None,  # the gate's step limit is the runaway guard
        model: str | None = None,
        extra: dict[str, Any] | None = None,
        client_factory=ClaudeSDKClient,
    ):
        self.gate = gate
        self._windows: dict[str, int | None] = {}
        self._last_usage: Usage | None = None
        self._msg_usage: dict[Any, dict[str, Any]] = {}
        self.project_root = project_root.resolve()
        self.cli_path = cli_path
        self.max_turns = max_turns
        self.extra = dict(extra or {})
        self.compact_window: int | None = None  # set by the CLI from [context]
        self.model: str | None = None
        self.set_model(model)
        self.active_model: str | None = None  # what the CLI reported for the last run
        self._models: list[ModelInfo] | None = None
        self._client_factory = client_factory
        self._client: Any = None
        self._cancelled = False
        self._interrupted = False
        self._last_error: str | None = None  # what the latest reply failed on, in this run
        self._rate: Any = None  # the CLI's latest RateLimitInfo: it reports changes only, so it's kept between runs
        # Long-lived conversation: one client, owned by one background task.
        self._session: asyncio.Task | None = None
        self._requests: asyncio.Queue | None = None
        self._applied_model: str | None = None
        # Claude session id; the next client resumes it, so context survives
        # :model switches, CLI crashes and twinloop restarts (via resume()).
        self.conversation_id: str | None = None
        self._emit: Emit | None = None
        self._announced: set[str] = set()
        self._streamed: dict[str, asyncio.Event] = {}
        # Messages sent while a task runs: held -> sent (to the CLI) -> read.
        self._held: list[tuple[str, str]] = []
        self._sent: dict[str, str] = {}
        self._pictures: dict[str, Sequence[Picture]] = {}  # of the held ones
        self._shown_read: set[str] = set()  # reported as read, not confirmed by the CLI yet
        self._tools_running: set[str] = set()
        self._reports_uuids = False  # this CLI says which messages a turn covers
        self._offered: list[Any] = []  # the MCP tools the open client was given
        self._ending = False  # the client is closing; the next task opens a new one

    # -- options -----------------------------------------------------------

    async def _route(self, ev: Event) -> None:
        """Deliver an event to whichever run is current (session hooks outlive runs)."""
        if self._emit is not None:
            await self._emit(ev)

    def build_options(self, emit: Emit | None = None) -> ClaudeAgentOptions:
        emit = emit or self._route

        async def announce(tid: str, tool: str, inp: dict[str, Any]) -> None:
            if tid not in self._announced:
                self._announced.add(tid)
                await emit(ToolRequest(tid, tool, inp))

        async def gate_hook(input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
            try:
                tool = self._tool_name(str(input_data.get("tool_name", "")))
                inp = input_data.get("tool_input") or {}
                tid = str(input_data.get("tool_use_id") or tool_use_id or f"hook-{id(input_data)}")
                # Let the assistant message carrying this tool call reach the UI
                # first, so text/explanations appear before the approval prompt.
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._streamed_flag(tid).wait(), self.order_wait)
                await announce(tid, tool, inp if isinstance(inp, dict) else {"raw": inp})
                self.gate.results_dir = _results_dir(input_data)
                res = await self.gate.check(tid, tool, inp if isinstance(inp, dict) else {"raw": inp}, emit)
                if self.gate.limit_hit or self._cancelled:
                    asyncio.get_running_loop().create_task(self._interrupt())
                decision, reason = ("allow", res.reason) if res.allowed else ("deny", res.reason)
                # The input that was judged is what runs: in the box by
                # gate.use(), without one by the CLI. If the gate ever hands
                # out another, updatedInput replaces the whole input.
                run = self.gate.runnable_input(tool, inp, res, tid) if res.allowed else inp
                updated = run if res.allowed and run is not inp else None
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # anything odd -> deny
                decision, reason, updated = "deny", f"gate hook error: {exc!r}", None
            else:
                # The decision is made. Written before our answer, so the CLI
                # has the message when this tool step ends.
                self._tools_running.add(tid)
                await self._send_held()
            out: dict[str, Any] = {
                "hookEventName": "PreToolUse",
                "permissionDecision": decision,
                "permissionDecisionReason": reason,
            }
            if updated is not None:
                out["updatedInput"] = updated
            return {"hookSpecificOutput": out}

        async def after_edit(input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
            self.gate.finished(str(input_data.get("tool_use_id") or tool_use_id or ""))
            return {}

        async def can_use_tool(tool: str, inp: dict[str, Any], ctx: ToolPermissionContext):
            try:
                tid = getattr(ctx, "tool_use_id", None) or f"cut-{id(inp)}"
                tool = self._tool_name(tool)
                if self.gate.was_approved(tid):
                    res = await self.gate.check(tid, tool, inp, emit)  # "already approved", keeps sandbox flag
                else:
                    await announce(tid, tool, inp)
                    res = await self.gate.check(tid, tool, inp, emit)
                if res.allowed:
                    return PermissionResultAllow(updated_input=self.gate.runnable_input(tool, inp, res, tid))
                return PermissionResultDeny(message=res.reason)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                return PermissionResultDeny(message=f"permission callback error: {exc!r}")

        base = ClaudeAgentOptions(
            max_turns=self.max_turns,
            model=self.model,
            resume=self.conversation_id,
            system_prompt={"type": "preset", "preset": "claude_code", "append": self.gate.system_prompt()},
            include_partial_messages=True,  # reply text as it's written (TextDelta)
            # Newer models leave their thinking out unless asked (ThinkingDelta).
            thinking={"type": "adaptive", "display": "summarized"},
        )
        for k, val in self.extra.items():
            base = dataclasses.replace(base, **{k: val})
        return harden(
            base,
            gate_hook=gate_hook,
            after_edit=after_edit,
            can_use_tool=can_use_tool,
            project_root=self.project_root,
            box_server=self._box_server(emit) if self.gate.box is not None else None,
            cli_path=self.cli_path,
            # one call can wait for two answers: "keep going?", then its own,
            # and longer while you read the changes. Too late still blocks.
            hook_timeout=2 * self.gate.approval_timeout + self.gate.max_reading + 30,
            compact_window=self.compact_window,
            web=self.gate.box is None or self.gate.offers("WebFetch"),
            no_notes=self.gate.reviewing,
        )

    def _tool_name(self, name: str) -> str:
        """The name the gate and you see. In the box, a tool that isn't ours
        or a web tool must never pass for one of ours."""
        if self.gate.box is None:
            return name
        if name.startswith(PREFIX):
            return name.removeprefix(PREFIX)
        return name if name in WEB_TOOLS else f"claude:{name}"

    def _box_server(self, emit: Emit) -> Any:
        def make(name: str, about: str, schema: dict[str, Any], reads: bool) -> Any:
            @tool(name, about, schema, annotations=ToolAnnotations(readOnlyHint=reads, maxResultSizeChars=100_000))
            async def run(args: dict[str, Any]) -> dict[str, Any]:
                try:
                    ans = await self.gate.use(name, args, emit)
                except Exception as exc:
                    return {"content": [{"type": "text", "text": f"twinloop error: {exc!r}"}], "is_error": True}
                content: list[dict[str, Any]] = [{"type": "text", "text": ans.text}]
                if ans.image and ans.type:
                    content.append({"type": "image", "data": ans.image, "mimeType": ans.type})
                return {"content": content, "is_error": ans.error}
            return run

        return create_sdk_mcp_server(SERVER, tools=[make(*s) for s in self.gate.specs()])

    def _mcp_tools(self) -> list[Any]:
        """Tools that can change between two tasks (mcpservers.py)."""
        return self.gate.mcp.specs() if self.gate.mcp is not None else []

    # -- Engine protocol ---------------------------------------------------

    def set_model(self, model: str | None) -> None:
        model = (model or "").strip()
        self.model = None if model in ("", "default") else model

    async def list_models(self) -> list[ModelInfo]:
        """Ask the CLI which models this login can use. Connects but sends no
        prompt, so it costs no usage. Only the 'models' field is read."""
        if self._models is None:
            async def noemit(_ev: Event) -> None:
                pass

            async with self._client_factory(options=self.build_options(noemit)) as client:
                info = await client.get_server_info() or {}
            self._models = [
                ModelInfo(
                    id=str(m.get("value", "")),
                    name=str(m.get("displayName", "")),
                    description=str(m.get("description", "")),
                    resolved=m.get("resolvedModel"),
                )
                for m in info.get("models", [])
                if isinstance(m, dict) and m.get("value")
            ]
        return list(self._models)

    def _streamed_flag(self, tid: str) -> asyncio.Event:
        return self._streamed.setdefault(tid, asyncio.Event())

    def run(self, task: str, pictures: Sequence[Picture] = ()) -> AsyncIterator[Event]:
        self.gate.start_run()
        self.active_model = None
        self._last_error = None
        self._cancelled = False
        self._interrupted = False
        self._announced = set()
        self._streamed = {}
        self._held = []
        self._sent = {}
        self._pictures = {}
        self._shown_read = set()
        self._tools_running = set()
        return stream(lambda emit: self._work(task, emit, pictures))

    def add_message(self, msg_id: str, text: str, pictures: Sequence[Picture] = ()) -> None:
        if pictures:
            self._pictures[msg_id] = pictures
        self._held.append((msg_id, text))
        if self._tools_running:  # its results are still to come, so the model reads this with them
            asyncio.get_running_loop().create_task(self._send_held())

    async def _send_held(self) -> None:
        """Hand held messages to the CLI. Never raises: it runs inside the
        permission hook, after the decision."""
        client = self._client
        if client is None or not self._reports_uuids or self._cancelled or self.gate.limit_hit:
            return
        while self._held:
            msg_id, text = self._held.pop(0)
            self._sent[msg_id] = text
            try:
                await client.query(_as_message(text, msg_id, self._pictures.pop(msg_id, ())))
            except Exception:  # the task itself will report a dead CLI
                self._sent.pop(msg_id, None)
                return

    async def _note_read(self, msg: Any, emit: Emit) -> None:
        """The CLI names the messages the current turn has taken in."""
        ids = list(getattr(msg, "user_message_uuids", None) or [])
        if one := getattr(msg, "user_message_uuid", None):
            ids.append(one)
        if ids:
            self._reports_uuids = True
        full = len(ids) >= MAX_LISTED_UUIDS and isinstance(msg, ResultMessage)
        for msg_id in [i for i in self._sent if full or i in ids]:
            text = self._sent.pop(msg_id)
            if msg_id not in self._shown_read:
                await emit(MessageRead(msg_id, text))
        # A message taken in partway may be named only on the result, after the
        # reply to it. They are sent during a tool step, so the model has them
        # when it starts again after the results: say so now, to keep the order.
        # They stay in _sent until the CLI confirms them.
        if (isinstance(msg, StreamEvent) and not msg.parent_tool_use_id and isinstance(msg.event, dict)
                and msg.event.get("type") == "message_start" and not self._tools_running):
            for msg_id, text in list(self._sent.items()):
                if msg_id not in self._shown_read:
                    self._shown_read.add(msg_id)
                    await emit(MessageRead(msg_id, text))

    async def _give_back(self, emit: Emit) -> None:
        """The task ends and the CLI never confirmed these after all."""
        for msg_id, text in list(self._sent.items()):
            if msg_id in self._shown_read:
                self._shown_read.discard(msg_id)
                await emit(MessageUnread(msg_id, text))

    def compact(self, instructions: str = "") -> AsyncIterator[Event]:
        """The CLI's own /compact (a built-in command: dispatched by the CLI,
        runs no tools), sent through the same long-lived client."""
        return self.run(f"/compact {' '.join(instructions.split())}".strip())

    async def cancel(self) -> None:
        self._cancelled = True
        self.gate.deny_pending()
        await self._interrupt()

    async def reset(self) -> None:
        """Forget the conversation: close the client; the next task starts fresh."""
        await self._stop_session()
        self.conversation_id = None
        self._last_usage = None

    async def resume(self, conversation_id: str) -> None:
        await self._stop_session()
        self.conversation_id = conversation_id

    async def _stop_session(self) -> None:
        session, self._session = self._session, None
        self._ending = False
        if session is None or session.done():
            if session is not None and not session.cancelled():
                session.exception()  # mark retrieved
            return
        if self._requests is not None:
            await self._requests.put(None)
        try:
            await asyncio.wait_for(asyncio.shield(session), 15)
        except (TimeoutError, Exception):
            session.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await session

    async def close(self) -> None:
        await self._stop_session()

    async def _interrupt(self) -> None:
        if self._client is None or self._interrupted:
            return
        self._interrupted = True
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self._client.interrupt(), 10)

    # -- session -------------------------------------------------------------

    async def _session_main(self) -> None:
        """Own the client for the whole conversation; serve one task at a time."""
        assert self._requests is not None
        try:
            self._offered = self._mcp_tools()
            async with self._client_factory(options=self.build_options()) as client:
                self._client = client
                self._applied_model = self.model
                while True:
                    req = await self._requests.get()
                    if req is None:
                        return
                    task, pictures, fut = req
                    try:
                        await self._one(client, task, pictures)
                    except BaseException as exc:
                        if not fut.done():
                            fut.set_exception(exc)
                        raise
                    if not fut.done():
                        fut.set_result(None)
                    if self._ending:
                        return
        finally:
            self._client = None

    async def _one(self, client: Any, task: str, pictures: Sequence[Picture] = ()) -> None:
        emit = self._route
        if self.model != self._applied_model:
            await client.set_model(self.model)
            self._applied_model = self.model
        if self._cancelled:
            await emit(Done("cancelled"))
            return
        self._msg_usage: dict[Any, dict[str, Any]] = {}
        await client.query(_as_message(task, str(uuid.uuid4()), pictures))
        done = await self._response(client, emit)
        # A message can miss the turn it was sent in; the CLI then starts
        # another turn for it. That turn still belongs to this task.
        while self._sent and done is not None and done.reason == "completed":
            more = await self._response(client, emit, begin_within=self.follow_up_wait)
            if more is None:
                break
            done = more
        if self._sent:
            # Stopped, failed, or never picked up: the CLI may still start a
            # turn for it on its own. Close this client so that can't happen;
            # the next task resumes the conversation in a new one.
            self._ending = True
            await self._give_back(emit)
        if done is None:
            await emit(Done("cancelled" if self._cancelled else "error", "stream ended without a result"))
            return
        window = await self._context_window(client)
        if window and self._last_usage is not None:
            await emit(dataclasses.replace(self._last_usage, context_window=window))
        done = dataclasses.replace(done, model=self.active_model)
        if done.reason == "error" and not done.lost:
            await emit(Error(done.detail))
        await emit(done)

    async def _response(self, client: Any, emit: Emit, begin_within: float | None = None) -> Done | None:
        """Read one response, up to its result. None: there was none (or it
        didn't begin in time)."""
        done: Done | None = None
        msgs = client.receive_response()  # ends at ResultMessage; no break (SDK advice)
        try:
            first = await asyncio.wait_for(anext(msgs), begin_within)
        except (StopAsyncIteration, TimeoutError):
            return None
        done = await self._translate(first, emit)
        async for msg in msgs:
            done = await self._translate(msg, emit) or done
        return done

    # -- worker --------------------------------------------------------------

    async def _work(self, task: str, emit: Emit, pictures: Sequence[Picture] = ()) -> None:
        self._emit = emit
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[None] = loop.create_future()
        try:
            if self._ending:  # wait for the old client to close: they share the conversation
                await self._stop_session()
            if self._session is not None and self._offered != self._mcp_tools():  # the CLI asks for the list of tools only once
                await self._stop_session()  # the conversation goes on in a new one
            if self._session is None or self._session.done():
                if self._session is not None and not self._session.cancelled():
                    self._session.exception()  # old session died; start a new one
                self._requests = asyncio.Queue()
                self._session = asyncio.create_task(self._session_main())
            session = self._session
            assert self._requests is not None
            await self._requests.put((task, pictures, fut))
            await asyncio.wait({fut, session}, return_when=asyncio.FIRST_COMPLETED)
            if fut.done():
                exc = fut.exception()
            elif session.cancelled():
                exc = ClaudeSDKError("session was cancelled")
            else:
                exc = session.exception() or ClaudeSDKError("session ended unexpectedly")
            if exc is not None:
                raise exc
        except ClaudeSDKError as exc:
            if self.conversation_id and conversation_gone(exc):  # no Error: twinloop goes on by itself (Repl.run_one)
                await self._give_back(emit)
                await emit(Done("error", f"{GONE_TEXT}: {self.conversation_id}", lost=True))
                return
            await emit(Error(f"Claude SDK error: {exc}"))
            await self._give_back(emit)
            await emit(Done("error", type(exc).__name__))
        finally:
            if not fut.done():  # consumer went away mid-task: stop the model
                await self._interrupt()

    async def _translate(self, msg: Any, emit: Emit) -> Done | None:
        if isinstance(msg, (StreamEvent, AssistantMessage, ResultMessage)):
            await self._note_read(msg, emit)
        if isinstance(msg, StreamEvent):
            ev = msg.event if isinstance(msg.event, dict) else {}
            delta = ev.get("delta") if ev.get("type") == "content_block_delta" else None
            if isinstance(delta, dict) and not msg.parent_tool_use_id:
                if delta.get("type") == "text_delta" and isinstance(delta.get("text"), str) and delta["text"]:
                    await emit(TextDelta(delta["text"]))
                # Mostly empty while it thinks; the summary then comes in one or a few pieces.
                if delta.get("type") == "thinking_delta" and isinstance(delta.get("thinking"), str):
                    await emit(ThinkingDelta(delta["thinking"]))
            return None
        if isinstance(msg, SystemMessage) and msg.subtype == "init":
            model = (msg.data or {}).get("model")
            if model:
                self.active_model = str(model)
        elif isinstance(msg, AssistantMessage):
            if msg.model:
                self.active_model = msg.model
            if isinstance(getattr(msg, "usage", None), dict) and not msg.parent_tool_use_id:
                # One API message can arrive as several AssistantMessages with
                # the same id; keep the latest usage per id, sum across ids.
                self._msg_usage[msg.message_id or id(msg)] = msg.usage
                await self._emit_usage(emit, latest=msg.usage)
            if not msg.parent_tool_use_id:
                self._last_error = getattr(msg, "error", None)
            if getattr(msg, "error", None):
                await emit(Error(f"assistant error: {msg.error}"))
            for block in msg.content:
                if isinstance(block, TextBlock) and block.text:
                    await emit(Text(block.text))
                elif isinstance(block, ToolUseBlock):
                    if block.id not in self._announced:
                        self._announced.add(block.id)
                        await emit(ToolRequest(block.id, self._tool_name(block.name), dict(block.input or {})))
                    self._streamed_flag(block.id).set()
        elif isinstance(msg, RateLimitEvent):
            self._rate = msg.rate_limit_info
        elif isinstance(msg, UserMessage) and isinstance(msg.content, list):
            for block in msg.content:
                if isinstance(block, ToolResultBlock):
                    self._tools_running.discard(block.tool_use_id)
                    self.gate.finished(block.tool_use_id)  # if the after_edit hook didn't come
                    await emit(ToolResult(block.tool_use_id, _result_text(block.content), bool(block.is_error)))
        elif isinstance(msg, ResultMessage):
            if msg.session_id:
                self.conversation_id = msg.session_id
            if isinstance(getattr(msg, "usage", None), dict):
                # The result's totals are authoritative for the main loop.
                # (A task can have several: see _one.)
                earlier = {k: u for k, u in self._msg_usage.items() if isinstance(k, tuple)}
                self._msg_usage = {**earlier, ("result", len(earlier)): msg.usage}
                await self._emit_usage(emit, cost=getattr(msg, "total_cost_usd", None))
            return self._done_for(msg)
        return None

    async def _emit_usage(self, emit: Emit, latest: dict[str, Any] | None = None, cost: float | None = None) -> None:
        def n(u: dict[str, Any], k: str) -> int:
            v = u.get(k)
            return v if isinstance(v, int) and not isinstance(v, bool) else 0

        us = list(getattr(self, "_msg_usage", {}).values())
        prev = self._last_usage
        ctx = prev.context_tokens if prev else None
        if latest is not None:
            ctx = n(latest, "input_tokens") + n(latest, "cache_read_input_tokens") + n(latest, "cache_creation_input_tokens")
        ev = Usage(
            input_tokens=sum(n(u, "input_tokens") for u in us),
            output_tokens=sum(n(u, "output_tokens") for u in us),
            cache_read_tokens=sum(n(u, "cache_read_input_tokens") for u in us),
            cache_write_tokens=sum(n(u, "cache_creation_input_tokens") for u in us),
            context_tokens=ctx,
            context_window=self._windows.get(self.active_model or ""),
            cost_usd=cost if isinstance(cost, (int, float)) else None,
        )
        self._last_usage = ev
        await emit(ev)

    async def _context_window(self, client: Any) -> int | None:
        """The model's context size, asked once per model (the SDK answers via
        token counting, which isn't billed). Failures just mean no %."""
        key = self.active_model or ""
        if key not in self._windows:
            try:
                info = await asyncio.wait_for(client.get_context_usage(), 10)
                mx = info.get("maxTokens") if isinstance(info, dict) else getattr(info, "maxTokens", None)
                self._windows[key] = mx if isinstance(mx, int) and mx > 0 else None
            except Exception:
                self._windows[key] = None
        return self._windows[key]

    def _done_for(self, msg: ResultMessage) -> Done:
        cost = msg.total_cost_usd
        detail = f"turns={msg.num_turns}" + (f" cost=${cost:.4f}" if cost else "")
        if self._cancelled:
            return Done("cancelled", detail)
        if self.gate.limit_hit:
            return Done("step_limit", detail)
        if msg.subtype == "error_max_turns":
            return Done("max_turns", detail)
        if msg.is_error and not msg.num_turns and conversation_gone(msg):
            return Done("error", f"{GONE_TEXT}: {self.conversation_id}", lost=True)
        if msg.is_error:
            limit = hit_limit(msg, self._last_error, self._rate)
            return Done("error", f"{msg.subtype}: {msg.result or msg.errors or ''} {detail}".strip(),
                        temporary=is_temporary(msg, self._last_error), limit=limit, resets_at=limit_reset(self._rate) if limit else None)
        return Done("completed", detail)
