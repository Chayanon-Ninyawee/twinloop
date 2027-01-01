"""The box as a whole: what is in it, and running the agent's tools there.

    box.py       the copy of the project, and what may come out of it
    wall.py      the list of what exists inside, as a bwrap command line
    openbox.py   that sandbox while it's open, with box_helper.py in it
    tooldoor.py  programs from outside /usr
    vmdoor.py    images for virtual machines, and /dev/kvm
    notes.py     the copy of the memory
    this file    puts them together

The gate decides; nothing here does. What runs outside the box is only
on_computer(), for a command you said yes to, and the package download.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import signal
import tempfile
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from twinloop import box_browser, box_helper, box_mcp, box_screen, box_vm, drop, installs, sandbox, tooldoor, vmdoor, wall
from twinloop.box import Box, Brought, Entry
from twinloop.commanddoor import Ready
from twinloop.notes import Notes
from twinloop.openbox import Answer, Limits, OpenBox, over_limit
from twinloop.wall import FOLDERS, MEMORY, OWN, PACKAGES, PROJECT, Mount

HELPER = "/run/twinloop/helper.py"
DRIVER = "/run/twinloop/box_browser.py"  # the helper looks for these four next to itself
SCREEN = "/run/twinloop/box_screen.py"
VM = "/run/twinloop/box_vm.py"
MCP = "/run/twinloop/box_mcp.py"
SKILLS = "/run/twinloop/skills"  # skills.INSIDE
TESTED = "/run/twinloop/tester"  # pictures of a goal's tester, for the agent to look at


def _schema(required: str, **props: Any) -> dict[str, Any]:
    kinds = {str: "string", int: "integer", bool: "boolean"}
    return {"type": "object", "required": required.split(), "additionalProperties": False,
            "properties": {k: v if isinstance(v, dict) else {"type": kinds[v]} for k, v in props.items()}}


# The agent's tools: name, description, inputs, only reads. Any engine can offer these.
SPECS: tuple[tuple[str, str, dict[str, Any], bool], ...] = (
    ("Read", "Read a file. Text comes with numbered lines, each as number, tab and text, and at most 2000 lines at once. Use offset and "
             "limit for a part of a long file. Read also shows pictures (png, jpg, gif, webp) and the text of PDFs, where pages is a "
             "range such as \"1-5\".",
     _schema("file_path", file_path=str, offset=int, limit=int, pages=str), True),
    ("Write", "Create a file, or replace all of it. To change part of a file use Edit.",
     _schema("file_path content", file_path=str, content=str), False),
    ("Edit", "Replace exact text in a file. old_string must match exactly, without the line numbers that Read adds. It must be unique "
             "in the file, unless replace_all is true.", _schema("file_path old_string new_string", file_path=str, old_string=str, new_string=str,
                                             replace_all=bool), False),
    ("Glob", "Find files by name, such as **/*.py. Newest first.", _schema("pattern", pattern=str, path=str), True),
    ("Grep", "Search file contents with a ripgrep regular expression.",
     _schema("pattern", pattern=str, path=str, glob=str, output_mode={"type": "string", "enum": ["files_with_matches", "content", "count"]},
             context=int, ignore_case=bool, head_limit=int), True),
    ("Bash", "Run a bash command in the project folder. Each call starts there again. The timeout is in seconds, 120 by default and at most 3600. "
             "A program started with & keeps running between calls. Use Read, Edit, Glob and Grep for files instead of cat, sed, find and grep.",
     _schema("command", command=str, timeout=int), False),
)
TOOLS = tuple(s[0] for s in SPECS)

BASE_ENV = {**sandbox.TOOL_ENV, "TWINLOOP_SANDBOX": "1", "CARGO_NET_OFFLINE": "true", "GOPROXY": "off",
            "GOTOOLCHAIN": "local", "COREPACK_ENABLE_NETWORK": "0"}


MAX_CHECK = 1 << 20  # of a check's output: the end is kept


@dataclass(frozen=True)
class Checked:
    """How a goal's check ended."""

    code: int | None  # None: twinloop stopped it, see why
    output: str
    why: str = ""
    seconds: float = 0
    put_back: tuple[tuple[str, str], ...] = ()  # files you froze, and what the agent had done to them
    packages: tuple[tuple[str, str], ...] = ()  # folders the agent could change, and the lock they were installed from (installs.fresh)

    @property
    def passed(self) -> bool:
        return self.code == 0


