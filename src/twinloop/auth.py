"""Auth preflight. twinloop never handles credentials: the official `claude`
CLI authenticates with its own login. We only check that nothing in the
environment would override that login, and that the CLI exists.

We test variable *presence* only; values are never read, printed or logged.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

# Any of these would make the CLI bill/auth with something other than the
# user's own Claude Code login.
OVERRIDE_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN")


class AuthError(RuntimeError):
    pass


@dataclass(frozen=True)
class AuthInfo:
    cli_path: Path


def preflight(env: Mapping[str, str] | None = None, which=shutil.which) -> AuthInfo:
    env = os.environ if env is None else env
    found = [v for v in OVERRIDE_VARS if v in env]
    if found:
        raise AuthError(
            f"WARNING: {', '.join(found)} is set. twinloop uses your Claude Code login "
            "and will not run with an API key or token in the environment. "
            f"Unset it (e.g. `unset {found[0]}`) and try again."
        )
    cli = which("claude")
    if not cli:
        raise AuthError("Claude Code CLI `claude` not found on PATH. Install it and run `claude` once to log in.")
    return AuthInfo(Path(cli))
