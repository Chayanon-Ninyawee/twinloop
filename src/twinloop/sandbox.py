"""Run shell commands in a bubblewrap sandbox. Shared by every engine: the
gate says *whether* a command must be sandboxed, the engine runs the string
returned by ``wrap()`` instead of the original command.

Inside the sandbox:
- the whole filesystem is read-only, and the project is the only writable
  place (plus private, empty /tmp and /var/tmp)
- protected project paths (.git, .claude, .twinloop.toml, .envrc) stay
  read-only, so a sandboxed command can't plant git hooks or new rules
- your home folder is replaced by an empty one; only toolchain folders you
  list (defaults: see DEFAULT_READ) are visible, read-only. ~/.ssh,
  ~/.claude, ~/.config, keyrings etc. are not there at all
- /run is empty: no D-Bus, no ssh-agent, no systemd --user, no Wayland/X11
- no network at all, and a fresh PID/IPC/UTS namespace; the environment is
  cleared except a few harmless variables
- `--new-session` so the command can't type into your terminal (TIOCSTI)
"""

from __future__ import annotations

import functools
import os
import shlex
import shutil
import subprocess
from pathlib import Path

PROTECTED = (".git", ".claude", ".twinloop.toml", ".envrc")
# Visible (read-only) parts of $HOME: where toolchains usually live.
DEFAULT_READ = (
    "~/.local/bin", "~/.local/lib", "~/.local/share/uv", "~/.cargo", "~/.rustup",
    "~/.nvm", "~/.pyenv", "~/go", "~/.cache/uv", "~/.cache/pip", "~/.npm",
)
# Package managers get private, throwaway caches (the real ones are
# read-only in here, and must not be poisoned for later unsandboxed runs).
TOOL_ENV = {
    "UV_CACHE_DIR": "/tmp/.cache/uv", "UV_OFFLINE": "1", "PIP_CACHE_DIR": "/tmp/.cache/pip",
    "PIP_NO_INDEX": "1", "npm_config_cache": "/tmp/.cache/npm", "npm_config_offline": "true",
    "XDG_CACHE_HOME": "/tmp/.cache",
}
KEEP_ENV = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "USER", "LOGNAME", "TZ")


@functools.cache
def bwrap_path() -> str | None:
    return shutil.which("bwrap")


@functools.cache
def available() -> bool:
    """bwrap exists and can actually create the namespaces we need (it can't
    inside some containers)."""
    exe = bwrap_path()
    if not exe:
        return False
    try:
        r = subprocess.run([exe, "--ro-bind", "/", "/", "--unshare-all", "--die-with-parent", "true"],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _expand(p: str, home: Path) -> Path:
    return Path(str(home) + p[1:]) if p == "~" or p.startswith("~/") else Path(p)


def bwrap_args(project: Path, *, read: tuple[str, ...] = DEFAULT_READ, write: tuple[str, ...] = (),
               env: dict[str, str] | None = None, home: Path | None = None) -> list[str]:
    """The bwrap argv (without the command). Order matters: later mounts
    cover earlier ones."""
    exe = bwrap_path() or "bwrap"
    home = (home or Path.home()).resolve()
    project = project.resolve()
    env = os.environ if env is None else env
    a = [exe, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
         "--tmpfs", "/tmp", "--tmpfs", "/var/tmp", "--tmpfs", "/run",
         "--tmpfs", str(home)]
    for p in read:
        src = _expand(p, home).resolve()
        a += ["--ro-bind-try", str(src), str(src)]
    for p in write:
        src = _expand(p, home).resolve()
        a += ["--bind-try", str(src), str(src)]
    a += ["--bind", str(project), str(project)]
    for name in PROTECTED:
        p = project / name
        a += ["--ro-bind-try", str(p), str(p)]
    a += ["--unshare-all", "--die-with-parent", "--new-session", "--clearenv"]
    for k in KEEP_ENV:
        if k in env:
            a += ["--setenv", k, env[k]]
    a += ["--setenv", "HOME", str(home), "--setenv", "TWINLOOP_SANDBOX", "1"]
    for k, v in TOOL_ENV.items():
        a += ["--setenv", k, v]
    a += ["--chdir", str(project)]
    return a


def wrap(command: str, project: Path, **kw) -> str:
    """A shell command line that runs `command` with bash inside the sandbox.

    Protected paths that exist are mounted read-only. One that doesn't exist
    yet can't be mounted, so if the command creates it (say `git init`, then
    a hook), it is removed once the sandbox has exited; the PID namespace
    dies with bwrap, so nothing inside can race this."""
    project = project.resolve()
    argv = bwrap_args(project, **kw) + ["--", "/bin/bash", "-c", command]
    run = " ".join(shlex.quote(x) for x in argv)
    missing = [str(project / n) for n in PROTECTED if not os.path.lexists(project / n)]
    if not missing:
        return run
    paths = " ".join(shlex.quote(m) for m in missing)
    return (f"( {run}; __tl_rc=$?; for __tl_p in {paths}; do "
            f'if [ -e "$__tl_p" ] || [ -L "$__tl_p" ]; then rm -rf -- "$__tl_p"; '
            f'echo "twinloop sandbox: removed $__tl_p (protected; created inside the sandbox)" >&2; fi; done; '
            f"exit $__tl_rc )")
