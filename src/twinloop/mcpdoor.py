"""The MCP door: which MCP servers run in the box (`:mcp add <name> <command>`).

A server is a command that twinloop starts in the box and talks to over stdin
and stdout. It has what any command there has and no more, so what this door
adds is only that its tools are offered to the agent, in the server's words.

Only ui.py, with what you typed, and projectdoors.py, after your yes to the
exact command, call add(); only they take one away. The list is kept per
project, outside every project, with the tools you were told of (saw()).
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from twinloop.memory import SECRET_RE
from twinloop.render import has_control

NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,18}[a-z0-9])?")  # no "_": so mcp_<name>_<tool> says whose tool it is
MAX_SERVERS = 10
MAX_COMMAND = 500
NO_REMOTE = "remote MCP servers aren't supported: a server runs in the box, which has no network"
NO_LOGIN = ("MCP servers that need a login aren't supported: a password or key in the command would be in the box, in the log and in front "
            "of the agent, and the box has no network to use it on")
_URL = re.compile(r"\b(https?|wss?|sse)://[^\s'\"<>|;&)]+", re.I)
_SECRET = r"[\w-]*(?:token|secret|passw(?:or)?d|passphrase|api[-_]?key|access[-_]?key|private[-_]?key|credential)[\w-]*"
_LOGIN = re.compile(rf"(?:^|[\s;&|(\"']){_SECRET}=|(?:^|\s)--?{_SECRET}(?:[=\s]\S)|\bbearer\s+\S|\bauthorization:", re.I)


@dataclass(frozen=True)
class Entry:
    name: str
    command: str
    seen: dict[str, dict[str, str]] | None = field(default=None, compare=False)  # {tool: {"about", "mark"}}; None: never listed


def why_not(name: str, command: str) -> str | None:
    """Why this can't be a server, or None."""
    from twinloop.browser import why_not_there

    if not NAME.fullmatch(name):
        return "the name may have small letters, digits and - inside, at most 20"
    if not command or len(command) > MAX_COMMAND or not command.isprintable() or has_control(command):
        return f"the command must be one plain line of at most {MAX_COMMAND} characters"
    for m in _URL.finditer(command):
        if why_not_there(re.sub(r"^(?:wss?|sse)", "http", m[0], flags=re.I)):
            return NO_REMOTE
    if re.search(r"(?:^|[\s/])mcp-remote(?:$|[\s@])", command):
        return NO_REMOTE
    if SECRET_RE.search(command) or _LOGIN.search(command):
        return NO_LOGIN
    if "TWINLOOP_OUTSIDE" in command:
        return "a server runs only in the box"
    return None


# -- your list -------------------------------------------------------------------------


def _file() -> Path:
    from twinloop.memory import state_home

    return state_home() / "mcp.json"


def _load() -> dict[str, dict[str, dict[str, Any]]]:
    """{a project's path: {name: {"command", "seen"}}}. Unreadable: there is none."""
    try:
        out: dict[str, dict[str, dict[str, Any]]] = {}
        for project, servers in json.loads(_file().read_text(encoding="utf-8")).items():
            mine = out[str(project)] = {}
            for name, s in servers.items():
                if why_not(name, s["command"]) is None:
                    seen = s.get("seen")
                    mine[name] = {"command": s["command"], "seen": None if seen is None else {
                        str(t): {"about": str(v["about"]), "mark": str(v["mark"])} for t, v in seen.items()}}
        return out
    except (OSError, ValueError, AttributeError, TypeError, KeyError):
        return {}


def _save(data: dict[str, dict[str, dict[str, Any]]]) -> None:
    p = _file()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, p)


def listed(project: Path) -> list[Entry]:
    return [Entry(n, s["command"], s["seen"]) for n, s in sorted(_load().get(str(project), {}).items())]


def add(name: str, command: str, project: Path) -> Entry:
    """You add a server. Raises ValueError with the reason if it can't be."""
    command = command.strip()
    if why := why_not(name, command):
        raise ValueError(why)
    data = _load()
    mine = data.setdefault(str(project), {})
    if name in mine:
        raise ValueError(f"there is an MCP server {name} already ({mine[name]['command']}). Remove it first")
    if len(mine) >= MAX_SERVERS:
        raise ValueError(f"there are {MAX_SERVERS} MCP servers already: remove one first")
    mine[name] = {"command": command, "seen": None}
    _save(data)
    return Entry(name, command)


def remove(name: str, project: Path, command: str | None = None) -> bool:
    """Off the list. command: only if it's still this one. False: it wasn't there."""
    data = _load()
    mine = data.get(str(project), {})
    if name not in mine or command is not None and mine[name]["command"] != command:
        return False
    del mine[name]
    _save(data)
    return True


def saw(entry: Entry, tools: dict[str, dict[str, str]], project: Path) -> None:
    """You were told of these tools: a change from now on is news."""
    data = _load()
    mine = data.get(str(project), {}).get(entry.name)
    if mine is not None and mine["command"] == entry.command and mine["seen"] != tools:
        mine["seen"] = tools
        _save(data)
