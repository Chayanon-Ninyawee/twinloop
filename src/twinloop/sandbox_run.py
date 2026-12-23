"""The sandbox runner: `python -I -m twinloop.sandbox_run <spec>`.

Started by the shell line from sandbox.wrap(), with an empty environment.
Runs the command in bwrap on an overlay of the project, then copies the
changes back, without protected paths and only when the command exited by
itself. Everything here runs OUTSIDE the sandbox, so it uses no PATH, runs
no other program than bwrap (by absolute path), and trusts nothing it finds
in the overlay's upper layer: names, file types and symlinks are all
handled as hostile data.
"""

from __future__ import annotations

import base64
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from twinloop.risk import CODE_FILES
from twinloop.rules import Rule
from twinloop.homelinks import hides_program
from twinloop.sandbox import PROTECTED, bwrap_args, remove_tree, session_tmp, unusable_reason

OPAQUE_XATTRS = ("user.overlay.opaque", "trusted.overlay.opaque")
# Overlay features that would make the upper layer mean something other
# than "these are the new files": never trust entries that carry them.
TRICK_XATTRS = ("user.overlay.metacopy", "user.overlay.redirect", "trusted.overlay.metacopy",
                "trusted.overlay.redirect")

# Limits, checked before anything is copied: past them, nothing is.
MAX_DEPTH = 200
MAX_ENTRIES = 200_000
MAX_BYTES = 4 << 30  # apparent size, so a sparse 800G file counts as 800G
# Deleting or emptying more of your files than this (build output and caches
# don't count) keeps nothing: that's a job to approve, not to run unasked.
MAX_DELETES = 25

# Files that run code automatically and that nobody reviews: Python runs
# every *.pth in site-packages at startup, and stale-looking .pyc files run
# instead of their source. Never copied back (caches are rebuilt anyway).
AUTO_RUN_NAMES = ("sitecustomize.py", "usercustomize.py")
AUTO_RUN_DIRS = ("__pycache__",)
AUTO_RUN_SUFFIXES = (".pyc", ".pyo", ".pth")
# A folder holding all of these is a git repository to git (even if it isn't
# called .git), and its config can make git run programs.
GITDIR_MARKERS = {"HEAD", "objects", "refs"}
# Tool environments and hook folders: what's in them runs outside the
# sandbox later (your `uv run`, `git commit`, `cargo build`), and nobody
# reviews them (often git-ignored). Changes there are never copied back.
KEPT_OUT_DIRS = (".venv", "venv", "node_modules", ".husky", ".githooks", ".cargo", ".direnv", ".tox", ".nox",
                 ".bundle", ".yarn", ".pnpm-store")


def shown(name: str) -> str:
    """A file name, safe to print: the model reads this output too."""
    return "".join(c if c.isprintable() else f"\\x{ord(c):02x}" for c in name)


def say(msg: str) -> None:
    try:
        sys.stderr.write(f"twinloop sandbox: {msg}\n")
        sys.stderr.flush()
    except OSError:
        pass


def is_whiteout(st: os.stat_result) -> bool:
    return stat.S_ISCHR(st.st_mode) and st.st_rdev == 0


def _has_xattr(path: str, names: tuple[str, ...], values: tuple[bytes, ...] | None = None) -> bool:
    for name in names:
        try:
            v = os.getxattr(path, name, follow_symlinks=False)
        except OSError:
            continue
        if values is None or v in values:
            return True
    return False


def is_opaque(path: str) -> bool:
    return _has_xattr(path, OPAQUE_XATTRS, (b"y", b"x"))


class Refused(Exception):
    pass


