"""The push door: `git push` from the box, without giving a command your whole
computer.

twinloop works out what a plain push would send, shows you that, and after
your yes does exactly that push itself: the commit you saw, to the place you
saw. It asks every time, and no hook runs, because a pre-push hook may start
code the agent wrote.

Only the plain forms count (`git push`, `git push REMOTE`, `git push [-u]
REMOTE BRANCH`). For anything else, or settings that make a push do more,
plan() returns None, and the command asks like any other on your computer.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from twinloop.box_git import QUIET, SHA, GitError, Repo, branches, find, git, head
from twinloop.commanddoor import Ready, plain
from twinloop.githooks import SYSTEM_PATH, hooks_path
from twinloop.policy_paths import shown

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")
MAX_SHOWN = 10  # commits
MAX_COMMITS = 5000
MAX_DIFF = 2 << 20
# Settings that make a push send more, or start a program.
SENDS_MORE = r"^remote\..*\.(mirror|push|receivepack|vcs)$"
STARTS = r"^(core\.(sshcommand|gitproxy|askpass)|credential\..*|url\..*|remote\..*\.proxy|http\..*|ssh\..*|protocol\..*)$"
KEPT_ENV = ("GIT_SSH", "GIT_SSH_COMMAND", "GIT_SSH_VARIANT", "GIT_ASKPASS")  # how you log in


@dataclass(frozen=True)
class Push:
    root: Path
    remote: str
    branch: str
    sha: str
    upstream: bool  # -u
    url: str  # where git would send it
    about: list[str] = field(default_factory=list)  # for you, before the yes
    notes: list[tuple[str, str]] = field(default_factory=list)  # (risk level, note)
    changes: list[tuple[str, str]] = field(default_factory=list)
    diff: list[tuple[str, list[str]]] = field(default_factory=list)


class NothingToPush(Exception):
    """The reason, for the agent."""


def _words(command: str) -> tuple[str | None, str | None, bool] | None:
    """(remote, branch, -u) of a plain push, or None."""
    text = plain(command)
    if not re.fullmatch(r"git push(?: [A-Za-z0-9._/-]+)*", text):
        return None
    words = shlex.split(text)[2:]
    upstream = bool(words) and words[0] in ("-u", "--set-upstream")
    words = words[1:] if upstream else words
    if len(words) > 2 or any(not NAME.fullmatch(w) for w in words) or (upstream and len(words) != 2):
        return None
    return (words[0] if words else None), (words[1] if len(words) > 1 else None), upstream


def _get(root: Path, key: str) -> str | None:
    out = git(root, "config", "--get", key, ok=(0, 1)).decode("utf-8", "replace").rstrip("\n")
    return out or None


def _unusual(root: Path, folders: list[Path]) -> bool:
    """Settings that make this more than sending commits."""
    if git(root, "config", "--get-regexp", SENDS_MORE, ok=(0, 1)).strip():
        return True
    for line in git(root, "config", "--show-scope", "--get-regexp", STARTS, ok=(0, 1)).decode("utf-8", "replace").splitlines():
        # Your own settings are yours; the project's can name its files.
        if line.partition("\t")[0] not in ("system", "global") or any(str(f) in line for f in folders):
            return True
    return any(str(f) in os.environ.get(k, "") for k in KEPT_ENV for f in folders)


def _url(root: Path, remote: str, folders: list[Path]) -> str | None:
    urls = git(root, "remote", "get-url", "--push", "--all", remote).decode("utf-8", "replace").splitlines()
    if len(urls) != 1 or not urls[0].isprintable():
        return None
    url = urls[0]
    scheme = re.match(r"([A-Za-z][\w.+-]*)://", url)
    if scheme:
        kind = scheme.group(1).lower()
        if kind in ("http", "https", "ssh", "git"):
            return url
        if kind != "file":
            return None  # ext:: and other remote helpers run programs
        path = Path(url.removeprefix("file://"))  # a local repository: check where it points, below
    elif re.fullmatch(r"(?:[\w.-]+@)?[\w.-]+:(?!:)[^\\]*", url):
        return url  # scp-like host:path over ssh
    else:
        path = Path(url)  # a bare local path
    if path.is_absolute() and path.is_dir() and not any(Path(os.path.realpath(path)).is_relative_to(f) for f in folders):
        return url
    return None


def without_login(url: str) -> str:
    """A name or password in the address isn't shown (git@ is fine)."""
    return re.sub(r"//[^/]*@", lambda m: "//git@" if m.group() == "//git@" else "//", url)


