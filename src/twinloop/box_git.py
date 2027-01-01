"""Bringing the agent's commits out of the box, into your repository.

The box's .git is hostile: its config, hooks and index could start programs.
So git never runs *in* it. Your own git, with your own config, only reads its
object files, packs the new commits, and checks every object (`index-pack
--strict`) before they are stored. Branch names are read here, as plain text.

A branch only moves forward from where it was when the box last took it in,
and not while one of its commits holds a file that waits for your yes:
checking such a commit out later would put that file in place. The one
exception is catching up (catchup.out): a branch twinloop made itself is
replaced by its rebuild on the new base, when that is safe.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import subprocess
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from twinloop.githooks import SYSTEM_PATH

NAME = re.compile(r"refs/heads/[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
MAX_REFS = 2000
MAX_PACK = 1 << 30
# Extra files next to the objects that git would believe without checking.
# No hooks: yours may call a script in the project, which the agent just changed.
QUIET = ("-c", "core.hooksPath=/dev/null", "-c", "core.commitGraph=false", "-c", "core.multiPackIndex=false",
         "-c", "core.fsmonitor=false", "-c", "gc.auto=0", "-c", "maintenance.auto=false")


class GitError(Exception):
    pass


@dataclass(frozen=True)
class Repo:
    """One of your repositories. `own` and `common` are the same folder,
    except in a worktree (git worktree add)."""

    root: Path    # its files
    own: Path     # HEAD, index, a rebase that is going on
    common: Path  # commits, branches, settings


def find(root: Path) -> Repo | str | None:
    """The repository at `root`, None if there is none, or why it isn't used.

    `.git` can be a file that names a folder elsewhere (worktrees and
    submodules). That folder must name `root` back, as git writes it: else a
    `.git` file in a project you downloaded could bring any other repository
    of yours into the box."""
    dot = root / ".git"
    if not os.path.lexists(dot):
        return None
    if dot.is_symlink():
        return "its .git is a link"
    if dot.is_dir():
        if os.path.lexists(dot / "commondir"):  # git would use the folder named there
            return "its .git names another repository"
        own = common = dot
    else:
        try:
            own = _follow(root, _text(dot, 5000).strip().removeprefix("gitdir:").strip())
            if os.path.lexists(own / "commondir"):  # a worktree
                back = _follow(own, _text(own / "gitdir", 5000).strip())
                common = _follow(own, _text(own / "commondir", 5000).strip())
                if own.parent != common / "worktrees":
                    return "its .git file points to a folder that isn't a worktree's"
            else:  # a submodule
                common = own
                inside = git(root, "config", "--file", str(own / "config"), "--get", "core.worktree", ok=(0, 1))
                back = _follow(own, os.fsdecode(inside).strip() or "/nowhere") / ".git"
        except (OSError, ValueError, GitError):
            return "its .git file can't be followed"
        if back != dot.parent.resolve() / ".git":
            return "its .git file points to a repository that doesn't point back"
    if not (own / "HEAD").is_file() or not (common / "objects").is_dir():
        return None  # git doesn't take it for one either
    return Repo(root, own, common)


def _follow(start: Path, written: str) -> Path:
    path = start / written  # an absolute one replaces start
    return path.parent.resolve() / path.name if path.name == ".git" else path.resolve()


def git(root: Path, *args: str, data: bytes | None = None, objects: Path | None = None, ok: tuple[int, ...] = (0,)) -> bytes:
    """Your git, in YOUR repository. `objects`: also look in this folder."""
    return git_said(root, *args, data=data, objects=objects, ok=ok)[0]


def git_said(root: Path, *args: str, data: bytes | None = None, objects: Path | None = None,
             ok: tuple[int, ...] = (0,)) -> tuple[bytes, bytes]:
    """The same, with what it complained about: (output, errors)."""
    exe = shutil.which("git", path=SYSTEM_PATH)
    if exe is None:
        raise GitError("git not found")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_NO_LAZY_FETCH"] = "1"
    env["GIT_CEILING_DIRECTORIES"] = str(root.parent)  # never a repository further up
    if objects is not None:
        env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = str(objects)
    try:
        r = subprocess.run([exe, "-C", str(root), *QUIET, *args], input=data if data is not None else b"",
                           capture_output=True, timeout=120, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        raise GitError(f"git {args[0]}: {type(exc).__name__}") from None
    if r.returncode not in ok:
        raise GitError(f"git {args[0]} failed: {r.stderr.decode(errors='replace').strip()[:200]}")
    return r.stdout, r.stderr


def _text(path: Path, limit: int = 1 << 20) -> str:
    """A small plain file; never through a link."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with open(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("not a file")
        return f.read(limit).decode("utf-8", "replace")


