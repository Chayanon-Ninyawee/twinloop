"""Asks you at start for what a project's `.twinloop.toml` wants
(projectfile.py), and opens or closes the doors by your answers.

No terminal, no answer, or anything but `y`: nothing opens.
"""

from __future__ import annotations

import asyncio
import dataclasses
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from twinloop import commanddoor, folderdoor, projectfile, sites, tooldoor
from twinloop.goal import Saved
from twinloop.policy_paths import shown
from twinloop.projectfile import DOOR_KINDS, Answer, Want
from twinloop.render import cut
from twinloop.rules import DOC_SITES, Rules


def in_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def say(text: str, err: bool = False) -> None:
    print(cut(shown(text), 700), file=sys.stderr if err else sys.stdout)


class Asker:
    """One question at a time."""

    def __init__(self, project: Path, path: Path) -> None:
        self.project, self.path = project, path
        self.enough = False  # you said: not now, for the rest too
        self.unanswered = 0
        self.first = True

    async def ask(self, w: Want, *extra: str) -> bool:
        """True for a yes. A no is kept; for a yes the caller does that, once
        the door is open."""
        if self.enough or not in_terminal():
            self.unanswered += 1
            return False
        if self.first:
            print()
            say(f"{self.path} asks for things that need your yes. Anyone who can change this project can write that file.")
            self.first = False
        print()
        say(f"  {w.title}")
        if w.why:
            say(f"    the project says: {w.why}")
        for text in (*extra, f"risk: {w.risk}"):
            say(f"    {text}")
        got = (await asyncio.to_thread(input, "  y yes · n no, don't ask again · Enter not now · q not now for all ")).strip().lower()
        if got in ("n", "no"):
            projectfile.answer(self.project, w.key, Answer(False))
        elif got not in ("y", "yes"):
            self.unanswered += 1
            self.enough = got == "q"
        return got in ("y", "yes")

    def done(self) -> None:
        if self.unanswered:
            n = self.unanswered
            say(f"twinloop: {n} thing{'s' * (n != 1)} {self.path.name} asks for {'are' if n != 1 else 'is'} not allowed: "
                + ("you're asked again at the next start" if in_terminal() else "start twinloop in a terminal to answer"), err=True)


async def rules_for(project: Path, base: Rules) -> Rules:
    """Your rules, refined by the project's file: what is stricter counts at
    once, each looser rule needs your yes."""
    pf = projectfile.load(project, base)
    if pf is not None and pf.error:
        say(f"twinloop: ignoring {pf.path}: {pf.error}", err=True)
        return base
    for w, _ in projectfile.gone(project, pf.wants if pf else (), ("setting", "allow")):
        projectfile.answer(project, w.key, None)
    if pf is None:
        return base
    if pf.stricter:
        say(f"twinloop: {pf.path.name} makes twinloop stricter in this project: {', '.join(pf.stricter)}")
    asker, yes = Asker(project, pf.path), set()
    before = projectfile.answers(project)
    for w in pf.wants:
        if w.key in before:
            if before[w.key].yes:
                yes.add(w.key)
        elif await asker.ask(w):
            projectfile.answer(project, w.key, Answer(True))
            yes.add(w.key)
    asker.done()
    return pf.with_yes(base, yes)