def _hook(root: Path) -> str | None:
    hooks = hooks_path(root)
    try:
        return (hooks / "pre-push").read_text("utf-8", "replace") if hooks and os.path.lexists(hooks / "pre-push") else None
    except OSError:
        return "?"


def plan(command: str, project: Path, writable: Iterable[Path] = (),
         protected: Callable[[str], str | None] = lambda name: None) -> Push | None:
    """What this push would send. None: not a plain push. Raises
    NothingToPush, and GitError when git can't tell. `protected`: the
    protected branch a name is, or None (protected.Protected.holds)."""
    words = _words(command)
    repo = find(project)
    if words is None or not isinstance(repo, Repo):
        return None
    remote, branch, upstream = words
    folders = [project, *writable]
    ours = branches(repo.common)
    on = (head(repo.own) or "").removeprefix("refs/heads/")
    name = branch or on
    sha = ours.get(f"refs/heads/{name}")
    if not name or sha is None or not SHA.fullmatch(sha) or _unusual(project, folders):
        return None
    known = git(project, "remote").decode("utf-8", "replace").split("\n")[:-1]
    if remote is None:
        remote = _get(project, f"branch.{name}.pushRemote") or _get(project, "remote.pushDefault") or _get(project, f"branch.{name}.remote")
    if branch is None:
        # Only where git itself would send this branch to one of the same name.
        same = _get(project, f"branch.{name}.merge") == f"refs/heads/{name}"
        if _get(project, "push.default") not in (None, "simple", "current", "upstream") or not same:
            return None
    if remote not in known or not NAME.fullmatch(remote) or (url := _url(project, remote, folders)) is None:
        return None
    hook = _hook(project)
    if hook is not None and ("lfs" in hook or hook == "?"):
        return None  # git-lfs sends its files from there

    there = f"refs/remotes/{remote}/{name}"
    was = git(project, "rev-parse", "--verify", "--quiet", f"{there}^{{commit}}", ok=(0, 1)).decode().strip()
    new = [sha, "--not", f"--remotes={remote}"] if not was else [sha, f"^{was}"]
    count = int(git(project, "rev-list", "--count", *new))
    if was and not count:
        raise NothingToPush(f"{name} has no commits that {remote} doesn't have, as of the last fetch")
    if count > MAX_COMMITS:
        return None
    p = _describe(Push(project, remote, name, sha, upstream, url), was, new, count, hook is not None)
    if kept := protected(name):
        p.about.insert(1, f"{shown(kept)} is a branch you protect ([git] protected): this sends commits straight to it on {remote}")
        p.notes.insert(0, ("high", f"goes to the protected branch {shown(kept)}"))
    return p


def _describe(p: Push, was: str, new: list[str], count: int, hook: bool) -> Push:
    from twinloop.risk import CI_FILES
    from twinloop.secretfiles import is_secret_name

    root = p.root
    log = git(root, "log", f"-{MAX_SHOWN}", "--no-show-signature", "--format=%h %s", *new).decode("utf-8", "replace").splitlines()
    about = [f"twinloop itself pushes this, and nothing else runs: {count} commit{'s' * (count != 1)}, branch {p.branch}",
             f"to {p.remote}: {shown(without_login(p.url))}" + ("" if was else " (a new branch there)")]
    about += [f"  {shown(line)[:160]}" for line in log]
    if count > len(log):
        about.append(f"  … and {count - len(log)} older ones")

    # Every file of every commit: one that a later commit deleted goes along too.
    raw = git(root, "log", "--format=", "--name-only", "-z", "-m", "--no-renames", "--no-show-signature", *new)
    files = sorted({os.fsdecode(f) for f in raw.replace(b"\n", b"\0").split(b"\0") if f})
    notes = [("medium", "whoever can read that repository can read these commits, for good")]
    if secret := [f for f in files if is_secret_name(Path(f).name)]:
        notes.append(("high", f"sends files that may hold passwords or keys: {_some(secret)}"))
    if ci := [f for f in files if CI_FILES.search(f)]:
        notes.append(("high", f"sends CI files ({_some(ci)}): the git host runs them with your repository's secrets"))
    if was and git(root, "merge-base", p.sha, was, ok=(0, 1)).decode().strip() != was:
        notes.append(("medium", f"{p.remote} has commits you don't, so it will refuse this"))
    if hook:
        notes.append(("low", "your pre-push hook doesn't run: it could start code the agent wrote"))
    changes, diff = _changes(root, was, p.sha, new)
    return Push(root, p.remote, p.branch, p.sha, p.upstream, p.url, about, notes, changes, diff)