class CopyBack:
    """Apply an overlay upper layer to the real project, safely.

    Everything in `upper` is hostile data. The walk is checked in full first
    (depth, count, size); then each entry is applied on its own, and an
    entry is left out when it is protected, would run code unreviewed, would
    write through a symlink, or the project changed there during the run.
    """

    def __init__(self, upper: Path, project: Path, started_ns: int | None = None, backup=None,
                 hidden: list[str] | tuple[str, ...] = (), kept_folders: list[str] | tuple[str, ...] = (),
                 kept_rules: list[str] | tuple[str, ...] = (), on_path: tuple[list[str], str] = ([], "")):
        self.path_folders, self.path_rest = on_path
        self.kept_folders = tuple(kept_folders)  # never changed: where git finds its hooks
        self.kept_rules = [Rule.parse(r) for r in kept_rules]  # your own deny and ask rules for edits
        self.backup = backup  # undo.Backup: saves each path before its first change
        self.hidden = frozenset(hidden)  # looked empty to the command: never written or deleted
        self.upper = upper
        self.project = project.resolve()
        self.started_ns = started_ns  # project paths changed after this are yours: kept
        self.kept_out: list[str] = []
        self.skipped: list[str] = []
        self.conflicts: list[str] = []
        self.changed: list[str] = []  # what was written or deleted in the project
        try:
            mask = os.umask(0)
            os.umask(mask)
        except OSError:
            mask = 0o022
        self.mode_mask = 0o777 & ~(mask | 0o022)

    # -- checks ---------------------------------------------------------------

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

    def rebuilt(self, rel: str) -> bool:
        from twinloop.undo import rebuildable

        return self.backup.rebuilt(rel) if self.backup is not None else rebuildable(rel)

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
        """You (or something else) changed this project path while the
        command ran: don't overwrite or delete it."""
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

    def looks_like_gitdir(self, rel: str, upper_names: list[str]) -> bool:
        names = set(upper_names)
        dst = self.project / rel if rel else self.project
        try:
            if os.path.isdir(dst) and not os.path.islink(dst):
                names |= set(os.listdir(dst))
        except OSError:
            pass
        return GITDIR_MARKERS <= names

    def check(self) -> None:
        """Refuse the whole copy when the upper layer is too big or too deep."""
        entries = 0
        size = 0
        stack = [(str(self.upper), 0)]
        while stack:
            d, depth = stack.pop()
            if depth > MAX_DEPTH:
                raise Refused(f"more than {MAX_DEPTH} folders deep")
            try:
                it = list(os.scandir(d))
            except OSError:
                continue
            for e in it:
                entries += 1
                if entries > MAX_ENTRIES:
                    raise Refused(f"more than {MAX_ENTRIES} changed files")
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISREG(st.st_mode):
                    size += st.st_size
                    if size > MAX_BYTES:
                        raise Refused(f"more than {MAX_BYTES >> 30} GiB of changes")
                elif stat.S_ISDIR(st.st_mode):
                    stack.append((e.path, depth + 1))

    # -- applying ---------------------------------------------------------------

    def remove(self, rel: str) -> None:
        """Delete a path in the project, but never anything protected or
        changed during the run inside it."""
        target = self.project / rel
        if rel in self.hidden:
            self.kept_out.append(rel + " (hidden from the command)")
            return
        try:
            st = os.lstat(target)
        except FileNotFoundError:
            return
        if self.changed_during_run(rel) and not stat.S_ISDIR(st.st_mode):
            self.conflicts.append(rel)
            return
        if not stat.S_ISDIR(st.st_mode):
            if not self._save(rel):
                return
            os.unlink(target)
            self.changed.append(rel + " (deleted)")
            return
        self._save(rel)
        self.changed.append(rel + "/ (deleted)")
        stack = [rel]
        order = []
        while stack:  # iterative: no recursion limit to hit halfway
            cur = stack.pop()
            order.append(cur)
            for name in os.listdir(self.project / cur):
                child = f"{cur}/{name}"
                if self.protected(child) or child in self.hidden or self.why_kept(child):
                    self.kept_out.append(child + " (not deleted)")
                    continue
                cst = os.lstat(self.project / child)
                if stat.S_ISDIR(cst.st_mode):
                    self._save(child)
                    stack.append(child)
                elif self.changed_during_run(child):
                    self.conflicts.append(child)
                elif self._save(child):
                    os.unlink(self.project / child)
        for cur in reversed(order):
            try:
                os.rmdir(self.project / cur)
            except OSError:
                pass  # something was kept inside

    def _save(self, rel: str) -> bool:
        if self.backup is None:
            return True
        if self.backup.save(rel):
            return True
        self.skipped.append(f"{rel} (too big to back up for :undo; run it outside the sandbox to change it)")
        return False

    def count_deletions(self) -> tuple[int, list[str]]:
        """How many of your files this would delete or empty."""

        hits: list[str] = []

        def mine(rel: str) -> bool:
            return not self.protected(rel) and not self.tool_dir(rel) and not self.rebuilt(rel)

        def under(rel: str) -> None:  # every file at or below a project path
            stack = [rel]
            while stack and len(hits) <= MAX_DELETES:
                cur = stack.pop()
                try:
                    st = os.lstat(self.project / cur)
                except OSError:
                    continue
                if stat.S_ISDIR(st.st_mode):
                    try:
                        stack += [f"{cur}/{n}" for n in os.listdir(self.project / cur)]
                    except OSError:
                        pass
                elif mine(cur):
                    hits.append(cur)

        stack = [""]
        while stack and len(hits) <= MAX_DELETES:
            rel = stack.pop()
            src_dir = self.upper / rel if rel else self.upper
            try:
                names = os.listdir(src_dir)
            except OSError:
                continue
            if rel and is_opaque(str(src_dir)) and os.path.isdir(self.project / rel) \
                    and not os.path.islink(self.project / rel):
                for n in os.listdir(self.project / rel):
                    if n not in names:
                        under(f"{rel}/{n}")
            for n in names:
                child = f"{rel}/{n}" if rel else n
                try:
                    st = os.lstat(src_dir / n)
                except OSError:
                    continue
                if is_whiteout(st):
                    under(child)
                elif stat.S_ISDIR(st.st_mode):
                    stack.append(child)
                elif os.path.isdir(self.project / child) and not os.path.islink(self.project / child):
                    under(child)  # a folder of yours replaced by a file or a symlink
                elif stat.S_ISREG(st.st_mode) and st.st_size == 0 and mine(child):
                    try:
                        old = os.lstat(self.project / child)
                    except OSError:
                        continue
                    if stat.S_ISREG(old.st_mode) and old.st_size > 0:
                        hits.append(child + " (emptied)")
        return len(hits), hits

    def apply(self) -> None:
        self.check()
        n, hits = self.count_deletions()
        if n > MAX_DELETES:
            raise Refused(f"it would delete or empty more than {MAX_DELETES} of your files "
                          f"({', '.join(shown(h) for h in hits[:5])} ...). If that's intended, run it again "
                          "starting with TWINLOOP_OUTSIDE=1 to ask the user")
        stack = [""]
        while stack:  # iterative walk; check() bounded its size
            self._dir(stack.pop(), stack)

    def _dir(self, rel: str, stack: list[str]) -> None:
        src_dir = self.upper / rel if rel else self.upper
        try:
            names = sorted(os.listdir(src_dir))
        except OSError:
            return
        if self.looks_like_gitdir(rel, names):
            self.kept_out.append(f"{rel or '.'} (looks like a git repository)")
            return
        if rel and is_opaque(str(src_dir)):
            # the folder was replaced: drop what the upper layer doesn't have
            dst = self.project / rel
            if os.path.isdir(dst) and not os.path.islink(dst):
                for name in os.listdir(dst):
                    if name not in names:
                        self.remove(f"{rel}/{name}")
        for name in names:
            child = f"{rel}/{name}" if rel else name
            if self.protected(child) or child in self.hidden:
                self.kept_out.append(child)
                continue
            if why := self.why_kept(child):
                self.kept_out.append(f"{child} ({why})")
                continue
            if self.tool_dir(child):
                self.kept_out.append(f"{child} (tool or hook folder)")
                continue
            try:
                self._entry(src_dir / name, rel, child, stack)
            except Exception as exc:  # e.g. a read-only folder of yours: skip it, go on
                self.skipped.append(f"{child} ({getattr(exc, 'strerror', None) or type(exc).__name__})")

    def _entry(self, src: Path, rel: str, child: str, stack: list[str]) -> None:
        st = os.lstat(src)
        if _has_xattr(str(src), TRICK_XATTRS):
            self.skipped.append(child + " (overlay redirect/metacopy)")
            return
        if is_whiteout(st):
            if self.target_dir_ok(rel):
                self.remove(child)
            return
        if not self.target_dir_ok(rel):
            self.skipped.append(child)
            return
        dst = self.project / child
        if stat.S_ISDIR(st.st_mode):
            if os.path.lexists(dst) and (os.path.islink(dst) or not os.path.isdir(dst)):
                if self.changed_during_run(child):
                    self.conflicts.append(child)
                    return
                if not self._save(child):
                    return
                os.unlink(dst)  # a folder replaced a file or a symlink (never followed)
            if not os.path.lexists(dst):
                self._save(child)
                os.mkdir(dst, 0o777 & self.mode_mask | 0o700)
            stack.append(child)
        elif stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode):
            if self.auto_runs(child):
                self.kept_out.append(f"{child} (would run code automatically)")
                return
            if stat.S_ISLNK(st.st_mode) and self.link_leaves_project(src, child):
                self.skipped.append(f"{child} (symlink to outside the project, or to a protected or tool folder)")
                return
            if stat.S_ISLNK(st.st_mode) and self.above_kept(child):
                self.kept_out.append(f"{child} (a link here would replace files that must not change)")
                return
            if self.changed_during_run(child):
                self.conflicts.append(child)
                return
            self._place(src, child, st)
        else:
            self.skipped.append(child)  # fifos, devices, sockets: never copied

    def _place(self, src: Path, rel: str, st: os.stat_result) -> None:
        dst = self.project / rel
        parent = dst.parent
        if os.path.isdir(dst) and not os.path.islink(dst):
            self.remove(rel)  # a file replaced a folder
        if not self._save(rel):
            return
        fd, tmp = tempfile.mkstemp(dir=parent, prefix=".twinloop-tmp-")
        os.close(fd)
        try:
            if stat.S_ISLNK(st.st_mode):
                os.unlink(tmp)
                os.symlink(os.readlink(src), tmp)
            else:
                _copy_sparse(src, tmp)
                # your umask, no group/other write, no setuid/setgid/sticky;
                # the time is now (a chosen old mtime could hide the change)
                os.chmod(tmp, stat.S_IMODE(st.st_mode) & self.mode_mask)
            os.replace(tmp, dst)  # replaces a symlink itself, never its target
            self.changed.append(rel)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def _copy_sparse(src: Path, dst: str) -> None:
    """Copy data, keeping holes as holes."""
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        size = os.fstat(fin.fileno()).st_size
        pos = 0
        while pos < size:
            try:
                data = os.lseek(fin.fileno(), pos, os.SEEK_DATA)
            except OSError:  # no more data: the rest is a hole
                break
            try:
                hole = os.lseek(fin.fileno(), data, os.SEEK_HOLE)
            except OSError:
                hole = size
            fin.seek(data)
            fout.seek(data)
            left = hole - data
            while left > 0:
                chunk = fin.read(min(left, 1 << 20))
                if not chunk:
                    break
                fout.write(chunk)
                left -= len(chunk)
            pos = hole
        fout.truncate(size)


