"""`:restart`: twinloop ends as `:exit` ends it and starts again with the same
options, in the same conversation. For after you reinstalled it. It installs
and updates nothing.

    cli.main()   at_start(): the program twinloop was started as, by its full path, and the environment then
    ui.py        command(): refused()? the program checked and tried (`--help`) -> a Plan; the loop ends
    cli.amain()  closes everything, as after `:exit`: mails go out, the box is shut, the log is closed
    cli.main()   the plan is carried out: the new copy takes this process's place (execve)
    the new copy cli.amain() sees MARK in its environment, and the Repl says one line

- Only ui.py calls command(), with what you typed, and only cli.main() carries
  the plan out, after everything is closed. Without a plan nothing happens, so
  the agent has no way to restart twinloop (tests/test_run.py holds the list).
- The program is the one of at_start(): PATH is never searched again. It's
  refused if it, a link to it or its folder is where the agent can put
  anything (commanddoor._why_not_program), when the plan is made and again
  right before it takes over.
- Nothing is closed before the new copy showed that it starts (`--help` ends
  with 0). If it can't take over after all (execve fails), the old copy starts
  over in this process, in the same conversation: cli.main().
- What stays is what stays after `:exit`: a stopped goal, the list of goals,
  what waits in `:waiting` and the box's contents are on disk. What `:exit`
  loses is lost: `:model`, `:away`, files you dragged in.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from twinloop.commanddoor import _why_not_program
from twinloop.policy_paths import shown
from twinloop.render import clean, cut

MARK = "TWINLOOP_RESTARTED"  # in the new copy's environment: it says the line, and takes it out
TRY_SECONDS = 60             # how long the new copy may take to print its help

PROGRAM: str | None = None        # what twinloop was started as: the full path, as it was at start
ENV: dict[str, str] | None = None  # the environment at start (cli.amain changes PATH)
CAME_BACK = False                 # this copy was started by `:restart`
_PLAN: Plan | None = None         # what `:restart` wants, until cli.main() carries it out
_exec = os.execve                 # tests put their own here


@dataclass(frozen=True)
class Plan:
    program: str             # the full path
    options: tuple[str, ...]  # what follows it
    env: dict[str, str]
    folders: tuple[Path, ...]  # where the agent can put anything, for the look right before

    @property
    def argv(self) -> list[str]:
        return [self.program, *self.options]


def at_start(argv0: str) -> None:
    """cli.main(), before anything else: how twinloop was started."""
    global PROGRAM, ENV, CAME_BACK
    CAME_BACK = os.environ.pop(MARK, None) is not None  # nothing twinloop starts inherits it
    ENV = dict(os.environ)
    path = os.path.abspath(argv0) if "/" in argv0 else shutil.which(argv0) if argv0 else None
    PROGRAM = os.path.abspath(path) if path else None


def options(args: Any) -> list[str]:
    """The options twinloop was started with (cli.parse_args), as words. Not
    the task, and not which conversation: command() adds that."""
    out = ["-C", str(args.project.expanduser().resolve())]
    if args.engine:
        out.append(f"--engine={args.engine}")
    out.append(f"--max-steps={args.max_steps}")
    if args.max_turns is not None:
        out.append(f"--max-turns={args.max_turns}")
    if args.approval_timeout is not None:
        out.append(f"--approval-timeout={args.approval_timeout}")
    if args.no_box:
        out.append("--no-box")
    if args.box:
        out.append("--box")
    if args.model:
        out.append(f"--model={args.model}")
    return out


def refused(ui: Any) -> str:
    """Why not now, or empty."""
    if ui._asked or ui._answering:
        return f"{ui._asked or 'a question'} waits for your answer: answer it first"
    if ui.queue_run is not None:
        return "the goals are being worked on: Ctrl+C stops them"
    if ui.goal is not None:
        return "a goal is being worked on: Ctrl+C stops it, and its work stays in the box"
    if ui.running:
        return "a task is running: Ctrl+C cancels it"
    if ui._run_proc is not None:
        return "a command of yours is running: Ctrl+C stops it"
    if ui._queue or str(getattr(ui.input, "draft", lambda: "")()).strip():
        return "the message you're writing would be lost: send it or empty the box first"
    if ui.attached:
        return f"the picture{'s' * (len(ui.attached) != 1)} for your next message would be lost: send the message, or :image remove all"
    if ui.drops.next or ui.drops.upload is not None:
        return "the files you dragged in for your next message would be lost: send the message, or :drop remove all"
    if ui._run_given is not None:
        return "the output of :run! that goes with your next message would be lost: send the message first"
    return ""


def folders(ui: Any) -> list[Path]:
    """Where the agent can put a program: the project and the folders opened
    to change. Without a box in your home folder nothing is left to start,
    so there it's none (as for mails, cli.py)."""
    gate = ui.gate
    if gate is None:
        return []
    project = Path(gate.project_root).resolve()
    if getattr(gate, "box", None) is None and Path.home().resolve().is_relative_to(project):
        return []
    shop = getattr(gate, "shop", None)
    return [project, *(Path(b.project) for b in (shop.writable if shop is not None else ()))]


