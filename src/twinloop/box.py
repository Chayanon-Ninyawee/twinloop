"""The box's files: a private copy of the project where the agent works.

    project  --refresh()-->  box/tree  --bring_out()-->  project
                               ^   |
              the agent's tools and commands, behind the wall

- `tree/` is mounted at the project's own path in the box (workshop.py).
  Secret files, and files your rules don't let the agent read, are never
  copied in, so there is nothing to hide.
- `git/` is the box's own .git, mounted at <project>/.git there. Its config
  belongs to the agent, and a git config can start any program: git must never
  run in `tree/` or `git/` on your computer. box_git.py only reads objects.
- refresh(), bring_out() and discard() only run while the box is closed
  (Workshop.shut), so nothing can swap a file for a link meanwhile. What the
  agent left there is still hostile: names, links, modes and sizes.
- `bring_out()` runs after each task. Ordinary files go to the project, with
  a backup for :undo. What could run by itself, or isn't the agent's to
  change, is held in the box until you say yes to exactly that content.

`base` is what box and project last agreed on, so a file you changed is
never overwritten: when both sides changed it, yours stays (a conflict), and
the agent's version waits in the box until you choose one (Brought.both, Over).
"""

from __future__ import annotations

import contextlib
import dataclasses
import fcntl
import hashlib
import json
import os
import stat
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from twinloop import box_git, secretfiles
from twinloop.copyback import GITDIR_MARKERS, MAX_BYTES, MAX_DELETES, CopyBack
from twinloop.policy_paths import shown
from twinloop.rules import Rule
from twinloop.undo import Backup, _copy, _real_dir_chain_ok, committed_tops, limits_text, locked, project_dir, rebuildable

# Installed packages: big, and never the agent's work. Commands see yours
# through a throwaway layer (tool_folders).
ENV_DIRS = (".venv", "venv", "node_modules", ".tox", ".nox", ".direnv", ".pnpm-store")
# git: see above. .twinloop: memory has its own rules and its own undo.
NEVER_IN_TREE = (".git", ".twinloop")
NOTES_PLACE = ".twinloop/memory"  # memory.project_memory_dir: in the box only as a copy, and only when trusted (notes.py)
MAX_REPOS = 50
MAX_DEPTH = 200  # folders in folders: Python's own path functions give up at about 1000
EMPTY = hashlib.sha256(b"").hexdigest()
# What a worktree shares with its main repository. The rest there (index,
# HEAD, a rebase going on) belongs to the main one's own files.
SHARED_GIT = ("config", "packed-refs", "objects", "refs", "hooks", "info", "logs", "description", "shallow")
FICLONE = 0x40049409


@dataclass(frozen=True)
class Entry:
    """What a path holds. Two equal entries are the same content."""

    kind: str  # "file" or "link"
    digest: str  # sha256, or the link's target
    x: bool = False


@dataclass(frozen=True)
class Held:
    path: str
    why: str
    entry: Entry | None  # None: the agent deleted it
    yours: Entry | None = None  # for a conflict (Brought.both): what the project had; None: you deleted it
    batch: bool = False  # held only for being one of many deleted or emptied files: one answer can be for all of them


@dataclass(frozen=True)
class Over:
    """Your yes to a conflict: the agent's version takes the place of yours,
    if both are still what you were shown."""

    theirs: Entry | None
    yours: Entry | None


BOTH = "you changed it too: yours is in the project, the agent's version is in the box"


@dataclass
class Brought:
    changed: list[str] = field(default_factory=list)
    held: list[Held] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    both: list[Held] = field(default_factory=list)  # the conflicts you can answer: one version or the other


def _copy_file(src: Path, dst: str) -> None:
    """Share the data on filesystems that can (btrfs, xfs), else copy it."""
    fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        with open(dst, "wb") as out:
            try:
                fcntl.ioctl(out.fileno(), FICLONE, fd)
                return
            except OSError:
                pass
    finally:
        os.close(fd)
    _copy(src, dst)


