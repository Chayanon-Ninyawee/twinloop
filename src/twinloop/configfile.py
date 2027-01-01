"""`:config`: your editor on twinloop's settings, which are three files.

- `mine`: `.twinloop.local.toml` in the project, yours alone and out of git.
- `shared`: `.twinloop.toml` in the project, for everyone who works on it.
- `user`: `~/.config/twinloop/config.toml`, for all your projects. Limits and
  VM images are only there: no project file can set them.

The two in the project are edited as a copy and written back by twinloop, and
only if they can be read: so what is new in the file afterwards is what you
wrote, and never half a file. This module opens no door and asks nothing:
ui.py does (`edited` in projectdoors.py).
"""

from __future__ import annotations

import asyncio
import os
import shlex
import stat
import subprocess
import tempfile
from pathlib import Path

from twinloop import localfile
from twinloop.projectfile import MAX_BYTES
from twinloop.rules import LOCAL_FILE, PROJECT_FILE

WHICH = {"": LOCAL_FILE, "mine": LOCAL_FILE, "shared": PROJECT_FILE}
USER = "user"

_DOORS = """
# [doors]
# folders  = [{ path = "~/Downloads" }, { path = "~/git/other", access = "write" }]   # folders the agent can read, or change too
# tools    = ["rg"]                                # programs of yours outside /usr, to use in the box
# commands = ["systemctl --user restart myapp"]   # run on your computer without asking, exactly these words
# sites    = ["docs.example.org"]                  # pages that open without asking
# mcp      = [{ name = "db", command = "uv run db-server" }]   # MCP servers, started in the box
#
# [git]
# protected = ["main"]                             # the agent's commits never reach these branches; []: commits on main are fine
# base = "upstream/main"                           # the project's main branch, which goals are measured against; without it: origin's
# catch_up = "always"                              # the goals' branches are rebuilt when that branch moved; "needed": only when they no longer fit
# together = false                                 # no branch twinloop/together, and no test of all unmerged goals' work as a whole
#
# [permissions]
# deny = ["Read(private/**)"]
# ask  = ["Edit(migrations/**)"]
# web  = "docs"                                    # allow, docs, ask or deny
"""

TEMPLATES = {
    LOCAL_FILE: "# Yours alone, for this project: twinloop keeps this file out of git and out of the box.\n"
                "# What you write here with :config counts at once. Take the # away from what you want.\n" + _DOORS,
    PROJECT_FILE: "# For everyone who works on this project (it's in git). What you write here with :config counts for you at once;\n"
                  "# everyone else is asked once for each line. A folder is a name here: where it is, each of you says.\n"
                  + _DOORS.replace('{ path = "~/Downloads" }, { path = "~/git/other", access = "write" }', '{ name = "library", access = "read" }'),
    USER: "# For all your projects. It applies from the next start of twinloop.\n"
          "#\n# [permissions]\n# web = \"docs\"\n# deny = [\"Read(~/private/**)\"]\n#\n"
          "# [approvals]\n# nudge_after = 3            # questions in a task before the next goes back to the agent once; 0: never\n# chain = 4                  # a command that chains more is sent back to be split\n# reading_minutes = 5        # each v in a question gives you this long\n# max_reading_minutes = 30\n# notify_seconds = 10        # a question waits this long before the desktop notification; 0: at once\n#\n"
          "# [memory]\n# lint_steps = 120          # tool calls one memory cleanup may make\n#\n"
          "# [auth]\n# env = \"stop\"             # stop when a key, another address or provider is in the environment; without it: the claude CLI uses it\n#\n"
          "# [auth.work]               # a sign-in: where requests go for some projects; never a key (keys stay in your environment)\n# set = { CLAUDE_CODE_USE_BEDROCK = \"1\", AWS_REGION = \"us-east-1\" }\n# projects = [\"~/git/work\"]  # or: default = true\n#\n"
          "# [btw]\n# model = \"haiku\"           # for side questions (:btw); without it: the model the main agent uses\n#\n"
          "# [box]\n# max_deletes = 25\n# memory_percent = 75\n# processes = 2000\n# disk_free_mb = 2048\n# run_lines = 5000\n",
}


