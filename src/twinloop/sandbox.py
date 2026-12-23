"""Run shell commands in a bubblewrap sandbox. Shared by every engine: the
gate says *whether* a command must be sandboxed, the engine runs the string
returned by ``wrap()`` instead of the original command.

How it works
------------
``wrap()`` returns a command line that starts twinloop's own runner
(``sandbox_run.py``) by absolute path, with an empty environment and Python
in isolated mode, so nothing from the shell (PATH, aliases, the project's
.venv/bin) is used outside the sandbox. The runner:

1. starts bwrap with the project mounted as an *overlay*: the command sees
   the project and can change it, but every change lands in a private layer
   under ~/.local/state/twinloop/sandbox/, never in the project itself;
2. after the command exits, copies the changes back into the project in
   Python, dropping anything under a protected name at ANY depth (.git,
   .claude, .envrc, .twinloop.toml, .vscode, .idea, .mcp.json, .cursor ...), and never
   following symlinks out of the project;
3. if the command is killed, times out or the runner dies, nothing is
   copied back: fail closed.

Inside the sandbox:
- the rest of the filesystem is read-only
- your home folder is replaced by an empty one; only toolchain folders
  (READ_DIRS) are visible, read-only
- /tmp, /var/tmp and /run are private: no D-Bus, no ssh-agent, no
  systemd --user, no Wayland/X11 sockets. /tmp is kept between the commands
  of one twinloop session (session_tmp), never shared with the real /tmp
- no network; new PID/IPC/UTS/user namespaces; environment cleared
- ``--new-session``, so the command can't type into your terminal (TIOCSTI)
"""

from __future__ import annotations

import base64
import functools
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from twinloop.homelinks import whole_project

# Never copied back from the sandbox, at any depth. Code that runs later
# outside the sandbox (git hooks/config, direnv, Claude/IDE settings) lives here.
PROTECTED = (".git", ".claude", ".twinloop.toml", ".twinloop", ".envrc", ".vscode", ".idea", ".mcp.json",
             ".cursor", ".zed", ".devcontainer", ".codex", ".gemini", ".mise.toml", "mise.toml", ".mise",
             "mise.local.toml", ".mise.local.toml", ".windsurf", ".continue", ".kiro", ".roo", ".opencode",
             "opencode.json", "opencode.jsonc", ".exrc", ".nvimrc", ".nvim.lua")
# Visible (read-only) parts of $HOME: toolchains only, no folders that keep
# credentials (~/.cargo/credentials.toml, uv's credential store, ~/.npmrc ...).
READ_DIRS = (
    "~/.local/bin", "~/.local/lib", "~/.local/share/uv/python", "~/.local/share/uv/tools",
    "~/.cargo/bin", "~/.cargo/registry", "~/.rustup", "~/.nvm", "~/.pyenv", "~/go/bin", "~/go/pkg/mod",
)
# Hidden inside the sandbox (empty), then the project and READ_DIRS are
# put back. What stays visible: the OS (/usr, /etc, /opt, /sys) and the
# toolchains below.
HIDDEN_ROOTS = ("/home", "/root", "/mnt", "/media", "/srv", "/var")
SYSTEM_READ = ("/home/linuxbrew", "/var/lib/alternatives")  # shared toolchains, no user data
SYSTEM_TOPS = {"/usr", "/etc", "/opt", "/bin", "/sbin", "/lib", "/lib64", "/boot", "/sys", "/proc", "/dev"}
# Top-level folders that stay visible or that the sandbox replaces itself.
# Any other one (/data, /nas, a second disk) is yours, and hidden.
KNOWN_TOPS = SYSTEM_TOPS | {"/tmp", "/run", "/nix", "/gnu", "/lib32", "/libx32", "/snap", "/lost+found"}


def _tops() -> list[str]:
    with os.scandir("/") as it:
        return sorted(e.path for e in it if e.is_dir(follow_symlinks=False))


def hidden_roots() -> list[str]:
    return [*HIDDEN_ROOTS, *(d for d in _tops() if d not in KNOWN_TOPS and d not in HIDDEN_ROOTS)]


# Package managers get private, throwaway caches and stay offline.
TOOL_ENV = {
    "UV_CACHE_DIR": "/tmp/.cache/uv", "UV_OFFLINE": "1", "PIP_CACHE_DIR": "/tmp/.cache/pip",
    "PIP_NO_INDEX": "1", "npm_config_cache": "/tmp/.cache/npm", "npm_config_offline": "true",
    "XDG_CACHE_HOME": "/tmp/.cache",
}
KEEP_ENV = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "USER", "LOGNAME", "TZ")
# Home folders a project must never be (or sit inside): the sandbox would
# expose or let the command change them.
SENSITIVE_HOME = (".ssh", ".gnupg", ".config", ".local", ".cache", ".claude", ".mozilla", ".pki", ".aws")


# Your own PATH, for commands inside the sandbox (set by cli.py).
SANDBOX_PATH: str | None = None


