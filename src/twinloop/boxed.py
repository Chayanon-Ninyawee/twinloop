"""The policy while the agent works in a box (box.py).

Inside the box nothing asks. A tool call is first routed: a project path
means the box's copy, except for reading what the box doesn't have
(installed packages, build output, secret files) and for memory, which are
the real ones. Whatever is routed to the box is allowed; everything else is
a door, and policy.decide() judges it as always, with the project as root.

Pure, like policy.py, apart from looking at the files. The routed input is
what must run: the gate keeps it for runnable_input().
"""

from __future__ import annotations

import dataclasses
import os
from pathlib import Path
from typing import Any

from twinloop import installs
from twinloop.box import Box, why_not_edit
from twinloop.policy import (EDIT_TOOLS, OUTSIDE_PREFIX, PATTERN_FIELDS, READ_TOOLS, Decision, Verdict, _match,
                             _mentions_credentials, _pattern_escapes, _rough_pieces, decide, resolve_path)
from twinloop.policy_paths import is_inside
from twinloop.rules import Rules

IN_THE_BOX = "in the box, which nothing leaves before the task is done"


def _rel(raw: str, box: Box) -> str | None:
    """`raw` as a path in the project, whichever of the two places it names."""
    p = Path(raw).expanduser()
    full = Path(os.path.normpath(p if p.is_absolute() else box.tree / p))
    for root in (box.tree, box.project):
        if full.is_relative_to(root):
            return str(full.relative_to(root))
    return None


def _is_memory(rel: str) -> bool:
    return Path(rel).parts[:1] == (".twinloop",)


def _read_place(raw: str, box: Box) -> str:
    rel = _rel(raw, box)
    if rel is None:
        return raw
    mine, real = box.tree / rel, box.project / rel
    # A file the agent deleted (still in `base`) is gone for it.
    if not _is_memory(rel) and (os.path.lexists(mine) or not os.path.lexists(real) or rel in box.base):
        return str(mine)
    return str(real)


def _edit_place(raw: str, box: Box) -> str:
    rel = _rel(raw, box)
    return raw if rel is None else str((box.project if _is_memory(rel) else box.tree) / rel)


def route(tool: str, tool_input: dict[str, Any], box: Box) -> dict[str, Any]:
    out = dict(tool_input)
    if tool in READ_TOOLS:
        field = READ_TOOLS[tool]
        if isinstance(out.get(field), str) and out[field]:
            out[field] = _read_place(out[field], box)
        elif tool in PATTERN_FIELDS:
            out[field] = str(box.tree)  # never where the engine happens to be
    elif tool in EDIT_TOOLS:
        for k, v in tool_input.items():
            if "path" in k.lower() and isinstance(v, str) and v:
                out[k] = _edit_place(v, box)
    return out


def as_project(value: Any, box: Box) -> Any:
    """The same input with your project's paths, for rules and for you."""
    if isinstance(value, str):
        return value.replace(str(box.tree), str(box.project))
    if isinstance(value, dict):
        return {k: as_project(v, box) for k, v in value.items()}
    if isinstance(value, list):
        return [as_project(v, box) for v in value]
    return value


def decide_boxed(tool: str, routed: dict[str, Any], box: Box, rules: Rules) -> Decision:
    """allow / ask / deny for a routed call."""
    if not isinstance(routed, dict):
        raise TypeError("tool input must be a dict")
    if _mentions_credentials(routed):
        return Decision(Verdict.DENY, "touches Claude login credentials")
    yours = as_project(routed, box)

    if tool == "Bash" and isinstance(routed.get("command"), str):
        cmd = routed["command"].strip()
        pieces = [*_rough_pieces(yours["command"]), yours["command"].strip()]
        pieces += [p[len(OUTSIDE_PREFIX):].strip() for p in pieces if p.startswith(OUTSIDE_PREFIX)]
        if r := _match(rules.deny, tool, yours, box.project, pieces):
            return Decision(Verdict.DENY, f"denied by rule {r}")
        if cmd.startswith(OUTSIDE_PREFIX):
            # Out of the box: always your decision, whatever the rules allow.
            return Decision(Verdict.ASK, "runs outside the box, on your computer", f"Bash:{cmd}")
        if r := _match(rules.ask, tool, yours, box.project, pieces):
            return Decision(Verdict.ASK, f"rule {r} always asks", sandbox=True)
        if rules.installs == "sandbox" and installs.plan(cmd, box.tree):
            return Decision(Verdict.ALLOW, installs.REASON, sandbox=True)
        return Decision(Verdict.ALLOW, f"command {IN_THE_BOX}", sandbox=True)

    if tool in READ_TOOLS and isinstance(routed.get(READ_TOOLS[tool]), str) and is_inside(routed[READ_TOOLS[tool]], box.tree):
        if r := _match(rules.deny, tool, yours, box.project, []):
            return Decision(Verdict.DENY, f"denied by rule {r}")
        if r := _match(rules.ask, tool, yours, box.project, []):
            return Decision(Verdict.ASK, f"rule {r} always asks")
        for field in PATTERN_FIELDS.get(tool, ()):
            if isinstance(routed.get(field), str) and _pattern_escapes(routed[field]):
                return Decision(Verdict.DENY, f"put the folder in `path` and only the pattern in `{field}`")
        return Decision(Verdict.ALLOW, f"read {IN_THE_BOX}")

    if tool in EDIT_TOOLS:
        raws = [v for k, v in routed.items() if "path" in k.lower() and isinstance(v, str) and v]
        ends = [resolve_path(x, box.tree) for x in raws]
        if ends and all(e.is_relative_to(box.tree) for e in ends):
            if r := _match(rules.deny, tool, yours, box.project, []):
                return Decision(Verdict.DENY, f"denied by rule {r}")
            for end in ends:
                if why := why_not_edit(str(end.relative_to(box.tree)), box.tree):
                    return Decision(Verdict.DENY, f"not possible with the edit tools: {why}")
            return Decision(Verdict.ALLOW, f"edit {IN_THE_BOX}")  # your `ask` rules hold it at the way out
        if any(e.is_relative_to(box.tree) or e.is_relative_to(box.dir) for e in ends):
            return Decision(Verdict.DENY, "not a file of the project")

    d = decide(tool, routed, box.project, rules)
    if tool in EDIT_TOOLS and d.verdict is Verdict.ALLOW and d.undoable:
        # Only the box's copy is edited unasked. (Can't happen: routed above.)
        return Decision(Verdict.ASK, "edit of the project itself, not of the box")
    return dataclasses.replace(d, sandbox=False) if tool != "Bash" else d