def why_not_program(program: str | None, where: list[Path] | tuple[Path, ...]) -> str | None:
    """Why this program isn't started, or None."""
    if not program or not os.path.isabs(program):
        return "twinloop doesn't know which program it was started as"
    if any(Path(os.path.normpath(program)).is_relative_to(f) for f in where):  # also a link there that leads out
        return f"{shown(program)} is in a folder the agent can change"
    if why := _why_not_program(os.path.realpath(program), list(where)):
        return f"{shown(program)} isn't started: {why}"
    return None


def _try(program: str, env: dict[str, str]) -> str | None:
    """Does the new copy start at all? Its help, nothing more. Why not, or None."""
    try:
        done = subprocess.run([program, "--help"], env=env, cwd="/", stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE, timeout=TRY_SECONDS)
    except subprocess.TimeoutExpired:
        return f"it didn't even print its help in {TRY_SECONDS} seconds"
    except OSError as exc:
        return exc.strerror or str(exc)
    if done.returncode == 0:
        return None
    said = [line for line in done.stderr.decode("utf-8", "replace").splitlines() if line.strip()]
    return f"its --help ended with {done.returncode}" + (f": {cut(shown(said[-1].strip()), 300)}" if said else "")


def _which_conversation(ui: Any) -> list[str] | str:
    """The words that make the new copy go on with this conversation, or why it couldn't."""
    cid = ui.engine.conversation_id
    if cid:
        return [f"--resume={cid}"]
    if not ui.turns and ui.before_next is None:
        return []  # nothing was said yet: a new one, as now
    # After a rewind the conversation has no id until your next message: `-c` finds the rewind, if it's the latest in the logs.
    if not ui.rewound_here():
        return "the conversation has no id yet: send a message first"
    return ["--continue"]


async def command(ui: Any, arg: str) -> bool:
    """`:restart`, as you typed it. The only way in. True: the plan is made,
    and twinloop should end now as after `:exit`."""
    global _PLAN
    from twinloop.inputs import PREFIX

    if arg:
        ui.r.warn(f"usage: {PREFIX}restart (it takes no words: the same options, the same conversation)")
        return False
    if why := refused(ui):
        ui.r.warn(f"{PREFIX}restart: not now, {why}")
        return False
    if ui.started is None or ENV is None:
        ui.r.warn(f"{PREFIX}restart: twinloop doesn't know how it was started")
        return False
    where = tuple(folders(ui))
    if why := why_not_program(PROGRAM, where):
        ui.r.warn(f"{PREFIX}restart: {why}")
        return False
    assert PROGRAM is not None
    which = _which_conversation(ui)
    if isinstance(which, str):
        ui.r.warn(f"{PREFIX}restart: not now, {which}")
        return False
    env = dict(ENV)
    if why := await asyncio.to_thread(_try, PROGRAM, env):
        ui.r.warn(f"{PREFIX}restart: {shown(PROGRAM)} can't start ({why}) · this copy keeps running")
        return False
    if refused(ui):  # something began meanwhile
        ui.r.warn(f"{PREFIX}restart: not now, {refused(ui)}")
        return False
    _PLAN = Plan(PROGRAM, (*ui.started, *which), {**env, MARK: "1"}, where)
    ui.log.write("restart", {"program": PROGRAM, "options": list(_PLAN.options)})
    ui.r.dim(f"restarting {shown(PROGRAM)} …")
    return True


def planned() -> Plan | None:
    return _PLAN


def go() -> tuple[str, list[str]] | None:
    """cli.main(), after everything is closed. With a plan this doesn't come
    back: the new copy has taken this process's place. None: there was no
    plan. Else the new copy couldn't start: why, and the options with which
    the old one starts over."""
    global _PLAN
    plan, _PLAN = _PLAN, None
    if plan is None:
        return None
    why = why_not_program(plan.program, plan.folders)
    if why is None:
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except (OSError, ValueError):
            pass
        try:
            _exec(plan.program, plan.argv, plan.env)
            why = "it didn't take over"  # only a test's stand-in comes back
        except OSError as exc:
            why = exc.strerror or str(exc)
    return why, list(plan.options)


def as_at_start() -> None:
    """cli.main(), before the old copy starts over: the environment of the start (cli.amain changed PATH)."""
    if ENV is not None:
        os.environ.clear()
        os.environ.update(ENV)


def line(cid: str | None, tasks: int, rewound: bool, name: str = "") -> str:
    """What the new copy says. name: the conversation in words (transcript.named)."""
    name = f" · {clean(name)}" if name else ""
    if rewound:
        return f"twinloop was restarted · it goes on where you rewound to{name}"
    if cid:
        return f"twinloop was restarted · it goes on with conversation {clean(cid)} ({tasks} task{'s' * (tasks != 1)}){name}"
    return "twinloop was restarted · no conversation was begun, so this is a new one"
