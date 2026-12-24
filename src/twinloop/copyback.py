"""What may be written into your project from the box, and where.

These checks run outside the box and trust nothing they find in it: names,
file types and links are all hostile data. box.py uses them for every file
that comes out.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from twinloop.homelinks import hides_program
from twinloop.rules import Rule
from twinloop.sandbox import PROTECTED

MAX_BYTES = 4 << 30  # of new files, by their apparent size: a sparse 800G file counts as 800G
# Deleting more of your files than this waits for your yes.
MAX_DELETES = 25

# Files that run code automatically and that nobody reviews: Python runs
# every *.pth in site-packages at startup, and stale-looking .pyc files run
# instead of their source. (Caches are rebuilt anyway.)
AUTO_RUN_NAMES = ("sitecustomize.py", "usercustomize.py")
AUTO_RUN_DIRS = ("__pycache__",)
AUTO_RUN_SUFFIXES = (".pyc", ".pyo", ".pth")
# A folder holding all of these is a git repository to git (even if it isn't
# called .git), and its config can make git run programs.
GITDIR_MARKERS = {"HEAD", "objects", "refs"}
# Tool environments and hook folders: what's in them runs on your computer
# later (your `uv run`, `git commit`, `cargo build`), and nobody reviews
# them (often git-ignored).
KEPT_OUT_DIRS = (".venv", "venv", "node_modules", ".husky", ".githooks", ".cargo", ".direnv", ".tox", ".nox",
                 ".bundle", ".yarn", ".pnpm-store")


class CopyBack:
    """The checks for one copy from `source` to `project`. kept_folders,
    kept_rules (your own deny and ask rules for edits) and on_path
    (homelinks.on_path) are what must not change without your yes."""

    def __init__(self, source: Path, project: Path, started_ns: int | None = None,
                 kept_folders: list[str] | tuple[str, ...] = (), kept_rules: list[str] | tuple[str, ...] = (),
                 on_path: tuple[list[str], str] = ([], "")):
        self.path_folders, self.path_rest = on_path
        self.kept_folders = tuple(kept_folders)
        self.kept_rules = [Rule.parse(r) for r in kept_rules]
        self.source = source
        self.project = project.resolve()
        self.started_ns = started_ns  # project paths changed after this are yours: kept
        try:
            mask = os.umask(0)
            os.umask(mask)
        except OSError:
            mask = 0o022
        self.mode_mask = 0o777 & ~(mask | 0o022)  # your umask, and no writing for others

    @staticmethod
    def protected(rel: str) -> bool:
        guard = {n.casefold() for n in PROTECTED}  # .GIT on case-insensitive disks too
        return any(part.casefold() in guard for part in Path(rel).parts)

    @staticmethod
    def auto_runs(rel: str) -> bool:
        parts = Path(rel).parts
        name = parts[-1]
        return (name in AUTO_RUN_NAMES or name.endswith(AUTO_RUN_SUFFIXES)
                or any(part in AUTO_RUN_DIRS for part in parts))

    @staticmethod
    def tool_dir(rel: str) -> bool:
        return any(part in KEPT_OUT_DIRS for part in Path(rel).parts)

    def why_kept(self, rel: str) -> str | None:
        if any(rel == f or rel.startswith(f + "/") for f in self.kept_folders):
            return "used elsewhere: a git hooks folder, or linked from your home folder or a protected name"
        if hides_program(rel, self.path_folders, self.path_rest):
            return "it would run in place of a program on your PATH"
        rule = next((r for r in self.kept_rules if r.matches_path(self.project / rel, self.project)), None)
        return f"your rule {rule} covers it" if rule else None

    def above_kept(self, rel: str) -> bool:
        """Something that must not change is, or could be, below this path:
        a link here would put other files in its place."""
        return (any(f.startswith(rel + "/") for f in self.kept_folders)
                or any(f == rel or f.startswith(rel + "/") for f in self.path_folders)
                or any(r.could_be_below(self.project / rel, self.project) for r in self.kept_rules))

    def target_dir_ok(self, rel_dir: str) -> bool:
        """The folder we're about to write into is a real folder inside the
        project, reached without following any symlink."""
        cur = self.project
        for part in Path(rel_dir).parts:
            cur = cur / part
            try:
                st = os.lstat(cur)
            except FileNotFoundError:
                return True  # will be created by us, as a real folder
            if not stat.S_ISDIR(st.st_mode):  # symlink or file in the way
                return False
        return True

    def changed_during_run(self, rel: str) -> bool:
        """You (or something else) changed this project path since the copy
        began: don't overwrite or delete it."""
        if self.started_ns is None:
            return False
        try:
            st = os.lstat(self.project / rel)
        except FileNotFoundError:
            return False
        return st.st_ctime_ns >= self.started_ns or st.st_mtime_ns >= self.started_ns

    def link_leaves_project(self, src: Path, rel: str) -> bool:
        """Also true for links into .git, hook folders and the like: a later
        write through such a link would land there."""
        target = os.readlink(src)
        parts = [p for p in target.split("/") if p not in ("", ".")]
        if ".." in parts[next((i for i, p in enumerate(parts) if p != ".."), len(parts)):]:
            return True  # `d/..` is not what it looks like when d is a link itself
        path = os.path.join((self.project / rel).parent, target)
        for full in (Path(os.path.normpath(path)), Path(os.path.realpath(path))):
            if not full.is_relative_to(self.project):
                return True
            inside = str(full.relative_to(self.project))
            if self.protected(inside) or self.tool_dir(inside) or self.why_kept(inside) or self.above_kept(inside):
                return True
        return False


def is_plain_file(project: Path, rel: str) -> bool:
    """A real file at exactly this place in the project, no link on the way."""
    p = project / rel
    try:
        return p.resolve() == p and p.is_relative_to(project) and stat.S_ISREG(os.lstat(p).st_mode)
    except (OSError, RuntimeError):
        return False
