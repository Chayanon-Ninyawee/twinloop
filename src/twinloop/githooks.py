"""Would `git commit` in this project run code? Only with git hooks, or with
config that names a program. Asks git itself, so hooksPath, includes and
worktrees count. Any doubt means yes."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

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