def branches(gitdir: Path) -> dict[str, str]:
    """refs/heads/... -> commit, read as text."""
    out: dict[str, str] = {}
    try:
        for line in _text(gitdir / "packed-refs", 16 << 20).splitlines():
            sha, _, name = line.partition(" ")
            if SHA.fullmatch(sha) and NAME.fullmatch(name):
                out[name] = sha
    except OSError:
        pass
    if os.path.islink(gitdir / "refs") or os.path.islink(gitdir / "refs" / "heads"):
        return out  # a link in place of the refs folder would read another repository
    for folder, _dirs, files in os.walk(gitdir / "refs" / "heads"):
        for f in files:
            path = Path(folder, f)
            name = str(path.relative_to(gitdir))
            try:
                sha = _text(path, 100).strip()
            except OSError:
                continue
            if SHA.fullmatch(sha) and NAME.fullmatch(name):
                out[name] = sha
        if len(out) > MAX_REFS:
            break
    return {n: out[n] for n in branches_named(out)}


def branches_named(names: Iterable[str]) -> list[str]:
    """Those that are names of branches as git would take them: refs/heads/..., without the tricks."""
    return [n for n in names if NAME.fullmatch(n) and ".." not in n and "//" not in n and not n.endswith((".lock", "/", ".")) and "/." not in n]


def head(gitdir: Path) -> str | None:
    """The branch HEAD is on."""
    try:
        name = _text(gitdir / "HEAD", 1000).strip().removeprefix("ref: ")
    except OSError:
        return None
    return name if NAME.fullmatch(name) else None


def in_use(repo: Repo) -> set[str]:
    """Branches another worktree is on, or that a rebase will move when it ends."""
    places = [repo.common]
    try:
        places += [repo.common / "worktrees" / n for n in os.listdir(repo.common / "worktrees")]
    except OSError:
        pass
    found = {head(p) for p in places if p != repo.own}
    if repo.own != repo.common and git(repo.root, "config", "--file", str(repo.common / "config"), "--type=bool", "--get", "core.bare",
                                       ok=(0, 1)).strip() == b"true":
        found.discard(head(repo.common))  # nobody has it open: a bare repository has no files
        found |= {head(p) for p in places[1:] if p != repo.own}
    for p in places:
        for name in ("rebase-merge/head-name", "rebase-apply/head-name"):
            try:
                found.add(_text(p / name, 1000).strip())
            except OSError:
                continue
    return {n for n in found if n}


def identity(root: Path) -> str:
    """Config lines that let commits work where your home folder isn't
    visible: your name, and no signing (your key isn't there either)."""
    lines = ["[commit]\n\tgpgsign = false\n[tag]\n\tgpgsign = false\n[user]\n"]
    for key in ("name", "email"):
        try:
            value = git(root, "config", f"user.{key}", ok=(0, 1)).decode("utf-8", "replace").strip()
        except GitError:
            continue
        if value and value.isprintable():
            value = value.replace("\\", "\\\\").replace('"', '\\"')
            lines.append(f'\t{key} = "{value}"\n')
    return "".join(lines)


def _blob(path: Path, sha_len: int) -> str | None:
    """The id git gives this file's content (without filters)."""
    try:
        st = os.lstat(path)
        data = os.readlink(path).encode("utf-8", "surrogateescape") if stat.S_ISLNK(st.st_mode) else path.read_bytes()
    except OSError:
        return None
    h = hashlib.sha1 if sha_len == 40 else hashlib.sha256
    return h(b"blob %d\0" % len(data) + data).hexdigest()


