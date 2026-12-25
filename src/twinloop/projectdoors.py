"""Asks you at start for what a project's `.twinloop.toml`, and your own
`.twinloop.local.toml`, want (projectfile.py), and opens or closes the doors by your answers.

No terminal, no answer, or anything but `y`: nothing opens.
"""

from __future__ import annotations

import asyncio
import dataclasses
import os
import shutil
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from twinloop import commanddoor, folderdoor, localfile, mcpdoor, projectfile, sites, tooldoor
from twinloop.goal import Saved
from twinloop.policy_paths import shown
from twinloop.projectfile import DOOR_KINDS, FILES, Answer, Want
from twinloop.render import cut
from twinloop.rules import DOC_SITES, LOCAL_FILE, Rules


def in_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def say(text: str, err: bool = False) -> None:
    print(cut(shown(text), 700), file=sys.stderr if err else sys.stdout)


class Asker:
    """One question at a time."""

    def __init__(self, project: Path) -> None:
        self.project = project
        self.enough = False  # you said: not now, for the rest too
        self.unanswered: Counter[str] = Counter()  # by file
        self.last = ""  # the file that asked last

    async def ask(self, w: Want, *extra: str) -> bool:
        """True for a yes. A no is kept; for a yes the caller does that, once
        the door is open."""
        if self.enough or not in_terminal():
            self.unanswered[w.file] += 1
            return False
        if w.file != self.last:
            print()
            say(f"{self.project / w.file} asks for things that need your yes. "
                + ("It's meant to be yours alone: if you didn't write it, say no." if w.file == LOCAL_FILE
                   else "Anyone who can change this project can write that file."))
            self.last = w.file
        print()
        say(f"  {w.title}")
        if w.why:
            say(f"    the {'file' if w.file == LOCAL_FILE else 'project'} says: {w.why}")
        for text in (*extra, f"risk: {w.risk}"):
            say(f"    {text}")
        got = (await asyncio.to_thread(input, "  y yes · n no, don't ask again · Enter not now · q not now for all ")).strip().lower()
        if got in ("n", "no"):
            projectfile.answer(self.project, w.key, Answer(False, file=w.file))
        elif got not in ("y", "yes"):
            self.unanswered[w.file] += 1
            self.enough = got == "q"
        return got in ("y", "yes")

    def done(self) -> None:
        for file, n in self.unanswered.items():
            say(f"twinloop: {n} thing{'s' * (n != 1)} {file} asks for {'are' if n != 1 else 'is'} not allowed: "
                + ("you're asked again at the next start" if in_terminal() else "start twinloop in a terminal to answer"), err=True)


async def rules_for(project: Path, base: Rules) -> Rules:
    """Your rules, refined by the project's file and then by your own for this
    project: what is stricter counts at once, each looser rule needs your yes."""
    asker, rules, wants, broken = Asker(project), base, [], False
    for name in FILES:
        pf = projectfile.load(project, rules, name)
        if pf is None:
            continue
        if pf.error:
            say(f"twinloop: ignoring {pf.path}: {pf.error}", err=True)
            broken = True
            continue
        if name == LOCAL_FILE and (note := localfile.keep_out_of_git(project)):
            say(f"twinloop: {note}", err=True)
        if pf.stricter:
            say(f"twinloop: {name} makes twinloop stricter in this project: {', '.join(pf.stricter)}")
        wants += pf.wants
        yes = set()
        for w in pf.wants:
            if (a := projectfile.settled(project, w)) is not None:
                if a.yes:
                    yes.add(w.key)
            elif await asker.ask(w):
                projectfile.answer(project, w.key, Answer(True, file=name))
                yes.add(w.key)
        rules = pf.with_yes(rules, yes)
    asker.done()
    if not broken:  # a typing mistake shouldn't throw your answers away
        for w, _ in projectfile.gone(project, wants, ("setting", "allow")):
            projectfile.answer(project, w.key, None)
    return rules


class Doors:
    def __init__(self, project: Path, gate: Any, log: Any) -> None:
        self.project, self.gate, self.log = project, gate, log
        self.boxed = gate.box is not None
        self.home = gate.shop.home if self.boxed else Path.home()
        self.was: dict[str, str] = {}  # folder name -> where it was, when only its access changed

    async def run(self) -> None:
        asked: dict[tuple[str, str], Want] = {}
        broken = False
        for name in FILES:  # yours second: it counts instead of the project's
            pf = projectfile.load(self.project, self.gate.rules or Rules(), name)
            if pf is None:
                continue
            if pf.door_error:
                say(f"twinloop: ignoring [doors] in {pf.path}: {pf.door_error}", err=True)
            broken = broken or bool(pf.error or pf.door_error)  # rules_for said the first
            asked.update({w.same: w for w in pf.doors})
        kinds = DOOR_KINDS if self.boxed else ("site",)  # the others are doors of the box
        wants = [w for kind in kinds for w in asked.values() if w.kind == kind]
        if not broken:  # else what is open stays: a typing mistake shouldn't throw your answers away
            for w, a in projectfile.gone(self.project, wants, kinds):
                if await self.close(w, a):
                    projectfile.answer(self.project, w.key, None)
        asker = Asker(self.project)
        for kind in kinds if wants else ():
            for w in wants:
                if w.kind == kind and projectfile.settled(self.project, w) is None:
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
        projectfile.answer(self.project, w.key, Answer(True, opened, w.file))
        if self.log:
            self.log.write("project_door", {"open": w.kind, "what": w.what, "how": w.how, "opened": opened, "file": w.file})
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
                    say(f"twinloop: {w.file} doesn't ask for {a.opened} any more, but the agent's work there isn't in your folder yet. "
                        "It stays open until that comes out, or you :close it", err=True)
                    return False
                closed = folderdoor.close(a.opened, self.home, self.project) is not None
        elif w.kind == "tool":
            closed = tooldoor.take_back(a.opened, self.project)
        elif w.kind == "command":
            closed = commanddoor.forget(a.opened, self.project)
        elif w.kind == "mcp":
            closed = mcpdoor.remove(w.what, self.project, a.opened)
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
            say(f"twinloop: closed, because {w.file} doesn't ask for it any more: {a.opened}")
        return True

    # -- opening: each goes through what `:open`, `:tools add` ... use -------------------

    async def _folder_at(self, w: Want, asker: Asker) -> None:
        """Your own file says where it is."""
        write, is_open = w.how == "write", folderdoor.which(w.what, self.home, self.project)
        if is_open is not None and (is_open.write or not write):
            return
        real = Path(os.path.realpath(folderdoor._typed(w.what, self.home)))
        if why := folderdoor.why_not(real, self.home, self.project, write):
            raise ValueError(why)
        if await asker.ask(w, f"on this computer: {real}"):
            self._opened(w, str(await asyncio.to_thread(folderdoor.open_, str(real), self.home, self.project, write)))

    async def _folder(self, w: Want, asker: Asker) -> None:
        if w.what.startswith(("/", "~/")):
            return await self._folder_at(w, asker)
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
        asker.unanswered[w.file] += 1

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

    async def _mcp(self, w: Want, asker: Asker) -> None:
        there = next((e.command for e in mcpdoor.listed(self.project) if e.name == w.what), None)
        if there == w.how:
            return
        if there is not None:
            raise ValueError(f"you have another MCP server with this name: {there}")
        if why := mcpdoor.why_not(w.what, w.how):
            raise ValueError(why)
        if await asker.ask(w):
            self._opened(w, mcpdoor.add(w.what, w.how, self.project).command)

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
