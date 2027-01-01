"""Branches the agent's commits never reach.

    [git]
    protected = ["main"]

A branch belongs to one repository, so the line is a project's setting: it
stands in the project's `.twinloop.toml` or in your own `.twinloop.local.toml`,
and never in your user config (`not_for_all()`). The names of both count
together: a file can add names and never take one of the other away. So the
shared file counts at once, like every rule that only makes things stricter.

`protected = []` is a decision too: commits on the main branch are fine here.
It protects nothing, and only ends the reminder (`reminder()`).

`base = "upstream/main"` stands beside it, in the same two files: the branch
that counts as the project's main branch (mainline.py). It opens nothing
either, and there your own file wins: it only says what your agent's work is
measured against.

`catch_up = "always"` or `"needed"` stands there too, and your own file wins
again: whether the goals' branches are rebuilt as soon as that main branch
moved, or only once they no longer fit on it (catchup.py).

`together = false` stands there as well, and your own file wins: twinloop then
keeps no branch `twinloop/together` and does not test the unmerged goals' work
as a whole (together.py). Without the line it does.

The setting is read here, from your files outside the box, each time commits
come out (`Box.bring_commits`): never from the box's copy, and never from what
the agent says. `box_git.bring_commits` is what holds the commits back.

The reminder is words for the agent, found from files alone: no model, and no
program is started. Nothing decides by it.
"""

from __future__ import annotations

import os
import re
import stat
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from twinloop import box_git
from twinloop.policy_paths import shown
from twinloop.rules import LOCAL_FILE, PROJECT_FILE, RulesError

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")  # a branch, as box_git.NAME without refs/heads/
MAX_NAMES = 50
MAX_BYTES = 256 << 10
MAX_FILES = 50   # workflow files looked at
MAX_REFS = 2000  # branches of a remote looked at


KEYS = ("protected", "base", "catch_up", "together")
CATCH_UP = ("always", "needed")  # the first is what counts when no file says


def base_of(data: Any, source: str) -> str | None:
    """`base` under [git] of one file: a branch, with its remote before it if it is one of a remote. None: it doesn't say."""
    if not isinstance(data, dict) or "base" not in data:
        return None
    name = data["base"]
    if not isinstance(name, str) or not NAME.fullmatch(name) or name.startswith("refs/") or not _plain(name):
        raise RulesError(f'{source}: [git] base: {str(name)[:60]!r} isn\'t a branch, such as "upstream/main" or "main"')
    return name


def catch_up_of(data: Any, source: str) -> str | None:
    """`catch_up` under [git] of one file. None: it doesn't say."""
    if not isinstance(data, dict) or "catch_up" not in data:
        return None
    value = data["catch_up"]
    if not isinstance(value, str) or value not in CATCH_UP:
        raise RulesError(f'{source}: [git] catch_up: {str(value)[:60]!r} isn\'t "always" (a branch is rebuilt as soon as the main branch '
                         'moved) or "needed" (only when it no longer fits on it)')
    return value


def together_of(data: Any, source: str) -> bool | None:
    """`together` under [git] of one file. None: it doesn't say."""
    if not isinstance(data, dict) or "together" not in data:
        return None
    value = data["together"]
    if not isinstance(value, bool):
        raise RulesError(f"{source}: [git] together: {str(value)[:60]!r} isn't true (the unmerged goals' work is tested as a whole and kept "
                         "as the branch twinloop/together) or false (no such branch and no such test)")
    return value


def parse(data: Any, source: str) -> tuple[str, ...] | None:
    """The names under [git] of one file. None: it doesn't say."""
    if data is None:
        return None
    if not isinstance(data, dict):
        raise RulesError(f"{source}: [git] must be a table")
    if unknown := set(data) - set(KEYS):
        raise RulesError(f"{source}: unknown git setting(s): {', '.join(sorted(map(str, unknown)))} (there is: {', '.join(KEYS)})")
    base_of(data, source)  # a wrong base is a mistake in the file too
    catch_up_of(data, source)
    together_of(data, source)
    if "protected" not in data:
        return None
    names = data["protected"]
    if not isinstance(names, list) or len(names) > MAX_NAMES:
        raise RulesError(f'{source}: [git] protected must be a list of at most {MAX_NAMES} branch names, such as ["main"]')
    for n in names:
        if not isinstance(n, str) or not NAME.fullmatch(n) or n.startswith("refs/") or not _plain(n):
            raise RulesError(f"{source}: [git] protected: {str(n)[:60]!r} isn't the name of a branch, such as main")
    return tuple(dict.fromkeys(names))


def not_for_all(data: Any, source: str) -> None:
    """Your user config can't say it: its branches would count for every project, whatever they call theirs."""
    if data is not None:
        raise RulesError(f"{source}: [git] belongs to one project, not to all of them. Write it into {PROJECT_FILE} "
                         f"or {LOCAL_FILE} of the project (:config opens them) and take it out here")