class Workshop:
    def __init__(self, copy: Box, session: int, limits: Limits = Limits()):
        self.copy = copy  # replaced before each task: what must not change can be new
        self.session = session
        self.home = Path.home().resolve()
        self.memory: list[Path] = []  # trusted memory folders
        self.notes = Notes(copy.dir / "memory", copy.project)
        self.folders: list[Box] = []  # copies of folders you opened (folderdoor.py)
        self.writable: list[Box] = []  # those whose changes come out
        self.folder_notes: list[str] = []  # why one of those isn't in the box
        self.remarks: list[str] = []  # what couldn't be put in, for you
        self.images: dict[str, str] = {}  # what a VM can start from, {name: format}, as of the last plan()
        self.mounts: list[Mount] = []  # as of the last time it opened
        self.open = OpenBox(self._argv, copy.dir, limits)
        self.reading = False  # see for_reviewer()
        self.testing: dict[str, Mount | None] | None = None  # see for_tester(): what is mounted there instead
        self._own = copy.dir / "own"
        self.tested = self._own / "tested"
        self.dropped = drop.place_for(self._own, session)  # dropping.py fills it, also while the box is open
        self.skills: Path | None = None  # the skills the agent can load, as files (show_skills)
        self._left_running: int | None = None  # which opening of the box has a program started with &

    def for_reviewer(self) -> Workshop:
        """A box of its own for the reviewer of a goal, a draft or sub-agents:
        the same files, nothing to change, an empty /tmp and no notes. Only use
        it while the agent's is idle (for sub-agents: shut); close() it before
        the work comes out."""
        shop = Workshop(self.copy, self.session, self.open.limits)
        shop.folders, shop.writable, shop.reading = list(self.folders), list(self.writable), True
        return shop

    @contextlib.asynccontextmanager
    async def for_tester(self, seconds: float) -> AsyncIterator[Workshop]:
        """A box of its own for the tester of a goal: the same files and
        packages as the check's box, and nothing of the agent's words: no notes,
        no git. Everything it changes is thrown away; its /tmp is on the disk
        until then, because a VM can fill it. Only while the agent's is shut,
        for all of the time."""
        place = installs.tools_dir(self.copy.state, self.copy.project) / "test"
        shop = Workshop(self.copy, self.session, self.open.limits)
        shop.home, shop.folders, shop.writable = self.home, list(self.folders), list(self.writable)
        try:
            await asyncio.to_thread(sandbox.remove_tree, place)  # left by a crash
            swap, _, failed = await self._fresh(place / "packages", seconds)
            if failed is not None:
                raise ValueError(f"{failed.why}: {failed.output.strip()[-500:]}")
            (place / "tmp").mkdir(parents=True, mode=0o700)
            shop.testing = {**swap, "/tmp": Mount("write", str(place / "tmp"), "/tmp", OWN)}
            await asyncio.to_thread(shop.plan)  # its first call can be a VM, which needs to know the images
            yield shop
        finally:
            try:
                await shop.close()
            finally:
                await asyncio.to_thread(sandbox.remove_tree, place)

    def show_tested(self, pictures: dict[str, Path]) -> list[str]:
        """The agent sees these from now on, in TESTED, and no others: which
        are there. Only while shut, or with none."""
        sandbox.remove_tree(self.tested)
        done = []
        for name, path in pictures.items():
            self.tested.mkdir(parents=True, exist_ok=True, mode=0o700)
            with contextlib.suppress(OSError):  # deleted meanwhile, as one of too many
                shutil.copyfile(path, self.tested / name)
                done.append(name)
        return done

    def show_skills(self, them: dict[str, dict[str, tuple[bytes, bool]]]) -> None:
        """The agent has these skills from now on, in skills.INSIDE, and no
        others: {name: {path: (content, can be run)}}. Only while shut."""
        place = self._own / "skills"
        sandbox.remove_tree(place)
        self.skills = place if them else None
        for name, files in them.items():
            for rel, (data, runs) in files.items():
                path = place / name / rel
                path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                path.write_bytes(data)
                path.chmod(0o700 if runs else 0o600)
        self.mounts = self.plan()[0]

    # -- what is in it ---------------------------------------------------------------

    def _empty(self) -> Path:
        self._own.mkdir(parents=True, exist_ok=True, mode=0o700)
        p = self._own / "empty"
        if not p.exists():
            p.touch(mode=0o400)
        return p

    def _ground(self) -> list[Mount]:
        """The same for the box and for the download step."""
        tools, notes = tooldoor.mounts(self.home, self.copy.project, self._empty())
        self.remarks = notes
        return [*wall.system(), *wall.accounts(self._own / "etc", self.home), *tools]

    def plan(self) -> tuple[list[Mount], dict[str, str]]:
        """Everything in the box, in order (later covers earlier), and the
        environment. `:access` shows exactly this."""
        project = self.copy.project
        tmp = sandbox.session_tmp(self.copy.state, self.session)
        ground = self._ground()
        tools = [m for m in ground if m.group == wall.TOOLS]
        own, cache, env = installs.prepare(self.copy.state, project, None)
        mounts = [*(m for m in ground if m.group != wall.TOOLS),
                  Mount("write", str(tmp), "/tmp", OWN, "its own /tmp, kept while twinloop runs"),
                  Mount("empty", "", str(self.home), OWN, "an empty home folder"),
                  *tools,
                  Mount("write", str(self.copy.tree), str(project), PROJECT, "the copy of your project")]
        for rel, there in self.copy.gits().items() if self.testing is None else ():
            mounts.append(Mount("write", str(there), str(project / rel / ".git"), PROJECT, self.copy.about_git(rel)))
        mounts += [Mount("write", src, dst, PACKAGES, "packages installed for the box") for src, dst in own]
        mine = {dst for _, dst in own}
        mounts += [Mount("layer", src, dst, PACKAGES, "your installed packages") for src, dst in self.copy.tool_folders() if dst not in mine]
        mounts += [Mount("layer", src, dst, PACKAGES, "downloaded packages") for src, dst in cache]
        for root in self.memory:
            mounts.append(Mount("write", str(self.notes.copy_of(root)), str(root), MEMORY, "the copy of the memory notes"))
        python, need = wall.own_python()
        mounts += [m for m in need if not any(Path(m.dst).is_relative_to(x.dst) for x in tools)]
        mounts.append(Mount("read", str(Path(box_helper.__file__).resolve()), HELPER, OWN, "twinloop's helper"))
        if not self.reading:
            mounts.append(Mount("read", str(Path(box_browser.__file__).resolve()), DRIVER, OWN, "what drives the browser"))
            mounts.append(Mount("read", str(Path(box_screen.__file__).resolve()), SCREEN, OWN, "what drives the screen"))
            mounts.append(Mount("read", str(Path(box_vm.__file__).resolve()), VM, OWN, "what drives virtual machines"))
            mounts.append(Mount("read", str(Path(box_mcp.__file__).resolve()), MCP, OWN, "what talks to MCP servers"))
            more, self.images, left_out = vmdoor.mounts(self.home, project, [b.project for b in self.folders if b.by])
            mounts += more
            self.remarks = [*self.remarks, *left_out]
            if self.testing is None and self.tested.is_dir():
                mounts.append(Mount("read", str(self.tested), TESTED, OWN, "what the tester of a goal saw"))
            if self.skills is not None:
                mounts.append(Mount("read", str(self.skills), SKILLS, OWN, "the skills it can load"))
        self.dropped.mkdir(parents=True, exist_ok=True, mode=0o700)
        mounts.append(Mount("read", str(self.dropped), drop.INSIDE, wall.DROPPED, "copies of what you drag into the input box"))
        mounts += self._opened(mounts)
        return mounts, self._env(mounts, env)

    def _opened(self, others: list[Mount]) -> list[Mount]:
        """The folders you opened. They never cover something else in the box."""
        out: list[Mount] = []
        for box in list(self.folders):
            at = box.project
            if clash := next((m.dst for m in others if m.how not in ("empty", "link") and m.dst != "/tmp"  # never opened, see why_not()
                              and (at.is_relative_to(m.dst) or Path(m.dst).is_relative_to(at))), None):
                self.folders.remove(box)
                self.folder_notes.append(f"{at}: {clash} is in the box already, and overlaps it")
                continue
            how, note = ("write", "a copy; you opened it to change too") if box.by else ("read", "a copy; you opened it")
            out.append(Mount(how, str(box.tree), str(at), FOLDERS, note))
            out += [Mount(how, str(there), str(at / rel / ".git"), FOLDERS, "its git") for rel, there in box.gits().items()
                    if self.testing is None]
            if box.by:  # to run its tests, as in the project
                out += [Mount("layer", src, dst, PACKAGES, "your installed packages") for src, dst in box.tool_folders()]
        return out

    def whose(self, name: str) -> tuple[Box, str]:
        """The copy a changed file is in, and its path there. Names are
        relative in the project and full paths in folders you opened."""
        if not os.path.isabs(name):
            return self.copy, name
        for box in self.writable:
            if Path(name).is_relative_to(box.project) and Path(name) != box.project:
                return box, str(Path(name).relative_to(box.project))
        raise ValueError(f"{name} isn't in a folder that is open to change")

    def bring_out(self, approved: dict[str, Entry | None] | None, session: int, task: int) -> tuple[Brought, list[str], list[str]]:
        """Everything the agent did goes to your project and to the folders
        you opened to change: (what came out, branches moved, commits that
        wait). Only while shut."""
        mine: dict[Path, dict[str, Entry | None]] = {}
        for name, entry in (approved or {}).items():
            box, rel = self.whose(name)
            mine.setdefault(box.dir, {})[rel] = entry

        def leave(box: Box) -> tuple[Brought, list[str], list[str]]:
            got = box.bring_out("the agent's work", approved=None if approved is None else mine.get(box.dir, {}), session=session, task=task)
            return got, *box.bring_commits(session=session, task=task)

        res, moved, waiting = leave(self.copy)
        for box in self.writable:
            at = box.project
            try:
                if Path(os.path.realpath(at)) != at or not at.is_dir():
                    raise OSError("it isn't there any more, or is a link now")
                got, there, waits = leave(box)
            except (OSError, ValueError) as exc:  # the rest still comes out
                res.failed.append(f"{at} ({exc})")
                continue
            res.changed += [str(at / x) for x in got.changed]
            res.held += [replace(h, path=str(at / h.path)) for h in got.held]
            res.both += [replace(h, path=str(at / h.path)) for h in got.both]
            res.conflicts += [str(at / x) for x in got.conflicts]
            res.failed += [str(at / x) for x in got.failed]
            moved += [f"{at}: {x}" for x in there]
            waiting += [f"{at}: {x}" for x in waits]
        return res, moved, waiting

    def waits(self) -> Brought:
        """What bring_out() would hold now, by name (see whose). It moves
        nothing. Only while shut."""
        res = self.copy.waits()
        for box in self.writable:
            at = box.project
            try:
                got = box.waits()
            except (OSError, ValueError):
                continue  # bring_out() says what is wrong with it
            res.held += [replace(h, path=str(at / h.path)) for h in got.held]
            res.both += [replace(h, path=str(at / h.path)) for h in got.both]
            res.conflicts += [str(at / x) for x in got.conflicts]
        return res

    def changed(self) -> dict[str, str]:
        """What the agent changed and didn't come out, by name (see whose)."""
        return {**self.copy.changed(), **{str(b.project / rel): how for b in self.writable for rel, how in b.changed().items()}}

    def work(self) -> list[tuple[str, str, list[str] | None]]:
        """changed(), with diffs. Only while shut."""
        return [*self.copy.work(), *((str(b.project / rel), how, lines) for b in self.writable for rel, how, lines in b.work())]

    def git_behind(self) -> list[str]:
        return [*self.copy.git_behind, *(str(b.project / rel) for b in self.writable for rel in b.git_behind)]

    def left_behind(self) -> list[str]:
        """The agent's work that isn't in your project or folders yet. Only while shut."""
        return [*self.copy.left_behind(), *(str(b.project / x) for b in self.writable for x in b.left_behind())]

    def drop(self) -> None:
        self.notes.forget()
        for box in (self.copy, *self.writable):
            box.drop()

    def _env(self, mounts: list[Mount], more: dict[str, str]) -> dict[str, str]:
        env = {k: os.environ[k] for k in sandbox.KEEP_ENV if k in os.environ}
        path = tooldoor.path_for(mounts, sandbox.SANDBOX_PATH or os.environ.get("PATH", ""))
        return {**env, "PATH": path, "HOME": str(self.home), **BASE_ENV, **more}

    def _command(self, clean: bool = False, keep: bool = True, swap: dict[str, Mount | None] | None = None) -> list[str]:
        """The sandbox, without what runs in it. Only while the box is
        closed. clean: with an empty /tmp instead of the agent's. keep=False:
        everything can be written to, and is as before once it ends.
        swap: other packages at these places (None: nothing there)."""
        mounts, env = self.plan()
        if clean:
            mounts = [Mount("empty", "", "/tmp", OWN) if m.dst == "/tmp" else m for m in mounts]
        wall.make_points(mounts)
        if self.reading:
            mounts = [replace(m, how="read") if m.how == "write" else m for m in mounts]
        elif not keep:
            mounts = [replace(m, how="layer") if m.how == "write" else m for m in mounts]
        if swap:
            mounts = [new for m in mounts if (new := swap.get(m.dst, m)) is not None]
        if not clean:
            self.mounts = mounts
        return wall.args(mounts, env, self.copy.project, sandbox.bwrap_path() or "/usr/bin/bwrap")

    def _argv(self) -> list[str]:
        if why := sandbox.unusable_reason(self.copy.project):
            raise ValueError(why)
        return [*self._command(self.reading, self.testing is None, self.testing), "--", wall.own_python()[0], "-I", "-S", HELPER]

    # -- using it --------------------------------------------------------------------

    async def run(self, tool: str, args: dict[str, Any], fetch: dict[str, Any] | None = None) -> Answer:
        """Run one of SPECS in the box. fetch: packages to download first."""
        if fetch is not None:
            if problem := await self.download(fetch):
                return Answer(problem, True)
        ans = await self.open.call(tool, args)
        if tool == "Bash":
            if self._left_running not in (None, self.open.opened):
                self._left_running = None
                ans = replace(ans, text=f"{ans.text}\n[the box was restarted since, so programs you left running in it are gone]")
            if re.search(r"(?<![&>])&(?![&>])", str(args.get("command", ""))):
                self._left_running = self.open.opened
        return ans

    def user_argv(self, command: str) -> list[str]:
        """`:run`: a command you typed, in a box of its own over the same
        files. Only while the agent's is closed."""
        if why := sandbox.unusable_reason(self.copy.project):
            raise ValueError(why)
        return [*self._command(), "--", "/bin/bash", "-c", command]

    async def run_check(self, command: str, seconds: float, keep: bool = True) -> Checked:
        """A goal's check, in a box of its own: the same files, but none of
        the agent's programs and an empty /tmp. Only while the agent's is
        closed. The exit code comes from the sandbox itself, never from a
        text the box wrote. keep=False: what it writes is thrown away. If the
        agent could change the installed packages, the check gets fresh ones."""
        if why := sandbox.unusable_reason(self.copy.project):
            raise ValueError(why)
        place = installs.tools_dir(self.copy.state, self.copy.project) / "fresh"
        try:
            swap, packages, failed = await self._fresh(place, seconds)
            if failed is not None:
                return failed
            res = await self._watched([*await asyncio.to_thread(self._command, True, keep, swap), "--", "/bin/bash", "-c", command], seconds)
            return replace(res, packages=packages)
        finally:
            await asyncio.to_thread(sandbox.remove_tree, place)

    async def check_on(self, tree: Path, command: str, seconds: float) -> Checked:
        """The same kind of check over other files than the box's: those of a
        rebuilt branch (catchup.py). Nothing of the agent's box is in it, and
        what it writes is thrown away. Only while the agent's box is closed."""
        import copy

        other = copy.copy(self.copy)
        other.tree, other.gits = tree, dict  # the files to check, and no repository of the box's
        return await Workshop(other, self.session, self.open.limits).run_check(command, seconds, keep=False)

    async def _fresh(self, place: Path, seconds: float) -> tuple[dict[str, Mount | None], tuple[tuple[str, str], ...], Checked | None]:
        """Packages for one check, installed from the lock file: (what goes
        where, what that is, or how it failed). They're made anew each time,
        because an install can run the project's own code. If it can't be
        done the check fails: the agent's packages never stand in for them."""
        state, project = self.copy.state, self.copy.project
        await asyncio.to_thread(sandbox.remove_tree, place)  # left by a crash
        try:
            plans = await asyncio.to_thread(installs.fresh, state, project, self.copy.tree)
        except ValueError as exc:
            return {}, (), Checked(None, str(exc), "its packages couldn't be installed fresh")
        swap: dict[str, Mount | None] = {}
        for name, lock, tries in plans:
            yours = project / name
            if tries:
                (place / name).mkdir(parents=True, mode=0o700)
                swap[str(yours)] = Mount("write", str(place / name), str(yours), PACKAGES, "fresh packages")
            elif lock == "yours":
                real = yours.is_dir() and not yours.is_symlink()
                swap[str(yours)] = Mount("layer", str(yours), str(yours), PACKAGES, "your installed packages") if real else None
        for name, lock, tries in plans:
            res = None
            for argv in tries:
                res = await self._install(argv, swap, seconds)
                if not res.passed and (fetch := installs.plan(" ".join(argv), self.copy.tree)):  # the cache may not have all of it
                    if problem := await self._download(fetch):
                        res = Checked(None, problem)
                    else:
                        res = await self._install(argv, swap, seconds)
                if res.passed:
                    break
            if res is not None and not res.passed:
                return {}, (), Checked(None, res.output, f"its packages couldn't be installed fresh from {lock}")
        return {at: m and replace(m, how="layer") for at, m in swap.items()}, tuple((name, lock) for name, lock, _ in plans), None

    async def _install(self, argv: list[str], swap: dict[str, Mount | None], seconds: float) -> Checked:
        """In a box without network, where only the new package folders are kept."""
        return await self._watched([*await asyncio.to_thread(self._command, True, False, swap), "--", "/usr/bin/env", *argv], seconds)

    async def _watched(self, argv: list[str], seconds: float) -> Checked:
        """Run a sandbox to its end, or stop it."""
        started = time.monotonic()
        proc = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.STDOUT, env={}, start_new_session=True)
        tail = b""

        async def read() -> None:
            nonlocal tail
            while data := await proc.stdout.read(65536):
                tail = (tail + data)[-MAX_CHECK:]

        reader, ended = asyncio.ensure_future(read()), asyncio.ensure_future(proc.wait())
        watch = asyncio.ensure_future(over_limit(proc, self.open.limits, self.copy.dir))
        why = ""
        try:
            await asyncio.wait({ended, watch}, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
            if not ended.done():
                why = (watch.result() if watch.done() else None) or f"it took longer than {seconds / 60:g} minutes"
        finally:
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
            await ended
            await asyncio.wait({reader}, timeout=5)
            for t in (reader, watch):
                t.cancel()
            await asyncio.gather(reader, watch, return_exceptions=True)
        return Checked(None if why else proc.returncode, tail.decode("utf-8", "replace"), why, time.monotonic() - started)

    @contextlib.asynccontextmanager
    async def shut(self, wait: bool = True) -> AsyncIterator[None]:
        async with self.open.shut(wait):
            yield

    def refresh(self) -> list[str]:
        """What you changed goes in. Only while shut."""
        both = self.copy.refresh()
        self.notes.refresh(self.memory)
        both += self._refresh_folders()
        self.mounts = self.plan()[0]  # for the screen, before it first opens
        return both

    def _refresh_folders(self) -> list[str]:
        """One that can't be copied is left out: the project still works."""
        from twinloop.folderdoor import too_big, with_work

        ready, both = [], []
        for box in self.folders:
            try:
                if why := too_big(box.project):
                    raise OSError(why)
                conflicts = box.refresh()
                both += [str(box.project / rel) for rel in conflicts if box.by]
                ready.append(box)
            except (OSError, ValueError) as exc:
                self.folder_notes.append(f"{box.project}: {exc}")
        self.folders = ready
        self.writable = [b for b in ready if b.by]
        # Copies of folders you closed.
        kept = {b.dir for b in ready} | with_work(self.copy.dir, self.copy.project)
        for old in (self.copy.dir / "open").glob("*"):
            if old not in kept:
                sandbox.remove_tree(old)
        return both

    async def close(self) -> None:
        sandbox.used_tmp(self.copy.state, self.session)  # its /tmp is kept two days from now
        await self.open.close()

    # -- packages --------------------------------------------------------------------

    async def download(self, fetch: dict[str, Any]) -> str | None:
        """Get packages from the registry (installs.py explains why this is
        its own step). None, or what went wrong."""
        async with self.open.shut():
            return await self._download(fetch)

    async def _download(self, fetch: dict[str, Any]) -> str | None:
        """Only while shut."""
        said: list[str] = []
        state, project = self.copy.state, self.copy.project
        work = Path(await asyncio.to_thread(tempfile.mkdtemp, dir=state, prefix="run-"))
        proc = None
        proxy = None
        try:
            await asyncio.to_thread(installs.prepare, state, project, fetch, said.append)
            argv = await asyncio.to_thread(self._download_argv, fetch, work)
            proxy = installs.Proxy(work / "out", fetch["hosts"])
            proc = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                                                        stderr=asyncio.subprocess.STDOUT, env={}, start_new_session=True)
            tail = b""
            while data := await proc.stdout.read(65536):
                tail = (tail + data)[-8000:]
            if await proc.wait() == 0:
                await asyncio.to_thread(installs.installed, state, project, fetch)
                return None
            blocked = f"\nBlocked, only the package registry is reachable: {', '.join(proxy.blocked[:5])}" if proxy.blocked else ""
            return (f"{tail.decode('utf-8', 'replace').strip()}{blocked}\nThe packages couldn't be downloaded, so nothing was installed. "
                    "Only PyPI and npm packages that need no build step to download are possible in the box.")
        except (OSError, ValueError) as exc:
            return f"not run: couldn't set up the box's own packages ({exc})"
        finally:
            if proc is not None and proc.returncode is None:
                proc.kill()
                await proc.wait()
            if proxy is not None:
                proxy.close()
            await asyncio.to_thread(sandbox.remove_tree, work)

    def _download_argv(self, fetch: dict[str, Any], work: Path) -> list[str]:
        """This sandbox has a way to the registry, so it holds the package
        lists and nothing else of the project: no source, no /tmp, no notes."""
        from twinloop import install_relay

        lists, out = work / "lists", work / "out"
        lists.mkdir()
        out.mkdir()
        project = self.copy.project
        for rel in fetch["files"]:
            if not installs._manifest(self.copy.tree, rel):
                raise OSError(f"{rel} changed")
            (lists / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.copy.tree / rel, lists / rel, follow_symlinks=False)
        cache = installs.tools_dir(self.copy.state, project) / "cache"
        _, _, env = installs.prepare(self.copy.state, project, None)
        ground = self._ground()
        python, need = wall.own_python()
        inside = installs.INSIDE
        mounts = [*(m for m in ground if m.group != wall.TOOLS), Mount("empty", "", "/tmp", OWN), Mount("empty", "", str(self.home), OWN),
                  *(m for m in ground if m.group == wall.TOOLS), *need, Mount("write", str(lists), str(project), PROJECT),
                  Mount("write", str(cache), f"{inside}/cache", PACKAGES), Mount("read", str(out), f"{inside}/out", OWN),
                  Mount("read", str(Path(install_relay.__file__).resolve()), f"{inside}/relay.py", OWN)]
        env = {**self._env(mounts, env), "UV_OFFLINE": "0", "npm_config_offline": "false", "PIP_NO_INDEX": "0",
               "npm_config_ignore_scripts": "true", "npm_config_update_notifier": "false", "UV_NO_PROGRESS": "1", **fetch.get("env", {})}
        return [*wall.args(mounts, env, project, sandbox.bwrap_path() or "/usr/bin/bwrap"), "--", python, "-I", f"{inside}/relay.py",
                f"{inside}/out/proxy", json.dumps(fetch["steps"])]


