"""Mails to you while you're away (`[notify]` in your own config, `:notify`).

    [notify]
    email = "me@example.com"
    command = "msmtp"        # gets the address as its last word, and the mail on stdin
    events = ["passed", "failed", "needs_you", "goals", "approval", "limit"]
    approval_minutes = 1     # how long an approval waits before you get a mail

- Off without an address. cli.py reads the settings from your config only.
- What a mail says is put together here, from fixed words, the project's name,
  the first line of a goal, times and counts. Nothing the agent wrote gets in:
  reason() lets only sentences through that it knows.
- The mail program runs outside the box and without a shell. It can't be one
  the agent could change. It knows the password, twinloop doesn't: what the
  program prints is thrown away unread, because it could hold one.
- Sending only. Nothing reads an answer.
- Everything happens in the background, and what goes wrong is one line for
  you. Events close together become one mail.
"""

from __future__ import annotations

import asyncio
import os
import re
import shlex
import shutil
import signal
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from email import policy
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from pathlib import Path
from typing import Any

from twinloop.commanddoor import _reaches, _why_not_program
from twinloop.policy_paths import shown

EVENTS = ("passed", "failed", "needs_you", "goals", "approval", "limit")
ADDRESS = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._%+'-]{0,63}@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*")
GATHER = 20.0         # seconds an event waits for others
SECONDS = 60.0        # for the mail program
LEAVING = 15.0        # the same when twinloop ends
MAX_NAME, MAX_GOAL, MAX_GOALS = 100, 200, 50


@dataclass(frozen=True)
class NotifyConfig:
    """[notify] in the user config."""

    email: str = ""
    command: str = "msmtp"
    events: tuple[str, ...] = EVENTS
    approval_minutes: float = 1  # below the 2 minutes after which an approval is denied by default

    @classmethod
    def parse(cls, data: Any, source: str) -> NotifyConfig:
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise ValueError(f"{source}: [notify] must be a table")
        if unknown := set(data) - set(cls.__dataclass_fields__):
            raise ValueError(f"{source}: unknown notify setting(s): {', '.join(sorted(unknown))}")
        email = data.get("email", "")
        if not isinstance(email, str) or (email and (len(email) > 254 or not ADDRESS.fullmatch(email))):
            raise ValueError(f"{source}: notify.email must be one plain address, such as me@example.com")
        command = data.get("command", cls.command)
        try:
            if not isinstance(command, str) or not command.isprintable() or not shlex.split(command):
                raise ValueError
        except ValueError:
            raise ValueError(f"{source}: notify.command must be a program and its options on one line, such as msmtp") from None
        events = data.get("events", list(EVENTS))
        if isinstance(events, list) and "queue" in events:
            raise ValueError(f'{source}: notify.events: "queue" is called "goals" now (all goals have ended)')
        if not isinstance(events, list) or any(e not in EVENTS for e in events):
            raise ValueError(f"{source}: notify.events must be a list of {', '.join(EVENTS)}")
        minutes = data.get("approval_minutes", cls.approval_minutes)
        if not isinstance(minutes, (int, float)) or isinstance(minutes, bool) or not 0 < minutes <= 24 * 60:
            raise ValueError(f"{source}: notify.approval_minutes must be a number of minutes, above 0")
        return cls(email, command, tuple(events), minutes)


# -- what a mail says --------------------------------------------------------------

# Why a goal stopped, as goal.py says it. What follows a ": " there can be the
# agent's words or a file's name, and is left out.
REASONS = re.compile(
    r"the agent needs you|the agent says it's impossible|the agent stopped with an error"
    r"|\d+ rounds? without progress|your limit of [\d,]+ (?:new tokens|minutes|rounds) is used up"
    r"|the (?:check|review|test) couldn't run|the (?:reviewer|tester) gave no answer"
    r"|the reviewer said no \d+ times|the tester found problems \d+ times"
    r"|the usage limit of your plan was hit|the usage limit of your plan didn't reset in time")


def reason(why: str) -> str:
    start = why.partition(": ")[0].partition(" (")[0]
    return start if REASONS.fullmatch(start) else "see twinloop"


def _cut(text: str, most: int) -> str:
    text = shown(text)
    return text if len(text) <= most else text[:most - 1] + "…"


def first_line(goal: str) -> str:
    return _cut(next((s.strip() for s in goal.splitlines() if s.strip()), ""), MAX_GOAL)


@dataclass(eq=False)
class Note:
    """One event: a few words for the subject, and its lines."""

    kind: str
    title: str
    lines: list[str] = field(default_factory=list)


def message(email: str, project: str, notes: list[Note]) -> bytes:
    name = _cut(project, MAX_NAME)
    now = datetime.now().astimezone()
    msg = EmailMessage(policy=policy.SMTP.clone(linesep="\n"))  # programs like sendmail take plain line ends
    msg["To"] = email
    msg["Subject"] = _cut(f"twinloop, {name}: {', '.join(dict.fromkeys(n.title for n in notes))}", 250)
    msg["Date"] = format_datetime(now)
    msg["Message-ID"] = make_msgid(domain=email.rpartition("@")[2])  # else it names your computer
    msg["Auto-Submitted"] = "auto-generated"  # no out-of-office replies
    parts = [f"Project: {name}", *("\n".join([n.title[:1].upper() + n.title[1:], *(f"  {s}" for s in n.lines)]) for n in notes),
             "Sent by twinloop, which never reads replies."]
    msg.set_content("\n\n".join(parts) + "\n", cte="quoted-printable")
    return msg.as_bytes()


