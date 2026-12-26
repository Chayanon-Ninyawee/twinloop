"""What changed in your project since a commit, for `:review`, read without
running anything the repository names.

    git: which files that commit had, and their contents ─┐
    twinloop: your files as they are now ─────────────────┴─> diffs -> parts

git itself compares nothing here: `git diff` and `git status` can start
filters, textconv, external diff programs and an fsmonitor. It only lists
names and prints stored objects, without hooks and without fetching what is
missing (a partial clone). Your files are read by twinloop, never through a
link. The price: a file that a filter changes on its way into git is compared
as it is on your disk.

Whatever can't be reviewed is named with the reason, never left out silently.
"""

from __future__ import annotations

import dataclasses
import difflib
import hashlib
import os
import re
import stat
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from twinloop import box_git
from twinloop.box_git import GitError
from twinloop.policy_paths import shown

MAX_FILE = 512 << 10   # bytes of one side of a diff
MAX_LINE = 2_000       # bytes of one line in a diff; the rest of a longer one is cut
AT_ONCE = 100          # files whose old contents are held in memory
LINK, SUBMODULE = "120000", "160000"
LFS = b"version https://git-lfs.github.com/spec/"
CUT = " [twinloop cut this line here]"
# Made by a tool from another file, long, and nothing a reader finds bugs in.
LOCK_FILES = {"uv.lock", "poetry.lock", "pdm.lock", "pipfile.lock", "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml",
              "bun.lock", "cargo.lock", "go.sum", "composer.lock", "gemfile.lock", "flake.lock"}
# Never a missing object from elsewhere: a remote can name any program. (An
# older git doesn't know GIT_NO_LAZY_FETCH, which box_git sets.)
SAFE = ("--no-replace-objects", "-c", "protocol.allow=never",
        *(x for p in ("ext", "file", "git", "ssh", "http", "https") for x in ("-c", f"protocol.{p}.allow=never")))


@dataclass
class Changes:
    since: str                  # for you: what they are compared with
    files: list[tuple[str, list[str]]] = field(default_factory=list)  # (name, its diff)
    left_out: dict[str, list[str]] = field(default_factory=dict)      # why -> names
    names: set[str] = field(default_factory=set)  # all files there are now

    def leave_out(self, why: str, name: str) -> None:
        them = self.left_out.setdefault(why, [])
        if name not in them:
            them.append(name)


@dataclass(frozen=True)
class Part:
    names: list[str]  # with "(piece 2 of 3)" if it's only a piece of that file
    text: str


def _git(root: Path, *args: str, data: bytes | None = None, ok: tuple[int, ...] = (0,)) -> bytes:
    return box_git.git(root, *SAFE, *args, data=data, ok=ok)


