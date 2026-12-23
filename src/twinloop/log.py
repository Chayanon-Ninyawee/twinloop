"""Append-only JSONL log of every event and permission decision.

Lives outside the repo: $TWINLOOP_LOG_DIR, else $XDG_STATE_HOME/twinloop/logs,
else ~/.local/state/twinloop/logs. Never logs the environment.
"""

from __future__ import annotations

import json
import os
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from twinloop.events import Event, event_to_dict


def default_log_dir() -> Path:
    if d := os.environ.get("TWINLOOP_LOG_DIR"):
        return Path(d).expanduser()
    state = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(state) / "twinloop" / "logs"


class EventLog:
    def __init__(self, log_dir: Path | None = None, *, forbid_inside: Path | None = None):
        log_dir = (log_dir or default_log_dir()).expanduser().resolve()
        if forbid_inside is not None:
            root = forbid_inside.resolve()
            if log_dir == root or root in log_dir.parents:
                raise ValueError(f"log dir {log_dir} is inside the project {root}; refusing")
        log_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Sortable by name: second, then microsecond, then a random tiebreak.
        now = datetime.now()
        self.session = f"{now:%Y%m%d-%H%M%S}-{now:%f}-{secrets.token_hex(3)}"
        self.path = log_dir / f"{self.session}.jsonl"
        # Only for you: it quotes your messages and the agent's commands. Half
        # a character (JSON allows it) becomes \udXXX, which is JSON again.
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        self._fh = open(fd, "a", encoding="utf-8", errors="backslashreplace")

    def write(self, type_: str, data: dict[str, Any]) -> None:
        rec = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "session": self.session,
            "type": type_,
            **data,
        }
        self._fh.write(json.dumps(rec, default=str, ensure_ascii=False) + "\n")
        self._fh.flush()

    def event(self, ev: Event) -> None:
        self.write("event", event_to_dict(ev))

    def close(self) -> None:
        if not self._fh.closed:
            self._fh.close()