def path_outside(project: Path) -> str:
    """PATH without the project's folders. twinloop, the engine and whatever
    they start (claude, bwrap, git, notify-send) run outside the sandbox, and
    a sandboxed command could put a program with such a name in ./bin. Tool
    folders like .venv/bin stay: those can't be changed without asking."""
    from twinloop.sandbox_run import CopyBack

    root = project.resolve()

    def ours(entry: str) -> bool:
        for p in (Path(os.path.normpath(entry)), Path(os.path.realpath(entry))):
            if p.is_relative_to(root) and not CopyBack.tool_dir(str(p.relative_to(root))):
                return True
        return False

    return os.pathsep.join(e for e in os.environ.get("PATH", "").split(os.pathsep) if os.path.isabs(e) and not ours(e))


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
    """Why this project can't be sandboxed safely, or None."""
    home = (home or Path.home()).resolve()
    p = project.resolve()
    if p == Path("/") or p == home or p in home.parents:
        return f"the project ({p}) is / or contains your home folder, which the sandbox can't protect"
    # The runner runs OUTSIDE the sandbox. If its own code, its Python or
    # its packages are inside the project, a sandboxed command could change
    # them (or plant a .pth file) and the next run would execute that
    # unsandboxed. So: twinloop can't sandbox its own checkout or venv.
    for own in runner_paths():
        if own == p or p in own.parents:
            return f"the project contains twinloop's own Python or code ({own}), which the sandbox runner uses"
    state = (state or state_dir()).resolve()
    if state == p or p in state.parents or state in p.parents:
        return "the sandbox's state folder and the project overlap"
    if not (state == home or home in state.parents
            or any(state.is_relative_to(t) for t in ("/tmp", "/var/tmp", "/run"))):
        return f"the sandbox state folder ({state}) would be visible inside the sandbox; keep XDG_STATE_HOME in your home"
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
    """Everything the runner process loads code from."""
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


def session_tmp(state: Path, session: int | None) -> Path | None:
    """The sandbox's /tmp for this twinloop session. Only sandboxed commands
    ever read it. Also deletes those of sessions unused for two days."""
    if session is None:
        return None
    mine = state / f"tmp-{int(session)}"
    mine.mkdir(mode=0o700, exist_ok=True)
    mine.chmod(0o700)  # a command may have changed it
    os.utime(mine)
    for other in state.glob("tmp-*"):
        try:
            if other != mine and time.time() - other.lstat().st_mtime > TMP_KEPT_SECONDS:
                remove_tree(other)
        except OSError:
            continue
    return mine


def _expand(p: str, home: Path) -> Path:
    return Path(str(home) + p[1:]) if p == "~" or p.startswith("~/") else Path(p)


