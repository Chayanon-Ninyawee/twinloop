"""`@` in the input box: the project's files and folders, to mention one.

Files makes the list with git, which knows .gitignore, in a thread of its own.
Secret files (secretfiles.py) are never in it. rank() orders it by what you
typed, and FileCompleter is what the box shows. A chosen file goes into your
message as its path and nothing more: nothing here reads a file, and the `@`
goes, because an engine could take `@path` as a request to attach the file.
"""

from __future__ import annotations

import asyncio
import heapq
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from pathlib import Path

from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.utils import get_cwidth

from twinloop import secretfiles
from twinloop.box import ENV_DIRS
from twinloop.githooks import SYSTEM_PATH
from twinloop.policy_paths import shown

LIST_SECONDS = 20    # for the whole list; it's made in the background
WAIT_FOR_NEW = 0.3   # then the previous list will do, until the new one is there
MOST = 50            # entries offered at once
NESTED = 3           # repositories in repositories
# What `@` may follow: not a letter, so not in me@example.com.
BEFORE = " \t\n([{<\"'`,"
TOKEN = r'@("[^"\n]*|[^\s"]*)'
_AT_CURSOR = re.compile(rf"(?:^|(?<=[{re.escape(BEFORE)}])){TOKEN}$")


class TooSlow(Exception):
    pass


def _git(folder: Path, until: float, *args: str, git_dir: str | None = None) -> list[str] | None:
    """Paths `git ls-files` prints, or None if it can't. It runs no program
    the project names, and fetches nothing."""
    git = shutil.which("git", path=SYSTEM_PATH)
    if git is None:
        return None
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env |= {"GIT_NO_LAZY_FETCH": "1", "GIT_OPTIONAL_LOCKS": "0"}
    where = [f"--git-dir={git_dir}", f"--work-tree={folder}"] if git_dir else []
    try:
        r = subprocess.run([git, "-c", "core.fsmonitor=false", *where, "ls-files", "-z", *args], cwd=folder, env=env,
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           timeout=max(0.1, until - time.monotonic()))
    except subprocess.TimeoutExpired:
        raise TooSlow from None
    except (OSError, ValueError):
        return None
    return [os.fsdecode(p) for p in r.stdout.split(b"\0") if p] if r.returncode == 0 else None


def _names(folder: Path, until: float, depth: int = 0) -> tuple[set[str], set[str]]:
    """(tracked, other) names below folder that git doesn't ignore."""
    others = ["--others", "--exclude-standard", *(f"--exclude={d}/" for d in ENV_DIRS)]
    tracked, new = _git(folder, until, "--cached"), None
    if tracked is not None:
        new = _git(folder, until, *others)
    if new is None:  # no repository, or a broken one: git still knows .gitignore
        tracked = []
        with tempfile.TemporaryDirectory(prefix="twinloop-") as empty:
            for d in ("objects", "refs"):
                os.mkdir(os.path.join(empty, d))
            Path(empty, "HEAD").write_text("ref: refs/heads/none\n")
            new = _git(folder, until, *others, git_dir=empty) or []
    mine, other = set(tracked or ()), set(new)
    if depth < NESTED:
        for name in [*mine, *other]:  # git names a repository in this one, but not what's in it
            inner = folder / name
            if os.path.lexists(inner / ".git") and not os.path.islink(str(inner).rstrip("/")):
                for names in _names(inner, until, depth + 1):
                    other |= {f"{name.rstrip('/')}/{n}" for n in names}
    return mine, other


def list_project(root: Path, show_secrets: bool = False) -> list[str]:
    """Files, and folders with a / at the end, as they are shown. Raises
    TooSlow for a project that is too big."""
    root = root.resolve()
    until = time.monotonic() + LIST_SECONDS
    tracked, other = _names(root, until)
    hidden: set[str] = set()
    if not show_secrets:
        try:
            hidden = set(secretfiles.hidden_files(root))
        except ValueError:  # too many: their names still tell
            pass
    has_home = Path.home().resolve().is_relative_to(root)

    def secret(rel: str) -> bool:
        return rel in hidden or (secretfiles.is_secret_name(os.path.basename(rel)) and rel not in tracked)

    files, folders = set(), set()
    for name in tracked | other:
        rel = name.rstrip("/")
        parts = rel.split("/")
        if not rel or rel.startswith("/") or ".." in parts:
            continue
        path = os.path.join(root, rel)
        try:
            mode = os.lstat(path).st_mode
        except (OSError, ValueError):  # tracked, but deleted
            continue
        folder = stat.S_ISDIR(mode) or stat.S_ISLNK(mode) and os.path.isdir(path)
        if not show_secrets:
            if not folder and secret(rel) or has_home and secretfiles.in_private_place(Path(path).resolve(), root):
                continue
            if stat.S_ISLNK(mode):  # a harmless name can lead to a secret file
                real = os.path.realpath(path)
                if secret(os.path.relpath(real, root)):
                    continue
        (folders if folder else files).add(rel)
        for i in range(len(parts) - 1, 0, -1):
            up = "/".join(parts[:i])
            if up in folders:
                break
            folders.add(up)
    return sorted([shown(f) for f in files] + [shown(f) + "/" for f in folders])


