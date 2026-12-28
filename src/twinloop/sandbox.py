"""What the box stands on: bubblewrap, twinloop's private folder for it, and
the projects it can't be used for. workshop.py and wall.py build the box.
"""

from __future__ import annotations

import contextlib
import functools
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from twinloop.homelinks import whole_project

# Never changed in your project without your yes, at any depth. Code that
# runs by itself (git hooks/config, direnv, Claude/IDE settings) lives here.
PROTECTED = (".git", ".claude", ".twinloop.toml", ".twinloop.local.toml", ".twinloop", ".envrc", ".vscode", ".idea", ".mcp.json",
             ".cursor", ".zed", ".devcontainer", ".codex", ".gemini", ".mise.toml", "mise.toml", ".mise",
             "mise.local.toml", ".mise.local.toml", ".windsurf", ".continue", ".kiro", ".roo", ".opencode",
             "opencode.json", "opencode.jsonc", ".exrc", ".nvimrc", ".nvim.lua")
# Package managers get private, throwaway caches and stay offline.
TOOL_ENV = {
    "UV_CACHE_DIR": "/tmp/.cache/uv", "UV_OFFLINE": "1", "PIP_CACHE_DIR": "/tmp/.cache/pip",
    "PIP_NO_INDEX": "1", "npm_config_cache": "/tmp/.cache/npm", "npm_config_offline": "true",
    "XDG_CACHE_HOME": "/tmp/.cache",
}
KEEP_ENV = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "USER", "LOGNAME", "TZ")
# Home folders a project must never be (or sit inside): the box would show
# them to the agent, or what comes out could change them.
SENSITIVE_HOME = (".ssh", ".gnupg", ".config", ".local", ".cache", ".claude", ".mozilla", ".pki", ".aws")

# Your own PATH, for commands in the box (set by cli.py).
SANDBOX_PATH: str | None = None


def path_outside(project: Path) -> str:
    """PATH without the project's folders. twinloop, the engine and whatever
    they start (claude, bwrap, git, notify-send) run outside the box, and the
    agent could put a program with such a name in ./bin. Tool folders like
    .venv/bin stay: those can't be changed without asking. With your home
    folder as the project (--no-box) your own ~/bin stays too."""
    from twinloop.copyback import CopyBack

    root = project.resolve()
    holds_home = Path.home().resolve().is_relative_to(root)

    def ours(entry: str) -> bool:
        for p in (Path(os.path.normpath(entry)), Path(os.path.realpath(entry))):
            if p.is_relative_to(root) and not CopyBack.tool_dir(str(p.relative_to(root))):
                return True
        return False

    return os.pathsep.join(e for e in os.environ.get("PATH", "").split(os.pathsep)
                           if os.path.isabs(e) and (holds_home or not ours(e)))


@functools.cache
def bwrap_path() -> str | None:
    return shutil.which("bwrap")


