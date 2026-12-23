"""Engines: implementations of twinloop.engines.base.Engine.

make_engine() is the only place that knows engine names. Add future engines
(own API loop, local models) here; nothing else changes.
"""

from __future__ import annotations

from pathlib import Path

from twinloop.engines.base import Engine
from twinloop.gate import PermissionGate

ENGINES = ("claude", "fake")


def make_engine(name: str, gate: PermissionGate, project: Path, *, cli_path: Path | None = None,
                max_turns: int | None = None, model: str | None = None, compact_window: int | None = None) -> Engine:
    """compact_window: where the engine's own mid-task auto-compaction may
    start at the latest (twinloop compacts earlier, between tasks)."""
    if name == "claude":
        from twinloop.engines.claude_sdk import ClaudeSDKEngine

        eng = ClaudeSDKEngine(gate, project, cli_path=cli_path, max_turns=max_turns, model=model)
        eng.compact_window = compact_window
        return eng
    if name == "fake":
        from twinloop.engines.fake import FakeEngine, Say, UseTool, Wait

        eng = FakeEngine(gate, [
            Say("(fake engine) reading README, then asking to run a command."),
            UseTool("Read", {"file_path": "README.md"}, result="(pretend contents)"),
            UseTool("Bash", {"command": "git commit -qm hello"}, result="hello"),
            Wait(0.2),
            Say("(fake engine) done."),
        ])
        eng.set_model(model)
        return eng
    raise ValueError(f"unknown engine: {name} (known: {', '.join(ENGINES)})")
