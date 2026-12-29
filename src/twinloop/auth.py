"""Auth preflight. twinloop never handles credentials: the official `claude`
CLI signs in by itself, with the login it saved or with a key or token in the
environment. We only say which of the two it will be, and check that the CLI
exists.

We test variable *presence* only; values are never read, printed or logged.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

# With any of these the CLI signs in with it, and not with the login it saved.
OVERRIDE_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN")
PER_USE = "ANTHROPIC_API_KEY"  # billed for each use, not from a plan
# `[auth] env` in your config: what to do when one of them is set.
USE, STOP = "use", "stop"


class AuthError(RuntimeError):
    pass


@dataclass(frozen=True)
class AuthInfo:
    cli_path: Path
    found: tuple[str, ...] = ()  # names of the variables that are set, never a value


def preflight(env: Mapping[str, str] | None = None, which=shutil.which, on_env: str = USE) -> AuthInfo:
    """`on_env` is yours alone (`config.Config.on_env`): "stop" refuses to run
    with a key or token in the environment, so that a forgotten one can't be
    billed instead of your login."""
    env = os.environ if env is None else env
    found = tuple(v for v in OVERRIDE_VARS if v in env)
    if found and on_env != USE:  # anything but a clear "use" stops
        raise AuthError(
            f"WARNING: {', '.join(found)} is set, and your config says [auth] env = \"stop\": twinloop "
            "will not run with a key or token in the environment. "
            f"Unset it (e.g. `unset {found[0]}`) and try again."
        )
    cli = which("claude")
    if not cli:
        raise AuthError("Claude Code CLI `claude` not found on PATH. Install it, then run `claude` once to log in "
                        "or set ANTHROPIC_API_KEY.")
    return AuthInfo(Path(cli), found)


def notice(found: tuple[str, ...]) -> str:
    """The line for the start when a key or token is set; empty without one."""
    if not found:
        return ""
    names = ", ".join(found)
    bill = " An API key is billed for each use." if PER_USE in found else ""
    return (f"{names} is set: the claude CLI signs in with it, not with the login it saved.{bill} "
            '([auth] env = "stop" in your config makes twinloop stop instead.)')
