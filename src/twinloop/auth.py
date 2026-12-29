"""Auth preflight. twinloop never handles credentials: the official `claude`
CLI signs in by itself, with the login it saved or with a key or token in the
environment. We only say what it will use and where its requests go, and
check that the CLI exists.

We test variable *presence* only; values are never read, printed or logged.

Where requests go can also stand in your config, as a named sign-in
(`[auth.<name>]`, `SignIn`): variables for the CLI that are no secrets. A key
or token is refused there: keys stay in your environment. Never from a
project's file: whoever can change a repository could send your code
elsewhere.
"""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# With any of these the CLI signs in with it, and not with the login it saved.
OVERRIDE_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN")
PER_USE = "ANTHROPIC_API_KEY"  # billed for each use, not from a plan
# `[auth] env` in your config: what to do when one of them is set.
USE, STOP = "use", "stop"

# What a variable of the CLI changes (`kind()`), by the form of its name: the
# CLI gets new ones with every version, and one we don't know must not go unsaid.
SIGN_IN, ADDRESS, PROVIDER = "sign-in", "address", "provider"
_OTHER_SIGN_IN = ("AWS_BEARER_TOKEN_BEDROCK", "ANTHROPIC_PROFILE", "CLAUDE_CODE_OAUTH_REFRESH_TOKEN", "ANTHROPIC_CUSTOM_HEADERS")
_NO_PROVIDER = ("CLAUDE_CODE_USE_POWERSHELL_TOOL",)


def kind(name: str) -> str:
    """SIGN_IN, ADDRESS or PROVIDER; "" for a variable that changes neither who signs in nor where requests go."""
    if name in OVERRIDE_VARS or name in _OTHER_SIGN_IN or (name.startswith("ANTHROPIC_") and name.endswith(("_API_KEY", "_AUTH_TOKEN"))):
        return SIGN_IN
    if name.startswith("ANTHROPIC_") and name.endswith(("_BASE_URL", "_RESOURCE")):
        return ADDRESS
    if name.startswith("CLAUDE_CODE_USE_") and name not in _NO_PROVIDER:
        return PROVIDER
    if name.startswith("CLAUDE_CODE_SKIP_") and name.endswith("_AUTH"):
        return PROVIDER
    return ""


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
    found = tuple(sorted((v for v in env if kind(v)), key=lambda v: (_ORDER.index(kind(v)), v)))
    if found and on_env != USE:  # anything but a clear "use" stops
        raise AuthError(
            f"WARNING: {', '.join(found)} is set, and your config says [auth] env = \"stop\": twinloop "
            "will not run with a key, a token, another address or another provider in the environment. "
            f"Unset it (e.g. `unset {found[0]}`) and try again."
        )
    cli = which("claude")
    if not cli:
        raise AuthError("Claude Code CLI `claude` not found on PATH. Install it, then run `claude` once to log in "
                        "or set ANTHROPIC_API_KEY.")
    return AuthInfo(Path(cli), found)


_ORDER = (SIGN_IN, ADDRESS, PROVIDER)
_SAYS = {SIGN_IN: "the claude CLI signs in with it, not with the login it saved.",
         ADDRESS: "the claude CLI sends its requests to another address than Anthropic's.",
         PROVIDER: "the claude CLI uses another provider, billed there."}


def notice(found: tuple[str, ...], ours: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """The lines for the start about what is set in the environment: one for
    each kind, names only. `ours`: what your sign-in sets (it wins, so such a
    name is left out here). None without any."""
    lines = []
    for what in _ORDER:
        names = [v for v in found if kind(v) == what and v not in (ours or {})]
        if not names:
            continue
        bill = " An API key is billed for each use." if PER_USE in names else ""
        lines.append(f"{', '.join(names)} is set: {_SAYS[what]}{bill}")
    if lines:
        lines[-1] += ' ([auth] env = "stop" in your config makes twinloop stop instead.)'
    return tuple(lines)


# -- named sign-ins in your config ------------------------------------------------

# What a sign-in may set: the CLI's own variables for where requests go.
SETTABLE = ("ANTHROPIC_", "CLAUDE_CODE_USE_", "CLAUDE_CODE_SKIP_", "VERTEX_REGION_")
SETTABLE_NAMES = ("AWS_REGION", "AWS_DEFAULT_REGION", "AWS_PROFILE", "CLOUD_ML_REGION")
SECRET_WORDS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSPHRASE", "HEADERS", "CERT", "CREDENTIAL")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}")
RESERVED = ("env",)  # `[auth] env` is the setting above