def _some(names: list[str]) -> str:
    return ", ".join(shown(n) for n in names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")


def _changes(root: Path, was: str, sha: str, new: list[str]) -> tuple[list[tuple[str, str]], list[tuple[str, list[str]]]]:
    """The files, and their diff from what is there already."""
    from twinloop.undo import summarize_diff

    start = was and git(root, "merge-base", was, sha, ok=(0, 1)).decode().split("\n")[0]
    if not start:
        edge = [x[1:] for x in git(root, "rev-list", "--boundary", *new).decode().split() if x.startswith("-")]
        # Nothing there yet: everything is new.
        start = edge[0] if edge else git(root, "hash-object", "-t", "tree", "--stdin").decode().strip()
    how = ("--no-ext-diff", "--no-textconv", "--no-renames", "--no-color", "--submodule=short", "--ignore-submodules=none")
    names = [os.fsdecode(n) for n in git(root, "diff", *how, "--name-only", "-z", start, sha).split(b"\0") if n]
    sizes = git(root, "diff", *how, "--shortstat", start, sha)
    if len(names) > 2000 or sum(int(n) for n in re.findall(rb"(\d+) (?:insertion|deletion)", sizes)) > 50_000:
        return [(n, "changed") for n in names], []
    patch = git(root, "diff", *how, "--src-prefix=a/", "--dst-prefix=b/", start, sha)
    if len(patch) > MAX_DIFF:
        return [(n, "changed") for n in names], []
    # Every line of a file's contents starts with a space, + or -, so this is never one.
    parts = re.split(r"(?m)^diff --git .*\n", patch.decode("utf-8", "replace"))[1:]
    if len(parts) != len(names):
        return [(n, "changed") for n in names], []
    diff = []
    for name, part in zip(names, parts, strict=True):
        lines = part.split("\n")[:-1]
        at = next((i for i, line in enumerate(lines) if line.startswith("--- ")), None)
        diff.append((name, lines[at:] if at is not None else ["(binary file, or only its mode or name changed)"]))
    return [(n, summarize_diff(lines)) for n, lines in diff], diff


def ready(p: Push) -> tuple[Ready, dict[str, str]]:
    """The push itself, and its environment."""
    exe = shutil.which("git", path=SYSTEM_PATH)
    if exe is None:
        raise GitError("git not found")
    # The commit, not the branch: it may have moved since you saw it. (still()
    # says if the address did.)
    argv = (exe, "-C", str(p.root), *QUIET, "-c", "protocol.ext.allow=never", "push", "--no-verify", "--no-follow-tags",
            "--recurse-submodules=no", "--porcelain", p.remote, f"{p.sha}:refs/heads/{p.branch}")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k in KEPT_ENV}
    env |= {"GIT_TERMINAL_PROMPT": "0", "GIT_CEILING_DIRECTORIES": str(p.root.parent), "GIT_NO_LAZY_FETCH": "1"}
    return Ready(argv, exe), env


def still(p: Push, writable: Iterable[Path] = ()) -> bool:
    """Is it still going where you saw it go?"""
    folders = [p.root, *writable]
    return not _unusual(p.root, folders) and _url(p.root, p.remote, folders) == p.url


def set_upstream(p: Push) -> None:
    git(p.root, "branch", f"--set-upstream-to={p.remote}/{p.branch}", p.branch)