def _changed_in(root: Path, new: str, objects: Path) -> Iterator[tuple[list[str], str]]:
    """Every file the new commits change: (git's raw fields, path)."""
    commits = git(root, "rev-list", new, "--not", "--all", objects=objects)
    raw = git(root, "diff-tree", "--stdin", "-r", "-m", "--root", "--raw", "-z", "--no-renames", "--no-abbrev",
              "--no-commit-id", data=commits, objects=objects)
    parts = raw.split(b"\0")
    i = 0
    while i < len(parts) - 1:
        if not parts[i].startswith(b":"):
            i += 1
            continue
        fields = parts[i][1:].decode().split(" ")
        rel = os.fsdecode(parts[i + 1])
        i += 2
        yield fields, rel


def pages_in_commits(repo: Repo, box_git: Path, folder: str) -> tuple[str, str, set[str], dict[str, str]] | None:
    """Memory pages (.md under `folder`) and the agent's commits, before they
    move: (its newest commit, the branch that is on, the pages its new
    commits change, every page in that commit -> blob). None: its HEAD is
    on no branch, or there is nothing to read. Moves nothing."""
    objects = box_git / "objects"
    if objects.is_symlink() or any(os.path.lexists(objects / "info" / n) for n in ("alternates", "http-alternates")):
        return None
    theirs, ours, on = branches(box_git), branches(repo.common), head(box_git)
    if on is None or on not in theirs:
        return None
    tip, new = theirs[on], set()
    if git(repo.root, "cat-file", "-t", tip, objects=objects, ok=(0, 1, 128)).strip() != b"commit":
        return None
    for name, sha in theirs.items():
        if sha != ours.get(name) and git(repo.root, "cat-file", "-t", sha, objects=objects, ok=(0, 1, 128)).strip() == b"commit":
            new |= {rel for _, rel in _changed_in(repo.root, sha, objects) if rel.startswith(folder + "/") and rel.endswith(".md")}
    held: dict[str, str] = {}
    raw = git(repo.root, "--literal-pathspecs", "ls-tree", "-r", "-z", tip, "--", folder, objects=objects)
    for line in raw.split(b"\0"):
        meta, _, rel = line.partition(b"\t")
        if rel and len(meta.split()) == 3 and meta.split()[1] == b"blob":
            held[os.fsdecode(rel)] = meta.split()[2].decode()
    return tip, on.removeprefix("refs/heads/"), new, held


def commits_touching(repo: Repo, box_git: Path, match: Callable[[str], bool]) -> list[str]:
    """Files among `match` that the agent's new commits hold in another
    version than yours is now. Moves nothing."""
    objects = box_git / "objects"
    if objects.is_symlink() or any(os.path.lexists(objects / "info" / n) for n in ("alternates", "http-alternates")):
        raise GitError("its commits point to objects outside the box")
    ours, found = branches(repo.common), set()
    for name, new in branches(box_git).items():
        if new == ours.get(name):
            continue
        if git(repo.root, "cat-file", "-t", new, objects=objects).strip() != b"commit":
            raise GitError(f"{name.removeprefix('refs/heads/')} isn't a commit")
        for fields, rel in _changed_in(repo.root, new, objects):
            if match(rel) and (_blob(repo.root / rel, len(fields[3])) or "0" * len(fields[3])) != fields[3]:
                found.add(rel)
    return sorted(found)


def _waiting_file(root: Path, new: str, objects: Path, why_held: Callable[[str], str | None],
                  have: Callable[[str, str], bool], note: Callable[[str, bool], str | None] | None = None) -> str | None:
    """Why the new commits wait, if a file in them isn't one you have or
    said yes to. note: for a memory page (see Box._note_waits)."""
    for fields, rel in _changed_in(root, new, objects):
        mode, blob = fields[1], fields[3]
        if mode == "160000" and fields[0] == mode and have(rel, blob):
            continue  # a submodule you have, moved to a commit you have
        if mode == "160000" or rel.casefold() == ".gitmodules":
            return HOLDS.format(f"{rel} (a submodule)")
        nothing = "0" * len(blob)
        there = _blob(root / rel, len(blob)) or nothing
        if note is not None and (text := note(rel, blob in (nothing, empty_blob(len(blob))))):
            if there != blob:
                return text
            continue
        if not why_held(rel):
            continue
        if there != blob:
            return HOLDS.format(rel)
    return None