def _plain(name: str) -> bool:
    return ".." not in name and "//" not in name and "/." not in name and not name.endswith((".lock", "/", "."))


@dataclass(frozen=True)
class Protected:
    """What your files say now."""

    names: tuple[str, ...] = ()
    decided: bool = False                         # the line stands in one of them, also as []
    where: tuple[tuple[str, str], ...] = ()       # (name, the file that gives it), to show
    errors: tuple[str, ...] = ()                  # files that couldn't be read, and why

    def holds(self, branch: str) -> str | None:
        """The protected name this branch is, or None. Upper and lower case
        count as the same: on many disks they are the same file."""
        short = branch.removeprefix("refs/heads/").casefold()
        return next((n for n in self.names if n.casefold() == short), None)

    def line(self) -> str:
        return ", ".join(shown(n) for n in self.names)


def named_in(command: str, state: Protected) -> str | None:
    """The protected branch a git command names, or None. A reading aid for the question about a command on your
    computer: it can miss one, and decides nothing."""
    words = [w for w in re.split(r"[\s:'\"=+;&|()^~]+", command) if w]
    if not state.names or not any(w == "git" or w.endswith("/git") for w in words):
        return None
    return next((kept for w in words for part in (w, w.rpartition("/")[2], w.removeprefix("refs/heads/")) if (kept := state.holds(part))), None)


class Reader:
    """Reads the two files of one project. A file that can't be read keeps
    what it last said here: a typing mistake never takes a name away."""

    def __init__(self, project: Path):
        self.project = project
        self._last: dict[str, tuple[str, ...] | None] = {}
        self._base: dict[str, str | None] = {}
        self._catch: dict[str, str | None] = {}
        self._together: dict[str, bool | None] = {}

    def elsewhere(self, folder: Path) -> Reader:
        """The same for a folder you opened to change: its own files."""
        return Reader(folder)

    def now(self) -> Protected:
        names: list[tuple[str, str]] = []
        decided, errors = False, []
        for label, path in ((PROJECT_FILE, self.project / PROJECT_FILE), (LOCAL_FILE, self.project / LOCAL_FILE)):
            try:
                table = _of(path, label, self.project)
                self._last[label], self._base[label] = parse(table, str(path)), base_of(table, str(path))
                self._catch[label] = catch_up_of(table, str(path))
                self._together[label] = together_of(table, str(path))
            except (OSError, ValueError, RecursionError) as exc:
                errors.append(f"{label}: {str(exc) or type(exc).__name__}")
            found = self._last.get(label)
            if found is not None:
                decided = True
                names += [(n, label) for n in found if n not in dict(names)]
        return Protected(tuple(n for n, _ in names), decided, tuple(names), tuple(errors))

    def base(self) -> tuple[str, str]:
        """(`base` under [git], the file that says it), or ("", ""): no file says. Your own file wins."""
        self.now()
        return next(((found, label) for label in (LOCAL_FILE, PROJECT_FILE) if (found := self._base.get(label))), ("", ""))


    def catch_up(self) -> tuple[str, str]:
        """(`catch_up` under [git], the file that says it). No file says: ("always", ""). Your own file wins."""
        self.now()
        return next(((found, label) for label in (LOCAL_FILE, PROJECT_FILE) if (found := self._catch.get(label))), (CATCH_UP[0], ""))

    def together(self) -> tuple[bool, str]:
        """(`together` under [git], the file that says it). No file says: (True, ""). Your own file wins."""
        self.now()
        return next(((found, label) for label in (LOCAL_FILE, PROJECT_FILE) if (found := self._together.get(label)) is not None), (True, ""))


