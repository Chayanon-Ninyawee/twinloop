"""Path containment helpers shared by policy.py and bashsafe.py."""

from __future__ import annotations

import os
from pathlib import Path


def shown(name: str) -> str:
    """A file name, safe to print, on one line: a newline in a name could
    draw a fake line next to a question."""
    return "".join(c if c.isprintable() else f"\\x{ord(c):02x}" for c in name)


def route(path: Path, root: Path) -> list[str]:
    """What inside root (a resolved folder) decides where `path` ends up:
    every symlink on the way and the end itself, relative to root. Changing
    any of them changes what `path` is."""
    out: list[str] = []
    cur, todo, links = Path("/"), list(Path(os.path.abspath(path)).parts[1:]), 0
    while True:
        if not todo or links > 40:
            if cur != root and cur.is_relative_to(root):
                out.append(str(cur.relative_to(root)))
            return list(dict.fromkeys(out))
        part = todo.pop(0)
        if part == "..":
            cur = cur.parent
            continue
        try:
            target = Path(os.readlink(cur / part))
        except OSError:  # not a link, or not there yet
            cur = cur / part
            continue
        links += 1
        if (cur / part).is_relative_to(root):
            out.append(str((cur / part).relative_to(root)))
        if target.is_absolute():
            cur = Path("/")
        todo = [p for p in target.parts if p != "/"] + todo


def resolve_path(raw: str, root: Path) -> Path:
    """Absolute, symlink-resolved path; relative paths are taken from root."""
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = root / p
    return p.resolve(strict=False)


def is_inside(raw: str, root: Path) -> bool:
    root = root.resolve(strict=False)
    try:
        p = resolve_path(raw, root)
    except (RuntimeError, OSError, ValueError):  # ~nosuchuser, odd paths: not provably inside
        return False
    return p == root or root in p.parents