# -- sending -------------------------------------------------------------------------

# What the exit codes of sendmail-like programs mean (sysexits.h).
EXITS = {os.EX_NOUSER: "it doesn't know the address", os.EX_NOHOST: "it can't find the mail server", os.EX_UNAVAILABLE: "the mail server can't be reached or refused it",
         os.EX_TEMPFAIL: "the mail server can't be reached now", os.EX_NOPERM: "the mail server refused the login", os.EX_CONFIG: "its settings are missing or wrong"}


def program(command: str, folders: Iterable[Path] = ()) -> list[str]:
    """The words to start, or ValueError. folders: where the agent can put
    anything. Looked at before each mail: links and opened folders change."""
    words, folders = [os.path.expanduser(w) if w.startswith("~/") else w for w in shlex.split(command)], list(folders)
    if "/" in words[0] and not os.path.isabs(words[0]):
        raise ValueError("notify.command needs the program's full path, or only its name")
    path = shutil.which(words[0])  # cli.py took the project's folders out of PATH
    if path is None or not os.path.isabs(path):
        raise ValueError(f"there is no program {shown(words[0])}")
    inside = any(Path(os.path.normpath(path)).is_relative_to(f) for f in folders)  # also a link there that leads out
    if why := "the program is in a folder the agent can change" if inside else _why_not_program(os.path.realpath(path), folders):
        raise ValueError(f"{shown(words[0])} isn't used: {why}")
    for word in words[1:]:  # it runs from /, so only a path can lead there
        if "/" in word and (folder := _reaches(word, Path("/"), folders)):
            raise ValueError(f"notify.command uses {shown(str(folder))}, where the agent can put anything")
    return [path, *words[1:]]


async def deliver(argv: list[str], mail: bytes, seconds: float) -> str:
    """Hand a mail to the program. Why that failed, or empty."""
    name = shown(Path(argv[0]).name)
    try:
        # Its own session: no terminal to ask you on, and your Ctrl+C isn't for it.
        proc = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True, cwd="/")
    except (OSError, ValueError) as exc:
        return f"{name} couldn't start: {getattr(exc, 'strerror', None) or type(exc).__name__}"
    try:
        async with asyncio.timeout(seconds):
            await proc.communicate(mail)
    except TimeoutError:
        return f"{name} took longer than {seconds:g} seconds"
    except OSError as exc:
        return f"{name} didn't take the mail: {exc.strerror}"
    finally:
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)  # with what it started
            except ProcessLookupError:
                pass
            await proc.wait()
    if proc.returncode:
        return f"{name} ended with exit code {proc.returncode}" + (f": {EXITS[proc.returncode]}" if proc.returncode in EXITS else "")
    return ""


class Waiting:
    """An approval you haven't answered."""

    def __init__(self, mailer: Mailer, timeout: float | None):
        self.mailer, self.timeout = mailer, timeout
        self.note: Note | None = None
        self.timer: asyncio.TimerHandle | None = None
        self.again()

    def again(self) -> None:
        """You're there, reading it: the minutes start anew."""
        self._stop()
        if self.mailer.wants("approval"):
            self.timer = asyncio.get_running_loop().call_later(self.mailer.config.approval_minutes * 60, self._late)

    def _stop(self) -> None:
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        if self.note in self.mailer.waiting:
            self.mailer.waiting.remove(self.note)

    def _late(self) -> None:
        self.timer = None
        lines = [f"Time: {_minutes(self.mailer.config.approval_minutes)} so far, {_clock()}"]
        if self.timeout:
            lines.append(f"Without an answer within {_minutes(self.timeout / 60)} it's denied, and the agent goes on without it.")
        self.note = Note("approval", "an approval waits for you", lines)
        self.mailer.add(self.note)

    def over(self, answered: bool) -> None:
        if answered:
            self._stop()  # also a mail that isn't out yet
        elif self.timer is not None:
            self.timer.cancel()


def _minutes(n: float) -> str:
    n = round(n, 1)
    return f"{n:g} minute{'s' * (n != 1)}"


def _clock() -> str:
    return f"{datetime.now():%Y-%m-%d %H:%M}"


def _facts(seconds: float, tokens: int) -> list[str]:
    from twinloop.ui import _short_time

    return [f"Time: {_short_time(seconds)}, ended {_clock()}", f"Tokens: {tokens:,} new"]


