"""Would `git commit` in this project run code? Only with git hooks, or with
config that names a program. Asks git itself, so hooksPath, includes and
worktrees count. Any doubt means yes. Also decides which commits are plain
enough to run without asking (is_plain_commit + why_commit_asks)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from twinloop.policy_paths import is_inside

# Never looked up on your PATH: a project folder can be on it.
SYSTEM_PATH = "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"
# Config that makes a commit run a program (git-lfs's own filter is fine).
RUNS_A_PROGRAM = r"^(hook\..*|core\.fsmonitor|filter\..*\.(clean|process))$"


def _git(root: Path, *args: str) -> tuple[int, str]:
    git = shutil.which("git", path=SYSTEM_PATH)
    if git is None:
        raise OSError("git not found")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    r = subprocess.run([git, "-C", str(root), *args], capture_output=True, text=True, timeout=3, env=env,
                       stdin=subprocess.DEVNULL)
    return r.returncode, r.stdout


def hooks_folder(root: Path) -> str | None:
    """The folder git runs hooks from (core.hooksPath), relative to the
    project, when it's an ordinary folder in it. .git/hooks is protected anyway."""
    root = root.resolve()
    try:
        code, out = _git(root, "rev-parse", "--git-path", "hooks")
        folder = (root / out.rstrip("\n")).resolve()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return None
    if code != 0 or folder == root or not folder.is_relative_to(root) or ".git" in folder.relative_to(root).parts:
        return None
    return str(folder.relative_to(root))


def commit_runs_code(root: Path) -> bool:
    try:
        code, out = _git(root, "rev-parse", "--git-path", "hooks")
        if code != 0 or not out.strip():
            return True
        hooks = root / out.rstrip("\n")
        if hooks.is_dir():
            if any(not name.endswith(".sample") for name in os.listdir(hooks)):
                return True
        elif os.path.lexists(hooks):
            return True
        code, out = _git(root, "config", "--get-regexp", RUNS_A_PROGRAM)
        if code not in (0, 1):  # 1: nothing set
            return True
        for line in out.splitlines():
            key, _, value = line.partition(" ")
            if key.startswith("filter.") and value.startswith("git-lfs "):
                continue
            if key == "core.fsmonitor" and value.lower() in ("true", "false", ""):
                continue
            return True
        return False
    except (OSError, ValueError, subprocess.SubprocessError):
        return True


# -- commits that need no approval ---------------------------------------------

PREFIX = "TWINLOOP_OUTSIDE=1"  # keep equal to policy.OUTSIDE_PREFIX (importing it would be circular)
# Config that makes a commit use your signing key or the network.
ALSO_ASKS = r"^(commit\.gpgsign|extensions\.partialclone|remote\..*\.promisor)$"
# Environment that can't change which repository git uses or what it runs.
HARMLESS_ENV = re.compile(r"GIT_(AUTHOR|COMMITTER)_(NAME|EMAIL|DATE)|GIT_(PAGER|EDITOR|TERMINAL_PROMPT|ASKPASS)")
ADD_FLAGS = {"-A", "--all", "-u", "--update", "-v", "--verbose"}
COMMIT_FLAGS = {"-q", "--quiet", "-a", "--all", "-qa", "-aq"}
BRANCH_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*")


def is_plain_commit(command: str, root: Path) -> bool:
    """Only `git add <paths in the project>`, `git commit -m "..."` and a new
    branch (`git switch -c name`), alone or chained. Everything else (--amend, --no-verify, -F, -C, -c, paths
    outside, shell expansion ...) is not plain. Looks only at the text; see
    why_commit_asks() for the repository."""
    from twinloop.bashsafe import split_pieces, unquoted_expansions

    if not command.isprintable() or unquoted_expansions(command):
        return False
    pieces, why = split_pieces(command.strip())
    if why is not None:
        return False
    return bool(pieces) and all(_plain_piece(p, root) for p in pieces)


def _plain_piece(argv: list[str], root: Path) -> bool:
    if argv[0] == PREFIX:
        argv = argv[1:]
    if len(argv) < 3 or argv[0] != "git":
        return False
    if argv[1] == "add":
        return _plain_add(argv[2:], root)
    if argv[1:-1] in (["branch"], ["switch", "-c"], ["checkout", "-b"]):
        # A new branch from where you are: no file changes, and git refuses
        # if the name exists. No start point, or it would check out files.
        return BRANCH_NAME.fullmatch(argv[-1]) is not None and ".." not in argv[-1]
    return argv[1] == "commit" and _plain_message(argv[2:])


def _plain_add(args: list[str], root: Path) -> bool:
    only_paths = False
    for a in args:
        if not only_paths and a == "--":
            only_paths = True
        elif not only_paths and a.startswith("-"):
            if a not in ADD_FLAGS:
                return False
        elif not a or a.startswith(":") or not is_inside(a, root):  # ":" is git's own pattern syntax
            return False
    return True


def _plain_message(args: list[str]) -> bool:
    """Flags we know and at least one -m (without it git opens an editor)."""
    messages, rest = 0, list(args)
    while rest:
        a = rest.pop(0)
        if a in COMMIT_FLAGS:
            continue
        if a.startswith("--message="):
            messages += 1
        elif a == "--message" or re.fullmatch(r"-[qa]*m", a):
            if not rest:
                return False
            rest.pop(0)
            messages += 1
        else:
            return False
    return messages > 0


def _git_from_project(root: Path) -> bool:
    """Would the shell find a `git` inside the project first?"""
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        found = root / entry / "git"  # an absolute entry replaces root
        if os.path.lexists(found):
            return is_inside(str(found), root) or is_inside(os.path.abspath(found), root)
    return True  # no git at all: nothing we can vouch for


def why_commit_asks(root: Path) -> str | None:
    """None if `git add` and a plain `git commit` here only write this
    project's own .git folder and run nothing else. Otherwise, or in doubt,
    the reason to ask."""
    try:
        root = root.resolve()
        if any(k.startswith("GIT_") and not HARMLESS_ENV.fullmatch(k) for k in os.environ):
            return "GIT_* variables change how git works here"
        if _git_from_project(root):
            return "the git program would come from inside the project"
        dot_git = root / ".git"
        if dot_git.is_symlink() or not dot_git.is_dir():
            return "the project folder isn't a git repository of its own"
        code, out = _git(root, "rev-parse", "--show-toplevel", "--absolute-git-dir", "--git-common-dir")
        places = out.splitlines()
        if code != 0 or len(places) != 3 or [(root / p).resolve() for p in places] != [root, dot_git, dot_git]:
            return "its git data is outside the project"
        if commit_runs_code(root):
            return "it runs hooks or other programs"
        code, out = _git(root, "config", "--get-regexp", ALSO_ASKS)
        if code not in (0, 1) or any(line.partition(" ")[2].strip().lower() not in ("false", "no", "off", "0")
                                     for line in out.splitlines()):
            return "it signs commits or may use the network"
        # git looks into submodules, which have config of their own.
        code, out = _git(root, "ls-files", "--stage")
        if code != 0 or os.path.lexists(root / ".gitmodules") or any(
                line.startswith("160000 ") for line in out.splitlines()):
            return "the repository has submodules"
        return None
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return "twinloop couldn't check the repository"
