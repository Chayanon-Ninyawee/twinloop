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
from collections.abc import Callable
from typing import Any

from twinloop import commanddoor, configfile, folderdoor, localfile, mcpdoor, projectfile, sites, tooldoor, vmdoor
from twinloop.policy_paths import shown
from twinloop.projectfile import DOOR_KINDS, FILES, Answer, Want
from twinloop.render import cut
from twinloop.rules import DOC_SITES, LOCAL_FILE, Rules, UnknownTool


def in_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def say(text: str, err: bool = False) -> None:
    print(cut(shown(text), 700), file=sys.stderr if err else sys.stdout)


class Asker:
    """One question at a time."""

    def __init__(self, project: Path, say: Callable[..., None] = say) -> None:
        self.project, self.say = project, say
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
            self.say(f"{self.project / w.file} asks for things that need your yes. "
                + ("It's meant to be yours alone: if you didn't write it, say no." if w.file == LOCAL_FILE
                   else "Anyone who can change this project can write that file."))
            self.last = w.file
        print()
        self.say(f"  {w.title}")
        if w.why:
            self.say(f"    the {'file' if w.file == LOCAL_FILE else 'project'} says: {w.why}")
        for text in (*extra, f"risk: {w.risk}"):
            self.say(f"    {text}")
        got = (await asyncio.to_thread(input, "  y yes · n no, don't ask again · Enter not now · q not now for all ")).strip().lower()
        if got in ("n", "no"):
            projectfile.answer(self.project, w.key, Answer(False, file=w.file))
        elif got not in ("y", "yes"):
            self.unanswered[w.file] += 1
            self.enough = got == "q"
        return got in ("y", "yes")

    def done(self) -> None:
        for file, n in self.unanswered.items():
            self.say(f"twinloop: {n} thing{'s' * (n != 1)} {file} asks for {'are' if n != 1 else 'is'} not allowed: "
                + ("you're asked again at the next start" if in_terminal() else "start twinloop in a terminal to answer"), err=True)


class Yours(Asker):
    """After `:config`: a line you just wrote there is your yes. Nothing is
    asked here, and everything else waits for the next start."""

    def __init__(self, project: Path, new: set[str], say: Callable[..., None] = say) -> None:
        super().__init__(project, say)
        self.new = new

    async def ask(self, w: Want, *extra: str) -> bool:
        if w.key in self.new:
            return True
        self.unanswered[w.file] += 1
        return False

    def done(self) -> None:
        for file, n in self.unanswered.items():
            self.say(f"{n} thing{'s' * (n != 1)} {file} asks for {'are' if n != 1 else 'is'} not allowed yet: you're asked at the next start")
        self.unanswered.clear()


def keys(project: Path, base: Rules, name: str) -> set[str]:
    """What this file asks for now, as Want.key, read as at start (the shared
    file first, with your answers). Unreadable or broken: nothing."""
    rules = base
    for n in FILES:
        pf = projectfile.load(project, rules, n)
        if n == name:
            return set() if pf is None or pf.error else {w.key for w in (*pf.wants, *pf.doors)}
        if pf is not None and not pf.error:
            said = projectfile.answers(project)
            rules = pf.with_yes(rules, {w.key for w in pf.wants if w.key in said and said[w.key].yes})
    return set()


async def edited(project: Path, gate: Any, log: Any, base: Rules, name: str, before: set[str] | None, say: Callable[..., None]) -> list[str]:
    """You changed this file with `:config`. What is new in it since `before`
    (keys()) was written by you, so it opens without a question; what is gone
    closes; the rest is as at start. `before` is None when the file couldn't be
    parsed before your edit: then nothing is proven new, so nothing opens
    without a question. Only ui.py calls this. Returns what is new."""
    new = set() if before is None else keys(project, base, name) - before
    for key in new:  # a no from before was to a line that was there: you wrote this one now
        a = projectfile.answers(project).get(key)
        if a is not None and not a.yes:
            projectfile.answer(project, key, None)
    asker = Yours(project, new, say)
    rules, old = await rules_for(project, base, asker), gate.rules
    if old is not None:
        gate.rules = dataclasses.replace(rules, memory=old.memory, memory_auto=old.memory_auto, sites=old.sites)
    await Doors(project, gate, log, asker).run()
    if log:
        log.write("config_edit", {"file": name, "new": sorted(new)})
    return sorted(new)


