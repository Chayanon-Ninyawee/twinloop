"""Engine backed by the Claude Agent SDK driving the official `claude` CLI.

This is the only module that imports claude_agent_sdk.

Permission hardening (see CLAUDE.md):
- A PreToolUse hook with matcher=None calls the shared PermissionGate for
  EVERY tool call. Per the SDK docs, hooks run before settings rules and
  permission modes, and a hook deny wins even under bypassPermissions.
- No settings sources (user/project/local) are loaded, so no allow rules,
  hooks, plugins or MCP servers from settings files can pre-approve anything.
- allowed_tools=[], permission_mode="default", no permission prompt tool,
  no skills/agents/plugins/MCP. These are forced in harden(); caller extras
  cannot override them.
- can_use_tool is a second gate: allows only calls the gate already approved
  (or re-runs the gate).
- Hook failures/timeouts block the call (on_failure="block").
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
from collections.abc import AsyncIterator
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
    ResultMessage,
    SystemMessage,
    TextBlock,
    ToolPermissionContext,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)

from twinloop.engines._stream import stream
from twinloop.engines.base import ModelInfo
from twinloop.events import Done, Error, Event, Text, ToolRequest, ToolResult
from twinloop.gate import Emit, PermissionGate

# The built-in tools twinloop exposes. Everything else is unavailable.
TOOLS = ["Read", "Glob", "Grep", "Write", "Edit", "NotebookEdit", "Bash", "WebFetch", "WebSearch"]

SYSTEM_APPEND = (
    "You are running inside twinloop, a harness where a human approves every edit, "
    "shell command and network call. Keep tool calls purposeful and explain briefly "
    "what you are about to do before risky actions."
)


def harden(opts: ClaudeAgentOptions, *, gate_hook, can_use_tool, project_root: Path, cli_path: Path | None,
           hook_timeout: float) -> ClaudeAgentOptions:
    """Force every permission-relevant option. Applied last, so nothing a
    caller passed in can loosen the policy."""
    return dataclasses.replace(
        opts,
        cwd=str(project_root),
        cli_path=str(cli_path) if cli_path else None,
        tools=list(TOOLS),
        allowed_tools=[],
        permission_mode="default",
        permission_prompt_tool_name=None,
        setting_sources=[],
        settings=None,
        add_dirs=[],
        mcp_servers={},
        strict_mcp_config=True,
        plugins=[],
        skills=None,
        agents=None,
        can_use_tool=can_use_tool,
        hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[gate_hook], timeout=hook_timeout, on_failure="block")]},
        env={},  # inherit only; never inject credentials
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
            else:
                parts.append(str(item))
        return "\n".join(parts)
    return str(content)


class ClaudeSDKEngine:
    name = "claude-agent-sdk"
    order_wait = 1.0  # max seconds the hook waits for its ToolUseBlock to stream

    def __init__(
        self,
        gate: PermissionGate,
        project_root: Path,
        *,
        cli_path: Path | None = None,
        max_turns: int = 30,
        model: str | None = None,
        extra: dict[str, Any] | None = None,
        client_factory=ClaudeSDKClient,
    ):
        self.gate = gate
        self.project_root = project_root.resolve()
        self.cli_path = cli_path
        self.max_turns = max_turns
        self.extra = dict(extra or {})
        self.model: str | None = None
        self.set_model(model)
        self.active_model: str | None = None  # what the CLI reported for the last run
        self._models: list[ModelInfo] | None = None
        self._client_factory = client_factory
        self._client: Any = None
        self._cancelled = False
        self._interrupted = False

    # -- options -----------------------------------------------------------

    def build_options(self, emit: Emit) -> ClaudeAgentOptions:
        announced: set[str] = set()
        self._announced = announced
        self._streamed: dict[str, asyncio.Event] = {}

        async def announce(tid: str, tool: str, inp: dict[str, Any]) -> None:
            if tid not in announced:
                announced.add(tid)
                await emit(ToolRequest(tid, tool, inp))

        async def gate_hook(input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
            try:
                tool = str(input_data.get("tool_name", ""))
                inp = input_data.get("tool_input") or {}
                tid = str(input_data.get("tool_use_id") or tool_use_id or f"hook-{id(input_data)}")
                # Let the assistant message carrying this tool call reach the UI
                # first, so text/explanations appear before the approval prompt.
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._streamed_flag(tid).wait(), self.order_wait)
                await announce(tid, tool, inp if isinstance(inp, dict) else {"raw": inp})
                res = await self.gate.check(tid, tool, inp if isinstance(inp, dict) else {"raw": inp}, emit)
                if self.gate.limit_hit or self._cancelled:
                    asyncio.get_running_loop().create_task(self._interrupt())
                decision, reason = ("allow", res.reason) if res.allowed else ("deny", res.reason)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # anything odd -> deny
                decision, reason = "deny", f"gate hook error: {exc!r}"
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": decision,
                    "permissionDecisionReason": reason,
                }
            }

        async def can_use_tool(tool: str, inp: dict[str, Any], ctx: ToolPermissionContext):
            try:
                tid = getattr(ctx, "tool_use_id", None) or f"cut-{id(inp)}"
                if self.gate.was_approved(tid):
                    return PermissionResultAllow(updated_input=inp)
                await announce(tid, tool, inp)
                res = await self.gate.check(tid, tool, inp, emit)
                if res.allowed:
                    return PermissionResultAllow(updated_input=inp)
                return PermissionResultDeny(message=res.reason)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                return PermissionResultDeny(message=f"permission callback error: {exc!r}")

        base = ClaudeAgentOptions(
            max_turns=self.max_turns,
            model=self.model,
            system_prompt={"type": "preset", "preset": "claude_code", "append": SYSTEM_APPEND},
        )
        for k, val in self.extra.items():
            base = dataclasses.replace(base, **{k: val})
        return harden(
            base,
            gate_hook=gate_hook,
            can_use_tool=can_use_tool,
            project_root=self.project_root,
            cli_path=self.cli_path,
            hook_timeout=self.gate.approval_timeout + 30,
        )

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

    def run(self, task: str) -> AsyncIterator[Event]:
        self.gate.start_run()
        self.active_model = None
        self._cancelled = False
        self._interrupted = False
        return stream(lambda emit: self._work(task, emit))

    async def cancel(self) -> None:
        self._cancelled = True
        self.gate.deny_pending()
        await self._interrupt()

    async def _interrupt(self) -> None:
        if self._client is None or self._interrupted:
            return
        self._interrupted = True
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self._client.interrupt(), 10)

    # -- worker --------------------------------------------------------------

    async def _work(self, task: str, emit: Emit) -> None:
        opts = self.build_options(emit)
        try:
            async with self._client_factory(options=opts) as client:
                self._client = client
                if self._cancelled:
                    await emit(Done("cancelled"))
                    return
                await client.query(task)
                async for msg in client.receive_response():
                    done = await self._translate(msg, emit)
                    if done is not None:
                        done = dataclasses.replace(done, model=self.active_model)
                        if done.reason == "error":
                            await emit(Error(done.detail))
                        await emit(done)
                        return
            await emit(Done("cancelled" if self._cancelled else "error", "stream ended without a result"))
        except ClaudeSDKError as exc:
            await emit(Error(f"Claude SDK error: {exc}"))
            await emit(Done("error", type(exc).__name__))
        finally:
            self._client = None

    async def _translate(self, msg: Any, emit: Emit) -> Done | None:
        if isinstance(msg, SystemMessage) and msg.subtype == "init":
            model = (msg.data or {}).get("model")
            if model:
                self.active_model = str(model)
        elif isinstance(msg, AssistantMessage):
            if msg.model and not self.active_model:
                self.active_model = msg.model
            if getattr(msg, "error", None):
                await emit(Error(f"assistant error: {msg.error}"))
            for block in msg.content:
                if isinstance(block, TextBlock) and block.text:
                    await emit(Text(block.text))
                elif isinstance(block, ToolUseBlock):
                    if block.id not in self._announced:
                        self._announced.add(block.id)
                        await emit(ToolRequest(block.id, block.name, dict(block.input or {})))
                    self._streamed_flag(block.id).set()
        elif isinstance(msg, UserMessage) and isinstance(msg.content, list):
            for block in msg.content:
                if isinstance(block, ToolResultBlock):
                    await emit(ToolResult(block.tool_use_id, _result_text(block.content), bool(block.is_error)))
        elif isinstance(msg, ResultMessage):
            return self._done_for(msg)
        return None

    def _done_for(self, msg: ResultMessage) -> Done:
        cost = msg.total_cost_usd
        detail = f"turns={msg.num_turns}" + (f" cost=${cost:.4f}" if cost else "")
        if self._cancelled:
            return Done("cancelled", detail)
        if self.gate.limit_hit:
            return Done("step_limit", detail)
        if msg.subtype == "error_max_turns":
            return Done("max_turns", detail)
        if msg.is_error:
            return Done("error", f"{msg.subtype}: {msg.result or msg.errors or ''} {detail}".strip())
        return Done("completed", detail)
