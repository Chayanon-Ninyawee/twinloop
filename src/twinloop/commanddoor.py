"""The commands door: exact commands you let the agent run on your computer
without asking (`[doors] commands` in your settings).

The agent can choose only when it runs, nothing else: not a word of it, not
the program, and not a file it uses. So:
- one plain program with fixed words, started directly, without a shell;
- it runs from your home folder, not from the project, and may not name the
  project or a folder the agent can change;
- the program is the file you had when you allowed it. If that changes, the
  command asks again.

What twinloop can't see: libraries and settings the program loads, and
services it talks to. The manual says so (docs/manual/box.md).

Only projectdoors.py, after your yes (at start, or a line you wrote with `:config`),
call allow() and forget(). The list is kept per project, outside every project.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from twinloop.policy import OUTSIDE_PREFIX

MAX_COMMANDS = 20
MAX_SCRIPT = 1 << 20
# Anything a shell would do something with. There is no shell, so it would
# mean something else than you expect.
SHELL_SIGNS = set("$`|&;<>(){}[]*?~!#\\\n\r\t")


@dataclass(frozen=True)
class Program:
    path: str  # as found on your PATH
    real: str  # links followed
    sha256: str


@dataclass(frozen=True)
class Ready:
    """An allowed command, checked just now."""

    argv: tuple[str, ...]
    program: str


def _file() -> Path:
    from twinloop.memory import state_home

    return state_home() / "commands.json"


def _load() -> dict[str, dict[str, Program]]:
    """{a project's path: {command: its program}}. Unreadable: nothing is allowed."""
    try:
        data = json.loads(_file().read_text())
        return {str(k): {str(c): Program(str(p["path"]), str(p["real"]), str(p["sha256"])) for c, p in v.items()}
                for k, v in data.items()}
    except (OSError, ValueError, AttributeError, TypeError, KeyError):
        return {}


def _save(data: dict[str, dict[str, Program]]) -> None:
    p = _file()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({k: {c: vars(x) for c, x in v.items()} for k, v in data.items()}, indent=1, sort_keys=True))
    os.replace(tmp, p)


def plain(command: str) -> str:
    """Without the prefix that sends a command out of the box."""
    return command.strip().removeprefix(OUTSIDE_PREFIX).strip()


@lru_cache(maxsize=64)
def _hash(path: str, _sig: tuple[int, ...]) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _sha256(path: str) -> str:
    st = os.stat(path)
    return _hash(path, (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns))


def _reaches(word: str, home: Path, folders: Iterable[Path]) -> Path | None:
    """The folder of the agent's that this word leads into or contains."""
    parts = {word, *re.split(r"[=:,@]", word)}
    if word.startswith("-"):
        parts.add(re.sub(r"^-+[A-Za-z]?", "", word))  # -C/some/folder
    for folder in folders:
        if str(folder) in word:
            return folder
        for part in parts:
            if not part:
                continue
            for p in {os.path.normpath(home / part), os.path.realpath(home / part)}:
                if Path(p).is_relative_to(folder) or folder.is_relative_to(p):
                    return folder
    return None


def why_not(command: str, home: Path, project: Path, writable: Iterable[Path] = ()) -> str | None:
    """Why these words can't be allowed, or None."""
    from twinloop import risk
    from twinloop.policy import _mentions_credentials
    from twinloop.shellscan import INTERP, RUNS_A_COMMAND, SHELL_C, nested_commands, unwrap

    if not command or len(command) > 500 or not command.isprintable():
        return "it must be one plain line"
    if found := sorted(SHELL_SIGNS & set(command)):
        return f"it runs without a shell, so it can't use {' '.join(found)} (write full paths and one command)"
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        return f"its quotes don't match ({exc})"
    if not argv or "=" in argv[0]:
        return "it must start with a program"
    prog = Path(argv[0]).name
    if prog in SHELL_C or INTERP.match(prog) or prog in risk.SHELLS:
        return f"{prog} runs whatever a script says: make the script executable and allow it by its own path"
    if unwrap(list(argv)) != argv or prog in RUNS_A_COMMAND or nested_commands(command):
        return "it runs another program, which twinloop couldn't watch for changes: allow that program itself"
    if _mentions_credentials({"command": command}):
        return "it touches your Claude login"
    folders = [project, *writable]
    if prog == "git":
        return "git works on the project, where the agent can put anything: it asks each time"
    for word in argv[1:]:  # the program itself: _why_not_program()
        if folder := _reaches(word, home, folders):
            return f"it uses {folder}, where the agent can put anything: such a command asks each time"
    a = risk.assess("Bash", {"command": command}, project)
    if a.level == "high":
        return f"high risk, which always asks: {next(n for lv, n in a.ranked() if lv == 'high')}"
    return None