async def command_key(project: Path, gate: Any, log: Any, raw: str) -> tuple[str, str]:
    """You pressed `t` at the question for this command and confirmed its
    line. It's written under [doors] in your own file for this project and
    counts like one you wrote there with `:config`. Only ui.py calls this,
    with the command of the question you answered. Returns (the command as
    allowed, its program). OSError, ValueError: why not. Nothing is allowed
    then, and a line that couldn't be allowed isn't written."""
    if gate.box is None or gate.shop is None:
        raise ValueError("commands on your computer are allowed only with the box")
    home, writable = gate.shop.home, [b.project for b in gate.shop.writable]
    command = commanddoor.plain(raw)
    if commanddoor.line_for(command, home, project, writable) is None:  # checked again: it can have changed since the question
        raise ValueError("this command can't be allowed")
    w = Want("command", command, file=LOCAL_FILE)
    await asyncio.to_thread(configfile.add, project, "commands", command)
    done, program = await asyncio.to_thread(commanddoor.allow, command, home, project, writable)
    projectfile.answer(project, w.key, Answer(True, done, LOCAL_FILE))
    if log:
        log.write("project_door", {"open": w.kind, "what": w.what, "how": w.how, "opened": done, "file": w.file, "by": "key"})
    return done, program.real


async def rules_for(project: Path, base: Rules, asker: Asker | None = None) -> Rules:
    """Your rules, refined by the project's file and then by your own for this
    project: what is stricter counts at once, each looser rule needs your yes."""
    asker = asker or Asker(project)
    say, rules, wants, broken = asker.say, base, [], False
    for name in FILES:
        pf = projectfile.load(project, rules, name)
        if pf is None:
            continue
        if pf.stops:  # a rule that never matches: leaving the file out would hide that the rule does nothing
            raise UnknownTool(pf.error)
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
        for w, _ in projectfile.gone(project, wants, projectfile.RULE_KINDS):
            projectfile.answer(project, w.key, None)
    return rules


async def move(project: Path, gate: Any, log: Any, say: Callable[..., None] = say) -> list[str]:
    """Once for a project: what you had opened by command, before doors were
    lines in a file, is written into your own file for it, as if you had
    written it with `:config`. Nothing opens or closes by this. From then on
    only the files say what is open. Returns what was written."""
    if projectfile.moved(project):
        return []
    boxed = gate.box is not None
    home = gate.shop.home if boxed else Path.home()
    said = {(w.kind, a.opened) for w, a in projectfile.answered(project) if a.yes}
    todo: list[tuple[str, Any, Want, str]] = []  # the list in the file, the entry, what it asks, what is open
    if boxed:
        writable = [b.project for b in gate.shop.writable]
        for f in folderdoor.listed(home, project)[0]:
            how = "write" if f.write else "read"
            todo.append(("folders", {"path": f.path, **({"access": "write"} if f.write else {})}, Want("folder", f.path, how, file=LOCAL_FILE), f.path))
        for t in await asyncio.to_thread(tooldoor.listed, home, project):
            if t.yours:
                todo.append(("tools", {"path": t.path}, Want("tool", t.path, file=LOCAL_FILE), t.path))
        for c in commanddoor.listed(project):
            todo.append(("commands", c, Want("command", c, file=LOCAL_FILE), c))
        for e in mcpdoor.listed(project):
            todo.append(("mcp", {"name": e.name, "command": e.command}, Want("mcp", e.name, e.command, file=LOCAL_FILE), e.command))
        for i in vmdoor.listed(home, project, writable):
            todo.append(("images", {"name": i.name, "path": i.path}, Want("image", i.name, i.path, file=LOCAL_FILE), i.path))
        if vmdoor.kvm(project):
            todo.append(("kvm", True, Want("kvm", "kvm", "on", file=LOCAL_FILE), vmdoor.KVM))
    for host in sites.for_project(project):
        todo.append(("sites", host, Want("site", host, file=LOCAL_FILE), host))
    todo = [x for x in todo if (x[2].kind, x[3]) not in said]
    hidden = tooldoor.hidden(home, project) if boxed else []
    try:
        for key, item, _, _ in todo:
            configfile.add(project, key, item)
        for path in hidden:
            configfile.add(project, "without_tools", path)
    except (OSError, ValueError) as exc:
        say(f"twinloop: what you opened by command couldn't be written into {LOCAL_FILE} ({exc}). It stays open; fix the file, and "
            "the next start tries again", err=True)
        return []
    for _, _, w, opened in todo:
        if w.kind == "tool":
            tooldoor.add(opened, home, project)  # one you added for every project is this project's now
        elif w.kind == "site":
            sites.set_here(opened, project, True)
        projectfile.answer(project, w.key, Answer(True, opened, LOCAL_FILE))
    if hidden:
        tooldoor.without(hidden, home, project)
    projectfile.set_moved(project)
    done = [w.title for _, _, w, _ in todo] + [f"without the program {p}" for p in hidden]
    if done:
        if log:
            log.write("config_moved", {"n": len(done)})
        say(f"twinloop: {len(done)} thing{'s' * (len(done) != 1)} you opened by command {'are lines' if len(done) != 1 else 'is a line'} in "
            f"{project / LOCAL_FILE} now, and stay{'s' * (len(done) == 1)} open. From now on that file says what is open here: :config edits it")
        for line in done[:30]:
            say(f"  {line}")
    return done