def _of(path: Path, label: str, project: Path) -> Any:
    """The [git] table of one file. None: it isn't there, or has none."""
    if not os.path.lexists(path):
        return None
    if label == LOCAL_FILE:
        from twinloop import localfile

        if localfile.why_not(project):  # in git or a link: not yours alone, so it is the shared file's word at most
            return None
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with open(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("not an ordinary file")
        raw = f.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("it's too big")
    return tomllib.loads(raw.decode("utf-8")).get("git")


# -- for the agent ------------------------------------------------------------------

ABOUT = ("The user protects {these}. twinloop never moves or creates a protected branch in the user's repository, so a commit you "
         "make on one stays in the box. Work on a branch of your own. When the box is on a protected branch, make a new branch "
         "before your first commit, and never merge into a protected one.")
NONE_NOW = "No branch is protected any more, so commits on every branch can come out of the box again."
REMINDER = ("[twinloop: this project's settings don't say whether your commits belong on its main branch, {branch}. "
            "It looks like a project that works by pull requests. {signs} "
            "If you are about to commit on {branch} in this task, first tell the user so, once, and name that sign. "
            "Give them both settings to copy, each in a code block of its own, with the line `[git]` above it. "
            "`protected = [\"{branch}\"]` keeps your commits off {branch}, and `protected = []` says that commits on it are fine. "
            "The line goes into .twinloop.toml for everyone who works on the project, or into .twinloop.local.toml for the user alone, and :config opens both. "
            "Ask nothing, change no setting unless the user asks you to, and carry on with the task. "
            "This note comes with every task until one of the two lines is written.]")


def these(names: tuple[str, ...]) -> str:
    return ("the branch " if len(names) == 1 else "these branches: ") + ", ".join(shown(n) for n in names)


def prompt_section(state: Protected) -> str:
    """For the agent's prompt: which branches are protected when it starts."""
    return "# Protected branches\n" + ABOUT.format(these=these(state.names)) if state.names else ""


def news(state: Protected) -> str:
    """For the agent, when the list changed since it last heard."""
    return "[twinloop: the protected branches changed. " + (ABOUT.format(these=these(state.names)) if state.names else NONE_NOW) + "]"


def default_branch(project: Path) -> str | None:
    """The repository's main branch, read as text: what its remote calls
    HEAD, else main or master if you have one."""
    repo = box_git.find(project)
    if not isinstance(repo, box_git.Repo):
        return None
    remotes = repo.common / "refs" / "remotes"
    try:
        found = sorted(os.listdir(remotes), key=lambda r: (r != "origin", r))[:10] if not remotes.is_symlink() else []
    except OSError:
        found = []
    for remote in found:
        try:
            text = box_git._text(remotes / remote / "HEAD", 1000).strip()
        except OSError:
            continue
        name = text.removeprefix(f"ref: refs/remotes/{remote}/")
        if name != text and NAME.fullmatch(name) and _plain(name):
            return name
    have = box_git.branches(repo.common)
    return next((n for n in ("main", "master") if f"refs/heads/{n}" in have), None)


def _small(path: Path) -> str:
    """A small plain file of yours, never through a link. "": there is none."""
    try:
        return box_git._text(path, MAX_BYTES)
    except OSError:
        return ""


def _workflows(project: Path) -> Iterator[tuple[str, str]]:
    """(name in the project, text) of the files that say what the git host runs."""
    folder = project / ".github" / "workflows"
    try:
        names = sorted(os.listdir(folder))[:MAX_FILES] if not folder.is_symlink() and not (project / ".github").is_symlink() else []
    except OSError:
        names = []
    for n in names:
        if n.endswith((".yml", ".yaml")):
            yield f".github/workflows/{n}", _small(folder / n)
    yield ".gitlab-ci.yml", _small(project / ".gitlab-ci.yml")


def _remote_branches(project: Path, but: str) -> list[str]:
    """Branches a remote has besides `but`, as of your last fetch: remote/name."""
    repo = box_git.find(project)
    if not isinstance(repo, box_git.Repo):
        return []
    out: set[str] = set()
    for line in _small(repo.common / "packed-refs").splitlines():
        sha, _, name = line.partition(" ")
        if box_git.SHA.fullmatch(sha) and name.startswith("refs/remotes/"):
            out.add(name.removeprefix("refs/remotes/"))
    top = repo.common / "refs" / "remotes"
    if not (repo.common / "refs").is_symlink() and not top.is_symlink():
        for folder, _dirs, files in os.walk(top):
            out |= {str(Path(folder, f).relative_to(top)) for f in files}
            if len(out) > MAX_REFS:
                break
    return sorted(n for n in out if "/" in n and n.partition("/")[2] not in ("HEAD", but) and NAME.fullmatch(n) and _plain(n))


def signs(project: Path, branch: str) -> list[str]:
    """What in this project looks like work by pull requests, in words."""
    out: list[str] = []
    flows = list(_workflows(project))
    if on_pr := [n for n, text in flows if re.search(r"\b(pull_request|pull_request_target|merge_request\w*)\b", text)]:
        out.append(f"its tests run on pull requests ({shown(on_pr[0])})")
    rp = [n for n in ("release-please-config.json", ".release-please-manifest.json") if (project / n).is_file()]
    rp += [n for n, text in flows if "release-please" in text]
    if rp:
        out.append(f"release-please makes its releases from what is merged ({shown(rp[0])})")
    if others := _remote_branches(project, branch):
        more = f" and {len(others) - 1} more" if len(others) > 1 else ""
        out.append(f"its remote has other branches ({shown(others[0])}{more})")
    return out


def reminder(project: Path, state: Protected) -> str:
    """The note for the agent, or "": the line is written, you aren't on the
    main branch, or nothing here looks like pull requests."""
    if state.decided or state.errors:
        return ""
    try:
        branch = default_branch(project)
        repo = box_git.find(project)
        if branch is None or not isinstance(repo, box_git.Repo) or box_git.head(repo.own) != f"refs/heads/{branch}":
            return ""
        found = signs(project, branch)
    except (OSError, ValueError):
        return ""
    if not found:
        return ""
    return REMINDER.format(branch=shown(branch), signs=" ".join(f"{s[0].upper()}{s[1:]}." for s in found))