def read(project: Path, name: str) -> bytes | None:
    """The file as it is; None: there is none. ValueError: not one to edit."""
    path = project / name
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"{name} is a link or not an ordinary file")
    if name == LOCAL_FILE and (why := localfile.why_not(project)):
        raise ValueError(f"{name}: {why}")
    if st.st_size > MAX_BYTES:
        raise ValueError(f"{name} is too big")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with open(fd, "rb") as f:
        return f.read(MAX_BYTES + 1)


def write(project: Path, name: str, raw: bytes) -> None:
    """Put it in place of the file, never through a link."""
    path = project / name
    if os.path.lexists(path) and not stat.S_ISREG(os.lstat(path).st_mode):
        raise ValueError(f"{name} is a link or not an ordinary file")
    fd, tmp = tempfile.mkstemp(prefix=f"{name}.", suffix=".tmp", dir=project)
    try:
        with open(fd, "wb") as f:
            f.write(raw)
        os.chmod(tmp, 0o600 if name == LOCAL_FILE else 0o644)
        os.replace(tmp, path)
    except OSError:
        if os.path.lexists(tmp):
            os.unlink(tmp)
        raise


def editor() -> list[str]:
    return shlex.split(os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi")


async def edit(text: str, name: str) -> str:
    """A copy of it in your editor, in a folder only you can read. The editor
    starts in your home folder, so it loads no settings from the project.
    OSError: no editor, or it ended with an error."""
    with tempfile.TemporaryDirectory(prefix="twinloop-") as folder:
        path = Path(folder, name.lstrip(".") if name != USER else "config.toml")
        path.write_text(text, encoding="utf-8")
        done = await asyncio.to_thread(subprocess.run, [*editor(), str(path)], cwd=Path.home())
        if done.returncode:
            raise OSError(f"{editor()[0]} ended with an error, so nothing was taken over")
        return path.read_text(encoding="utf-8", errors="replace")


async def edit_in_place(path: Path) -> None:
    """The user config itself: it may be a link into your own dotfiles."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not os.path.lexists(path):
        path.write_text(TEMPLATES[USER], encoding="utf-8")
    done = await asyncio.to_thread(subprocess.run, [*editor(), str(path)], cwd=Path.home())
    if done.returncode:
        raise OSError(f"{editor()[0]} ended with an error")


# -- lines twinloop writes for you -----------------------------------------------------------------

def with_item(text: str, key: str, item: str | bool | dict[str, str]) -> str:
    """The file's text with one more entry under [doors]: `key` is a list
    (folders, tools, commands, sites, mcp, images) or `kvm`. Your comments and
    layout stay. ValueError: the file can't be read as it is."""
    import tomlkit
    from tomlkit.exceptions import TOMLKitError

    try:
        doc = tomlkit.parse(text)
        doors = doc.get("doors")
        if doors is None:
            doors = doc["doors"] = tomlkit.table()
        if isinstance(item, bool):
            doors[key] = item
            return tomlkit.dumps(doc)
        have = doors.get(key)
        if have is None:
            have = doors[key] = tomlkit.array()
        if isinstance(item, dict):
            row = tomlkit.inline_table()
            row.update(item)
            item = row
        if not any(x == item for x in have):
            have.append(item)
        return tomlkit.dumps(doc)
    except (TOMLKitError, AttributeError, TypeError, ValueError) as exc:
        raise ValueError(str(exc) or type(exc).__name__) from None


def add(project: Path, key: str, item: str | bool | dict[str, str]) -> bool:
    """Write one entry into your own file for this project. False: it was
    there. OSError, ValueError: not written, and the file is as it was."""
    from twinloop import projectfile
    from twinloop.rules import Rules

    old = read(project, LOCAL_FILE)
    text = "" if old is None else old.decode("utf-8")
    new = with_item(text, key, item)
    if new == text:
        return False
    pf = projectfile.parsed(new.encode("utf-8"), project / LOCAL_FILE, Rules(), LOCAL_FILE)
    if pf.error or pf.door_error:
        raise ValueError(pf.error or pf.door_error)
    write(project, LOCAL_FILE, new.encode("utf-8"))
    localfile.keep_out_of_git(project)
    return True
