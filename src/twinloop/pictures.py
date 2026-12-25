"""Pictures you add to a message with `:image`.

Only ui.py calls from_file() and from_clipboard(), with what you typed: the
agent has no way to have a file or your clipboard read (tests/test_images.py).
What a picture is, its first bytes say, never its name. A picture the service
refuses would come along in every later request of the conversation, so size,
measures and completeness are checked before it is attached.

The bytes stay in memory. Logs get about(): never the picture itself.
"""

from __future__ import annotations

import asyncio
import os
import shlex
import shutil
import stat
import struct
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from twinloop.policy_paths import shown

MAX_BYTES = 3_500_000    # one picture: as base64 under the 5 MB of the strictest service (Amazon Bedrock)
MAX_TOGETHER = 14_000_000  # all pictures of one message
MAX_COUNT = 10           # the same
MAX_SIDE = 8000          # pixels (vision docs, checked 2026-12-25)
CLIPBOARD_SECONDS = 5.0
KINDS = {"image/png": "PNG", "image/jpeg": "JPEG", "image/gif": "GIF", "image/webp": "WebP"}


class PictureError(ValueError):
    """Why a picture can't be attached, for you to read."""


@dataclass(frozen=True)
class Picture:
    name: str
    media_type: str
    width: int
    height: int
    data: bytes = field(repr=False)

    @property
    def label(self) -> str:
        return _label(self.name, self.media_type, self.width, self.height, len(self.data))

    def about(self) -> dict[str, Any]:
        """For the log."""
        return {"name": self.name, "media_type": self.media_type, "width": self.width, "height": self.height,
                "bytes": len(self.data)}


def size(n: int) -> str:
    return f"{n / 1_000_000:.1f} MB" if n >= 1_000_000 else f"{max(1, round(n / 1000))} KB"


def _label(name: str, media_type: str, width: int, height: int, n: int) -> str:
    return f"{shown(name)} ({KINDS.get(media_type, '?')}, {width}×{height}, {size(n)})"


def labels(logged: Any) -> list[str]:
    """The labels of what about() put into a log. Logs can be damaged."""
    out = []
    for a in logged if isinstance(logged, list) else []:
        try:
            out.append(_label(str(a["name"]), str(a["media_type"]), int(a["width"]), int(a["height"]), int(a["bytes"])))
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    return out


# -- what the bytes are --------------------------------------------------------------


def _jpeg(data: bytes) -> tuple[int, int] | None:
    at = 2
    while at + 9 <= len(data):
        if data[at] != 0xFF:
            return None
        mark = data[at + 1]
        if mark == 0xFF:  # padding
            at += 1
        elif mark == 0x01 or 0xD0 <= mark <= 0xD8:  # these have no length
            at += 2
        elif 0xC0 <= mark <= 0xCF and mark not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack(">HH", data[at + 5:at + 9])
            return width, height
        else:
            at += 2 + int.from_bytes(data[at + 2:at + 4])
    return None


def _webp(data: bytes) -> tuple[int, int] | None:
    kind = data[12:16]
    if len(data) < 30:
        return None
    if kind == b"VP8X":
        return 1 + int.from_bytes(data[24:27], "little"), 1 + int.from_bytes(data[27:30], "little")
    if kind == b"VP8L":
        bits = int.from_bytes(data[21:25], "little")
        return 1 + (bits & 0x3FFF), 1 + (bits >> 14 & 0x3FFF)
    if kind == b"VP8 ":
        width, height = struct.unpack("<HH", data[26:30])
        return width & 0x3FFF, height & 0x3FFF
    return None


def _look(data: bytes) -> tuple[str, tuple[int, int] | None, bool] | None:
    """(media type, (width, height), is it all there), or None: no picture we take."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        measures = struct.unpack(">II", data[16:24]) if len(data) >= 24 and data[12:16] == b"IHDR" else None
        return "image/png", measures, b"IEND" in data[-4096:] or b"IEND\xaeB`\x82" in data
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", _jpeg(data), b"\xff\xd9" in data
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif", struct.unpack("<HH", data[6:10]) if len(data) >= 10 else None, b"\x3b" in data[10:]
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", _webp(data), len(data) >= int.from_bytes(data[4:8], "little") + 8
    return None


def check(name: str, data: bytes) -> Picture:
    """The picture, or PictureError."""
    if not data:
        raise PictureError(f"{shown(name)} is empty")
    if len(data) > MAX_BYTES:
        raise PictureError(f"{shown(name)} is larger than {size(MAX_BYTES)}, the limit for one picture. Make it smaller, or save it as JPEG")
    if (found := _look(data)) is None:
        raise PictureError(f"{shown(name)} isn't a PNG, JPEG, GIF or WebP picture")
    media_type, measures, whole = found
    if measures is None or 0 in measures or not whole:
        raise PictureError(f"{shown(name)} is a damaged or cut-off {KINDS[media_type]} picture")
    if max(measures) > MAX_SIDE:
        raise PictureError(f"{shown(name)} is {measures[0]}×{measures[1]} pixels; the limit is {MAX_SIDE} on each side")
    return Picture(name, media_type, *measures, data)


def fits(have: Iterable[Picture], new: Picture) -> None:
    """PictureError if one message can't hold this one too."""
    have = list(have)
    if len(have) >= MAX_COUNT:
        raise PictureError(f"a message can have at most {MAX_COUNT} pictures")
    if sum(len(p.data) for p in have) + len(new.data) > MAX_TOGETHER:
        raise PictureError(f"the pictures of one message can have at most {size(MAX_TOGETHER)} together")


# -- where they come from ------------------------------------------------------------


def _path(typed: str, base: Path) -> Path:
    """What you typed, as a path. A terminal quotes a file you drag into it,
    or gives a file:// address."""
    def at(text: str) -> Path:
        return base / os.path.expanduser(text)

    if typed.startswith("file://"):
        return Path(unquote(urlsplit(typed).path))
    if not os.path.lexists(at(typed)):
        try:
            words = shlex.split(typed)
        except ValueError:
            words = []
        if len(words) == 1:
            return at(words[0])
    return at(typed)


def from_file(typed: str, base: Path) -> tuple[Picture, str]:
    """The picture in the file you named (relative to base), and where it
    really is if a link led there: the agent can make links in the project."""
    try:
        path = _path(typed, base)
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)  # a pipe must not hang it
        with open(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise PictureError(f"{shown(typed)} isn't a file")
            data = fh.read(MAX_BYTES + 1)
            real = os.path.realpath(f"/proc/self/fd/{fd}")
    except FileNotFoundError:
        raise PictureError(f"there is no file {shown(typed)}") from None
    except IsADirectoryError:
        raise PictureError(f"{shown(typed)} is a folder") from None
    except PictureError:
        raise
    except (OSError, ValueError) as exc:  # ValueError: a NUL in the name
        raise PictureError(f"can't read {shown(typed)}: {getattr(exc, 'strerror', None) or exc}") from None
    return check(path.name, data), real if real != os.path.abspath(path) else ""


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


async def from_clipboard() -> Picture:
    """The picture in the clipboard. shutil.which: PATH has no folder of the
    project's by then (cli.py), so the agent can't have put a program there."""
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
            raise PictureError("there is no PNG, JPEG, GIF or WebP picture in the clipboard. For a file you copied, use :image <file>"
                               if offered else "the clipboard is empty")
        data = await _output(get(kind))
    except OSError as exc:
        raise PictureError(f"can't read the clipboard: {exc.strerror or exc}") from None
    if data is None:
        raise PictureError("the clipboard program failed")
    return check("clipboard", data)
