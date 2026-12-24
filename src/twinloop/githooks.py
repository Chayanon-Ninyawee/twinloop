"""Would git run code in this project: when committing (hooks, or config that
names a program), or even when reading? Asks git itself, so hooksPath,
includes and worktrees count. Any doubt means yes."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from twinloop.policy_paths import route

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


def hooks_path(root: Path) -> Path | None:
    """Where git looks for this repository's hooks (core.hooksPath)."""
    try:
        code, out = _git(root, "rev-parse", "--git-path", "hooks")
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return None
    return root / out.rstrip("\n") if code == 0 and out.strip() else None


def hooks_folder(root: Path) -> list[str]:
    """The folder git runs hooks from, relative to the project, when it's an
    ordinary folder in it, with any links that lead there. .git/hooks is
    protected anyway."""
    root = root.resolve()
    path = hooks_path(root)
    try:
        found = route(path, root) if path else []
    except (OSError, ValueError, RuntimeError):
        return []
    return [rel for rel in found if ".git" not in Path(rel).parts]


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
            if key.startswith("filter.") and re.fullmatch(r"git-lfs [a-z][a-z -]*(%f)?", value):
                continue
            if key == "core.fsmonitor" and value.lower() in ("true", "false", ""):
                continue
            return True
        return False
    except (OSError, ValueError, subprocess.SubprocessError):
        return True


# Config of the project itself that makes `git status`, `diff` or `log` run a
# program. (Your own, outside the project, is yours.) A partial clone fetches
# what is missing, with whatever program its remote names.
READING_RUNS = (r"^(core\.fsmonitor|diff\.external|diff\..*\.(command|textconv)|filter\..*\.(clean|smudge|process)|gpg\..*|"
                r"hook\..*|extensions\.partialclone|remote\..*\.(promisor|partialclonefilter))$")


def reading_runs_code(root: Path) -> str | None:
    """Why reading with git isn't harmless in this project, or None. A
    downloaded folder can bring its own .git/config. Any doubt is a reason."""
    try:
        for scope in ("--local", "--worktree"):
            code, out = _git(root, "config", scope, "--includes", "--get-regexp", READING_RUNS)
            if code not in (0, 1):  # 1: nothing set
                return "it isn't a git repository twinloop can check"
            for line in out.splitlines():
                key, _, value = line.partition(" ")
                if key.startswith("filter.") and re.fullmatch(r"git-lfs [a-z][a-z -]*(%f)?", value):
                    continue
                if key == "core.fsmonitor" and value.lower() in ("true", "false", ""):
                    continue
                return f"its settings name one ({key})"
        # `git status` notes new file times in the index, and that runs a hook.
        code, out = _git(root, "rev-parse", "--git-path", "hooks/post-index-change")
        if code != 0 or os.path.lexists(root / out.rstrip("\n")):
            return "it has a post-index-change hook"
        code, out = _git(root, "ls-files", "--stage", ":/")
        if code != 0:
            return "it isn't a git repository twinloop can check"
        if any(line.startswith("160000 ") for line in out.splitlines()):
            return "it has submodules, with settings of their own"
        return None
    except (OSError, ValueError, subprocess.SubprocessError):
        return "twinloop couldn't check the repository"