async def on_computer(command: str | Ready, folder: Path, timeout: float = 120, env: dict[str, str] | None = None) -> Answer:
    """Run a command on your computer itself: one you approved, in the
    project, or a Ready one (a command from your settings, a push), without a shell."""
    argv, program = (["/bin/bash", "-c", command], None) if isinstance(command, str) else (command.argv, command.program)
    try:
        seconds = float(timeout)
        seconds = min(max(seconds, 1), 3600) if seconds == seconds else 120  # seconds == seconds is False for NaN
    except (TypeError, ValueError):
        seconds = 120  # a value that isn't a number: the default, never a crash after the command has started
    with tempfile.TemporaryFile() as out:
        proc = await asyncio.create_subprocess_exec(*argv, executable=program, cwd=folder, env=env, stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=out, stderr=asyncio.subprocess.STDOUT, start_new_session=True)
        late = False
        try:
            await asyncio.wait_for(proc.wait(), seconds)
        except TimeoutError:
            late = True
        finally:
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                await proc.wait()
        out.seek(0)
        text = out.read(8 << 20).decode("utf-8", "replace").strip("\n")
    text = box_helper.cut(text, box_helper.MAX_SHELL, "Send the output to a file and read parts of it.")
    if late:
        return Answer(f"{text}\n[stopped after {seconds:g} seconds]", True)
    if proc.returncode:
        return Answer(f"Exit code {proc.returncode}\n{text}", True)
    return Answer(text or "[no output]", False)


