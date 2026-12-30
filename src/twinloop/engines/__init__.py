"""Engines: implementations of twinloop.engines.base.Engine.

make_engine() is the only place that knows engine names. Add future engines
(own API loop, local models) here; nothing else changes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from twinloop.engines.base import Engine
from twinloop.gate import PermissionGate

ENGINES = ("claude", "openai", "fake")


def at_start(name: str, section: Any, source: str, *, boxed: bool, model: str | None) -> tuple[Any, list[str]]:
    """What an engine needs looked at before anything starts, other than the
    Claude CLI's sign-in (auth.py): (its settings, for make_engine; lines for
    you). section: its `[engines.<name>]` of YOUR config, never of a project's
    file. ValueError: why twinloop can't start with it."""
    if name != "openai":
        return None, []
    from twinloop.engines.openai import Settings, why_not_start

    settings = Settings.parse(section, source)
    if why := why_not_start(settings, boxed=boxed, model=model):
        raise ValueError(why)
    return settings, [settings.line()]


def make_engine(name: str, gate: PermissionGate, project: Path, *, cli_path: Path | None = None, cli_env: dict[str, str] | None = None,
                max_turns: int | None = None, model: str | None = None, compact_window: int | None = None, settings: Any = None) -> Engine:
    """compact_window: where the engine's own mid-task auto-compaction may
    start at the latest (twinloop compacts earlier, between tasks).
    cli_env: what your sign-in sets for the `claude` CLI (auth.SignIn): no
    secrets, and only from your own config.
    settings: what at_start() returned for this engine."""
    if name == "claude":
        from twinloop.engines.claude_sdk import ClaudeSDKEngine

        eng = ClaudeSDKEngine(gate, project, cli_path=cli_path, cli_env=cli_env, max_turns=max_turns, model=model)
        eng.compact_window = compact_window
        return eng
    if name == "openai":
        from twinloop.engines.openai import OpenAIEngine

        return OpenAIEngine(gate, project, settings, model=model, max_turns=max_turns)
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