class Mailer:
    """Only goal.py, goalqueue.py and ui.py report events here."""

    def __init__(self, config: NotifyConfig | None = None, project: Path | None = None, *, folders: Callable[[], list[Path]] = list,
                 failed: Callable[[str], None] = lambda text: None, log: Any = None):
        self.config, self.project, self.folders, self.failed, self.log = config or NotifyConfig(), project or Path.cwd(), folders, failed, log
        self.waiting: list[Note] = []
        self.sending: list[Note] = []
        self.last = ""  # how the latest mail went, for `:notify`
        self._task: asyncio.Task[None] | None = None
        self._now = asyncio.Event()  # twinloop ends: don't wait for more events

    @property
    def on(self) -> bool:
        return bool(self.config.email)

    def wants(self, kind: str) -> bool:
        return self.on and kind in self.config.events

    def problem(self) -> str:
        """Why no mail can be sent, as far as one can tell before, or empty."""
        try:
            program(self.config.command, self.folders())
        except (OSError, ValueError) as exc:
            return str(exc)
        return ""

    # -- events. None of these waits, or raises anything

    def goal(self, state: str, goal: str, why: str, seconds: float, tokens: int, whole: bool = True) -> None:
        """state: of goalqueue.py. whole: all of its work reached the project."""
        from twinloop.goalqueue import FAILED, NEEDS_YOU, PASSED

        kind, title = {PASSED: ("passed", "goal passed"), FAILED: ("failed", "goal failed"),
                       NEEDS_YOU: ("needs_you", "goal needs you")}.get(state, ("", ""))
        if kind:  # else you stopped it, so you're there
            result = {"passed": "passed" + ("" if whole else ", but some of its work waits for you in twinloop"),
                      "failed": f"failed ({reason(why)})", "needs_you": "needs you: the agent's question is in twinloop"}[kind]
            self.add(Note(kind, title, [f"Goal: {first_line(goal)}", f"Result: {result}", *_facts(seconds, tokens)]))

    def queue(self, items: list[Any], seconds: float, tokens: int) -> None:
        """items: the goals, as goalqueue.Item."""
        from twinloop.goalqueue import DROPPED, FAILED, NEEDS_YOU, OUT, PASSED, RUNNING, STOPPED, WAITING

        states = [i.state if i.state in (DROPPED, FAILED, NEEDS_YOU, OUT, PASSED, RUNNING, STOPPED, WAITING) else "unknown" for i in items]
        n = len(items)
        lines = [f"Result: {states.count(PASSED)} of {n} goal{'s' * (n != 1)} passed", *_facts(seconds, tokens)]
        lines += [f"{k}. {state}{', some of its work waits for you' if state == PASSED and i.held else ''}: {first_line(i.goal)}"
                  for k, (i, state) in enumerate(zip(items, states), 1)][:MAX_GOALS]
        if n > MAX_GOALS:
            lines.append(f"(+{n - MAX_GOALS} more)")
        self.add(Note("goals", "the goals ended", lines))

    def limit(self, goal: str, until: str, known: bool) -> None:
        """A goal waits for your plan's usage limit. until: a time of day,
        made by twinloop (events.reset_time)."""
        if not re.fullmatch(r"[\d: -]{5,16}", until):
            until = "see twinloop"
        self.add(Note("limit", "waiting for the usage limit", [
            f"Goal: {first_line(goal)}", f"Waiting until: {until}",
            "It goes on by itself then." if known else "When the limit resets isn't known, so it's tried again then."]))

    def approval(self, timeout: float | None) -> Waiting:
        return Waiting(self, timeout)

    def add(self, note: Note) -> None:
        if not self.wants(note.kind):
            return
        self.waiting.append(note)
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._work())

    # -- sending

    async def _work(self) -> None:
        while self.waiting:
            try:
                await asyncio.wait_for(self._now.wait(), GATHER)
            except TimeoutError:
                pass
            self.sending, self.waiting = self.waiting, []
            if self.sending:  # an approval can have been answered meanwhile
                if why := await self._send(self.sending):
                    self.failed(f"no mail was sent: {why} · :notify test tries again")
                self.sending = []

    async def _send(self, notes: list[Note]) -> str:
        """Why it failed, or empty."""
        try:
            argv = [*program(self.config.command, self.folders()), self.config.email]
            why = await deliver(argv, message(self.config.email, self.project.name or "/", notes), SECONDS)
        except Exception as exc:  # whatever it is, it's no reason to stop a goal
            why = shown(str(exc))[:300] or type(exc).__name__
        self.last = f"{'failed: ' + why if why else 'sent'}, {_clock()}"
        if self.log is not None:
            self.log.write("mail", {"events": [n.kind for n in notes], "why": why})
        return why

    async def test(self) -> str:
        """`:notify test`: one now. Why it failed, or empty."""
        return await self._send([Note("test", "a test", ["You asked for it with :notify test. Mails work.", f"Time: {_clock()}"])])

    async def close(self) -> None:
        """twinloop ends: what still waits goes out now, within LEAVING seconds."""
        self._now.set()
        if self._task is None or self._task.done():
            return
        try:
            await asyncio.wait_for(self._task, LEAVING)
        except TimeoutError:
            self.failed(f"no mail was sent: twinloop ended, and {shown(self.config.command)} took longer than {LEAVING:g} seconds")