def empty_blob(sha_len: int) -> str:
    return (hashlib.sha1 if sha_len == 40 else hashlib.sha256)(b"blob 0\0").hexdigest()


HOLDS = "a commit holds {}, which waits for your yes"
GONE = "a commit deletes or empties the memory page {}, which you still have"
PROTECTED = "it is a protected branch ([git] protected in the settings), so commits on it stay in the box"
NOT_THERE = "a commit changes the memory page {}, but your memory notes were not in the box (they aren't trusted now)"


def bring_commits(repo: Repo, box_git: Path, base: dict[str, str], base_head: str | None,
                  why_held: Callable[[str], str | None], record: dict | None = None,
                  have: Callable[[str, str], bool] = lambda rel, commit: False,
                  note: Callable[[str, bool], str | None] | None = None,
                  protected: Callable[[str], str | None] = lambda name: None) -> tuple[list[str], list[str]]:
    """Move your branches forward to the agent's commits. `base`: your
    branches when the box last took them in. Returns (moved, waiting), each
    as text to show. `record` gets what undo_commits() needs. `have`: is
    this commit in your repository at that path (a submodule)? `note`: why
    a commit waits that changes this memory page (and deletes or empties
    it: True), or None. `protected`: the protected branch this name is, or
    None (protected.Protected.holds). Such a branch is never moved or made,
    and your checkout never follows the agent to it."""
    record = {} if record is None else record
    moved: list[str] = []
    waiting: list[str] = []
    root = repo.root
    if not box_git.is_dir():
        return moved, waiting
    objects = box_git / "objects"
    if objects.is_symlink() or any(os.path.lexists(objects / "info" / n) for n in ("alternates", "http-alternates")):
        return moved, ["its commits point to objects outside the box"]
    theirs, ours = branches(box_git), branches(repo.common)
    now, wanted = head(repo.own), head(box_git)
    busy = in_use(repo)
    for name, new in sorted(theirs.items()):
        old = base.get(name)
        short = name.removeprefix("refs/heads/")
        if new == old or new == ours.get(name):
            continue
        if kept := protected(name):
            waiting.append(f"{short}: {_why_protected(short, kept, ours.get(name))}")
            continue
        try:
            if ours.get(name) != old:
                waiting.append(f"{short}: you changed this branch too")
                continue
            if name in busy:
                waiting.append(f"{short}: in use in another worktree or a rebase")
                continue
            on_it = name == now
            if on_it and old and git(root, "diff-index", "--cached", "--name-only", "HEAD", "--"):
                waiting.append(f"{short}: you have staged changes")
                continue
            if git(root, "cat-file", "-t", new, objects=objects).strip() != b"commit":
                waiting.append(f"{short}: not a commit")
                continue
            if old and git(root, "merge-base", old, new, objects=objects, ok=(0, 1)).decode().strip() != old:
                waiting.append(f"{short}: it rewrites commits you already have")
                continue
            if (leads := _leads_to(root, name)) and (kept := protected(leads)):  # yours is only a name for another branch
                waiting.append(f"{short}: in your repository it is another name for {kept}, which is protected ([git] protected in the settings)")
                continue
            if why := _waiting_file(root, new, objects, why_held, have, note):
                waiting.append(f"{short}: {why}")
                continue
            known = git(root, "for-each-ref", "--format=^%(objectname)")
            pack = git(root, "pack-objects", "--revs", "--stdout", "-q", data=f"{new}\n".encode() + known, objects=objects)
            if len(pack) > MAX_PACK:
                waiting.append(f"{short}: more than {MAX_PACK >> 30} GiB")
                continue
            git(root, "index-pack", "--stdin", "--strict", "--fix-thin", data=pack)
            git(root, "rev-list", "--objects", "--quiet", new, "--not", "--all")  # all there, without the box
            git(root, "update-ref", "-m", "twinloop: from the box", name, new, old or "0" * len(new))
            record.setdefault("moved", {})[name] = [old, new]
            if on_it:
                git(root, "read-tree", new)
            moved.append(short)
        except GitError as exc:
            waiting.append(f"{short}: {exc}")
    # The agent started a branch or changed to one: follow, if you didn't move.
    if wanted and wanted != now and not protected(wanted) and wanted not in busy and now == base_head and theirs.get(wanted) == branches(repo.common).get(wanted) is not None:
        try:
            if not git(root, "diff-index", "--cached", "--name-only", "HEAD", "--"):
                git(root, "symbolic-ref", "-m", "twinloop: from the box", "HEAD", wanted)
                record["head"] = [now, wanted]
                git(root, "read-tree", wanted)
                moved.append(f"now on {wanted.removeprefix('refs/heads/')}")
        except GitError as exc:
            waiting.append(str(exc))
    return moved, waiting


