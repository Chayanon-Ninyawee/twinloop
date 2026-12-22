"""Engines: implementations of twinloop.engines.base.Engine.

make_engine() is the only place that knows engine names. Add future engines
(own API loop, local models) here; nothing else changes.
"""

from __future__ import annotations

from pathlib import Path

from twinloop.engines.base import Engine
from twinloop.gate import PermissionGate


def make_engine(name: str, gate: PermissionGate, project: Path, *, cli_path: Path | None = None,
                max_turns: int = 30, model: str | None = None) -> Engine:
    if name == "claude":
        from twinloop.engines.claude_sdk import ClaudeSDKEngine

        extra = {"model": model} if model else {}
        return ClaudeSDKEngine(gate, project, cli_path=cli_path, max_turns=max_turns, extra=extra)
    if name == "fake":
        from twinloop.engines.fake import FakeEngine, Say, UseTool, Wait

        return FakeEngine(gate, [
            Say("(fake engine) reading README, then asking to run a command."),
            UseTool("Read", {"file_path": "README.md"}, result="(pretend contents)"),
            UseTool("Bash", {"command": "echo hello"}, result="hello"),
            Wait(0.2),
            Say("(fake engine) done."),
        ])
    raise ValueError(f"unknown engine: {name}")
