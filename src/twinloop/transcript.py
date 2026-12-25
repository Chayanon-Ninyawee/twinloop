"""Conversation transcripts rebuilt from twinloop's own JSONL logs.

Engine-agnostic: works for any engine that reports a conversation_id. We
never read an engine's private storage (e.g. Claude Code's ~/.claude files).

Log records used:
  start     {"project", "engine", ...}           first line of each log file
  task      {"engine", "task", "pictures", ...}  a task begins ("pictures": what they are, only if it has some)
  pictures  {"id", "pictures"}                   those of the message with that id, before its message_read event
  goal_round {"engine", "task", ...}             the task goes on (a goal's next round)
  event     {"kind", ...}                        every event of that task
  decision  {"id", "allowed", ...}               gate decisions
  turn_end  {"engine", "conversation_id"}        a task ended in that conversation
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from twinloop import pictures
from twinloop.events import ApprovalNeeded, Done, Event, MessageRead, event_from_dict


@dataclass
class Turn:
    """One task in a conversation: what was typed and everything that followed."""

    task: str
    events: list[Event] = field(default_factory=list)
    approvals: dict[str, bool] = field(default_factory=dict)  # approval id -> approved?
    pictures: dict[str, list[str]] = field(default_factory=dict)  # labels by message id; "": those of the task
    todo: list[dict[str, str]] = field(default_factory=list)  # the task list when it began

    @property
    def done(self) -> Done | None:
        return next((e for e in reversed(self.events) if isinstance(e, Done)), None)


def _records(path: Path, skip: tuple[str, ...] = ()) -> Iterator[dict[str, Any]]:
    """skip: kinds of events to leave out without parsing them (most of a log is tool output)."""
    marks = [f'"type": "event", "kind": "{kind}"' for kind in skip]  # as log.py writes it; inside a text the quotes are escaped
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:  # a hard exit can cut a character in two
            for line in fh:
                if marks and any(m in line[:250] for m in marks):
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue  # e.g. a line cut off by a hard exit
                if isinstance(rec, dict):
                    yield rec
    except OSError:
        return


def _log_files(log_dir: Path) -> list[Path]:
    """Oldest first. A link isn't one of ours: it could lead to an engine's own storage."""
    return sorted(p for p in log_dir.glob("*.jsonl") if p.is_file() and not p.is_symlink()) if log_dir.is_dir() else []


def find_last_conversation(log_dir: Path, project: Path, engine: str) -> str | None:
    """Most recent conversation id for this project and engine."""
    project_s = str(project.resolve())
    for path in reversed(_log_files(log_dir)):
        recs = list(_records(path))
        if not recs or recs[0].get("type") != "start" or recs[0].get("project") != project_s:
            continue
        for rec in reversed(recs):
            if rec.get("type") == "turn_end" and rec.get("engine") == engine and rec.get("conversation_id"):
                return str(rec["conversation_id"])
    return None


def ended_tasks(path: Path, skip: tuple[str, ...] = ()) -> Iterator[tuple[dict[str, Any], Turn]]:
    """(its turn_end record, the task) for each finished task in a log file.
    A goal's task comes again after each round, as the same Turn with more in
    it. skip: see _records()."""
    return ((rec, turn) for rec, turn in _walk(path, skip) if turn is not None)


def _walk(path: Path, skip: tuple[str, ...] = ()) -> Iterator[tuple[dict[str, Any], Turn | None]]:
    """(its turn_end record, the task) for each finished task in a log file."""
    steps: list[dict[str, str]] = []  # the task list
    current: Turn | None = None
    last: Turn | None = None  # the latest finished one
    decisions: dict[str, bool] = {}
    sent: dict[str, list[str]] = {}  # labels of the pictures of messages, read or not
    for rec in _records(path, skip):
        typ = rec.get("type")
        if typ == "task":
            current, decisions = Turn(str(rec.get("task", "")), todo=steps), {}
            if labels := pictures.labels(rec.get("pictures")):
                current.pictures[""] = labels
        elif typ == "pictures":
            sent[str(rec.get("id"))] = pictures.labels(rec.get("pictures"))
        elif typ in ("reset", "resume"):  # another conversation from here on
            steps = []
        elif typ == "todo":
            steps = _todo_items(rec.get("items"))
        elif typ == "goal_round":  # the same task goes on (goal.py)
            if last is not None:
                current, decisions = last, dict(last.approvals)
        elif current is None:
            if last is not None and typ == "event" and isinstance(ev := event_from_dict(rec), MessageRead):
                last.events.append(ev)  # you said it between two rounds of a goal
                if ev.id in sent:
                    last.pictures[ev.id] = sent[ev.id]
        elif typ == "event":
            ev = event_from_dict(rec)
            if ev is not None:
                current.events.append(ev)
                if isinstance(ev, MessageRead) and ev.id in sent:
                    current.pictures[ev.id] = sent[ev.id]
        elif typ == "decision" and rec.get("id"):
            decisions[str(rec["id"])] = bool(rec.get("allowed"))
        elif typ == "turn_end":
            asked = {e.id for e in current.events if isinstance(e, ApprovalNeeded)}
            current.approvals = {k: v for k, v in decisions.items() if k in asked}
            last, current = current, None
            yield rec, last


def _todo_items(items: Any) -> list[dict[str, str]]:
    from twinloop.todo import problem

    return items if problem({"items": items}) is None else []


def load_turns(log_dir: Path, conversation_id: str) -> list[Turn]:
    """All finished tasks of a conversation, across every log file, in order."""
    turns: list[Turn] = []
    for path in _log_files(log_dir):
        for rec, turn in _walk(path):
            if turn is None:
                continue
            if rec.get("conversation_id") == conversation_id and not (turns and turns[-1] is turn):
                turns.append(turn)
    return turns