MOST_COMMITS = 1000


def came_out(repo: Repo, box_git: Path, before: dict[str, str], moved: dict[str, list], base: dict[str, str]) -> dict:
    """What bring_commits() just did, as facts for the list of goals:
    "moved": branch -> [where yours was (None: it was made), where it is now,
    the new commits from the oldest on], and "waits": branch -> the box's
    commit that didn't come out. Read from your repository, after the move.
    `base`: your branches when the box last took them in."""
    out: dict = {"moved": {}, "waits": {}}
    new_ones: dict[str, list[str]] = {}
    for name, (old, new) in moved.items():
        if not NAME.fullmatch(name) or not new:
            continue
        known = [s for n, s in before.items() if n != name] + ([old] if old else [])
        raw = git(repo.root, "rev-list", "--reverse", "--topo-order", f"--max-count={MOST_COMMITS + 1}", new, "--not", "--remotes",
                  *known, "--")
        new_ones[name] = [c for c in raw.decode().split() if SHA.fullmatch(c)]
    counted: set[str] = set()
    for name in sorted(new_ones, key=lambda n: (len(new_ones[n]), n)):  # a commit two branches got is the one's that has less: it is under the other
        commits = [c for c in new_ones[name] if c not in counted]
        counted |= set(commits)
        out["moved"][name] = [moved[name][0], moved[name][1], commits if len(new_ones[name]) <= MOST_COMMITS else []]
    yours = branches(repo.common)
    out["waits"] = {n: s for n, s in branches(box_git).items() if yours.get(n) != s and base.get(n) != s}
    return out


def _why_protected(short: str, kept: str, yours: str | None) -> str:
    other = "" if kept == short else f" (it is {kept} but for upper and lower case)"
    where = f". Yours is at {yours[:12]}" if yours else ". You have no such branch, and it isn't made"
    return PROTECTED + other + where


def _leads_to(root: Path, name: str) -> str | None:
    """The branch that this one of yours is only another name for (a symbolic ref), or None."""
    out = git(root, "symbolic-ref", "-q", name, ok=(0, 1, 128)).decode("utf-8", "replace").strip()
    return out if NAME.fullmatch(out) else None