def is_plain_file(project: Path, rel: str) -> bool:
    """A real file at exactly this place in the project, no link on the way."""
    p = project / rel
    try:
        return p.resolve() == p and p.is_relative_to(project) and stat.S_ISREG(os.lstat(p).st_mode)
    except (OSError, RuntimeError):
        return False


def _clean_git_configs(project: Path, box: Path) -> list[tuple[str, str]]:
    """For each git config that holds a password or token, the command gets
    a copy without it (an empty one would break git)."""
    from twinloop.secretfiles import git_passwords, without_passwords

    out = []
    for n, rel in enumerate(git_passwords(project)):
        if is_plain_file(project, rel):
            copy = box / f"git-config-{n}"
            copy.write_bytes(without_passwords((project / rel).read_bytes()))
            out.append((str(copy), str(project / rel)))
    return out


def _into_box(inside, upper: Path, mounts: list[tuple[str, str]], started: int, say) -> int:
    """Copy a command's changes into the box. Nothing reaches the project
    here: Box.bring_out() does that after the task."""
    from twinloop.box import IntoTree
    from twinloop.undo import locked

    for _, dst in mounts:  # empty folders bwrap made to mount on: not the command's
        if Path(dst).is_relative_to(inside.project):
            try:
                os.rmdir(upper / Path(dst).relative_to(inside.project))
            except OSError:
                pass
    cb = IntoTree(upper, inside.tree, started_ns=started)
    try:
        with locked(inside.tree, inside.state):
            cb.apply()
    except Refused as exc:
        say(f"none of its changes were kept: {exc}")
        return 1
    for what, items in (("kept out of the box", cb.kept_out), ("not kept (unsafe)", cb.skipped),
                        ("not kept, an edit changed it while the command ran", cb.conflicts)):
        if items:
            say(f"{what}: {', '.join(shown(x) for x in sorted(set(items))[:8])}" + (" ..." if len(set(items)) > 8 else ""))
    return 0


