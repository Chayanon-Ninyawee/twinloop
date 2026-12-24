"""The folders door: other folders of yours in the box (`:open PATH`).

What goes in is a copy, made the same way as the project's (box.Box): files
that look like secrets, files your rules don't let the agent read, sockets
and other special files never go in, and what appears in your folder later
does so only at the next task. The agent can read the copy and not change it.

Only ui.py calls open_() and close(), with what you typed. The list is kept
per project, outside every project, and shown at each start: an open door
must not be forgotten.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

from twinloop import tooldoor
from twinloop.sandbox import SENSITIVE_HOME

MAX_FILES = 200_000
MAX_SIZE = 5 << 30
MAX_OPEN = 20


@dataclass(frozen=True)
class Folder:
    path: str


def _file() -> Path:
    from twinloop.memory import state_home

    return state_home() / "folders.json"


def _load() -> dict[str, list[str]]:
    """{a project's path: [folders]}. Unreadable: nothing is open."""
    try:
        data = json.loads(_file().read_text())
        return {str(k): [str(x) for x in v] for k, v in data.items()}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def _save(data: dict[str, list[str]]) -> None:
    p = _file()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
    os.replace(tmp, p)


def _overlap(a: Path, b: Path) -> bool:
    return a.is_relative_to(b) or b.is_relative_to(a)


def why_not(p: Path, home: Path, project: Path) -> str | None:
    """Why this folder can't be opened, or None."""
    if Path(os.path.realpath(p)) != p:
        return "it's a link, or behind one"
    if not p.is_dir():
        return "it's not a folder" if p.exists() else "it doesn't exist"
    if why := tooldoor.why_not(p, home, project):
        return why
    if p.is_relative_to("/usr"):
        return "it's in the box already"
    if p.is_relative_to(home) and p.relative_to(home).parts[0] in SENSITIVE_HOME:
        return f"~/{p.relative_to(home).parts[0]} holds settings and private data of your programs"
    return None


def too_big(path: Path) -> str | None:
    """A copy is made of it, so not of a whole disk by mistake."""
    from twinloop.box import ENV_DIRS

    files = size = 0

    def unreadable(exc: OSError) -> None:
        raise exc

    for folder, dirs, names in os.walk(path, onerror=unreadable if not os.access(path, os.R_OK | os.X_OK) else None):
        dirs[:] = [d for d in dirs if d not in ENV_DIRS]
        for name in names:
            files += 1
            try:
                size += os.lstat(os.path.join(folder, name)).st_size
            except OSError:
                continue
        if files > MAX_FILES or size > MAX_SIZE:
            return f"it holds more than {MAX_FILES:,} files or {MAX_SIZE >> 30} GiB: open a smaller folder in it"
    return None


def open_(raw: str, home: Path, project: Path) -> Path:
    """You open a folder. Raises ValueError with the reason if it can't be."""
    p = Path(str(home) + raw[1:] if raw == "~" or raw.startswith("~/") else raw)
    if not p.is_absolute():
        raise ValueError("give the full path, such as ~/code/library")
    p = Path(os.path.realpath(p))  # where a link leads now; it isn't followed again later
    if p.is_file():
        raise ValueError(f"it's a file: open its folder ({p.parent}), or copy it into the project")
    if why := why_not(p, home, project):
        raise ValueError(f"{p}: {why}")
    data = _load()
    mine = data.get(str(project), [])
    if str(p) in mine:
        return p
    if other := next((x for x in mine if _overlap(p, Path(x))), None):
        raise ValueError(f"{other} is open and overlaps it: close that one first")
    if len(mine) >= MAX_OPEN:
        raise ValueError(f"{MAX_OPEN} folders are open already: close one first")
    if why := too_big(p):
        raise ValueError(why)
    data[str(project)] = sorted([*mine, str(p)])
    _save(data)
    return p


def close(raw: str, home: Path, project: Path) -> str | None:
    """The folder that was closed, or None: it wasn't open."""
    p = os.path.normpath(str(home) + raw[1:] if raw == "~" or raw.startswith("~/") else raw)
    data = _load()
    mine = data.get(str(project), [])
    found = next((x for x in mine if x in (p, os.path.realpath(p))), None)
    if found is not None:
        data[str(project)] = [x for x in mine if x != found]
        _save(data)
    return found


def listed(home: Path, project: Path) -> tuple[list[Folder], list[str]]:
    """What is open now, and why the others are left out. Checked again each
    time: a folder can have become a link to somewhere else."""
    ok, notes = [], []
    for x in _load().get(str(project), []):
        why = why_not(Path(x), home, project)
        if why is None:
            ok.append(Folder(x))
        else:
            notes.append(f"{x}: {why}")
    return ok, notes


def place(box_dir: Path, folder: Folder) -> Path:
    """Where its copy is kept."""
    return box_dir / "open" / hashlib.sha256(os.fsencode(folder.path)).hexdigest()[:20]


def for_the_agent(paths: list[str]) -> str:
    """Told to the agent when the list changes."""
    from twinloop.policy_paths import shown

    if not paths:
        return "[twinloop: no other folder than the project is in the box any more]"
    return ("[twinloop: the user opened these folders for you, at their usual paths in the box. They are read-only copies, "
            "without files that may hold passwords or keys: " + ", ".join(shown(p) for p in paths) + "]")
