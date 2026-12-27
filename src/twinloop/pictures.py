"""Pictures: files like any other. A message names them by their paths, and
the agent looks at them with Read.

- named(): which paths in a message are pictures that are there, by name
  only. NOTE is what the agent is told in front of such a message, once in a
  conversation (ui.py).
- check(): what the bytes are, never the name. The same look as Read in the
  box has (box_helper.picture), which refuses a picture the model can't take.
- from_clipboard: the picture in the clipboard, for Ctrl+V. Only
  dropping.py calls it, for that key: the agent has no way to have your
  clipboard read (tests/test_picture_files.py). It becomes a file among the
  dropped files, so nothing of a picture is kept in memory or in a log.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
from collections.abc import Callable, Iterable
from pathlib import Path

from twinloop import box_helper
from twinloop.policy_paths import shown

MAX_BYTES = box_helper.MAX_IMAGE  # one picture
MAX_SIDE = box_helper.MAX_SIDE
CLIPBOARD_SECONDS = 5.0
KINDS = box_helper.KINDS
ENDINGS = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}  # of a picture from the clipboard
NAMES = tuple(box_helper.IMAGES)  # how a picture's name ends
MOST_NAMED = 50
NOTE = ("[twinloop: this message names pictures by their paths{which}. Look at each with the Read tool before you answer. "
        "The same goes for pictures the user names later in this conversation]")
_WORD = re.compile(r'"([^"\n]+)"|\'([^\'\n]+)\'|(\S+)')
size = box_helper.megabytes


class PictureError(ValueError):
    """Why something isn't a picture the model can take, for you to read."""


def check(name: str, data: bytes) -> tuple[str, int, int]:
    """(media type, width, height), or PictureError."""
    try:
        return box_helper.picture(shown(name), data)
    except box_helper.ToolError as exc:
        raise PictureError(str(exc)) from None


def named(text: str, there: Callable[[str], bool]) -> list[str]:
    """The paths in a message that end like a picture and that `there` says
    are files, as they are written. Nothing is opened."""
    out: list[str] = []
    for double, single, bare in _WORD.findall(text):
        for word in dict.fromkeys((double or single or bare, (double or single or bare.strip("()[]{}<>,;:!?\"'`")).rstrip("."))):
            if word.lower().endswith(NAMES) and "\0" not in word and word not in out and there(word):
                out.append(word)
                break
        if len(out) >= MOST_NAMED:
            break
    return out


def note(paths: Iterable[str]) -> str:
    """For the agent, in front of the message."""
    return NOTE.format(which=": " + ", ".join(shown(p) for p in paths))


def is_file(project: Path, inside: str = "", place: Path | None = None) -> Callable[[str], bool]:
    """`there` for named(): a file in the project, or one of the dropped
    files (inside: their folder in the box; place: where that really is)."""
    def there(word: str) -> bool:
        try:
            if inside and word.startswith(inside + "/"):
                return place is not None and ".." not in word.split("/") and (place / word[len(inside) + 1:]).is_file()
            return (project / os.path.expanduser(word)).is_file()
        except (OSError, ValueError):
            return False
    return there


async def _output(argv: list[str]) -> bytes | None:
    """What a clipboard program prints, at most a byte over the limit. None: it failed."""
    proc = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
    try:
        async with asyncio.timeout(CLIPBOARD_SECONDS):
            data = b""
            while len(data) <= MAX_BYTES and (more := await proc.stdout.read(1 << 16)):
                data += more
            if len(data) > MAX_BYTES:
                return data
            return data if await proc.wait() == 0 else None
    except TimeoutError:
        raise PictureError("the clipboard didn't answer") from None
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()


async def from_clipboard() -> bytes:
    """The picture in the clipboard, for check(): at most a byte over the
    limit. shutil.which: PATH has no folder of the project's by then (cli.py),
    so the agent can't have put a program there."""
    if os.environ.get("WAYLAND_DISPLAY") and (exe := shutil.which("wl-paste")):
        types, get = [exe, "--list-types"], lambda kind: [exe, "--no-newline", "--type", kind]
    elif os.environ.get("DISPLAY") and (exe := shutil.which("xclip")):
        base = [exe, "-selection", "clipboard", "-o", "-t"]
        types, get = [*base, "TARGETS"], lambda kind: [*base, kind]
    elif os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"):
        need = "wl-paste (package wl-clipboard)" if os.environ.get("WAYLAND_DISPLAY") else "xclip"
        raise PictureError(f"the clipboard needs {need}, which isn't installed")
    else:
        raise PictureError("there is no clipboard here (no desktop session; over SSH it stays on your own computer)")
    try:
        offered = (await _output(types) or b"").decode("utf-8", "replace").split()
        kind = next((k for k in KINDS if k in offered), None)
        if kind is None:
            raise PictureError("there is no PNG, JPEG, GIF or WebP picture in the clipboard. For a file you copied, use :drop <file>"
                               if offered else "the clipboard is empty")
        data = await _output(get(kind))
    except OSError as exc:
        raise PictureError(f"can't read the clipboard: {exc.strerror or exc}") from None
    if data is None:
        raise PictureError("the clipboard program failed")
    return data
