"""Project files that are in use outside the project.

Dotfiles are often kept in a repository, with links from the home folder
(~/.bashrc -> ~/dotfiles/bashrc). Changing such a file changes your home
folder, so it waits for your yes when it comes out of the box, and always asks
without one. The same goes for twinloop's own settings and records,
wherever they are: one line in config.toml would allow everything.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path

from twinloop.config import config_path
from twinloop.policy_paths import route

# Folders of your home to look for links in, and how deep.
PLACES = {".config": 4, ".agents": 2, ".ssh": 2, ".claude": 3, ".gnupg": 1, ".vim": 3, ".emacs.d": 2, ".zsh": 2, ".bashrc.d": 1,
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
    _seen[key] = (time.monotonic(), tuple(_with_inner_links(root, found)), whole)
    return _seen[key][1:]


NIX_FILES = ("flake.nix", "flake.lock", "shell.nix", "default.nix", "devenv.nix", "devenv.yaml", "devenv.lock")


def direnv_loads(root: Path, into: Path | None = None) -> list[str]:
    """Files that .envrc names, in the project or in `into`. direnv asks
    again when .envrc changes, but not when these do, and runs them when you
    enter the folder."""
    into = into or root
    home = str(Path.home())
    try:
        text = (root / ".envrc").read_text(encoding="utf-8", errors="replace")[:100_000]
    except OSError:
        return []
    out: list[str] = []
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        line = re.sub(r"\$\{?PWD\}?/|\$\(pwd\)/", "", line)
        line = re.sub(r"\$\{?HOME\}?/|(?<![\w./~])~/", lambda _: home + "/", line)
        if m := re.match(r"\s*use\s+(?:flake|nix|devenv)\b\s*([^\s#;&|]*)", line):
            out += [os.path.join(m.group(1) or ".", n) for n in NIX_FILES]
        for word in re.findall(r"[^\s\"'`$(){};&|<>=]+", line):
            there = os.path.lexists(root / word)
            if not os.path.isdir(root / word) and (there or "/" in word or "." in word):
                out.append(word)
    return [rel for word in dict.fromkeys(out) for rel in route(root / word, into)]


_ends_seen: dict[Path, tuple[float, list[str]]] = {}


def _with_inner_links(root: Path, rels: list[str]) -> list[str]:
    """`rels`, and where links inside those folders lead, and so on."""
    out = list(dict.fromkeys(rels))
    for rel in out:  # grows while we go
        for folder, dirs, files in os.walk(root / rel):
            for n in (*dirs, *files):
                if os.path.islink(os.path.join(folder, n)):
                    out += [r for r in route(Path(folder, n), root) if r not in out]
    return out


def _protected_links(root: Path) -> list[Path]:
    """Links in the project with a protected name, or inside a protected
    folder (.vscode -> tools/vscode, .git/hooks/pre-commit -> ../../scripts/x)."""
    from twinloop.copyback import KEPT_OUT_DIRS, CopyBack

    out = []
    for folder, dirs, files in os.walk(root):
        rel = Path(folder).relative_to(root)
        inside = CopyBack.protected(str(rel))
        out += [Path(folder, n) for n in (*dirs, *files)
                if (inside or CopyBack.protected(n)) and os.path.islink(os.path.join(folder, n))]
        if rel.name == ".git":
            dirs[:] = [d for d in dirs if d == "hooks"]  # the rest is big, and git doesn't link from it
        else:
            dirs[:] = [d for d in dirs if d not in KEPT_OUT_DIRS]
    return out


def protected_ends(root: Path) -> list[str]:
    """Where those links lead inside the project: changing these files
    changes the protected ones, whatever they are called."""
    root = root.resolve()
    if root not in _ends_seen or time.monotonic() - _ends_seen[root][0] >= FRESH_SECONDS:
        ends = _with_inner_links(root, [rel for link in _protected_links(root) for rel in route(link, root)])
        _ends_seen[root] = (time.monotonic(), ends)
    return _ends_seen[root][1]


def used_by(project: Path, root: Path) -> list[str]:
    """What the project runs or obeys by itself that lies in another folder,
    `root`: its git hooks, what its .envrc loads, and where its links with
    protected names lead. ValueError: all of `root` is such a thing."""
    from twinloop.githooks import hooks_path

    project, root = project.resolve(), root.resolve()
    ends = [p for p in (*_protected_links(project), hooks_path(project)) if p is not None]
    for p in ends:
        if root.is_relative_to(p.resolve()):
            raise ValueError(f"your project uses all of it, through {p}")
    found = [rel for p in ends for rel in route(p, root)]
    return _with_inner_links(root, [*found, *direnv_loads(project, root)])


def in_use(root: Path, home: Path | None = None) -> list[str]:
    """Files and folders of the project that your home folder links to, that
    direnv loads, or that are twinloop's own."""
    root = root.resolve()
    found = _scan(root, (home or Path.home()).resolve())[0]
    return list(dict.fromkeys([*found, *direnv_loads(root), *(rel for p in own_paths() for rel in route(p, root))]))


def on_path(root: Path) -> tuple[list[str], str]:
    """The project's folders on your own PATH, and the rest of it."""
    from twinloop import sandbox

    root = root.resolve()
    folders, rest = [], []
    for entry in (sandbox.SANDBOX_PATH or os.environ.get("PATH", "")).split(os.pathsep):
        end = (root / entry).resolve()  # an absolute entry replaces root
        if end.is_relative_to(root):
            folders.append(str(end.relative_to(root)))
        else:
            rest.append(entry)
    return list(dict.fromkeys(folders)), os.pathsep.join(rest)


def hides_program(rel: str, folders: list[str] | tuple[str, ...], rest: str) -> bool:
    """Would this project file run in place of a program you have, when you
    type its name?"""
    folder, name = os.path.split(rel)
    return (folder or ".") in folders and any(
        os.path.lexists(os.path.join(d, name)) for d in rest.split(os.pathsep) if os.path.isabs(d))


def whole_project(root: Path, home: Path | None = None) -> str | None:
    """The link through which your home folder uses all of the project."""
    return _scan(root.resolve(), (home or Path.home()).resolve())[1]