def _digest(path: Path | str)-> str:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with open(fd, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _sig(st: os.stat_result) -> list[int]:
    return [st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size]


def _read_entry(path: Path | str,cached: list | None = None) -> tuple[Entry | None, list | None]:
    """The entry at `path` (None: nothing, or not a file or link), and what
    to remember so an unchanged file isn't read again. ctime can't be set by
    a program, so a forged mtime doesn't hide a change."""
    try:
        st = os.lstat(path)
    except OSError:
        return None, None
    if stat.S_ISLNK(st.st_mode):
        return Entry("link", os.readlink(path)), None
    if not stat.S_ISREG(st.st_mode):
        return None, None
    sig = _sig(st)
    digest = cached[4] if cached and cached[:4] == sig else _digest(path)
    return Entry("file", digest, bool(st.st_mode & 0o100)), [*sig, digest]


def is_frozen(rel: str, frozen: list[str] | tuple[str, ...]) -> bool:
    return any(rel == f or rel.startswith(f + "/") for f in frozen)


class Box:
    def __init__(self, project: Path, state: Path, *, unread: list[Rule] | tuple[Rule, ...] = (),
                 kept_folders: list[str] | tuple[str, ...] = (), kept_rules: list[str] | tuple[str, ...] = (),
                 on_path: tuple[list[str], str] = ([], ""), show_secrets: bool = False, notes: str | None = None,
                 place: Path | None = None, by: Path | None = None, max_deletes: int = MAX_DELETES,
                 protected: Callable[[], Any] | None = None):
        """place: where to keep it, for a folder opened next to a project
        (folderdoor.py): it can be a project of its own, with its own box.
        by: that project, if you let its agent change the folder too."""
        self.project = project.resolve()
        self.state = state = state.resolve()  # .../twinloop/sandbox: hidden from every command
        self.dir = place or state / "box" / project_dir(self.project, state).name
        self.tree = self.dir / "tree"
        self.git = self.dir / "git"
        self.unread = tuple(unread)  # your deny rules for reading
        self.show_secrets = show_secrets
        self.by = by
        self.max_deletes = max_deletes  # yours, from the user config
        self.protected = protected  # protected.Reader.now: your protected branches, read when commits come out
        self.notes = notes  # the memory folder in the project, if it is there
        self.kept = {"kept_folders": kept_folders, "kept_rules": kept_rules, "on_path": on_path}
        self.base: dict[str, Entry] = {}
        self.cache: dict[str, dict[str, list]] = {"tree": {}, "project": {}}
        self.git_seen: dict[str, dict] = {}  # repository -> both sides' git when they last agreed
        self.git_behind: list[str] = []  # you committed, and so did the agent: yours aren't in the box
        self.git_left_out: list[str] = []  # repositories that aren't in the box, and why
        self.repos: list[str] = []  # folders in the project with a .git, as of the last scan
        self.came_out: dict = {}  # box_git.came_out(), as of the last bring_commits(): the project's own repository only
        self.note_commits: tuple[str, str, set[str], dict[str, str]] | None = None  # box_git.pages_in_commits(), as of the last bring_commits()
        self._load()

    # -- what is remembered ------------------------------------------------------

    def _load(self) -> None:
        try:
            data = json.loads((self.dir / "box.json").read_text())
            self.base = {k: Entry(*v) for k, v in data["base"].items()}
            self.cache = data["cache"]
            seen = dict(data["git"])
            self.git_seen = {"": seen} if "yours" in seen else seen  # written before nested repositories
        except (OSError, ValueError, KeyError, TypeError):
            # Unknown base: every difference is a conflict, nothing is lost.
            self.base, self.cache, self.git_seen = {}, {"tree": {}, "project": {}}, {}

    def _save(self) -> None:
        tmp = self.dir / "box.json.tmp"
        tmp.write_text(json.dumps({"base": {k: dataclasses.astuple(v) for k, v in self.base.items()},
                                   "cache": self.cache, "git": self.git_seen}))
        os.replace(tmp, self.dir / "box.json")

    # -- looking -----------------------------------------------------------------

    def _scan(self, side: str) -> dict[str, Entry]:
        root = self.tree if side == "tree" else self.project
        mine = set(committed_tops(self.project))
        out: dict[str, Entry] = {}
        old, new = self.cache.get(side, {}), {}
        size = 0  # new content on the box's side: a file can claim to be 800G

        def broken(exc: OSError) -> None:
            if side == "tree":  # leaving it out would look like the agent deleted it
                raise OSError(f"a folder in the box can't be read ({exc.strerror}: {shown(str(exc.filename))[-200:]})")

        if side == "tree":
            os.chmod(root, 0o700)
        else:
            self.repos = []
        for folder, dirs, files in os.walk(root, onerror=broken):
            rel_dir = os.path.relpath(folder, root)
            prefix = "" if rel_dir == "." else rel_dir + "/"
            if side == "tree" and prefix.count("/") > MAX_DEPTH:
                raise OSError(f"folders more than {MAX_DEPTH} deep, in {shown(prefix.split('/')[0])}")
            if prefix and side == "project" and (".git" in dirs or ".git" in files):
                self.repos.append(rel_dir)

            def skipped(name: str) -> bool:
                """By its own name: the walk never enters a skipped folder."""
                # Build output stays on its own side: it's made again, and
                # programs built in the box shouldn't run outside it.
                return (name.casefold() in NEVER_IN_TREE or name in ENV_DIRS or name == "__pycache__"
                        or (not prefix and rebuildable(name) and name not in mine))

            for name in [*files, *(d for d in dirs if os.path.islink(os.path.join(folder, d)))]:
                if skipped(name):
                    continue
                rel, path = prefix + name, f"{folder}/{name}"
                if side == "tree":
                    size += self._settle(path, old.get(rel))
                    if size > MAX_BYTES:
                        raise OSError(f"more than {MAX_BYTES >> 30} GiB of new files, such as {shown(rel)}")
                entry, note = _read_entry(path, old.get(rel))
                if entry is not None:
                    out[rel] = entry
                    if note is not None:
                        new[rel] = note
            dirs[:] = [d for d in dirs if not skipped(d)]
            if side == "tree":
                for d in dirs:
                    path = os.path.join(folder, d)
                    mode = os.lstat(path).st_mode
                    if stat.S_ISDIR(mode) and mode & 0o700 != 0o700:
                        os.chmod(path, 0o700)
        self.cache[side] = new
        return out

    @staticmethod
    def _settle(path: str,cached: list | None) -> int:
        """Make a file the agent left readable for us; its size if it's new."""
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode):
            return 0
        if st.st_mode & 0o600 != 0o600:
            os.chmod(path, stat.S_IMODE(st.st_mode) | 0o600)
        return 0 if cached and cached[:2] == [st.st_ino, st.st_mtime_ns] and cached[3] == st.st_size else st.st_size

    def _not_for_the_agent(self) -> set[str]:
        """Project files that never go in."""
        return set() if self.show_secrets else set(secretfiles.hidden_files(self.project))

    def in_git(self) -> list[str]:
        """Files with a secret name that are in the box all the same, because
        they are committed to git: for the line at start and `:access`."""
        return [] if self.show_secrets else [f for f in secretfiles.in_git(self.project) if not self._unreadable(f)]

    def kept_back(self) -> list[str]:
        """Files of yours that aren't in the box, for `:access`."""
        rules = [] if not self.unread else [r for r in self._scan("project") if self._unreadable(r)]
        return sorted({*self._not_for_the_agent(), *rules})

    def _unreadable(self, rel: str) -> bool:
        return any(r.matches_path(self.project / rel, self.project) for r in self.unread)

    def hides(self, names: list[str]) -> set[str]:
        """Which of these a model must not see, by the same rules as work()."""
        secret = self._not_for_the_agent()
        return {n for n in names if n in secret or secretfiles.is_secret_name(Path(n).name) or self._unreadable(n)}

    def tool_folders(self) -> list[tuple[str, str]]:
        """Your installed packages, as (from, to) for a throwaway layer."""
        found = []
        for folder, dirs, _files in os.walk(self.project):
            for d in dirs:
                p = os.path.join(folder, d)
                if d in ENV_DIRS and not os.path.islink(p):
                    found.append((p, p))
            dirs[:] = [d for d in dirs if d not in ENV_DIRS and d not in NEVER_IN_TREE]
        return found

    # -- project -> box ------------------------------------------------------------

    def refresh(self) -> list[str]:
        """Take in what you changed since last time. Returns the files both
        sides changed: those stay as they are in the box."""
        for d in (self.dir.parent, self.dir, self.tree):
            d.mkdir(parents=True, exist_ok=True, mode=0o700)
        conflicts = []
        with locked(self.tree, self.state):
            secret = self._not_for_the_agent()
            theirs = {k: v for k, v in self._scan("project").items() if k not in secret and not self._unreadable(k)}
            mine = self._scan("tree")
            gone = [r for r in self.base if r not in theirs]
            cb = CopyBack(self.project, self.tree)
            for rel in [*gone, *theirs]:  # deletions first: a folder may replace a file
                p, t, b = theirs.get(rel), mine.get(rel), self.base.get(rel)
                if p == b:
                    continue
                if t != b and t != p:
                    conflicts.append(rel)
                    continue
                if t != p:
                    seen = self.cache["project"].get(rel)
                    if not self._put(self.project, self.tree, rel, p, cb, seen):
                        conflicts.append(rel)
                        continue
                    if seen and p is not None and p.kind == "file":  # so the next scan needn't read our own copy
                        self.cache["tree"][rel] = [*_sig(os.lstat(self.tree / rel)), p.digest]
                self._agree(rel, p)
            self._refresh_git()
            self._save()
        return conflicts

    def _agree(self, rel: str, entry: Entry | None) -> None:
        if entry is None:
            self.base.pop(rel, None)
        else:
            self.base[rel] = entry

    def _put(self, src_root: Path, dst_root: Path, rel: str, entry: Entry | None, cb: CopyBack | None = None,
             seen: list | None = None) -> bool:
        """Make dst_root/rel hold `entry`, read from src_root. Never goes
        through a link, never removes a folder that isn't empty. `seen`: the
        note _read_entry() made of the source, to check it is still that
        file without reading it twice (only for copying in)."""
        dst = dst_root / rel
        cb = cb or CopyBack(src_root, dst_root)
        if not cb.target_dir_ok(str(Path(rel).parent)):
            return False
        if entry is None:
            if os.path.lexists(dst):
                if os.path.isdir(dst) and not os.path.islink(dst):
                    return False
                os.unlink(dst)
            for parent in Path(rel).parents[:-1]:
                try:
                    os.rmdir(dst_root / parent)
                except OSError:
                    break
            return True
        if os.path.isdir(dst) and not os.path.islink(dst):
            return False
        dst.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=dst.parent, prefix=".twinloop-tmp-")
        os.close(fd)
        try:
            if entry.kind == "link":
                os.unlink(tmp)
                os.symlink(entry.digest, tmp)
            else:
                _copy_file(src_root / rel, tmp)
                same = seen is not None and seen == [*_sig(os.lstat(src_root / rel)), entry.digest]
                if not same and _digest(Path(tmp)) != entry.digest:  # changed since we looked
                    return False
                os.chmod(tmp, (0o777 if entry.x else 0o666) & cb.mode_mask)
            os.replace(tmp, dst)
            return True
        finally:
            if os.path.lexists(tmp):
                os.unlink(tmp)

    # -- git -------------------------------------------------------------------------

    # Every repository in the project has a copy: the project itself (""), and
    # submodules, worktrees and other repositories in it (their folder).

    def git_of(self, rel: str) -> Path:
        return self.dir / "gits" / hashlib.sha256(os.fsencode(rel)).hexdigest()[:20] if rel else self.git

    def gits(self) -> dict[str, Path]:
        """The box's repositories: folder in the project -> its .git."""
        return {rel: self.git_of(rel) for rel in sorted(self.git_seen) if self.git_of(rel).is_dir()}

    def about_git(self, rel: str) -> str:
        repo = box_git.find(self._root(rel))
        if isinstance(repo, box_git.Repo) and repo.own != repo.common:
            return f"its own git, with all commits of {shown(str(repo.common))}"
        return "its own git"

    def _root(self, rel: str) -> Path:
        return self.project / rel if rel else self.project

    @staticmethod
    def _mark(own: Path, common: Path | None = None, names: tuple[str, ...] = ("HEAD", "packed-refs", "index", "config")) -> str:
        """Changes with every commit, branch, fetch and `git add`."""
        h = hashlib.sha256()
        common = common or own
        files = [(n, (own if n in ("HEAD", "index") else common) / n) for n in names]
        if os.path.islink(common / "refs"):  # a link in place of refs: os.walk would follow its top
            files.append(("refs", common / "refs"))  # hash its target string, never walk the tree behind it
        else:
            for folder, dirs, found in os.walk(common / "refs"):
                dirs.sort()
                files += [(os.path.relpath(os.path.join(folder, n), common), Path(folder, n)) for n in sorted(found)]
        for name, f in files:
            try:
                st = os.lstat(f)
                if stat.S_ISLNK(st.st_mode):
                    data = os.readlink(f).encode("utf-8", "surrogateescape")  # a link among refs: its target, not what it points at
                elif stat.S_ISREG(st.st_mode):
                    with open(f, "rb") as fh:
                        data = fh.read(MAX_BYTES)  # a ref is tiny; a huge planted file can't stall this
                else:
                    continue  # a pipe, device or socket planted in refs would block or never end
                h.update(f"{name}\0".encode("utf-8", "surrogateescape") + data + b"\0")
            except OSError:
                continue
        return h.hexdigest()

    def _refresh_git(self) -> None:
        from twinloop.sandbox import remove_tree

        self.git_behind, self.git_left_out = [], []
        found: dict[str, box_git.Repo] = {}
        for rel in ("", *self.repos):
            repo = box_git.find(self._root(rel))
            if rel and repo is not None and (self._unreadable(rel) or self._unreadable(f"{rel}/.git/HEAD")):
                repo = "your rules don't let the agent read this folder"
            if isinstance(repo, str):
                self.git_left_out.append(f"git in {shown(rel) if rel else 'the project'}: {repo}")
            elif repo is not None and len(found) >= MAX_REPOS:
                self.git_left_out.append(f"git in {shown(rel)}: more than {MAX_REPOS} repositories")
            elif repo is not None:
                found[rel] = repo
        for rel in [r for r in self.git_seen if r not in found]:  # you removed it
            if self.git_of(rel).is_dir():
                remove_tree(self.git_of(rel))
            del self.git_seen[rel]
        for rel, repo in found.items():
            self._refresh_repo(rel, repo)

    def _refresh_repo(self, rel: str, repo: box_git.Repo) -> None:
        """Copy your .git in when it changed. The box's own commits are kept:
        then it isn't replaced."""
        from twinloop.sandbox import remove_tree

        there, seen, now = self.git_of(rel), self.git_seen.get(rel, {}), self._mark(repo.own, repo.common)
        if there.is_dir():
            if seen.get("yours") == now:
                return
            if seen.get("box") != self._own_mark(rel):
                self.git_behind.append(rel)
                return
        new = self.dir / f"git.new-{time.time_ns()}"
        if repo.own == repo.common:
            self._copy_git(repo.own, new)
        else:  # a worktree: a repository of its own here, with the shared commits
            self._copy_git(repo.common, new, only=SHARED_GIT)
            self._copy_git(repo.own, new)
        extra = "\n" + box_git.identity(repo.root)
        if not (repo.root / ".git").is_dir():
            path = str(repo.root).replace("\\", "\\\\").replace('"', '\\"')
            extra += f'[core]\n\tbare = false\n\tworktree = "{path}"\n'
        for name in secretfiles.GIT_CONFIGS:
            if name == "config" or (new / name).exists():
                with open(new / name, "a", encoding="utf-8") as f:
                    f.write(extra)
        if there.is_dir():
            remove_tree(there)
        there.parent.mkdir(exist_ok=True, mode=0o700)
        new.rename(there)
        self.git_seen[rel] = {"yours": now, "box": self._own_mark(rel), "branches": box_git.branches(repo.common),
                              "head": box_git.head(repo.own)}

    def _copy_git(self, real: Path, new: Path, only: tuple[str, ...] = ()) -> None:
        for folder, dirs, files in os.walk(real):
            if folder == str(real):
                # Your other worktrees aren't in the box, and git would call their
                # branches taken. Submodules have a copy of their own.
                dirs[:] = [d for d in dirs if d not in ("worktrees", "modules") and (not only or d in only)]
                files = [f for f in files if f not in ("commondir", "gitdir") and (not only or f in only)]
            to = new / os.path.relpath(folder, real)
            to.mkdir(parents=True, exist_ok=True, mode=0o700)
            for name in [*files, *(d for d in dirs if os.path.islink(os.path.join(folder, d)))]:
                src = Path(folder, name)
                if name.endswith(".lock") or not stat.S_ISREG(os.lstat(src).st_mode):
                    continue  # links could lead anywhere, and git doesn't need them
                _copy_file(src, str(to / name))
                if name in secretfiles.GIT_CONFIGS and not self.show_secrets:
                    (to / name).write_bytes(secretfiles.without_passwords(src.read_bytes()))
                os.chmod(to / name, 0o700 if os.access(src, os.X_OK) else 0o600)

    def _own_mark(self, rel: str = "") -> str:
        """Without the index and config: `git status` alone writes those."""
        return self._mark(self.git_of(rel), names=("HEAD", "packed-refs"))

    def bring_commits(self, *, session: int | None = None, task: int | None = None) -> tuple[list[str], list[str]]:
        """After bring_out(): (branches moved, what waits and why)."""
        moved: list[str] = []
        waiting: list[str] = []
        self.came_out = {}
        if not self.gits():
            return moved, waiting
        with locked(self.tree, self.state), locked(self.project, self.state):
            secret = self._not_for_the_agent()
            cb = CopyBack(self.tree, self.project, **self.kept)
            self.note_commits = None
            if self.notes is not None and "" in self.gits():  # before they move: afterwards they are yours, not new
                repo = box_git.find(self.project)
                if isinstance(repo, box_git.Repo):
                    with contextlib.suppress(box_git.GitError, OSError, ValueError):
                        self.note_commits = box_git.pages_in_commits(repo, self.git_of(""), self.notes)
            # Submodules first: a commit of the project can point to theirs.
            for rel in sorted(self.gits(), key=lambda r: -len(Path(r).parts)):
                repo = box_git.find(self._root(rel)) if _real_dir_chain_ok(self.project, rel) else None
                if isinstance(repo, box_git.Repo):
                    there, waits = self._bring_repo(rel, repo, cb, secret, session, task)
                    moved += [f"{rel}: {x}" if rel else x for x in there]
                    waiting += [f"{rel}: {x}" if rel else x for x in waits]
            self._save()
        return moved, waiting

    def _bring_repo(self, rel: str, repo: box_git.Repo, cb: CopyBack, secret: set[str], session: int | None,
                    task: int | None) -> tuple[list[str], list[str]]:
        here, seen, there = Entry("file", ""), self.git_seen[rel], self.git_of(rel)
        prefix = rel + "/" if rel else ""

        def held(name: str) -> str | None:
            return None if self._is_note(prefix + name) else self._why_held(cb, prefix + name, here, secret)

        def note(name: str, gone: bool) -> str | None:
            return self._note_waits(prefix + name, gone)

        def have(name: str, commit: str) -> bool:
            sub = prefix + name
            if sub not in self.git_seen or not isinstance(box_git.find(self._root(sub)), box_git.Repo):
                return False
            try:
                return box_git.git(self._root(sub), "cat-file", "-t", commit).strip() == b"commit"
            except box_git.GitError:
                return False

        record: dict = {}
        before, base = box_git.branches(repo.common), dict(seen["branches"])
        try:
            moved, waiting = box_git.bring_commits(repo, there, seen["branches"], seen["head"], held, record, have, note,
                                                   self._protected())
        except box_git.GitError as exc:  # the other repositories can still come out
            moved, waiting = [], [str(exc)]
        finally:  # also when it was interrupted halfway
            if record:  # its own step of the task: the newest, so :undo starts with it
                backup = Backup(self.project, self.state, "the agent's commits", session, task=task, by=self.by)
                backup.meta["git"] = {**record, "repo": rel}
                backup.write()
            if not rel:  # for the list of goals (goalqueue.note_made): facts from your repository, never the agent's words
                with contextlib.suppress(box_git.GitError, OSError, ValueError):
                    self.came_out = box_git.came_out(repo, there, before, record.get("moved", {}), base)
        if moved:
            yours, own = box_git.branches(repo.common), box_git.branches(there)
            seen["branches"] = {**seen["branches"], **{n: s for n, s in yours.items() if own.get(n) == s}}
            # You changed the branch outside meanwhile, and the box is still on the old one. Then
            # "where you were" stays what the box knew: noting your new branch made the next
            # bring_commits() take the box's branch for one the agent changed to, and move your HEAD there.
            now = box_git.head(repo.own)
            switched = now != seen["head"] and now != box_git.head(there)
            if not switched:
                seen["head"] = now
            if not waiting:  # nothing of the agent's is left behind: may be replaced later
                # "" is no mark: after a switch the next refresh() takes your git in again, with your branch.
                seen.update(yours="" if switched else self._mark(repo.own, repo.common), box=self._own_mark(rel))
        elif not waiting and self._holds_no_commit_of_its_own(there, repo, seen):
            # It only changed to another branch, or moved one and put it back. Its mark differs, yet nothing
            # is left to come out: without this your later commits stayed out of the box for good.
            seen["box"] = self._own_mark(rel)
        return moved, waiting

    def replace_branch(self, objects: Path, branch: str, old: str, new: str, about: dict, base: Any, notes: dict, *,
                       session: int | None = None, task: int | None = None) -> Any:
        """A rebuilt branch comes out (catchup.out): your branch is replaced
        only if everything there holds, read now from your repository and your
        files; else the work gets a new name. What undo needs is written
        before a branch moves."""
        from twinloop import catchup

        with locked(self.tree, self.state), locked(self.project, self.state):
            repo = box_git.find(self.project)
            if not isinstance(repo, box_git.Repo):
                raise box_git.GitError("the project is no git repository any more")
            secret, here = self._not_for_the_agent(), Entry("file", "")
            cb = CopyBack(self.tree, self.project, **self.kept)

            def held(name: str) -> str | None:
                return None if self._is_note(name) else self._why_held(cb, name, here, secret)

            def write(record: dict) -> None:
                backup = Backup(self.project, self.state, f"catching up: branch {branch} rebuilt", session, task=task, by=self.by)
                backup.meta["git"] = {**record, "repo": "", "notes": notes}
                backup.write()

            return catchup.out(repo, objects, branch, old, new, about, base, self._protected(), held, write)

    def together_branch(self, objects: Path, new: str, base: Any, tips: list[str], *,
                        session: int | None = None, task: int | None = None) -> str:
        """The branch twinloop/together is made, or replaced if it is still
        where twinloop last set it (together.out). Why it stays as it is, or
        "". What undo needs is written before the branch moves."""
        from twinloop import together

        with locked(self.tree, self.state), locked(self.project, self.state):
            repo = box_git.find(self.project)
            if not isinstance(repo, box_git.Repo):
                raise box_git.GitError("the project is no git repository any more")
            secret, here = self._not_for_the_agent(), Entry("file", "")
            cb = CopyBack(self.tree, self.project, **self.kept)

            def held(name: str) -> str | None:
                return None if self._is_note(name) else self._why_held(cb, name, here, secret)

            def write(record: dict) -> None:
                backup = Backup(self.project, self.state, f"the branch {together.NAME}", session, task=task, by=self.by)
                backup.meta["git"] = {**record, "repo": ""}
                backup.write()

            return together.out(repo, objects, new, tips, base, self._protected(), held, write)

    def _protected(self) -> Callable[[str], str | None]:
        """Your protected branches, read now from your files outside the box. Unreadable: every branch counts as one."""
        if self.protected is None:
            return lambda name: None
        try:
            return self.protected().holds
        except Exception:
            return lambda name: name.removeprefix("refs/heads/")

    @staticmethod
    def _holds_no_commit_of_its_own(there: Path, repo: box_git.Repo, seen: dict) -> bool:
        """Is every branch of the box's git where yours is, or where it was when the box took it in?
        Not when HEAD is on no branch: then commits can hang on it that no branch names."""
        try:
            theirs, yours = box_git.branches(there), box_git.branches(repo.common)
        except OSError:
            return False
        if os.path.islink(there / "refs") or os.path.islink(there / "refs" / "heads") or box_git.head(there) not in theirs:
            return False
        return all(sha in (seen["branches"].get(name), yours.get(name)) for name, sha in theirs.items())

    # -- box -> project --------------------------------------------------------------

    def _is_note(self, rel: str) -> bool:
        """A memory page in a commit. The files themselves come out through
        notes.py; in git's history they do nothing."""
        return self.notes is not None and rel.startswith(self.notes + "/") and rel.endswith(".md") and ".." not in Path(rel).parts

    def _note_waits(self, rel: str, gone: bool) -> str | None:
        """Why a commit that changes this path waits, if it is a memory page
        and your file isn't the commit's (box_git._waiting_file compares).
        gone: the commit deletes or empties it. A page is deleted only by
        your yes (notes.py), so a commit that deletes one waits for that. And
        when the notes weren't in the box, its git calls every page deleted:
        such a commit never comes out."""
        if self._is_note(rel):
            return box_git.GONE.format(shown(rel)) if gone else None
        if rel.startswith(NOTES_PLACE + "/") and rel.endswith(".md"):
            return box_git.NOT_THERE.format(shown(rel))
        return None

    def notes_apart(self, own: dict[str, bytes | None]) -> list[tuple[str, str, str, bool]]:
        """Memory pages that your file and the agent's newest commit hold
        differently: (page in the notes folder, commit, branch, is it one
        its new commits changed). Only pages those commits changed, and
        pages in `own` (the agent's version of each, None: deleted) that
        an earlier commit of its holds in just that version: what you
        changed and didn't commit is your business. After bring_commits()."""
        if self.note_commits is None or self.notes is None:
            return []
        tip, branch, new, held = self.note_commits
        n, out = len(tip), []

        def blob(data: bytes | None) -> str | None:
            return None if data is None else (hashlib.sha1 if n == 40 else hashlib.sha256)(b"blob %d\0" % len(data) + data).hexdigest()

        for path in sorted({*new, *(f"{self.notes}/{rel}" for rel in own)}):
            rel = path.removeprefix(self.notes + "/")
            if not self._is_note(path):
                continue
            there = box_git._blob(self.project / path, n)
            if there == held.get(path) or (path not in new and (rel not in own or blob(own[rel]) != held.get(path))):
                continue
            out.append((rel, tip[:7], branch, path in new))
        return out

    def _why_held(self, cb: CopyBack, rel: str, entry: Entry | None, secret: set[str]) -> str | None:
        """Why this change waits for your yes, or None for an ordinary one."""
        low = rel.casefold()
        if cb.protected(rel):
            return "settings that programs on your computer run or obey by themselves"
        if cb.tool_dir(rel) or cb.tool_dir(low):
            return "in a tool or hook folder, whose code runs later"
        if entry is not None and (cb.auto_runs(rel) or cb.auto_runs(low)):
            return "this kind of file runs code by itself"
        if why := cb.why_kept(rel):
            return why
        if rel in secret or secretfiles.is_secret_name(Path(rel).name):
            return "named like a file for passwords or keys"
        if self._unreadable(rel):
            return "your rules don't let the agent read this file"
        if entry is not None and entry.kind == "link" and (
                cb.link_leaves_project(self.tree / rel, rel) or cb.above_kept(rel)):
            return "a link to outside the project, or to a protected place"
        for parent in Path(rel).parents:
            names = {n for root in (self.tree, self.project) if (root / parent).is_dir()
                     for n in os.listdir(root / parent)}
            if entry is not None and GITDIR_MARKERS <= names:
                return f"{'the project' if str(parent) == '.' else parent} looks like a git repository, whose settings can run programs"
        return None

    def bring_out(self, command: str = "work from the box", *, approved: dict[str, Entry | None] | None = None,
                  session: int | None = None, task: int | None = None) -> Brought:
        """Copy the agent's changes to the project. `approved` holds the held
        changes you said yes to, with the exact content you were shown: if it
        changed since, it waits again. Then nothing else moves ({}: nothing)."""
        res = Brought()
        answering, approved = approved is not None, approved or {}
        with locked(self.tree, self.state), locked(self.project, self.state):
            started = time.time_ns()
            secret = self._not_for_the_agent()
            mine, theirs = self._scan("tree"), self._scan("project")
            backup = Backup(self.project, self.state, command, session, task=task, yours=committed_tops(self.project),
                            reviewed=answering, by=self.by)
            cb = CopyBack(self.tree, self.project, started_ns=started, **self.kept)
            todo, same = self._sort(res, cb, mine, theirs, secret, approved, answering)
            for rel, t in same:
                self._agree(rel, t)
            try:
                for rel, entry in sorted(todo, key=lambda x: x[1] is not None):  # deletions first
                    self._bring(cb, backup, rel, entry, res)
            finally:
                backup.finish()
                self._save()
        return res

    def _blanked(self, rel: str) -> bool:
        """The agent's file holds only whitespace: emptied in all but bytes,
        so it counts toward the deletion limit, as notes.py does for a page
        (strip()). Huge files are never an emptying: they still have content."""
        try:
            if os.lstat(self.tree / rel).st_size > 1 << 16:
                return False
            return not (self.tree / rel).read_bytes().strip()
        except OSError:
            return False

    def _sort(self, res: Brought, cb: CopyBack, mine: dict[str, Entry], theirs: dict[str, Entry], secret: set[str],
              approved: dict, answering: bool) -> tuple[list[tuple[str, Entry | None]], list[tuple[str, Entry | None]]]:
        """Which changes wait and why (into res), which may go out, and which
        are yours already. It changes nothing: bring_out() and waits() must
        never disagree about what is held."""
        todo: list[tuple[str, Entry | None]] = []
        same: list[tuple[str, Entry | None]] = []
        for rel in sorted({*self.base, *mine}):
            t, b, p = mine.get(rel), self.base.get(rel), theirs.get(rel)
            if t == b:
                continue
            yes = approved.get(rel)
            over = isinstance(yes, Over)
            ok = rel in approved and (yes.theirs if over else yes) == t
            why = None if ok else self._why_held(cb, rel, t, secret)
            if why:  # before comparing: "the same as yours" would tell the agent what a secret is
                res.held.append(Held(rel, why, t))
            elif t == p:
                same.append((rel, t))
            elif p != b or (p is None and _real_dir_chain_ok(self.project, str(Path(rel).parent))  # not through a link
                            and os.path.lexists(self.project / rel) and not os.path.isdir(self.project / rel)):
                if ok and over and p != b and yes.yours == p:  # you saw both and chose the agent's; yours is backed up for :undo
                    todo.append((rel, t))
                    continue
                res.conflicts.append(rel)
                if p != b:
                    res.both.append(Held(rel, BOTH, t, p))
            elif not answering or ok:  # answering about held files moves nothing else
                todo.append((rel, t))
        gone = [(r, t) for r, t in todo if r not in approved
                and (t is None or (t.kind == "file" and r in self.base
                                   and (t.digest == EMPTY or self._blanked(r))))]
        if len(gone) > self.max_deletes:
            res.held += [Held(r, f"one of {len(gone)} files it deleted or emptied", t, batch=True) for r, t in gone]
            todo = [x for x in todo if x not in gone]
        return todo, same

    def waits(self) -> Brought:
        """What bring_out() would hold now (held, both, conflicts), without
        moving or noting anything. Only while shut."""
        res = Brought()
        if not self.tree.is_dir():
            return res
        with locked(self.tree, self.state), locked(self.project, self.state):
            cache = {side: dict(seen) for side, seen in self.cache.items()}
            try:
                secret = self._not_for_the_agent()
                mine, theirs = self._scan("tree"), self._scan("project")
                self._sort(res, CopyBack(self.tree, self.project, started_ns=time.time_ns(), **self.kept), mine, theirs, secret, {}, False)
            finally:
                self.cache = cache
        return res

    def _bring(self, cb: CopyBack, backup: Backup, rel: str, entry: Entry | None, res: Brought) -> None:
        try:
            if cb.changed_during_run(rel):  # you saved it just now
                res.conflicts.append(rel)
                return
            if not cb.target_dir_ok(str(Path(rel).parent)):
                res.failed.append(f"{rel} (a link or file is in the way)")
                return
            for parent in reversed(Path(rel).parents[:-1]):  # so :undo removes or restores folders too
                backup.save(str(parent))
            if not backup.save(rel, keep_all=True):
                res.failed.append(f"{rel} (too big to back up for :undo: {limits_text()})")
                return
            if self._put(self.tree, self.project, rel, entry):
                self._agree(rel, entry)
                res.changed.append(rel)
            else:
                res.failed.append(f"{rel} (something else is there)")
        except OSError as exc:
            res.failed.append(f"{rel} ({exc.strerror or type(exc).__name__})")

    def changed(self) -> dict[str, str]:
        """What the agent changed and didn't come out: path -> new, changed or deleted."""
        with locked(self.tree, self.state):
            mine = self._scan("tree")
        return {rel: "new" if rel not in self.base else "deleted" if rel not in mine else "changed"
                for rel in sorted({*self.base, *mine}) if mine.get(rel) != self.base.get(rel)}

    def work(self) -> list[tuple[str, str, list[str] | None]]:
        """changed(), with the diff of each file. None: a name of a file the
        agent may not read, so its diff could show yours."""
        secret, out = self._not_for_the_agent(), []
        for rel, how in self.changed().items():
            hide = rel in secret or secretfiles.is_secret_name(Path(rel).name) or self._unreadable(rel)
            out.append((rel, how, None if hide else self.diff(Held(rel, "", _read_entry(self.tree / rel)[0]))))
        return out

    def put_back(self, frozen: list[str]) -> tuple[dict[str, str], list[str]]:
        """Files you froze (goal.py) become your version again: (what the
        agent had done to them, what couldn't be put back and why)."""
        from twinloop.sandbox import remove_tree

        done: dict[str, str] = {}
        stuck: list[str] = []
        with locked(self.tree, self.state):
            mine, secret = self._scan("tree"), self._not_for_the_agent()
            todo = []
            for rel in sorted({*self.base, *mine}):
                if is_frozen(rel, frozen) and mine.get(rel) != self.base.get(rel):
                    ours = None if rel in secret or self._unreadable(rel) else _read_entry(self.project / rel)[0]
                    todo.append((rel, ours, "new" if rel not in self.base else "deleted" if rel not in mine else "changed"))
            for rel, ours, how in sorted(todo, key=lambda x: x[1] is not None):  # what's in the way first
                if self._put(self.project, self.tree, rel, ours):
                    self._agree(rel, ours)
                    done[rel] = how
                else:
                    stuck.append(f"{rel} (a link or folder is in the way)")
            # What _scan skips isn't looked at above, and could run in place
            # of your files: compiled ones, or a package folder in the way.
            for top in frozen:
                if (whole := _real_dir_chain_ok(self.tree, top)) or _real_dir_chain_ok(self.tree, str(Path(top).parent)):
                    for folder, dirs, files in os.walk(self.tree / (top if whole else Path(top).parent)):
                        # Next to a single file only what's compiled: the rest isn't frozen.
                        for name in [n for n in [*dirs, *files] if n == "__pycache__" or whole and n in ENV_DIRS]:
                            path = Path(folder, name)
                            if path.is_symlink() or not path.is_dir():
                                path.unlink()
                            else:
                                os.chmod(path, 0o700)
                                if name != "__pycache__" and any(path.iterdir()):  # empty: where yours is mounted
                                    done[os.path.relpath(path, self.tree)] = "new"
                                remove_tree(path)
                                if os.path.lexists(path):
                                    stuck.append(f"{os.path.relpath(path, self.tree)} (couldn't be removed)")
                        if not whole:
                            break
                        dirs[:] = [d for d in dirs if d != "__pycache__" and d not in ENV_DIRS]
            self._save()
            for rel, there in self.gits().items():
                repo = box_git.find(self._root(rel))
                prefix = rel + "/" if rel else ""
                if isinstance(repo, box_git.Repo):
                    try:
                        found = box_git.commits_touching(repo, there, lambda p, prefix=prefix: is_frozen(prefix + p, frozen))
                        stuck += [f"{prefix}{p} (changed in a commit)" for p in found]
                    except box_git.GitError as exc:
                        stuck.append(f"the commits{f' in {rel}' if rel else ''} ({exc})")
        return done, stuck

    def left_behind(self) -> list[str]:
        """The agent's work that would be lost with this copy."""
        if not self.tree.is_dir():
            return []
        return [*self.changed(), *(f"commits{f' in {rel}' if rel else ''}" for rel in self.gits()
                                   if self.git_seen[rel].get("box") != self._own_mark(rel))]

    def drop(self) -> None:
        """Throw away the agent's work: the next refresh() copies yours again."""
        from twinloop.sandbox import remove_tree

        with locked(self.tree, self.state):
            for d in (self.tree, self.git, self.dir / "gits"):
                if os.path.lexists(d):
                    remove_tree(d)
            self.tree.mkdir(mode=0o700)
            self.base, self.cache, self.git_seen = {}, {"tree": {}, "project": {}}, {}
            self._save()

    def diff(self, held: Held) -> list[str]:
        """What a yes to this would change. Raw lines: clean them to print."""
        import difflib

        from twinloop.undo import _side

        def side(root: Path) -> bytes | None:
            p = root / held.path
            if not os.path.lexists(p):
                return b""
            if os.path.isdir(p) and not os.path.islink(p):
                return None
            return _side(p, os.readlink(p) if os.path.islink(p) else None)

        old, new = side(self.project), side(self.tree)
        if old is None or new is None:
            return ["(too big to show, or a folder is in its place)"]
        if held.entry is not None and held.entry.kind == "file" and hashlib.sha256(new).hexdigest() != held.entry.digest:
            return ["(it changed just now: look again)"]
        try:
            if b"\0" in old + new:
                raise ValueError
            a, b = (x.decode("utf-8").splitlines() for x in (old, new))
        except ValueError:
            return ["(binary file)"]
        there = os.path.lexists(self.project / held.path)
        lines = list(difflib.unified_diff(a, b, f"a/{shown(held.path)}" if there else "/dev/null",
                                          f"b/{shown(held.path)}" if held.entry else "/dev/null", lineterm=""))
        if held.entry is not None and held.entry.x:
            lines.append("(it can be run as a program)")
        return lines or ["(the same text as yours)"]

    def discard(self, rel: str) -> bool:
        """You said no to a held change: the box gets your version back."""
        with locked(self.tree, self.state):
            ours = _read_entry(self.project / rel)[0]
            if rel in self._not_for_the_agent() or self._unreadable(rel):
                ours = None  # still not for the agent
            ok = self._put(self.project, self.tree, rel, ours)
            if ok:
                self._agree(rel, ours)
            self._save()
        return ok