def _why_not_program(real: str, folders: list[Path]) -> str | None:
    p = Path(real)
    if any(p.is_relative_to(f) for f in folders):
        return "the program is in a folder the agent can change"
    try:
        for x in (p, p.parent):
            st = os.stat(x)
            if st.st_uid not in (0, os.getuid()):
                return f"{x} belongs to someone else"
            if st.st_mode & 0o002 and not st.st_mode & stat.S_ISVTX:
                return f"others can change {x}"
        if not stat.S_ISREG(os.stat(p).st_mode) or not os.access(p, os.X_OK):
            return "it's not a program that can be started"
        with open(p, "rb") as f:
            text = f.read(MAX_SCRIPT)
    except OSError as exc:
        return f"its program can't be read ({exc.strerror})"
    if text.startswith(b"#!"):
        first = text.split(b"\n", 1)[0][2:].decode("utf-8", "replace").split()
        if any(w.startswith("/") and Path(os.path.realpath(w)).is_relative_to(f) for w in first for f in folders):
            return "it's started by a program the agent can change"
        if any(os.fsencode(f) in text for f in folders):
            return "it's a script that names a folder the agent can change, so it could run the agent's code"
    return None


def allow(raw: str, home: Path, project: Path, writable: Iterable[Path] = ()) -> tuple[str, Program]:
    """You allow a command. Raises ValueError with the reason if it can't be.
    Allowing one again takes its program as it is now."""
    command = plain(raw)
    path, real = _program(command, home, project, writable)
    data = _load()
    mine = data.setdefault(str(project), {})
    if command not in mine and len(mine) >= MAX_COMMANDS:
        raise ValueError(f"{MAX_COMMANDS} commands are allowed already: take one out first")
    mine[command] = Program(path, real, _sha256(real))
    _save(data)
    return command, mine[command]


def _program(command: str, home: Path, project: Path, writable: Iterable[Path]) -> tuple[str, str]:
    """The program these words would start: (as found, the file itself).
    ValueError: why the command can't be allowed."""
    folders = [project, *writable]
    if why := why_not(command, home, project, writable):
        raise ValueError(why)
    name = shlex.split(command)[0]
    if "/" in name and not os.path.isabs(name):
        raise ValueError("give the full path of the program")
    path = shutil.which(name)
    if path is None or not os.path.isabs(path):
        raise ValueError(f"there is no program {name} on your PATH")
    real = os.path.realpath(path)
    if any(Path(os.path.normpath(path)).is_relative_to(f) for f in folders):
        raise ValueError("the program is in a folder the agent can change")
    if why := _why_not_program(real, folders):
        raise ValueError(why)
    return path, real


def line_for(raw: str, home: Path, project: Path, writable: Iterable[Path] = ()) -> str | None:
    """The line under `[doors]` in your settings that would let exactly this
    command run without asking, or None: it can't be allowed, or its words
    wouldn't survive being written there. Only a hint for you: it allows
    nothing, and the same checks run again when you write the line."""
    import json

    command = plain(raw)
    try:
        _program(command, home, project, list(writable))
    except (ValueError, OSError):
        return None
    if "\\" in command or len(command) > 200:
        return None
    return f"commands = [{json.dumps(command, ensure_ascii=False)}]"


def forget(raw: str, project: Path) -> bool:
    """False: it wasn't allowed."""
    data = _load()
    if data.get(str(project), {}).pop(plain(raw), None) is None:
        return False
    _save(data)
    return True


def listed(project: Path) -> list[str]:
    return sorted(_load().get(str(project), {}))


def look(command: str, home: Path, project: Path, writable: Iterable[Path] = ()) -> Ready | str | None:
    """None: you didn't allow exactly this. Ready: it may run now. Else why
    it asks again. Everything is checked each time: a folder can have been
    opened, or a link changed, since you allowed it."""
    writable = list(writable)
    program = _load().get(str(project), {}).get(command)
    if program is None:
        return None
    if why := why_not(command, home, project, writable):
        return why
    try:
        if os.path.realpath(program.path) != program.real or _sha256(program.real) != program.sha256:
            return "its program changed since"
    except OSError:
        return "its program is gone"
    if why := _why_not_program(program.real, [project, *writable]):
        return why
    return Ready(tuple(shlex.split(command)), program.path)


def for_the_agent(commands: list[str]) -> str:
    """Told to the agent when the list changes."""
    if not commands:
        return "[twinloop: no command is allowed on the user's computer without asking any more]"
    return ("[twinloop: the user lets you run these exact commands on their real computer without asking, also during a goal: "
            + "; ".join(f"`{OUTSIDE_PREFIX} {c}`" for c in commands)
            + ". Any other wording asks. They run from the user's home folder and don't see your unfinished work.]")