def bwrap_args(project: Path, upper: Path, work: Path, *, read: tuple[str, ...] | list[str] = READ_DIRS,
               env: dict[str, str] | None = None, home: Path | None = None,
               bwrap: str | None = None, tmp: Path | None = None,
               hide: list[str] | tuple[str, ...] = (), empty: Path | None = None,
               mounts: list[tuple[str, str]] | tuple = (), read_only: list[tuple[str, str]] | tuple = (),
               throwaway: list[tuple[str, str]] | tuple = (),
               extra_env: dict[str, str] | None = None, source: Path | None = None) -> list[str]:
    """The bwrap argv (without the command). Order matters: later mounts
    cover earlier ones. `source`: what the command sees at the project's
    place, when that isn't the project itself (box.py)."""
    exe = bwrap or bwrap_path() or "/usr/bin/bwrap"
    home = (home or Path.home()).resolve()
    project = project.resolve()
    env = os.environ if env is None else env
    a = [exe, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
    # Hide user data: every home (yours and others'), /root, mounts, /var
    # (logs, the journal, databases) and the folders around the project.
    for d in hidden_roots():
        if os.path.isdir(d):
            a += ["--tmpfs", d]
    a += ["--bind", str(tmp), "/tmp"] if tmp else ["--tmpfs", "/tmp"]
    a += ["--dir", "/var/tmp", "--tmpfs", "/var/tmp", "--tmpfs", "/run",
          "--symlink", "../run", "/var/run"]
    around = _around_project(project, home)
    if around:
        a += ["--tmpfs", str(around)]
    a += ["--dir", str(home), "--tmpfs", str(home)]
    for p in (*read, *SYSTEM_READ, *_runtime_dirs()):
        src = _expand(p, home).resolve()
        a += ["--ro-bind-try", str(src), str(src)]
    a += ["--overlay-src", str(source or project), "--overlay", str(upper), str(work), str(project)]
    if source:  # the file tools name files by that path, so it works in commands too
        a += ["--symlink", str(project), str(source)]
    for flag, pairs in (("--bind", mounts), ("--ro-bind", read_only)):  # installs.py: only the sandbox's own folders
        for src, dst in pairs:
            a += [flag, src, dst]
    for src, dst in throwaway:  # writable, but what the command writes is gone afterwards
        a += ["--overlay-src", src, "--tmp-overlay", dst]
    for rel in hide:  # an empty file over each: it can't be read, renamed or deleted
        a += ["--ro-bind", str(empty), str(project / rel)]
    a += ["--unshare-all", "--die-with-parent", "--new-session", "--clearenv"]
    for k in KEEP_ENV:
        if k in env:
            a += ["--setenv", k, env[k]]
    a += ["--setenv", "HOME", str(home), "--setenv", "TWINLOOP_SANDBOX", "1"]
    for k, v in {**TOOL_ENV, **(extra_env or {})}.items():
        a += ["--setenv", k, v]
    a += ["--chdir", str(project)]
    return a


def _around_project(project: Path, home: Path) -> Path | None:
    """A folder to hide around the project, so its neighbours aren't
    readable: the top-level folder it's in, unless that's already hidden
    or a system folder (then just its parent)."""
    if project.is_relative_to(home) or any(project.is_relative_to(t) for t in ("/tmp", "/var/tmp")):
        return None
    if any(project.is_relative_to(d) for d in hidden_roots()):
        return None
    parts = project.parts
    if len(parts) < 3:
        return None
    top = Path(parts[0], parts[1])
    if str(top) in SYSTEM_TOPS:
        return project.parent if project.parent != top else None
    return top


def _runtime_dirs() -> list[str]:
    """Where the Python and tools we were started with really live, when
    that's somewhere hidden (e.g. /home/linuxbrew)."""
    out = []
    for p in {sys.base_prefix}:  # the real install, not a venv
        try:
            real = str(Path(p).resolve())
        except OSError:
            continue
        if any(real.startswith(d + "/") for d in hidden_roots()):
            out.append(real)
    return out


def spec(command: str, project: Path, *, home: Path | None = None, env: dict[str, str] | None = None,
         read: tuple[str, ...] = READ_DIRS, hint: bool = False, session: int | None = None,
         task: int | None = None, hide: list[str] | tuple[str, ...] = (),
         fetch: dict | None = None, redact: bool = True, yours: list[str] | tuple[str, ...] = (),
         kept_folders: list[str] | tuple[str, ...] = (), kept_rules: list[str] | tuple[str, ...] = (),
         on_path: tuple[list[str], str] = ([], ""), box: bool = False) -> dict:
    env =dict({**os.environ, **({"PATH": SANDBOX_PATH} if SANDBOX_PATH else {})} if env is None else env)
    return {
        "box": box,  # run on the project's box (box.py), not on the project
        "fetch": fetch,  # packages to download first (installs.plan)
        "redact": redact,  # leave passwords out of .git/config
        "yours": list(yours),  # folders that only look like build output (undo.committed_tops)
        "kept_folders": list(kept_folders), "kept_rules": list(kept_rules),  # what the command must not change
        "on_path": list(on_path),  # its folders on your PATH, and the rest of that (homelinks.on_path)
        "hide": list(hide),  # project files that look empty inside (secretfiles.hidden_files)
        "task": task,  # :undo reverts a whole task
        "session": session,  # undo history from this session is never pruned
        "hint": hint,  # on failure, tell the agent how to ask for a run outside
        "command": command,
        "project": str(project.resolve()),
        "home": str((home or Path.home()).resolve()),
        "env": {k: env[k] for k in KEEP_ENV if k in env},
        "read": list(read),
        "bwrap": bwrap_path() or "/usr/bin/bwrap",
        "state": str(state_dir()),
    }


def runner_argv(command: str, project: Path, **kw) -> list[str]:
    """What starts twinloop's runner for `command`: absolute paths only and
    an empty environment. Raises ValueError if it can't be sandboxed."""
    reason = unusable_reason(project, kw.get("home"))
    if reason:
        raise ValueError(f"can't sandbox: {reason}")  # callers treat errors as deny
    blob = base64.urlsafe_b64encode(json.dumps(spec(command, project, **kw)).encode()).decode()
    return ["/usr/bin/env", "-i", sys.executable, "-I", "-m", "twinloop.sandbox_run", blob]


def wrap(command: str, project: Path, **kw) -> str:
    """runner_argv() as a shell command line. `\\command` skips aliases, but
    NOT shell functions: we rely on the CLI's fresh Bash, which nothing in
    the project or the sandbox can give functions to."""
    return "\\command " + " ".join(shlex.quote(x) for x in runner_argv(command, project, **kw))


def remove_tree(path: Path) -> None:
    """Delete a tree even where the command (or overlayfs's work dir) left
    folders without permissions."""
    for root, dirs, _files in os.walk(path, topdown=True):
        for d in dirs:
            p = os.path.join(root, d)
            if not os.path.islink(p):
                try:
                    os.chmod(p, 0o700)
                except OSError:
                    pass
    shutil.rmtree(path, ignore_errors=True)