class Files:
    """The latest list. refresh() makes a new one without holding up the box."""

    def __init__(self, root: Path, show_secrets: Callable[[], bool] = lambda: False):
        self.root, self.show_secrets = root, show_secrets
        self.problem = ""
        self._list: list[str] | None = None
        self._making: Future[None] | None = None

    def refresh(self) -> None:
        if self._making is not None and not self._making.done():
            return
        self._making = made = Future()

        def make() -> None:
            try:
                self._list, self.problem = list_project(self.root, self.show_secrets()), ""
            except TooSlow:
                self.problem = "too many files here to list them for @"
            except Exception as exc:  # the box works without a list
                self.problem = f"no files for @: {type(exc).__name__}"
            finally:
                made.set_result(None)

        # A daemon: quitting doesn't wait for it.
        threading.Thread(target=make, name="twinloop-files", daemon=True).start()

    async def get(self) -> list[str]:
        if self._making is None:
            self.refresh()
        assert self._making is not None
        await asyncio.wait([asyncio.wrap_future(self._making)], timeout=None if self._list is None else WAIT_FOR_NEW)
        return self._list or []


def _span(query: str, text: str) -> int | None:
    """How far apart the letters of query are in text, in this order. None: not all there."""
    first = at = text.find(query[0])
    for c in query[1:]:
        if at < 0:
            return None
        at = text.find(c, at + 1)
    return None if at < 0 else at - first


def _score(query: str, path: str) -> tuple[int, int] | None:
    """Smaller is better, None is no match. The name counts before the folders."""
    low = path.casefold()
    if query not in low:
        name = low[low.rfind("/", 0, -1) + 1:]
        if (span := _span(query, name)) is not None:
            return 6, span
        return None if (span := _span(query, low)) is None else (7, span)
    if low == query and query.endswith("/"):
        return None  # you're in that folder already
    name = low[low.rfind("/", 0, -1) + 1:]
    if query in (low, name, name.rstrip("/")):
        return 0, 0
    if name.startswith(query):
        return 1, 0
    if low.startswith(query):
        return 2, 0
    at = name.find(query)
    if at >= 0:
        return (4 if name[at - 1].isalnum() else 3), 0
    return 5, 0


def rank(paths: list[str], query: str, most: int = MOST) -> list[str]:
    """The best matches first. Without a query: what's at the top of the project."""
    query = query.casefold()
    found = []
    for path in paths:
        score = _score(query, path) if query else (0, 0)
        if score is not None:
            found.append((score, path.count("/", 0, -1), len(path) if query else 0, path))
    return [f[-1] for f in heapq.nsmallest(most, found)]


def as_written(path: str) -> str:
    """The path as it goes into the message: in quotes if it could be read as more than one word."""
    if not re.search(r"[\s\"'`]", path):
        return path
    if '"' not in path:
        return f'"{path}"'
    return f"'{path}'" if "'" not in path else '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'


def fit(path: str, width: int) -> str:
    """The end of a long path says more than its start."""
    if get_cwidth(path) <= width:
        return path
    while path and get_cwidth(path) >= width:
        path = path[1:]
    return "…" + path


class FileCompleter(Completer):
    """Opens by itself only for an `@` you typed as the start of a word, so
    pasted code and addresses don't open it. Tab opens it for any."""

    def __init__(self, width: Callable[[], int]):
        self.files: Files | None = None  # None: there is no project to list
        self.width = width
        self._at: int | None = None      # where that `@` is
        self._folders: set[str] = set()  # offered since then: type on after choosing one

    def typed_at(self, text_before: str) -> None:
        """You're typing an `@` after this text."""
        self._at, self._folders = None, set()
        if self.files is not None and (not text_before or text_before[-1] in BEFORE):
            self._at = len(text_before)
            self.files.refresh()

    def done(self) -> None:
        """What comes next isn't part of a mention: you pasted, or sent the message."""
        self._at = None

    def mention(self, text: str, asked: bool = False) -> tuple[int, str] | None:
        """(where it starts, what to look for) if text ends in a mention."""
        if self._at is not None:
            word = text[self._at:]
            if m := re.fullmatch(TOKEN, word):
                return self._at, m[1].lstrip('"')
            if not re.search(r"\s", word) and word[:word.rfind("/") + 1] and any(word.startswith(f) for f in self._folders):
                return self._at, word
        if asked and (m := _AT_CURSOR.search(text, text.rfind("\n") + 1)):
            return m.start(), m[1].lstrip('"')
        return None

    def get_completions(self, document, complete_event):
        return iter(())  # the box asks get_completions_async()

    async def get_completions_async(self, document, complete_event):
        asked = complete_event.completion_requested
        found = self.mention(document.text_before_cursor, asked) if self.files is not None else None
        if found is None:
            return
        start, query = found
        if start != self._at:
            self._at, self._folders = start, set()
            self.files.refresh()
        # In a thread: typing goes on meanwhile.
        for path in await asyncio.to_thread(rank, await self.files.get(), query):
            text = as_written(path)
            if text.endswith("/"):
                self._folders.add(text)
            yield Completion(text, start_position=start - document.cursor_position, display=fit(path, self.width()))
