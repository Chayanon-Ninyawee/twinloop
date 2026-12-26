"""The box while it's open: one bubblewrap sandbox with our helper in it.

call() runs one tool in it, many at the same time if asked to. shut() closes
it and keeps it closed while twinloop reads or changes the files it works on:
with every process in it gone, nothing can swap a file for a link meanwhile.
The next call opens it again; what survives is what's on disk.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import os
import select
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_ANSWER = 8 << 20  # a longer line isn't from our helper
OPEN_SECONDS = 20.0
STOPPED = "the box stopped, so this didn't finish. The next call opens it again; programs left running in it are gone"


@dataclass(frozen=True)
class Answer:
    text: str
    error: bool
    image: str | None = None  # base64
    type: str | None = None
    saved: Path | None = None  # where twinloop kept the picture for you (browser.keep); never set by what the box says


@dataclass(frozen=True)
class Limits:
    """Checked twice a second from outside. That needs no root rights, but a
    program can go over for a moment before it's stopped."""

    memory: int = 0  # bytes; 0: three quarters of the computer's
    processes: int = 2000
    disk_free: int = 2 << 30  # the box stops when less than this is left on the disk

    def max_memory(self) -> int:
        return self.memory or os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") * 3 // 4


@dataclass(frozen=True)
class BoxConfig:
    """[box] in the user config. A project file can't set any of it."""

    max_deletes: int = 25       # more files deleted or emptied by one task wait for your yes (copyback.MAX_DELETES)
    memory_percent: int = 75    # of the computer's memory
    processes: int = 2000
    disk_free_mb: int = 2048    # the box stops when less is left on the disk
    run_lines: int = 5000       # of a `:run` command's output that are shown; the rest is counted

    @classmethod
    def parse(cls, data: Any, source: str) -> BoxConfig:
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise ValueError(f"{source}: [box] must be a table")
        if unknown := set(data) - set(cls.__dataclass_fields__):
            raise ValueError(f"{source}: unknown box setting(s): {', '.join(sorted(unknown))}")
        for name, low, high in (("max_deletes", 0, None), ("memory_percent", 5, 95), ("processes", 50, None), ("disk_free_mb", 100, None), ("run_lines", 10, None)):
            v = data.get(name, low)
            if not isinstance(v, int) or isinstance(v, bool) or v < low or high is not None and v > high:
                raise ValueError(f"{source}: box.{name} must be a whole number, "
                                 + (f"{low} to {high}" if high is not None else f"at least {low}"))
        return cls(**data)

    def limits(self) -> Limits:
        whole = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
        return Limits(whole * self.memory_percent // 100, self.processes, self.disk_free_mb << 20)


def _tree(root: int) -> dict[int, int]:
    """Every process below `root` and the memory it holds, in bytes."""
    kids: dict[int, list[int]] = {}
    size: dict[int, int] = {}
    page = os.sysconf("SC_PAGE_SIZE")
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", "rb") as f:
                rest = f.read().rpartition(b")")[2].split()  # the name before it can hold anything
            with open(f"/proc/{name}/statm", "rb") as f:
                sizes = f.read().split()
        except OSError:
            continue
        kids.setdefault(int(rest[1]), []).append(int(name))
        size[int(name)] = (int(sizes[1]) - int(sizes[2])) * page  # without shared pages, or they'd count many times
    out, todo = {}, [root]
    while todo:
        pid = todo.pop()
        out[pid] = size.get(pid, 0)
        todo += kids.get(pid, ())
    return out


def _first_inside(outer: int) -> int | None:
    """A handle on the first process in the box (bwrap's child). The kernel
    lets it end only after all the others in there are gone."""
    inside = list(_tree(outer))[1:2]
    try:
        return os.pidfd_open(inside[0]) if inside else None
    except OSError:
        return None


class OpenBox:
    def __init__(self, argv: Callable[[], list[str]], disk: Path, limits: Limits = Limits()):
        self.argv = argv  # made anew each time it opens: what's in the box can change
        self.disk, self.limits = disk, limits
        self.opened = 0  # how often, so callers can tell that programs in it are gone
        self._proc: asyncio.subprocess.Process | None = None
        self._first: int | None = None  # a handle on the box's own first process (pidfd)
        self._tasks: list[asyncio.Task] = []
        self._ids = itertools.count(1)
        self._waiting: dict[int, asyncio.Future[Answer]] = {}
        self._why = ""  # why twinloop stopped it, for the calls that were running
        self._turn = asyncio.Condition()
        self._calls = 0
        self._shut = False
        self._opening = asyncio.Lock()

    # -- calls ---------------------------------------------------------------------

    async def call(self, tool: str, args: dict[str, Any]) -> Answer:
        async with self._turn:
            await self._turn.wait_for(lambda: not self._shut)
            self._calls += 1
        n = next(self._ids)
        try:
            async with self._opening:
                if self._proc is None or self._proc.returncode is not None or self._tasks[0].done():
                    await self._stop()
                    try:
                        await self._open()
                    except (OSError, ValueError, TimeoutError) as exc:
                        await self._stop()
                        return Answer(f"the box couldn't be opened: {exc or 'it took too long'}", True)
            proc = self._proc
            fut = self._waiting[n] = asyncio.get_running_loop().create_future()
            try:
                await self._send(proc, {"id": n, "tool": tool, "args": args})
                return await fut
            except ConnectionError:
                return Answer(self._why or STOPPED, True)
            except asyncio.CancelledError:
                with contextlib.suppress(Exception):
                    await self._send(proc, {"cancel": n})
                raise
        finally:
            self._waiting.pop(n, None)
            # Not async: a cancelled call must be counted off in any case.
            self._calls -= 1
            asyncio.get_running_loop().create_task(self._tell())

    async def _tell(self) -> None:
        async with self._turn:
            self._turn.notify_all()

    @staticmethod
    async def _send(proc: asyncio.subprocess.Process, msg: dict[str, Any]) -> None:
        proc.stdin.write(json.dumps(msg).encode() + b"\n")
        await proc.stdin.drain()

    @contextlib.asynccontextmanager
    async def shut(self, wait: bool = True) -> AsyncIterator[None]:
        """Closed inside this block. wait: running calls finish first, else
        they are stopped. New ones wait until the block ends."""
        async with self._turn:
            await self._turn.wait_for(lambda: not self._shut)
            self._shut = True
        try:
            if not wait:
                await self._stop()
            async with self._turn:
                await self._turn.wait_for(lambda: self._calls == 0)
            await self._stop()
            yield
        finally:
            self._shut = False
            await self._tell()

    async def close(self) -> None:
        async with self.shut(wait=False):
            pass

    # -- the process -----------------------------------------------------------------

    async def _open(self) -> None:
        self._why = ""
        ready = self._waiting[0] = asyncio.get_running_loop().create_future()
        argv = await asyncio.to_thread(self.argv)  # it looks through folders
        proc = self._proc = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            limit=MAX_ANSWER, env={}, start_new_session=True)
        said: list[bytes] = []
        self._tasks = [asyncio.create_task(self._read(proc)), asyncio.create_task(self._watch(proc)),
                       asyncio.create_task(self._errors(proc, said))]
        try:
            first = await asyncio.wait_for(ready, OPEN_SECONDS)
        finally:
            self._waiting.pop(0, None)
        if first.error:
            await asyncio.wait([self._tasks[2]], timeout=1)
            raise OSError(b"".join(said).decode("utf-8", "replace").strip()[-500:] or "it stopped at once")
        self._first = await asyncio.to_thread(_first_inside, proc.pid)
        self.opened += 1

    async def _stop(self) -> None:
        """Killing bwrap ends its first process, and with it all others in
        the box: they are in their own process namespace."""
        proc, self._proc = self._proc, None
        if proc is not None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._gone(proc), 5)
        first, self._first = self._first, None
        if first is not None:
            # A program whose output goes elsewhere doesn't hold ours, and is still ending now.
            try:
                await asyncio.to_thread(select.select, [first], [], [], 5)
            finally:
                os.close(first)
        tasks, self._tasks = self._tasks, []
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._end_calls()

    async def _gone(self, proc: asyncio.subprocess.Process) -> None:
        """Its output only ends when the last process holding it is gone."""
        await asyncio.gather(*(t for t in self._tasks if t is not self._tasks[1]), return_exceptions=True)

    def _end_calls(self) -> None:
        for fut in self._waiting.values():
            if not fut.done():
                fut.set_result(Answer(self._why or STOPPED, True))

    async def _errors(self, proc: asyncio.subprocess.Process, said: list[bytes]) -> None:
        while data := await proc.stderr.read(4096):
            if sum(map(len, said)) < 65536:
                said.append(data)

    async def _read(self, proc: asyncio.subprocess.Process) -> None:
        try:
            while line := await proc.stdout.readline():
                msg = json.loads(line)
                fut = self._waiting.get(msg["id"])
                if fut is not None and not fut.done():
                    image, kind = msg.get("image"), msg.get("type")
                    ok = isinstance(image, str) and isinstance(kind, str)
                    fut.set_result(Answer(str(msg["text"]), bool(msg["error"]), image if ok else None, kind if ok else None))
        except (ValueError, KeyError, TypeError, AttributeError):  # not our helper talking
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
        finally:
            self._end_calls()

    async def _watch(self, proc: asyncio.subprocess.Process) -> None:
        if why := await over_limit(proc, self.limits, self.disk):
            self._why = f"twinloop stopped the box: {why}. Programs left running in it are gone"
            with contextlib.suppress(ProcessLookupError):
                proc.kill()


async def over_limit(proc: asyncio.subprocess.Process, limits: Limits, disk: Path) -> str | None:
    """Watch a sandbox until it ends (None) or goes over a limit (which)."""
    most = limits.max_memory()
    while proc.returncode is None:
        await asyncio.sleep(0.5)
        tree = await asyncio.to_thread(_tree, proc.pid)
        free = os.statvfs(disk)
        if sum(tree.values()) > most:
            return f"it used more than {most >> 20} MB of memory"
        if len(tree) > limits.processes:
            return f"it had more than {limits.processes} processes"
        if free.f_bavail * free.f_frsize < limits.disk_free:
            return f"less than {limits.disk_free >> 20} MB is left on the disk"
    return None
