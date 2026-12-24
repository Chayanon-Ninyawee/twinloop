"""A box that starts empty: only what box_args() lists exists in it.

Test version. It works directly on the folder it is given (no copy, no way
out, no memory limits), so only use it on throwaway folders.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
MAX_ANSWER = 4 * 1024 * 1024  # an answer longer than this breaks the connection


def box_args(project: Path) -> list[str]:
    """Everything the box can see. The access screen could be drawn from this."""
    return [
        "/usr/bin/bwrap",
        "--ro-bind", "/usr", "/usr",
        "--symlink", "usr/bin", "/bin", "--symlink", "usr/bin", "/sbin",
        "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
        "--ro-bind-try", "/etc/ld.so.cache", "/etc/ld.so.cache",
        "--ro-bind-try", "/etc/alternatives", "/etc/alternatives",
        "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
        "--ro-bind", str(HERE / "helper.py"), "/box/helper.py",
        "--bind", str(project), str(project), "--chdir", str(project),
        "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
        "--setenv", "PATH", "/usr/bin", "--setenv", "HOME", "/tmp", "--setenv", "LANG", "C.UTF-8",
    ]


class Box:
    """One box that stays open. Its answers are only ever text for the model:
    commands in there run as the same user as the helper and could fake them."""

    def __init__(self, project: Path):
        self.project = project.resolve()
        self._proc: asyncio.subprocess.Process | None = None
        self._ids = itertools.count(1)
        self._waiting: dict[int, asyncio.Future[tuple[str, bool]]] = {}
        self._reader: asyncio.Task | None = None

    async def __aenter__(self) -> Box:
        self._proc = await asyncio.create_subprocess_exec(
            *box_args(self.project), "/usr/bin/python3", "-I", "/box/helper.py",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            limit=MAX_ANSWER, env={})
        self._reader = asyncio.create_task(self._read())
        return self

    async def __aexit__(self, *exc: Any) -> None:
        assert self._proc is not None and self._reader is not None
        with contextlib.suppress(ProcessLookupError):
            self._proc.kill()
        await self._proc.wait()
        await self._reader

    async def call(self, tool: str, args: dict[str, Any]) -> tuple[str, bool]:
        """(text, whether it failed)"""
        assert self._proc is not None and self._proc.stdin is not None and self._reader is not None
        if self._reader.done():
            return "the box has stopped", True
        n = next(self._ids)
        fut = self._waiting[n] = asyncio.get_running_loop().create_future()
        try:
            self._proc.stdin.write(json.dumps({"id": n, "tool": tool, "args": args}).encode() + b"\n")
            await self._proc.stdin.drain()
            return await fut
        except ConnectionError:
            return "the box has stopped", True
        finally:
            self._waiting.pop(n, None)

    async def _read(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        try:
            while line := await self._proc.stdout.readline():
                msg = json.loads(line)
                fut = self._waiting.get(msg["id"])
                if fut is not None and not fut.done():
                    fut.set_result((str(msg["text"]), bool(msg["error"])))
        except (ValueError, KeyError, TypeError):  # not our helper's format, or far too long
            with contextlib.suppress(ProcessLookupError):
                self._proc.kill()
        finally:
            for fut in self._waiting.values():
                if not fut.done():
                    fut.set_result(("the box has stopped", True))