def run(spec: dict) -> int:
    project = Path(spec["project"])
    reason = unusable_reason(project, Path(spec["home"]), Path(spec["state"]))
    if reason:
        say(f"not run: {reason}")
        return 126
    state = Path(spec["state"])
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    box = Path(tempfile.mkdtemp(dir=state, prefix="run-"))
    upper, work = box / "upper", box / "work"
    upper.mkdir()
    work.mkdir()
    empty = box / "empty"
    empty.touch(mode=0o444)
    hide = [h for h in spec.get("hide", ()) if is_plain_file(project, h)]
    inside = None  # the project's box (box.py): what the command sees and changes instead of the project
    if spec.get("box"):
        from twinloop.box import Box

        inside = Box(project, state)
        if not inside.tree.is_dir():
            say("not run: the box isn't set up")
            remove_tree(box)
            return 126
        hide = []  # secrets never got in
    source = inside.tree if inside else project
    proc = None
    stopped = False

    def stop(signum, frame):  # killed / timed out / Ctrl+C: copy nothing
        nonlocal stopped
        stopped = True
        if proc is not None and proc.poll() is None:
            proc.kill()

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, stop)
    try:
        import time

        from twinloop import installs

        fetch = spec.get("fetch")
        common = {"read": spec["read"], "env": spec["env"], "home": Path(spec["home"]), "bwrap": spec["bwrap"]}
        try:
            mounts, cache, tool_env = installs.prepare(state, project, fetch, say)
            if fetch and not stopped:
                (box / "out").mkdir()
                proxy = installs.Proxy(box / "out", fetch["hosts"])
                try:
                    proc = subprocess.Popen(installs.download_argv(
                        fetch, source, box, installs.tools_dir(state, project) / "cache", tool_env, common),
                        stdin=subprocess.DEVNULL, env={})
                    rc = proc.wait()
                finally:
                    proxy.close()
                if rc and not stopped:
                    if proxy.blocked:
                        say(f"blocked, only the package registry is reachable: {', '.join(map(shown, proxy.blocked[:5]))}")
                    say("the packages couldn't be downloaded for the sandbox, so nothing was installed. If the names are "
                        "right, run it again starting with TWINLOOP_OUTSIDE=1 to ask the user")
                    return rc
        except OSError as exc:
            say(f"not run: couldn't set up the sandbox's own packages ({exc})")
            return 126
        if stopped:
            say("stopped before it finished: none of its changes were kept")
            return 143
        if inside:
            own = {dst for _, dst in mounts}
            cache = [*cache, *(x for x in inside.tool_folders() if x[1] not in own)]
            if inside.git.is_dir():
                mounts = [*mounts, (str(inside.git), str(project / ".git"))]
        redact = spec.get("redact", True) and not inside  # the box's git was cleaned when it was copied
        argv = bwrap_args(project, upper, work, **common,
                          tmp=session_tmp(state, spec.get("session")), hide=hide, empty=empty,
                          read_only=_clean_git_configs(project, box) if redact else (),
                          mounts=mounts, throwaway=cache, extra_env=tool_env, source=inside.tree if inside else None)
        argv += ["--", "/bin/bash", "-c", spec["command"]]

        started = time.time_ns()  # project paths changed after this were changed by you, not by the command
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, env={})
        rc = proc.wait()
        if stopped:
            say("stopped before it finished: none of its changes were kept")
            return 143
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)  # don't leave a half-applied copy
        from twinloop.undo import Backup, locked

        if inside:
            return _into_box(inside, upper, [*mounts, *cache], started, say) or rc

        backup = Backup(project, state, spec["command"], session=spec.get("session"),
                        task=spec.get("task"), yours=spec.get("yours", ()))
        for name in installs.FOLDER.values():  # only the place its own copy was mounted on
            try:
                if any(dst == str(project / name) for _, dst in mounts):
                    os.rmdir(upper / name)
            except OSError:
                pass
        cb = CopyBack(upper, project, started_ns=started, backup=backup, hidden=hide,
                      kept_folders=spec.get("kept_folders", ()), kept_rules=spec.get("kept_rules", ()),
                      on_path=spec.get("on_path", ([], "")))
        if hide and (rc != 0 or spec.get("hint") or any(Path(h).name in spec["command"] for h in hide)):
            more = f" (+{len(hide) - 3} more)" if len(hide) > 3 else ""
            say(f"these may hold passwords or keys, so they look empty in the sandbox: "
                f"{', '.join(shown(h) for h in hide[:3])}{more}. If it can't work without them, run it again "
                "starting with TWINLOOP_OUTSIDE=1 to ask the user")
        try:
            with locked(project, state):
                cb.apply()
        except Refused as exc:
            say(f"none of its changes were kept: {exc}")
            return rc or 1
        finally:
            try:
                backup.finish()
            except OSError as exc:
                say(f"couldn't save the undo record: {exc}")

        def listed(items):
            items = sorted(set(items))
            more = f" (+{len(items) - 8} more)" if len(items) > 8 else ""
            return ", ".join(shown(x) for x in items[:8]) + more

        if cb.kept_out:
            say(f"kept out of the project: {listed(cb.kept_out)}")
            names = [k.split(" (")[0] for k in cb.kept_out]
            if any(cb.protected(n) and ".git" not in Path(n).parts for n in names):
                say("commands can't change protected settings. If that change was intended, make it with the edit "
                    "tools, which ask the user")
        if cb.skipped:
            say(f"not copied back (unsafe): {listed(cb.skipped)}")
        if cb.conflicts:
            say(f"not copied back, changed in the project while it ran: {listed(cb.conflicts)}")

        mine = [c for c in cb.changed if not backup.rebuilt(c.split(" (")[0].rstrip("/"))]  # caches: not worth a line
        if mine:
            say(f"changed in the project: {listed(mine)} (:undo restores it)")
            runs = [c for c in cb.changed if CODE_FILES.search(c)]
            if runs:
                say(f"note: these run code when you build, test or install: {listed(runs)}")
        if rc != 0 and spec.get("hint"):
            say("it ran in the sandbox (no network, empty home folder, changes to .git not kept). If it "
                "failed because of that, run it again starting with TWINLOOP_OUTSIDE=1 to ask the user")
        return rc
    finally:
        remove_tree(box)


def main() -> None:
    try:
        spec = json.loads(base64.urlsafe_b64decode(sys.argv[1]))
    except (IndexError, ValueError) as exc:
        say(f"bad arguments: {exc}")
        sys.exit(2)
    sys.exit(run(spec))


if __name__ == "__main__":
    main()
