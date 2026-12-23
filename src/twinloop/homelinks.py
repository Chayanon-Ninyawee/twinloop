"""Project files that are in use outside the project.

Dotfiles are often kept in a repository, with links from the home folder
(~/.bashrc -> ~/dotfiles/bashrc). Changing such a file changes your home
folder, so it asks like any edit outside the project, and sandboxed commands
can't change it. The same goes for twinloop's own settings and records,
wherever they are: one line in config.toml would allow everything.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from twinloop.config import config_path
from twinloop.policy_paths import route

# Folders of your home to look for links in, and how deep.
PLACES = {".config": 4, ".ssh": 2, ".claude": 3, ".gnupg": 1, ".vim": 3, ".emacs.d": 2, ".zsh": 2, ".bashrc.d": 1,
          ".local/share/applications": 1, ".local/share/systemd": 3}
MAX_ENTRIES = 20_000  # shallow folders first, so a huge browser profile only costs the deep ones
FRESH_SECONDS = 20.0
_seen: dict[tuple[Path, Path], tuple[float, tuple[str, ...], str | None]] = {}


def own_paths() -> list[Path]:
    """twinloop's settings, and its records of what you trusted and undo."""
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "twinloop"
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "twinloop"
    return [config_path(), state, data]


def is_own(path: Path) -> bool:
    """`path` must be resolved."""
    return any(path.is_relative_to(p.resolve()) for p in own_paths())


def _links(home: Path) -> list[Path]:
    def entries(folder: Path) -> list[os.DirEntry]:
        try:
            with os.scandir(folder) as it:
                return list(it)
        except OSError:
            return []

    out = [Path(e.path) for e in entries(home) if e.name.startswith(".") and e.is_symlink()]
    todo = [(home / p, depth) for p, depth in PLACES.items()]
    left = MAX_ENTRIES
    while todo and left > 0:
        folder, depth = todo.pop(0)
        for e in entries(folder):
            left -= 1
            if e.is_symlink():
                out.append(Path(e.path))
            elif depth > 1 and e.is_dir(follow_symlinks=False):
                todo.append((Path(e.path), depth - 1))
    return out


def _scan(root: Path, home: Path) -> tuple[tuple[str, ...], str | None]:
    key = (root, home)
    if key in _seen and time.monotonic() - _seen[key][0] < FRESH_SECONDS:
        return _seen[key][1:]
    found: list[str] = []
    whole = None
    for link in _links(home):
        try:
            end = link.resolve()
        except (OSError, RuntimeError):
            continue
        # ~/.config -> dotfiles/config with the project in it. (A shortcut
        # like ~/.projects -> ~/git says nothing about the project.)
        if end == root or (link.relative_to(home).parts[0] in (".config", ".ssh", ".claude", ".local", ".gnupg")
                           and root.is_relative_to(end)):
            whole = whole or f"~/{link.relative_to(home)}"
        found += route(link, root)
    _seen[key] = (time.monotonic(), tuple(dict.fromkeys(found)), whole)
    return _seen[key][1:]


def in_use(root: Path, home: Path | None = None) -> list[str]:
    """Files and folders of the project that your home folder links to, or
    that are twinloop's own."""
    root = root.resolve()
    found = _scan(root, (home or Path.home()).resolve())[0]
    return list(dict.fromkeys([*found, *(rel for p in own_paths() for rel in route(p, root))]))


def whole_project(root: Path, home: Path | None = None) -> str | None:
    """The link through which your home folder uses all of the project."""
    return _scan(root.resolve(), (home or Path.home()).resolve())[1]
