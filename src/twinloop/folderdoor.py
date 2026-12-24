"""The folders door: other folders of yours in the box (`:open PATH [write]`).

What goes in is a copy, made the same way as the project's (box.Box): files
that look like secrets, files your rules don't let the agent read, sockets
and other special files never go in, and what appears in your folder later
does so only at the next task. The agent can read the copy and not change it.

With `write` it can change the copy too, and its work comes out after the
task by the project's rules: what runs by itself waits for your yes, your
version wins, one :undo takes back all of it. The two kinds of copy are kept
apart: a copy to read never turns into one whose changes come out.

Only ui.py, with what you typed, and projectdoors.py, after your yes at start,
call open_() and close(). The list is kept per project, outside every project, and shown at each start: an open door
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
    write: bool = False


def _file() -> Path:
    from twinloop.memory import state_home

    return state_home() / "folders.json"


def _load() -> dict[str, dict[str, str]]:
    """{a project's path: {folder: "read" or "write"}}. Unreadable: nothing is open."""
    try:
        data = json.loads(_file().read_text())
        return {str(k): {str(p): "write" if how == "write" else "read" for p, how in v.items()} for k, v in data.items()}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def _save(data: dict[str, dict[str, str]]) -> None:
    p = _file()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
    os.replace(tmp, p)


def _overlap(a: Path, b: Path) -> bool:
    return a.is_relative_to(b) or b.is_relative_to(a)


def why_not(p: Path, home: Path, project: Path, write: bool = False) -> str | None:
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
    return _why_not_write(p, project) if write else None


def _why_not_write(p: Path, project: Path) -> str | None:
    """Folders whose files are programs you use: new ones there would run
    outside the box without a question."""
    from twinloop import homelinks, sandbox

    if why := sandbox.unusable_reason(p):
        return why.replace("the project", "it").replace("this whole project", "all of it")
    if homelinks.on_path(p)[0]:
        return "programs in it are on your PATH, so it can only be opened to read"
    try:
        homelinks.used_by(project, p)
    except ValueError as exc:
        return str(exc)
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


def _typed(raw: str, home: Path) -> str:
    return str(home) + raw[1:] if raw == "~" or raw.startswith("~/") else raw


def split(arg: str, home: Path) -> tuple[str, bool]:
    """What you typed after `:open`: (folder, to change it too). A folder
    that is really called `x write` is that folder, to read."""
    path = arg.removesuffix(" write").rstrip()
    return (path, True) if path != arg and not os.path.lexists(_typed(arg, home)) else (arg, False)


def open_(raw: str, home: Path, project: Path, write: bool = False) -> Path:
    """You open a folder. Raises ValueError with the reason if it can't be.
    One that is open already changes to what you say now."""
    p = Path(_typed(raw, home))
    if not p.is_absolute():
        raise ValueError("give the full path, such as ~/code/library")
    p = Path(os.path.realpath(p))  # where a link leads now; it isn't followed again later
    if p.is_file():
        raise ValueError(f"it's a file: open its folder ({p.parent}), or copy it into the project")
    if why := why_not(p, home, project, write):
        raise ValueError(f"{p}: {why}")
    data = _load()
    mine = data.setdefault(str(project), {})
    how = "write" if write else "read"
    if mine.get(str(p)) == how:
        return p
    if str(p) not in mine:
        if other := next((x for x in mine if _overlap(p, Path(x))), None):
            raise ValueError(f"{other} is open and overlaps it: close that one first")
        if len(mine) >= MAX_OPEN:
            raise ValueError(f"{MAX_OPEN} folders are open already: close one first")
    if why := too_big(p):
        raise ValueError(why)
    mine[str(p)] = how
    _save(data)
    return p


def which(raw: str, home: Path, project: Path) -> Folder | None:
    """The open folder you mean, also one that can't be put in the box now."""
    p = os.path.normpath(_typed(raw, home))
    mine = _load().get(str(project), {})
    found = next((x for x in (p, os.path.realpath(p)) if x in mine), None)
    return Folder(found, mine[found] == "write") if found is not None else None


def close(raw: str, home: Path, project: Path) -> str | None:
    """The folder that was closed, or None: it wasn't open."""
    if (found := which(raw, home, project)) is None:
        return None
    data = _load()
    del data[str(project)][found.path]
    _save(data)
    return found.path


def listed(home: Path, project: Path) -> tuple[list[Folder], list[str]]:
    """What is open now, and why the others are left out. Checked again each
    time: a folder can have become a link to somewhere else."""
    ok, notes = [], []
    for x, how in sorted(_load().get(str(project), {}).items()):
        why = why_not(Path(x), home, project, how == "write")
        if why is None:
            ok.append(Folder(x, how == "write"))
        else:
            notes.append(f"{x}: {why}")
    return ok, notes


def place(box_dir: Path, folder: Folder) -> Path:
    """Where its copy is kept."""
    name = hashlib.sha256(os.fsencode(folder.path)).hexdigest()[:20]
    return box_dir / "open" / (f"{name}-write" if folder.write else name)


def with_work(box_dir: Path, project: Path) -> set[Path]:
    """Copies that can hold work which isn't in your folder yet. They stay
    until you close the folder, also while it can't be put in the box."""
    return {place(box_dir, Folder(x, True)) for x, how in _load().get(str(project), {}).items() if how == "write"}


def for_the_agent(folders: list[Folder]) -> str:
    """Told to the agent when the list changes."""
    from twinloop.policy_paths import shown

    if not folders:
        return "[twinloop: no other folder than the project is in the box any more]"
    read, write = ([shown(f.path) for f in folders if f.write is w] for w in (False, True))
    parts = []
    if read:
        parts.append("read-only copies: " + ", ".join(read))
    if write:
        parts.append("copies you may change, and twinloop brings your changes and commits there out after the task, as in the project: "
                     + ", ".join(write))
    return ("[twinloop: the user opened these folders for you, at their usual paths in the box, without files that may hold "
            "passwords or keys. " + ". ".join(p[0].upper() + p[1:] for p in parts) + "]")