class Doors:
    def __init__(self, project: Path, gate: Any, log: Any) -> None:
        self.project, self.gate, self.log = project, gate, log
        self.boxed = gate.box is not None
        self.home = gate.shop.home if self.boxed else Path.home()
        self.was: dict[str, str] = {}  # folder name -> where it was, when only its access changed

    async def run(self) -> None:
        pf = projectfile.load(self.project, self.gate.rules or Rules())
        if pf is not None and (pf.error or pf.door_error):
            if not pf.error:  # that one was said already
                say(f"twinloop: ignoring [doors] in {pf.path}: {pf.door_error}", err=True)
            return  # and what is open stays: a typing mistake shouldn't throw your answers away
        kinds = DOOR_KINDS if self.boxed else ("site",)  # the others are doors of the box
        wants = [w for kind in kinds for w in (pf.doors if pf else ()) if w.kind == kind]
        for w, a in projectfile.gone(self.project, wants, kinds):
            if await self.close(w, a):
                projectfile.answer(self.project, w.key, None)
        if pf is not None:
            asker = Asker(self.project, pf.path)
            for kind in kinds:
                before = projectfile.answers(self.project)
                for w in wants:
                    if w.kind == kind and w.key not in before:
                        try:
                            await getattr(self, f"_{kind}")(w, asker)
                        except (OSError, ValueError) as exc:
                            say(f"  not opened: {w.title}: {exc}", err=True)
                if kind == "folder":  # a command may not use a folder the agent can change now
                    await self.gate.fill_box()
            asker.done()
        if self.gate.rules is not None:
            self.gate.rules = dataclasses.replace(self.gate.rules, sites=sites.for_project(self.project))

    def _opened(self, w: Want, opened: str) -> None:
        projectfile.answer(self.project, w.key, Answer(True, opened))
        if self.log:
            self.log.write("project_door", {"open": w.kind, "what": w.what, "how": w.how, "opened": opened})
        say(f"  ✓ {opened or 'it was open already'}")

    # -- closing --------------------------------------------------------------------

    async def close(self, w: Want, a: Answer) -> bool:
        """The file doesn't ask for it any more. Closes only what your yes to
        that question opened. False: it can't be closed yet."""
        if not a.yes or not a.opened:
            return True
        closed = False
        if w.kind == "folder":
            self.was[w.what] = a.opened
            f = folderdoor.which(a.opened, self.home, self.project)
            if f is not None and f.write == (w.how == "write"):  # else you opened it anew yourself
                if await self.gate.left_in(f):
                    say(f"twinloop: the project doesn't ask for {a.opened} any more, but the agent's work there isn't in your folder yet. "
                        "It stays open until that comes out, or you :close it", err=True)
                    return False
                closed = folderdoor.close(a.opened, self.home, self.project) is not None
        elif w.kind == "tool":
            closed = tooldoor.take_back(a.opened, self.project)
        elif w.kind == "command":
            closed = commanddoor.forget(a.opened, self.project)
        elif w.kind == "site":
            if closed := a.opened in sites.here(self.project):
                sites.set_here(a.opened, self.project, False)
        elif w.kind == "check":
            saved = Saved.load(self.gate.box.dir)
            if closed := saved.check == a.opened:
                saved.check = ""
                saved.save(self.gate.box.dir)
        if closed:
            if self.log:
                self.log.write("project_door", {"close": w.kind, "what": w.what, "opened": a.opened})
            say(f"twinloop: closed, because the project doesn't ask for it any more: {a.opened}")
        return True

    # -- opening: each goes through what `:open`, `:tools add` ... use -------------------

    async def _folder(self, w: Want, asker: Asker) -> None:
        if not await asker.ask(w):
            return
        write = w.how == "write"
        guess = Path(self.was.get(w.what) or self.project.parent / w.what)
        near = str(guess) if folderdoor.why_not(guess, self.home, self.project, write) is None else ""
        for _ in range(3):
            got = (await asyncio.to_thread(input, f"  where is it on this computer? {f'Enter: {shown(near)} · ' if near else ''}full path: ")).strip()
            if not (raw := got or near):
                break
            is_open = folderdoor.which(raw, self.home, self.project)
            if is_open is not None and (is_open.write or not write):
                self._opened(w, "")
                return
            try:
                p = await asyncio.to_thread(folderdoor.open_, raw, self.home, self.project, write)
            except (OSError, ValueError) as exc:
                say(f"  {exc}")
                continue
            self._opened(w, str(p))
            return
        asker.unanswered += 1

    async def _tool(self, w: Want, asker: Asker) -> None:
        path = shutil.which(w.what)
        if path is None:
            say(f"twinloop: the project uses {w.what}, which isn't on this computer's PATH", err=True)
            return
        p, real = Path(os.path.normpath(path)), Path(os.path.realpath(path))
        have = [Path(t.path) for t in await asyncio.to_thread(tooldoor.listed, self.home, self.project)] + [Path("/usr")]
        if any(p.is_relative_to(h) for h in have) or real.is_relative_to("/usr"):
            return  # in the box already
        if why := tooldoor.why_not(p, self.home, self.project):
            raise ValueError(f"{p}: {why}")
        if await asker.ask(w, f"on this computer: {p}" + (f" -> {real}" if real != p else "")):
            self._opened(w, str(await asyncio.to_thread(tooldoor.add, str(p), self.home, self.project)))

    async def _command(self, w: Want, asker: Asker) -> None:
        command, writable = commanddoor.plain(w.what), [b.project for b in self.gate.shop.writable]
        if command in commanddoor.listed(self.project):
            return
        if why := commanddoor.why_not(command, self.home, self.project, writable):
            raise ValueError(why)
        if await asker.ask(w):
            done, program = await asyncio.to_thread(commanddoor.allow, command, self.home, self.project, writable)
            self._opened(w, done)
            say(f"    program: {program.real} · it asks again if that file changes")

    async def _site(self, w: Want, asker: Asker) -> None:
        if w.what in DOC_SITES or w.what in sites.for_project(self.project) or self.gate.rules is None or self.gate.rules.web != "docs":
            return
        if why := sites.why_not(w.what):
            raise ValueError(why)
        if await asker.ask(w):
            sites.set_here(w.what, self.project, True)
            self._opened(w, w.what)

    async def _check(self, w: Want, asker: Asker) -> None:
        if Saved.load(self.gate.box.dir).check:  # yours counts
            return
        if await asker.ask(w):
            saved = Saved.load(self.gate.box.dir)
            saved.check = w.what
            saved.save(self.gate.box.dir)
            self._opened(w, w.what)
