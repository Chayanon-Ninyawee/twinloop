"""Past approvals (`:approvals`), rebuilt from twinloop's own logs: what asked,
why, and what you answered. Only reads; it can't approve anything.

Log records used (see transcript.py): "event" with kind approval_needed,
"away" (denied without asking, `:away`), "step_limit", and the "decision"
that followed for the same id.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from twinloop.transcript import _log_files

MAX_FILES = 200  # how many log files back to look
WANTED = ('"approval_needed"', '"type": "decision"', '"type": "away"', '"type": "step_limit"')


@dataclass
class Past:
    when: datetime | None
    tool: str
    input: dict[str, Any]
    why: str
    risk: str
    answer: str = "cancelled"  # no decision followed
    waited: float | None = None  # seconds until the answer


def _time(rec: dict[str, Any]) -> datetime | None:
    try:
        return datetime.fromisoformat(str(rec.get("ts"))).astimezone()
    except ValueError:
        return None


def _answer(rec: dict[str, Any]) -> str:
    reason = str(rec.get("reason", ""))
    if rec.get("allowed") is True:
        if reason.startswith("approved by user for this session"):
            return "allowed for the session"
        return "allowed in the box" if reason.startswith(("approved by user, sandboxed", "approved by user, in the box")) else "allowed"
    if reason.startswith(("There was no answer", "no answer")):  # gate.NO_ANSWER, and how it began until 2026-12-30
        return "no answer"
    return "denied" if reason.startswith("denied by user") else "not run"


def _wanted(path: Path, project: str) -> Iterator[dict[str, Any]]:
    """The records about approvals, if this log is about this project."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for n, line in enumerate(fh):
                if n and not any(w in line for w in WANTED):
                    continue  # most lines: don't parse them
                try:
                    rec = json.loads(line)
                except ValueError:
                    rec = None
                if n == 0 and not (isinstance(rec, dict) and rec.get("type") == "start" and rec.get("project") == project):
                    return
                if isinstance(rec, dict):
                    yield rec
    except OSError:
        return


def _in_file(path: Path, project: str) -> list[Past]:
    out: list[Past] = []
    waiting: dict[str, Past] = {}
    for rec in _wanted(path, project):
        kind, id_ = rec.get("type"), str(rec.get("id"))
        if kind == "away" or (kind == "event" and rec.get("kind") == "approval_needed"):
            inp = rec.get("input")
            past = Past(_time(rec), str(rec.get("tool", "?")), inp if isinstance(inp, dict) else {},
                        str(rec.get("reason", "")), str(rec.get("risk", "")))
            if kind == "away":
                past.answer = "not asked (away)"
                # It was already on screen when you went away: one entry.
                if (shown := waiting.pop(id_, None)) is not None:
                    shown.answer = past.answer
                    continue
            else:
                waiting[id_] = past
            out.append(past)
            continue
        if kind == "step_limit":
            id_ = next((i for i in waiting if i.endswith(":steps")), "")
        done = waiting.pop(id_, None)
        if done is None:
            continue
        done.answer = ("allowed" if rec.get("continued") is True else "not allowed") if kind == "step_limit" else _answer(rec)
        end = _time(rec)
        if done.when is not None and end is not None:
            done.waited = max(0.0, (end - done.when).total_seconds())
    return out


def history(log_dir: Path, project: Path, limit: int = 20) -> list[Past]:
    """The latest approvals in this project, oldest first."""
    found: list[Past] = []
    for path in reversed(_log_files(log_dir)[-MAX_FILES:]):
        found = _in_file(path, str(project.resolve())) + found
        if len(found) >= limit:
            break
    return found[-limit:]