def _commit(root: Path, name: str) -> str | None:
    if not name or name.startswith("-") or not name.isprintable():
        return None
    out = _git(root, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{name}^{{commit}}", ok=(0, 1, 128)).decode("ascii", "replace").strip()
    return out if box_git.SHA.fullmatch(out) else None


def _start(root: Path, since: str) -> tuple[str | None, str]:
    """(the commit to compare with, how to call it). None: there is no commit yet."""
    head = _commit(root, "HEAD")
    if not since:
        return head, "uncommitted changes"
    there = _commit(root, since)
    if there is None:
        raise ValueError(f"there is no commit or branch {shown(since)}")
    if head is None:
        raise ValueError("this repository has no commit yet")
    # Of a branch that went on: only what is yours since you left it.
    base = _git(root, "merge-base", head, there, ok=(0, 1)).decode().split()
    if not base:
        raise ValueError(f"{shown(since)} has no commit in common with yours")
    return base[0], f"everything since {shown(since)} ({base[0][:10]})"


def _tree(root: Path, commit: str | None) -> dict[str, tuple[str, str]]:
    """name -> (mode, object) in that commit."""
    if commit is None:
        return {}
    out = {}
    for row in _git(root, "ls-tree", "-r", "-z", "--full-tree", commit).split(b"\0")[:-1]:
        about, _, name = row.partition(b"\t")
        mode, _, sha = about.decode().split()
        out[os.fsdecode(name)] = mode, sha
    return out


def _index(root: Path) -> dict[str, tuple[str, str, bool]]:
    """name -> (mode, object, left out of your files on purpose: a sparse checkout)."""
    out = {}
    for row in _git(root, "ls-files", "-z", "-t", "--stage").split(b"\0")[:-1]:
        about, _, name = row.partition(b"\t")
        tag, mode, sha, _ = about.decode().split()
        out[os.fsdecode(name)] = mode, sha, tag == "S"
    return out


def _blobs(root: Path, wanted: list[str]) -> dict[str, bytes | None]:
    """Contents of these objects. None: too big. Not in there: missing."""
    if not wanted:
        return {}
    ask = "".join(f"{sha}\n" for sha in dict.fromkeys(wanted)).encode()
    out: dict[str, bytes | None] = {}
    for row in _git(root, "cat-file", "--batch-check", data=ask).decode().splitlines():
        sha, kind, *size = row.split()
        if kind == "blob" and size:
            out[sha] = None if int(size[0]) > MAX_FILE else b""
    small = [sha for sha, data in out.items() if data is not None]
    raw, at = _git(root, "cat-file", "--batch", data="".join(f"{s}\n" for s in small).encode()) if small else b"", 0
    for sha in small:
        end = raw.index(b"\n", at)
        size = int(raw[at:end].split()[2])
        out[sha] = raw[end + 1:end + 1 + size]
        at = end + 2 + size
    return out


@dataclass(frozen=True)
class _Now:
    """A file as it is on your disk."""

    mode: str
    data: bytes | None  # None: too big
    sha: str            # the object git would make of it, without filters
    sha256: str


def _now(root: Path, name: str, sha_len: int, new: bool = False) -> _Now | None:
    """None: it isn't there. OSError: it can't be read, or is no file. new:
    git has no earlier version, so one that is too big isn't read at all."""
    from twinloop.undo import _real_dir_chain_ok

    path = root / name
    if not _real_dir_chain_ok(root, str(Path(name).parent)):
        return None  # a folder became a link: to git its files are gone
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    make = hashlib.sha1 if sha_len == 40 else hashlib.sha256
    if stat.S_ISLNK(st.st_mode):
        data = os.fsencode(os.readlink(path))
        return _Now(LINK, data, make(b"blob %d\0" % len(data) + data).hexdigest(), "")
    if stat.S_ISDIR(st.st_mode):
        return None
    if not stat.S_ISREG(st.st_mode):
        raise OSError("it isn't an ordinary file")
    mode = "100755" if st.st_mode & 0o100 else "100644"
    if new and st.st_size > MAX_FILE:
        return _Now(mode, None, "not read", "")  # nothing to compare its contents with
    with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        size = os.fstat(f.fileno()).st_size
        git_id, plain, kept = make(b"blob %d\0" % size), hashlib.sha256(), []
        while piece := f.read(1 << 20):
            git_id.update(piece)
            plain.update(piece)
            if size <= MAX_FILE:
                kept.append(piece)
    return _Now(mode, b"".join(kept) if size <= MAX_FILE else None, git_id.hexdigest(), plain.hexdigest())


def _lines(data: bytes) -> list[str]:
    # Bytes that aren't UTF-8 stay apart (\xe9, \xfc): as "?" a change of one into another would show as no change.
    rows = data.decode("utf-8", "backslashreplace").replace("\r\n", "\n").split("\n")
    return rows[:-1] if rows[-1] == "" else rows


def _same_text(before: bytes, after: bytes) -> str:
    """Why two different files have the same lines."""
    x, y = before.replace(b"\r\n", b"\n"), after.replace(b"\r\n", b"\n")
    if x == y:
        return "only its line endings changed"
    if x.removesuffix(b"\n") == y.removesuffix(b"\n"):
        return "only the newline at its end changed"
    return "it changed in a way that doesn't show as text"


def _not_ours(name: str, tracked: bool) -> tuple[str, str] | None:
    """(why, what to call it) for files that are nobody's code to review, or
    that no sub-agent may see."""
    from twinloop.box import ENV_DIRS, NEVER_IN_TREE
    from twinloop.undo import rebuildable

    parts = Path(name).parts
    for i, p in enumerate(parts[:-1]):
        if p.casefold() in NEVER_IN_TREE:
            return "twinloop's own notes, which sub-agents never see", "/".join(parts[:i + 2]) + "/" * (len(parts) > i + 2)
        if not tracked and (p in ENV_DIRS or p == "__pycache__" or i == 0 and rebuildable(p)):
            return "installed packages or build output, not in git", "/".join(parts[:i + 1]) + "/"
    if parts[-1].casefold() in LOCK_FILES:
        return "made by a tool", name
    return None


def read(root: Path, since: str, hidden: Callable[[list[str]], set[str]]) -> Changes:
    """since: a commit or branch, or "" for what isn't committed. hidden:
    which of these names a sub-agent may not see. ValueError and GitError say
    why it can't be done."""
    repo = box_git.find(root)
    if repo is None:
        raise ValueError("this folder isn't the top of a git repository")
    if isinstance(repo, str):
        raise ValueError(f"its git isn't read: {repo}")
    commit, what = _start(root, since)
    old, index = _tree(root, commit), _index(root)
    loose = [os.fsdecode(n) for n in _git(root, "ls-files", "-z", "--others", "--exclude-standard").split(b"\0")[:-1]]
    exec_counts = _git(root, "config", "--type=bool", "--get", "core.filemode", ok=(0, 1)).strip() != b"false"
    # Without links (core.symlinks=false: Windows, some filesystems) git writes one as a file that holds where it leads.
    links_are_files = _git(root, "config", "--type=bool", "--get", "core.symlinks", ok=(0, 1)).strip() == b"false"
    c = Changes(what, names={n for n in [*index, *loose] if not n.endswith("/")})

    todo: list[tuple[str, str, _Now | str | None, bool]] = []  # name, object before, now (a str: that object), was a link
    for name in sorted({*old, *index, *loose}):
        mode, sha = old.get(name, ("", ""))
        staged = index.get(name)
        if name.endswith("/"):
            c.leave_out("a git repository of its own", name)
            continue
        if SUBMODULE in (mode, staged[0] if staged else ""):
            c.leave_out("a submodule", name)
            continue
        now: _Now | str | None = None
        tracked = bool(sha or staged)
        if not tracked and (why := _not_ours(name, tracked=False)):
            c.leave_out(*why)  # before it's read: installed packages can be many and big
            continue
        if name in c.names:
            try:
                now = _now(root, name, len(sha or (staged[1] if staged else "")) or 40, new=not tracked)
            except OSError as exc:
                c.leave_out(f"it can't be read ({exc.strerror or exc})", name)
                continue
            if now is None and staged is not None and staged[2]:
                now = staged[1]
            if links_are_files and isinstance(now, _Now) and staged is not None and staged[0] == LINK and now.mode != LINK:
                now = dataclasses.replace(now, mode=LINK)  # to git it still is the link
        if now == sha or now is None and not sha:
            continue
        if isinstance(now, _Now) and now.sha == sha and (now.mode == LINK) == (mode == LINK):
            if now.mode != mode:
                if exec_counts:
                    c.leave_out("only its mode changed (whether it can be run as a program)", name)
            continue
        if why := _not_ours(name, tracked):
            c.leave_out(*why)
            continue
        todo.append((name, sha, now, mode == LINK))

    secret = hidden([name for name, *_ in todo])
    for name in sorted(secret):
        c.leave_out("it may hold passwords or keys, or your rules hide it", name)
    todo = [t for t in todo if t[0] not in secret]
    for i in range(0, len(todo), AT_ONCE):
        some = todo[i:i + AT_ONCE]
        blobs = _blobs(root, [s for _, sha, now, _ in some for s in (sha, now if isinstance(now, str) else "") if s])
        for name, sha, now, was_link in some:
            _compare(c, blobs, name, sha, now, was_link)
    c.files.sort()
    return c


def _compare(c: Changes, blobs: dict[str, bytes | None], name: str, sha: str, now: _Now | str | None, was_link: bool = False) -> None:
    if any(s and s not in blobs for s in (sha, now if isinstance(now, str) else "")):
        c.leave_out("its earlier version isn't in this repository", name)
        return
    before = blobs[sha] if sha else b""
    after = b"" if now is None else blobs[now] if isinstance(now, str) else now.data
    if before is not None and before.startswith(LFS):
        if isinstance(now, _Now) and f"oid sha256:{now.sha256}\n".encode() in before:
            return  # unchanged
        if after is None or not after.startswith(LFS):
            c.leave_out("git-lfs keeps its contents elsewhere", name)
            return
    if before is None or after is None:
        c.leave_out(f"bigger than {MAX_FILE >> 10} KB", name)
        return
    if b"\0" in before + after:
        c.leave_out("not text", name)
        return
    a, b = _lines(before), _lines(after)
    diff = list(difflib.unified_diff(a, b, f"a/{shown(name)}" if sha else "/dev/null", f"b/{shown(name)}" if now is not None else "/dev/null", lineterm=""))
    is_link = isinstance(now, _Now) and now.mode == LINK
    if not diff and isinstance(now, _Now) and is_link != was_link:  # the same text, as a file and as a link
        diff = [f"--- a/{shown(name)}", f"+++ b/{shown(name)}", f"@@ -1,{len(a)} +1,{len(b)} @@", *(f"-{row}" for row in a), *(f"+{row}" for row in b)]
    if not diff:
        if a or sha and now is not None:
            c.leave_out(_same_text(before, after), name)
            return
        diff = [f"--- {f'a/{shown(name)}' if sha else '/dev/null'}", f"+++ {f'b/{shown(name)}' if now is not None else '/dev/null'}", "@@ -0,0 +0,0 @@ (an empty file)"]
    if was_link and now is not None and not is_link:
        diff[0] += " (a link; its text is where it led)"
    if is_link:
        diff[1] += " (a link; its text is where it leads)"
    long = False
    for i, row in enumerate(diff[2:], 2):
        if len(raw := row.encode("utf-8", "replace")) > MAX_LINE:
            diff[i], long = raw[:MAX_LINE].decode("utf-8", "ignore") + CUT, True
    if long:
        c.leave_out(f"only the start of its very long lines (over {MAX_LINE:,} bytes) was looked at", name)
    c.files.append((name, diff))


# -- into parts ----------------------------------------------------------------------


def _size(text: str) -> int:
    return len(text.encode("utf-8", "replace"))


_HUNK = re.compile(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def _pieces(diff: list[str], room: int) -> list[str]:
    """One file's diff in texts of at most `room` bytes. A piece that starts in
    the middle of a hunk gets a header with the right line numbers."""
    head = diff[:2]
    top = sum(_size(row) + 1 for row in head)
    out: list[str] = []
    rows: list[str] = []
    used = top
    a = b = 0

    def close() -> None:
        nonlocal rows, used
        if rows:
            out.append("\n".join([*head, *rows]))
        rows, used = [], top

    for row in diff[2:]:
        size = _size(row) + 1
        if m := _HUNK.match(row):
            if used + size + MAX_LINE > room:
                close()
            a, b = int(m[1]), int(m[2])
        elif used + size > room and rows:
            close()
            rows.append(f"@@ -{a} +{b} @@ (goes on)")
            used += _size(rows[0]) + 1
        rows.append(row)
        used += size
        if not m:
            a += row[:1] in (" ", "-")
            b += row[:1] in (" ", "+")
    close()
    return out


def split(files: list[tuple[str, list[str]]], room: int) -> list[Part]:
    """Parts of at most `room` bytes, neighbours together."""
    parts: list[Part] = []
    names: list[str] = []
    texts: list[str] = []
    used = 0
    for name, diff in files:
        pieces = _pieces(diff, room)
        for i, text in enumerate(pieces, 1):
            size = _size(text) + 2
            if texts and used + size > room:
                parts.append(Part(names, "\n\n".join(texts)))
                names, texts, used = [], [], 0
            names.append(shown(name) + (f" (piece {i} of {len(pieces)})" if len(pieces) > 1 else ""))
            texts.append(text)
            used += size
    if texts:
        parts.append(Part(names, "\n\n".join(texts)))
    return parts


__all__ = ["Changes", "GitError", "Part", "read", "split"]