@functools.cache
def available() -> bool:
    """bwrap exists and can create the namespaces and the overlay we need
    (it can't inside some containers or on old kernels)."""
    exe = bwrap_path()
    if not exe:
        return False
    import tempfile

    try:
        t = Path(tempfile.mkdtemp(dir=state_dir(create=True), prefix="probe-"))
        try:
            low, up, work = (t / n for n in ("low", "up", "work"))
            for d in (low, up, work):
                d.mkdir()
            r = subprocess.run([exe, "--ro-bind", "/", "/", "--overlay-src", str(low),
                                "--overlay", str(up), str(work), str(low),
                                "--unshare-all", "--die-with-parent", "true"],
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
            return r.returncode == 0
        finally:
            remove_tree(t)
    except (OSError, subprocess.SubprocessError):
        return False


def unusable_reason(project: Path, home: Path | None = None, state: Path | None = None) -> str | None:
    """Why this project can't have a box, or None."""
    home = (home or Path.home()).resolve()
    p = project.resolve()
    if p == Path("/") or p == home or p in home.parents:
        return f"the project ({p}) is / or contains your home folder, which the box is there to protect"
    # twinloop runs OUTSIDE the box. If its own code, its Python or its
    # packages are inside the project, the agent's changes to them (or a
    # planted .pth file) would run there next time.
    for own in runner_paths():
        if own == p or p in own.parents:
            return f"the project contains twinloop's own Python or code ({own}), which runs outside the box"
    state = (state or state_dir()).resolve()
    if state == p or p in state.parents or state in p.parents:
        return "twinloop's own folder for the box and the project overlap"
    if link := whole_project(p, home):
        return f"your home folder uses this whole project through the link {link}"
    try:
        rel = p.relative_to(home)
    except ValueError:
        return None
    if rel.parts and rel.parts[0] in SENSITIVE_HOME:
        return f"the project is inside ~/{rel.parts[0]}"
    return None


def runner_paths() -> list[Path]:
    """Everything twinloop loads code from."""
    import twinloop

    paths = {Path(sys.prefix), Path(sys.base_prefix), Path(sys.executable).parent,
             Path(twinloop.__file__).parent}
    paths |= {Path(x) for x in sys.path if x}
    out = []
    for x in paths:
        try:
            out.append(x.resolve())
        except OSError:
            continue
    return out


def state_dir(create: bool = False) -> Path:
    state = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    d = Path(state) / "twinloop" / "sandbox"
    if create:
        d.mkdir(parents=True, exist_ok=True)
        d.chmod(0o700)
    return d


TMP_KEPT_SECONDS = 2 * 24 * 3600
TMP_MANY = 10_000  # files: from here on the cleanup says what it deleted
USED = ".used"  # tmp-<session>.used, next to the folder: when twinloop last used it. Commands in the box can't reach it.
GONE = "gone-"  # a folder that is being deleted: never used again, whatever its age


def session_tmp(state: Path, session: int | None) -> Path | None:
    """The box's /tmp for this twinloop session. Only commands in the box
    ever read it. It deletes nothing: clean_tmp() does, off the start path."""
    if session is None:
        return None
    mine = state / f"tmp-{int(session)}"
    used_tmp(state, session)  # first: a folder with a fresh mark is never cleaned up
    mine.mkdir(mode=0o700, exist_ok=True)
    mine.chmod(0o700)  # a command may have changed it
    return mine


def used_tmp(state: Path, session: int | None) -> None:
    """Now: when a session uses its /tmp, and when it ends."""
    if session is None:
        return
    mark = state / f"tmp-{int(session)}{USED}"
    try:
        fd = os.open(mark, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError:
        return
    try:
        os.utime(fd)
    finally:
        os.close(fd)


def clean_tmp(state: Path, session: int | None, now: float | None = None) -> tuple[int, int]:
    """Delete the /tmp of sessions unused for two days: (folders, files in
    them). Slow with many files, so never on the way to the prompt. The age
    is that of the mark twinloop wrote, not of the folder: deleting changes
    the folder's own. Never this session's."""
    now = time.time() if now is None else now
    mine = f"tmp-{int(session)}" if session is not None else ""
    folders = files = 0
    try:
        names = sorted(os.listdir(state))
    except OSError:
        return 0, 0
    for name in names:
        path = state / name
        try:
            if name.startswith(GONE + "tmp-"):  # an earlier cleanup was cut off
                pass
            elif name.startswith("tmp-") and name.endswith(USED):
                if name != mine + USED and not os.path.lexists(state / name[:-len(USED)]) and now - path.lstat().st_mtime > TMP_KEPT_SECONDS:
                    path.unlink()
                continue
            elif name.startswith("tmp-") and name != mine and not path.is_symlink() and path.is_dir():
                mark = state / (name + USED)
                # No mark: from a twinloop before there were marks, which may still run.
                at = (mark if os.path.lexists(mark) else path).lstat().st_mtime
                if now - at <= TMP_KEPT_SECONDS:
                    continue
                gone = state / (GONE + name)
                if os.path.lexists(gone):
                    files += _remove_counting(gone)
                os.rename(path, gone)  # from here on it's deleted, also by a later start
                with contextlib.suppress(OSError):
                    mark.unlink()
                path = gone
            else:
                continue
            files += _remove_counting(path)
            folders += not os.path.lexists(path)
        except OSError:
            continue
    return folders, files


def _remove_counting(path: Path) -> int:
    if not path.is_symlink() and path.is_dir():
        return remove_tree(path)
    path.unlink()
    return 1


def cleaned_line(folders: int, files: int) -> str:
    """What the user reads after a big cleanup, or nothing."""
    if files < TMP_MANY:
        return ""
    return f"deleted the /tmp of {folders} earlier session{'s' * (folders != 1)} of the box, unused for two days: {files:,} files"


def remove_tree(path: Path) -> int:
    """Delete a tree even where the command (or overlayfs's work dir) left
    folders without permissions. Returns how many files it found there."""
    n = 0
    for root, dirs, files in os.walk(path, topdown=True):
        n += len(files)
        for d in dirs:
            p = os.path.join(root, d)
            if not os.path.islink(p):
                try:
                    os.chmod(p, 0o700)
                except OSError:
                    pass
    shutil.rmtree(path, ignore_errors=True)
    return n
