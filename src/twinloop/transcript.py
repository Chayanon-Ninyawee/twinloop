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
  turn_work {"turn", "steps", "outside", "notes"}  what a task did, for `:rewind`; can come more than once
  rewind    {"id", "keep", "extra", ...}         the conversation that starts next goes on from earlier tasks (rewind.py)
  lost      {"conversation_id", "keep"}          the engine no longer had that conversation: the one that starts next goes on from its tasks
  reset, resume                                  another conversation from here on
"""

from __future__ import annotations

import json
from datetime import datetime
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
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
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    todo: list[dict[str, str]] = field(default_factory=list)  # the task list when it began
    steps: list[int] = field(default_factory=list)    # ids of its undo records (gate.task_ns)
    outside: list[str] = field(default_factory=list)  # commands that ran on your computer itself
    notes: list[str] = field(default_factory=list)    # memory notes it changed
    goal: bool = False
    at: datetime | None = None  # when it ended, if the log says
    cut: int | None = None  # `:rewind` to a message sent while it ran: only what came before its message number `cut`

    def add_work(self, work: dict[str, Any]) -> None:
        for mine, new in ((self.steps, work.get("steps")), (self.outside, work.get("outside")), (self.notes, work.get("notes"))):
            mine += [x for x in new or [] if x not in mine]
        self.goal = self.goal or bool(work.get("goal"))

    def until(self, cut: int | None) -> Turn:
        """A copy that can change on its own, with only what came before the
        message number `cut` you sent while it ran (from 0; None: all)."""
        events, seen = [], 0
        for ev in self.events:
            if isinstance(ev, MessageRead):
                if cut is not None and seen >= cut:
                    break
                seen += 1
            events.append(ev)
        return replace(self, events=events, approvals=dict(self.approvals), pictures=dict(self.pictures), todo=list(self.todo),
                       steps=list(self.steps), outside=list(self.outside), notes=list(self.notes), cut=self.cut if cut is None else cut)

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


def when(rec: dict[str, Any]) -> datetime | None:
    """When a record was written, in your time zone."""
    try:
        return datetime.fromisoformat(str(rec.get("ts"))).astimezone()
    except ValueError:
        return None


def named(turns: list[Turn], most: int = 80) -> str:
    """A conversation in words you know it by: the date of its latest task
    and your first message, cut short. Empty: nothing to go by."""
    if not turns:
        return ""
    late = max((t.at for t in turns if t.at is not None), default=None)
    first = " ".join(turns[0].task.split())
    first = first if len(first) <= most else first[:most].rstrip() + "…"
    return (f"latest task {late:%Y-%m-%d %H:%M}, " if late else "") + f"began with: {first}"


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
    """ended_tasks(), and between them the records about conversations and work, with None."""
    count = 0
    steps: list[dict[str, str]] = []  # the task list
    current: Turn | None = None
    last: Turn | None = None  # the latest finished one
    decisions: dict[str, bool] = {}
    sent: dict[str, list[str]] = {}  # labels of the pictures of messages, read or not
    for rec in _records(path, skip):
        typ = rec.get("type")
        if typ == "task":
            count += 1
            # Older logs have no ids: then its place in the log is one.
            current, decisions = Turn(str(rec.get("task", "")), id=str(rec.get("turn") or f"{path.stem}:{count}"), todo=steps), {}
            if labels := pictures.labels(rec.get("pictures")):
                current.pictures[""] = labels
        elif typ == "pictures":
            sent[str(rec.get("id"))] = pictures.labels(rec.get("pictures"))
        elif typ in ("rewind", "lost", "turn_work", "reset", "resume"):
            if typ in ("reset", "resume"):
                steps = []
            yield rec, None
        elif typ == "todo":
            steps = _todo_items(rec.get("items"))
        elif typ == "goal_round":  # the same task goes on (goal.py)
            if last is not None:
                current, decisions = last, dict(last.approvals)
        elif current is None and typ == "turn_end":
            yield rec, None  # a step of twinloop's own, such as a compaction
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
            last.at = when(rec) or last.at
            yield rec, last


def _todo_items(items: Any) -> list[dict[str, str]]:
    from twinloop.todo import problem

    return items if problem({"items": items}) is None else []


def load_turns(log_dir: Path, conversation_id: str) -> list[Turn]:
    """All finished tasks of a conversation, across every log file, in order.
    After a `:rewind` that includes the ones it went on from."""
    turns: list[Turn] = []
    work: list[dict[str, Any]] = []
    base: dict[str, Any] | None = None
    for path in _log_files(log_dir):
        before: dict[str, Any] | None = None  # what the next new conversation goes on from
        for rec, turn in _walk(path):
            if rec["type"] == "turn_end" and rec.get("conversation_id"):
                if rec["conversation_id"] == conversation_id:
                    base = base or (before if not turns else None)
                before = None
            if turn is None:
                match rec["type"]:
                    case "turn_work":
                        work.append(rec)
                    case "rewind" | "lost" if "keep" in rec:
                        before = rec
                    case "reset" | "resume":
                        before = None
                continue
            if rec.get("conversation_id") == conversation_id and not (turns and turns[-1] is turn):
                turns.append(turn)
    _add_work(turns, work)
    return [*(kept_turns(log_dir, base) if base else []), *turns]


def _add_work(turns: list[Turn], work: list[dict[str, Any]]) -> None:
    by_id = {t.id: t for t in turns}
    for rec in work:
        if (turn := by_id.get(str(rec.get("turn")))) is not None:
            turn.add_work(rec)


def kept_turns(log_dir: Path, rec: dict[str, Any]) -> list[Turn]:
    """The tasks a rewound conversation goes on from. extra: the work of the
    ones that left it counts with the last, so that a rewind to further back
    finds their files."""
    turns = turns_by_id(log_dir, rec.get("keep"))
    if turns and isinstance(extra := rec.get("extra"), dict):
        turns[-1].add_work({**extra, "goal": False})
    return turns


def turns_by_id(log_dir: Path, wanted: Any) -> list[Turn]:
    """wanted: [[id, cut], ...] as a rewind record has them. Without those
    whose log is gone."""
    try:
        cuts = {str(i): cut if isinstance(cut, int) else None for i, cut in wanted or []}
    except (TypeError, ValueError):
        return []
    found: dict[str, Turn] = {}
    work: list[dict[str, Any]] = []
    for path in _log_files(log_dir) if cuts else []:
        for rec, turn in _walk(path):
            if turn is None:
                if rec["type"] == "turn_work":
                    work.append(rec)
            elif turn.id in cuts:
                found[turn.id] = turn
    _add_work(list(found.values()), work)
    return [found[i].until(cut) for i, cut in cuts.items() if i in found]
