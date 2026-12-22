"""The one permission policy. Pure: (tool, input, project root) -> Decision.

Rules (v0.1):
- read inside the project            -> allow
- read outside the project           -> ask
- any edit / write                   -> ask
- read-only shell command in project -> allow (see bashsafe.py)
- any other shell command            -> ask
- any network tool                   -> ask
- anything that names Claude login credential files -> deny
- unknown tool                       -> ask
Errors are not handled here; the gate turns any exception into deny.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from twinloop.policy_paths import is_inside, resolve_path  # noqa: F401  (re-exported)


class Verdict(str, Enum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


@dataclass(frozen=True)
class Decision:
    verdict: Verdict
    reason: str


# tool name -> input field holding the path it reads ("" = optional, defaults to cwd)
READ_TOOLS: dict[str, str] = {
    "Read": "file_path",
    "Glob": "path",
    "Grep": "path",
    "NotebookRead": "notebook_path",
}
# Fields that hold glob patterns that may escape the search root.
PATTERN_FIELDS: dict[str, tuple[str, ...]] = {"Glob": ("pattern",), "Grep": ("glob",)}

EDIT_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"})
SHELL_TOOLS = frozenset({"Bash", "BashOutput", "KillShell", "KillBash", "Monitor"})
NETWORK_TOOLS = frozenset({"WebFetch", "WebSearch"})

# Best-effort tripwire: twinloop must never read or touch Claude login tokens.
CREDENTIAL_MARKERS = (".credentials.json", ".claude/.credentials", "claude-code-credentials")


def _mentions_credentials(value: Any) -> bool:
    if isinstance(value, str):
        return any(m in value for m in CREDENTIAL_MARKERS)
    if isinstance(value, dict):
        return any(_mentions_credentials(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(_mentions_credentials(v) for v in value)
    return False


def _pattern_escapes(pattern: str) -> bool:
    return pattern.startswith(("/", "~")) or ".." in Path(pattern).parts


def decide(tool: str, tool_input: dict[str, Any], project_root: Path) -> Decision:
    if not isinstance(tool_input, dict):
        raise TypeError(f"tool input must be a dict, got {type(tool_input).__name__}")

    if _mentions_credentials(tool_input):
        return Decision(Verdict.DENY, "touches Claude login credentials")

    if tool in READ_TOOLS:
        field = READ_TOOLS[tool]
        raw = tool_input.get(field)
        if raw is None or raw == "":
            if tool in ("Read", "NotebookRead"):
                return Decision(Verdict.ASK, f"{tool} without a path")
            raw = "."
        if not isinstance(raw, str):
            return Decision(Verdict.ASK, f"{tool} with a non-string path")
        for pf in PATTERN_FIELDS.get(tool, ()):
            pat = tool_input.get(pf)
            if isinstance(pat, str) and _pattern_escapes(pat):
                return Decision(Verdict.ASK, f"{tool} pattern may leave the project: {pat}")
        if is_inside(raw, project_root):
            return Decision(Verdict.ALLOW, "read inside project")
        return Decision(Verdict.ASK, f"read outside project: {raw}")

    if tool in EDIT_TOOLS:
        return Decision(Verdict.ASK, "edits always ask")
    if tool == "Bash":
        cmd = tool_input.get("command")
        if not isinstance(cmd, str):
            return Decision(Verdict.ASK, "shell command without a command string")
        from twinloop.bashsafe import analyze

        a = analyze(cmd, project_root)
        if a.safe:
            return Decision(Verdict.ALLOW, "read-only command inside the project")
        return Decision(Verdict.ASK, f"shell command ({a.reason})")
    if tool in SHELL_TOOLS:
        return Decision(Verdict.ASK, "shell commands always ask")
    if tool in NETWORK_TOOLS:
        return Decision(Verdict.ASK, "network use always asks")
    return Decision(Verdict.ASK, f"unknown tool: {tool}")