def undo_commits(root: Path, record: dict) -> tuple[list[str], list[str]]:
    """Put your branches back where they were before bring_commits(). Files
    aren't touched. Returns (undone, not undone and why). The commits
    themselves stay in git's store for a while (`git reflog`)."""
    done: list[str] = []
    left: list[str] = []
    repo = find(root)
    if not isinstance(repo, Repo):
        return done, ["commits (the repository isn't there any more)"]
    moved = {n: v for n, v in record.get("moved", {}).items() if NAME.fullmatch(n)}
    ours, now, busy = branches(repo.common), head(repo.own), in_use(repo)
    before, after = record.get("head") or (None, None)
    back = now if now != after or not before else before  # the branch you'll be on
    if (now in moved or back != now) and ours.get(now) == moved.get(now, [None, ours.get(now)])[1]:
        target = moved.get(back, [ours.get(back)])[0]  # an index that is already there (a crash) loses nothing
        if all(git(root, "diff-index", "--cached", "--name-only", c, "--") for c in ("HEAD", target) if c):
            return [], ["commits (you have staged changes)"]
    for name, (old, new) in moved.items():
        if new is None and old and name not in ours:  # `:rewind` had removed this branch
            git(root, "update-ref", "-m", "twinloop: undo", name, old, "0" * len(old))
            ours[name] = old
            done.append(f"branch {name.removeprefix('refs/heads/')}")
    if back != now:
        if back in ours and back not in busy:
            git(root, "symbolic-ref", "-m", "twinloop: undo", "HEAD", back)
            done.append(f"on {back.removeprefix('refs/heads/')} again")
        else:
            left.append(f"the branch you were on ({back} is gone, or in use in another worktree)")
            back = now
    for name, (old, new) in moved.items():
        short = name.removeprefix("refs/heads/")
        if name not in ours:
            continue
        try:
            if ours[name] == old:
                continue  # already back
            if ours[name] != new:
                left.append(f"commits on {short} (it has newer ones)")
            elif name in busy:
                left.append(f"branch {short} (in use in another worktree or a rebase)")
            elif old and record.get("catch_up") and name == back:  # a rebuilt branch you are on: your files go back with it
                git(root, "reset", "--keep", "-q", old)
                done.append(f"branch {short} as it was before it was rebuilt")
            elif old:
                git(root, "update-ref", "-m", "twinloop: undo", name, old, new)
                done.append(f"commits on {short}" if not record.get("catch_up") else f"branch {short} as it was before it was rebuilt")
            elif name == back:
                left.append(f"branch {short} (you're on it)")
            else:
                git(root, "update-ref", "-d", name, new)
                done.append(f"branch {short}")
        except GitError as exc:  # the others can still go back
            left.append(f"branch {short} ({exc})")
    if done and back in branches(repo.common):
        git(root, "read-tree", "HEAD")
    return done, left


def plan_undo(root: Path, records: list[dict]) -> tuple[list[str], list[str]]:
    """What undo_commits() would do with these, one after the other, as text
    to show: (what goes back, what stays and why). Changes nothing."""
    repo = find(root)
    if not isinstance(repo, Repo):
        return [], ["commits (the repository isn't there any more)"]
    start, was_on, busy = branches(repo.common), head(repo.own), in_use(repo)
    ours, now = dict(start), was_on
    left: list[str] = []
    staged = None  # looked up once: what undo_commits() leaves behind has nothing staged
    for record in records:
        moved = {n: v for n, v in record.get("moved", {}).items() if NAME.fullmatch(n)}
        before, after = record.get("head") or (None, None)
        back = now if now != after or not before else before
        if staged is None and (now in moved or back != now) and ours.get(now) == moved.get(now, [None, ours.get(now)])[1]:
            target = moved.get(back, [ours.get(back)])[0]
            staged = all(git(root, "diff-index", "--cached", "--name-only", c, "--") for c in ("HEAD", target) if c)
            if staged:
                left.append("commits (you have staged changes)")
                break
        for name, (old, new) in moved.items():
            if new is None and old and name not in ours:
                ours[name] = old
        if back != now:
            if back in ours and back not in busy:
                now = back
            else:
                left.append(f"the branch you were on ({back} is gone, or in use in another worktree)")
        for name, (old, new) in moved.items():
            short = name.removeprefix("refs/heads/")
            if name not in ours or ours[name] == old:
                continue
            if ours[name] != new:
                left.append(f"commits on {short} (it has newer ones)")
            elif name in busy:
                left.append(f"branch {short} (in use in another worktree or a rebase)")
            elif old:
                ours[name] = old
            elif name == now:
                left.append(f"branch {short} (you're on it)")
            else:
                del ours[name]
    said = [f"on {now.removeprefix('refs/heads/')} again"] if now and now != was_on else []
    for name in sorted({*start, *ours}):
        short, old, new = name.removeprefix("refs/heads/"), start.get(name), ours.get(name)
        if old == new:
            continue
        if new is None:
            said.append(f"branch {short} goes away")
        elif old is None:
            said.append(f"branch {short} comes back")
        else:
            for how, span in (("without", f"{new}..{old}"), ("again with", f"{old}..{new}")):
                titles = git(root, "log", "--format=%s", "--max-count=1000", span, "--").decode("utf-8", "replace").splitlines()
                if titles:
                    more = f" (+{len(titles) - 3} more)" if len(titles) > 3 else ""
                    said.append(f"{short} {how} {len(titles)} commit{'s' * (len(titles) != 1)}: {' · '.join(t[:60] for t in titles[:3])}{more}")
    return said, list(dict.fromkeys(left))