@dataclass(frozen=True)
class SignIn:
    name: str
    sets: tuple[tuple[str, str], ...] = ()  # variables for the CLI, no secrets
    projects: tuple[Path, ...] = ()         # folders: it counts for a project in one of them
    default: bool = False                   # for every other project

    @property
    def env(self) -> dict[str, str]:
        return dict(self.sets)

    def line(self) -> str:
        names = ", ".join(k for k, _ in self.sets) or "nothing"
        return f'sign-in "{self.name}" from your config sets for the claude CLI: {names}'


def why_not_settable(name: str, value: Any) -> str:
    """Why a sign-in may not set this; empty if it may."""
    if not isinstance(name, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]*", name):
        return "not a variable name"
    if any(w in name for w in SECRET_WORDS):
        return "it looks like a key or token, and those stay in your environment: twinloop reads and stores none"
    if "MODEL" in name:
        return "the model is [engines.claude] model"
    if not (name.startswith(SETTABLE) or name in SETTABLE_NAMES):
        return f"a sign-in sets only the claude CLI's variables for where requests go ({', '.join(p + '*' for p in SETTABLE)}, {', '.join(SETTABLE_NAMES)})"
    if not isinstance(value, str) or not value or any(ord(c) < 32 or ord(c) == 127 for c in value):
        return "its value must be text in quotes"
    if "://" in value and "@" in value.split("://", 1)[1].split("/", 1)[0]:
        return "an address with a user or password in it is a secret"
    return ""


def parse_sign_ins(auth: Any, source: str) -> tuple[SignIn, ...]:
    """The `[auth.<name>]` tables of your config. ValueError: one is wrong."""
    if not isinstance(auth, dict):
        return ()
    out = []
    for name, data in auth.items():
        if not isinstance(data, dict):
            continue  # a setting of [auth] itself
        where = f"{source}: [auth.{str(name)[:40]}]"
        if name in RESERVED or not _NAME.fullmatch(str(name)):
            raise ValueError(f"{where}: a sign-in's name is letters, digits, - and _, and not {', '.join(RESERVED)}")
        if unknown := set(data) - {"set", "projects", "default"}:
            raise ValueError(f"{where}: unknown setting(s): {', '.join(sorted(map(str, unknown)))} (there is: set, projects, default)")
        sets = data.get("set", {})
        if not isinstance(sets, dict):
            raise ValueError(f"{where}: set must be a table, such as set = {{ CLAUDE_CODE_USE_BEDROCK = \"1\" }}")
        for k, v in sets.items():
            if why := why_not_settable(k, v):
                raise ValueError(f"{where}: set can't hold {str(k)[:60]}: {why}")
        folders = data.get("projects", [])
        if not isinstance(folders, list) or not all(isinstance(f, str) and f.strip() for f in folders):
            raise ValueError(f"{where}: projects must be a list of folders in quotes")
        default = data.get("default", False)
        if not isinstance(default, bool):
            raise ValueError(f"{where}: default must be true or false")
        if not folders and not default:
            raise ValueError(f"{where}: it never counts: give it projects = [...] or default = true")
        out.append(SignIn(str(name), tuple(sets.items()), tuple(Path(f.strip()).expanduser() for f in folders), default))
    if len(defaults := [s.name for s in out if s.default]) > 1:
        raise ValueError(f"{source}: only one sign-in can have default = true, not {', '.join(defaults)}")
    return tuple(out)


def pick(sign_ins: tuple[SignIn, ...], project: Path) -> SignIn | None:
    """The sign-in for this project: the one with the nearest folder around
    it, else the default, else none (the CLI as it is). ValueError: two name
    the same folder."""
    project = project.resolve()
    best: list[tuple[int, SignIn]] = []
    for s in sign_ins:
        for folder in s.projects:
            folder = folder.resolve()
            if project == folder or project.is_relative_to(folder):
                best.append((len(folder.parts), s))
    if best:
        top = max(n for n, _ in best)
        names = sorted({s.name for n, s in best if n == top})
        if len(names) > 1:
            raise ValueError(f"the sign-ins {', '.join(names)} in your config name the same folder for this project: only one can count")
        return next(s for n, s in best if n == top)
    return next((s for s in sign_ins if s.default), None)
