"""`.twinloop.local.toml`: like `.twinloop.toml` (projectfile.py), but yours
alone. It lies in the project and stays out of git.

It is no safer to believe than the shared file: a zip, a script or a forced
`git add` can bring one. So it only asks, too. What is special is here:
- one that git tracks came from (or goes to) others, and is ignored;
- git is told to leave it alone, in its private list and not in the shared
  .gitignore. Nothing is written through a link;
- it never goes into the box (secretfiles.py): it names folders of yours.

This module never prints.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

from twinloop import box_git
from twinloop.githooks import _git
from twinloop.rules import LOCAL_FILE

LINE = f"/{LOCAL_FILE}"


def why_not(project: Path) -> str | None:
    """Why the file that is there isn't used, or None."""
    try:
        if not stat.S_ISREG(os.lstat(project / LOCAL_FILE).st_mode):
            return "it's a link or not an ordinary file"
    except OSError as exc:
        return str(exc)
    try:
        code, _ = _git(project, "-c", "core.fsmonitor=false", "--literal-pathspecs", "ls-files", "--error-unmatch", "--", LOCAL_FILE)
    except (OSError, ValueError, subprocess.SubprocessError):
        code = -1
    if code == 0:
        return f"it's in git, so it isn't yours alone. Take it out with: git rm --cached {LOCAL_FILE}"
    if code != 1 and os.path.lexists(project / ".git"):
        return "git couldn't tell whether it's shared"
    return None


def _ignored(project: Path) -> bool | None:
    """None: not in a repository."""
    try:
        code, _ = _git(project, "-c", "core.fsmonitor=false", "check-ignore", "-q", "--", LOCAL_FILE)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False if os.path.lexists(project / ".git") else None
    return {0: True, 1: False}.get(code)


def _exclude(project: Path) -> bool:
    """Add it to the list git keeps for this clone only (.git/info/exclude)."""
    repo = box_git.find(project)  # follows a .git file only if the other side points back
    if not isinstance(repo, box_git.Repo):
        return False
    folder = repo.common / "info"
    if folder.is_symlink():
        return False
    try:
        folder.mkdir(exist_ok=True)
        # A repository you downloaded can have a link here, to any file of yours.
        fd = os.open(folder / "exclude", os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o644)
        with open(fd, "r+b", buffering=0) as f:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > 1 << 20:
                return False
            have = f.read() or b""
            if LINE.encode() in have.splitlines():
                return False  # there already, and another rule brings the file back
            f.write((b"" if not have or have.endswith(b"\n") else b"\n") + LINE.encode() + b"\n")
    except OSError:
        return False
    return True


def keep_out_of_git(project: Path) -> str | None:
    """Make git ignore the file. What to tell you, or None: nothing to do."""
    if _ignored(project) is not False:
        return None
    if _exclude(project) and _ignored(project):
        return f"git ignores {LOCAL_FILE} now (.git/info/exclude, only on this computer)"
    return f"git doesn't ignore {LOCAL_FILE}, and twinloop couldn't change that: add it to your .gitignore, so it isn't shared by mistake"