class Doors:
    def __init__(self, project: Path, gate: Any, log: Any, asker: Asker | None = None) -> None:
        self.project, self.gate, self.log = project, gate, log
        self.asker = asker or Asker(project)
        self.say = self.asker.say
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
                self.say(f"twinloop: ignoring [doors] in {pf.path}: {pf.door_error}", err=True)
            if pf.old_check and self.boxed:
                self.say(f"twinloop: check under [doors] in {pf.path.name} does nothing any more: every goal has its own check now, as its last "
                    "line (check: <command>), or proposed by the agent for a goal you send without one")
            broken = broken or bool(pf.error or pf.door_error)  # rules_for said the first
            asked.update({w.same: w for w in pf.doors})
            if pf.without is not None and self.boxed and projectfile.moved(self.project):
                tooldoor.without(list(pf.without), self.home, self.project)
        kinds = DOOR_KINDS if self.boxed else ("site",)  # the others are doors of the box
        wants = [w for kind in kinds for w in asked.values() if w.kind == kind]
        if not broken:  # else what is open stays: a typing mistake shouldn't throw your answers away
            for w, a in projectfile.gone(self.project, wants, kinds):
                if await self.close(w, a):
                    projectfile.answer(self.project, w.key, None)
        asker = self.asker
        for kind in kinds if wants else ():
            for w in wants:
                if w.kind == kind and projectfile.settled(self.project, w) is None:
                    try:
                        await getattr(self, f"_{kind}")(w, asker)
                    except (OSError, ValueError) as exc:
                        self.say(f"  not opened: {w.title}: {exc}", err=True)
            if kind == "folder":  # a command may not use a folder the agent can change now
                await self.gate.fill_box()
                for note in self.gate.shop.folder_notes:  # open on your list, and still not there
                    self.say(f"  not in the box: {note}", err=True)
        for w in wants if self.boxed else ():
            if w.kind == "command" and (a := projectfile.settled(self.project, w)) is not None and a.yes:
                try:
                    await self._command_again(w, asker)
                except (OSError, ValueError) as exc:
                    self.say(f"  not allowed again: {w.title}: {exc}", err=True)
        asker.done()
        if self.gate.rules is not None:
            self.gate.rules = dataclasses.replace(self.gate.rules, sites=sites.for_project(self.project))

    def _opened(self, w: Want, opened: str) -> None:
        projectfile.answer(self.project, w.key, Answer(True, opened, w.file))
        if self.log:
            self.log.write("project_door", {"open": w.kind, "what": w.what, "how": w.how, "opened": opened, "file": w.file})
        self.say(f"  ✓ {opened or 'it was open already'}")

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
                    self.say(f"twinloop: {w.file} doesn't ask for {a.opened} any more, but the agent's work there isn't in your folder yet. "
                        "It stays open until that comes out (:waiting)", err=True)
                    return False
                closed = folderdoor.close(a.opened, self.home, self.project) is not None
        elif w.kind == "tool":
            closed = tooldoor.take_back(a.opened, self.project)
        elif w.kind == "command":
            closed = commanddoor.forget(a.opened, self.project)
        elif w.kind == "mcp":
            closed = mcpdoor.remove(w.what, self.project, a.opened)
        elif w.kind == "image":
            closed = any(i.name == w.what and i.path == a.opened for i in vmdoor.listed(self.home, self.project)) and vmdoor.remove(w.what, self.project)
        elif w.kind == "kvm":
            if closed := vmdoor.kvm(self.project):
                vmdoor.set_kvm(False, self.project)
        elif w.kind == "site":
            if closed := a.opened in sites.here(self.project):
                sites.set_here(a.opened, self.project, False)
        if closed:
            if self.log:
                self.log.write("project_door", {"close": w.kind, "what": w.what, "opened": a.opened})
            self.say(f"twinloop: closed, because {w.file} doesn't ask for it any more: {a.opened}")
        return True

    # -- opening ------------------------------------------------------------------------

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
        if isinstance(asker, Yours):  # no questions here: where it is, is asked at the next start
            self.say(f"  {w.title}: twinloop asks where it is at the next start. In {LOCAL_FILE} you can name it by its full path instead")
            asker.unanswered[w.file] += 1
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
                self.say(f"  {exc}")
                continue
            self._opened(w, str(p))
            return
        asker.unanswered[w.file] += 1

    async def _tool(self, w: Want, asker: Asker) -> None:
        by_path = w.what.startswith(("/", "~/"))  # only your own file can
        path = folderdoor._typed(w.what, self.home) if by_path else shutil.which(w.what)
        if by_path and not os.path.exists(path):
            raise ValueError(f"{path} doesn't exist")
        if path is None:
            self.say(f"twinloop: the project uses {w.what}, which isn't on this computer's PATH", err=True)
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
            self.say(f"    program: {program.real} · it asks again if that file changes")

    async def _command_again(self, w: Want, asker: Asker) -> None:
        """Your yes was for the program as it was. If it changed, the command
        asks each time it runs, until you say yes to the program as it is now."""
        command, writable = commanddoor.plain(w.what), [b.project for b in self.gate.shop.writable]
        found = commanddoor.look(command, self.home, self.project, writable)
        if not isinstance(found, str) or commanddoor.why_not(command, self.home, self.project, writable):
            return  # as you allowed it, gone from your list, or refused whatever the program is
        if await asker.ask(w, f"you said yes to this before, but {found}"):
            done, program = await asyncio.to_thread(commanddoor.allow, command, self.home, self.project, writable)
            self._opened(w, done)
            self.say(f"    program: {program.real} · it asks again if that file changes")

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

    async def _image(self, w: Want, asker: Asker) -> None:
        writable = [b.project for b in self.gate.shop.writable]
        there = next((i.path for i in vmdoor.listed(self.home, self.project, writable) if i.name == w.what), None)
        real = os.path.realpath(folderdoor._typed(w.how, self.home))
        if there == real:
            return
        if there is not None:
            raise ValueError(f"you have another image with this name: {there}")
        if why := vmdoor.why_not(Path(real), self.home, self.project, writable):
            raise ValueError(why)
        vmdoor.look(Path(real))  # ValueError: not an image that can start
        if await asker.ask(w, f"on this computer: {real}"):
            self._opened(w, (await asyncio.to_thread(vmdoor.add, w.what, real, self.home, self.project, writable)).path)

    async def _kvm(self, w: Want, asker: Asker) -> None:
        if vmdoor.kvm(self.project):
            return
        if why := vmdoor.no_kvm():
            raise ValueError(why)
        if await asker.ask(w):
            vmdoor.set_kvm(True, self.project)
            self._opened(w, vmdoor.KVM)
