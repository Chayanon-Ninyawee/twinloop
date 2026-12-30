"""Optional user config: $XDG_CONFIG_HOME/twinloop/config.toml
(default ~/.config/twinloop/config.toml). Settings are per engine so each
engine (SDK, own loop, local models) keeps its own default model.

    engine = "claude"          # default engine

    [engines.claude]
    model = "sonnet"           # alias or full id; omit for the CLI default

    [engines.openai]           # engines/openai.py: its Settings. Only here, never in a project's file
    model = "qwen3-coder"
    base_url = "http://localhost:11434/v1"
    key_env = "OPENAI_API_KEY" # the NAME of the variable that holds the key

    [auth]
    env = "use"                # a key or token in the environment: "use" it (default) or "stop"

    [auth.work]                # a named sign-in (auth.SignIn): where requests go, never a key
    set = { CLAUDE_CODE_USE_BEDROCK = "1", AWS_REGION = "us-east-1" }
    projects = ["~/git/work"]

Command-line flags override this file.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def config_path() -> Path:
    if p := os.environ.get("TWINLOOP_CONFIG"):
        return Path(p).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "twinloop" / "config.toml"


@dataclass(frozen=True)
class Config:
    engine: str | None = None
    engines: dict[str, dict[str, Any]] = field(default_factory=dict)
    on_env: str = "use"  # [auth] env: "use" or "stop" (auth.preflight)
    sign_ins: tuple = ()  # [auth.<name>]: auth.SignIn

    def model_for(self, engine: str) -> str | None:
        m = self.engines.get(engine, {}).get("model")
        return str(m) if m else None


class ConfigError(ValueError):
    pass


def load_config(path: Path | None = None) -> Config:
    path = path or config_path()
    if not path.exists():
        return Config()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"bad config {path}: {exc}") from exc
    engines = data.get("engines", {})
    if not isinstance(engines, dict) or not all(isinstance(v, dict) for v in engines.values()):
        raise ConfigError(f"bad config {path}: [engines.<name>] sections expected")
    engine = data.get("engine")
    return Config(engine=str(engine) if engine else None, engines=engines, on_env=_on_env(data.get("auth"), path),
                  sign_ins=_sign_ins(data.get("auth"), path))


def _on_env(auth: Any, path: Path) -> str:
    if auth is None:
        return "use"
    if not isinstance(auth, dict):
        raise ConfigError(f"bad config {path}: [auth] must be a table")
    if unknown := {k for k, v in auth.items() if not isinstance(v, dict)} - {"env"}:  # a table is a sign-in
        raise ConfigError(f"bad config {path}: unknown auth setting(s): {', '.join(sorted(map(str, unknown)))} (there is: env, and [auth.<name>] for a sign-in)")
    value = auth.get("env", "use")
    if value not in ("use", "stop"):
        raise ConfigError(f'bad config {path}: [auth] env = {str(value)[:60]}: it must be "use" (default: a key or token in the '
                          'environment is used) or "stop" (twinloop stops when one is set)')
    return value


def _sign_ins(auth: Any, path: Path) -> tuple:
    from twinloop.auth import parse_sign_ins

    try:
        return parse_sign_ins(auth, f"bad config {path}")
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
