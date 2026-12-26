"""The policy while the agent works in the box (workshop.py).

Inside the box nothing asks: the agent's file and shell tools run there and
can't reach anything else, so there is nothing to judge but your own `deny`
and `ask` rules. Doors are what's left: policy.decide() judges the web as
always, and a command on your computer asks, unless you allowed exactly that
one (commanddoor.py).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from twinloop import commanddoor, installs
from twinloop.memory import memory_root_of, write_problem
from twinloop.policy import (EDIT_TOOLS, NETWORK_TOOLS, OUTSIDE_PREFIX, READ_TOOLS, Decision, Verdict, _match, _mentions_credentials,
                             _rough_pieces, decide)
from twinloop.rules import Rules
from twinloop.workshop import TOOLS, Workshop

IN_THE_BOX = "in the box, which nothing leaves before the task is done"


def in_memory(raw: str, shop: Workshop) -> tuple[Path, Path] | None:
    """(page, its memory folder) if this path is in the memory."""
    p = Path(raw)
    p = Path(os.path.normpath(p if p.is_absolute() else shop.copy.project / p))
    top = memory_root_of(p, tuple(shop.memory))
    return (p, Path(os.path.abspath(top))) if top is not None else None


def decide_boxed(tool: str, tool_input: dict[str, Any], shop: Workshop, rules: Rules) -> Decision:
    if not isinstance(tool_input, dict):
        raise TypeError("tool input must be a dict")
    project = shop.copy.project
    if tool in NETWORK_TOOLS:
        return decide(tool, tool_input, project, rules)
    if tool not in TOOLS:
        return Decision(Verdict.DENY, f"there is no such tool here; use {', '.join(TOOLS)}, WebFetch or WebSearch")

    pieces: list[str] = []
    if tool == "Bash":
        cmd = str(tool_input.get("command", "")).strip()
        pieces = [*_rough_pieces(cmd), cmd]
        pieces += [p[len(OUTSIDE_PREFIX):].strip() for p in pieces if p.startswith(OUTSIDE_PREFIX)]
    if r := _match(rules.deny, tool, tool_input, project, pieces):
        return Decision(Verdict.DENY, f"denied by rule {r}")

    if tool == "Bash" and cmd.startswith(OUTSIDE_PREFIX):
        if _mentions_credentials(tool_input):
            return Decision(Verdict.DENY, "touches Claude login credentials")
        # Out of the box: always your decision, whatever the rules allow. You
        # can have made it before, for exactly this command (commanddoor.py).
        why = "runs outside the box, on your computer"
        found = commanddoor.look(commanddoor.plain(cmd), shop.home, project, [b.project for b in shop.writable])
        if isinstance(found, str):
            why += f" (your settings allow it, but it asks again: {found})"
        elif found and (r := _match(rules.ask, tool, tool_input, project, pieces)):
            why += f" (rule {r} always asks)"
        elif found:
            return Decision(Verdict.ALLOW, "your settings allow exactly this command on your computer ([doors] commands)", door=True)
        return Decision(Verdict.ASK, why, f"Bash:{cmd}")
    if r := _match(rules.ask, tool, tool_input, project, pieces):
        return Decision(Verdict.ASK, f"rule {r} always asks", sandbox=True)

    if tool == "Bash":
        if installs.plan(cmd, shop.copy.tree):
            if rules.installs == "ask":
                return Decision(Verdict.ASK, f'{installs.REASON} (installs = "ask")', f"Bash:{cmd}", sandbox=True)
            return Decision(Verdict.ALLOW, installs.REASON, sandbox=True)
        return Decision(Verdict.ALLOW, f"command {IN_THE_BOX}", sandbox=True)
    if tool in READ_TOOLS:
        return Decision(Verdict.ALLOW, f"read {IN_THE_BOX}", sandbox=True)
    assert tool in EDIT_TOOLS
    if where := in_memory(str(tool_input.get("file_path", "")), shop):
        # Checked again when it comes out; now the agent can still fix it.
        page, top = where
        copy = shop.notes.copy_of(top)
        if why := write_problem(tool, tool_input, copy / page.relative_to(top), copy, copy.parent):
            return Decision(Verdict.DENY, f"memory: {why}")
        if not rules.memory_auto:
            return Decision(Verdict.ASK, f"memory update (memory.auto = false): {page}", sandbox=True)
        return Decision(Verdict.ALLOW, "memory note (needs no approval; :memory undo reverts it)", sandbox=True)
    return Decision(Verdict.ALLOW, f"edit {IN_THE_BOX}", sandbox=True)  # your `ask` rules hold it at the way out
