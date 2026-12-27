"""Where the tokens and the time went (`:usage`), counted from twinloop's own
logs. Only reads; it saves nothing and can't change anything.

    twinloop's own logs -> read(): every goal, every day, and this conversation
        -> lines(): one screen (the latest GOALS goals, the last DAYS days), or all of it

- Only twinloop's own JSONL logs are read, as approvals.py does: files whose
  first record is the `start` of this project. Never an engine's storage, no
  model, no program.
- What a log holds is data: a goal's line and why it stopped are cut
  (MAX_LINE, MAX_WHY) and printed with shown(). A line that can't be read, or
  a number that is none, is skipped.
- A number the logs don't hold is None, shown as "not recorded": never a guess
  and never a zero.
- Only ui.py calls it (`:usage`), never the agent.

Log records used (see transcript.py):
  task, goal_round       the main agent's work starts or goes on
  any other record with "requested_model": another run starts (a reviewer, a
                         tester, a draft, a compaction, memory cleanup ...)
  event, kind usage      the tokens of the run so far (events.Usage): the last one is what the run took
  subagent               {"run", "what", "data"}: the same for one sub-agent
  btw                    the same for your side questions (btw.py): they count for the task they were asked in or after
  turn_end               a task ended; with the `ts` of its task record that is how long it took
  goal                   {"goal", "again", "id"}; "id" (its place in the list of goals) since `:usage`
  goal_end               {"reached", "why", "rounds", "tokens", "split"}; "split" (who used the tokens:
                         agent, reviewer, tester, subagents, as goal.py counted them for your limits) since `:usage`;
                         and "btw" in it, if you asked side questions while it ran
  queue_add              {"id", "draft"}; "draft" (the new tokens of the goal's draft, 0: you typed it) since `:usage`
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from twinloop.policy_paths import shown
from twinloop.transcript import _log_files

GOALS = 10       # on the one screen
DAYS = 7
MAX_LINE = 100   # characters of a goal's first line
MAX_WHY = 100    # of why it stopped
MAX_READ = 2_000  # of a text from a log that are looked at
HEAD = 600       # of a log line that say what kind of record it is
NOT_RECORDED = "not recorded"
WHO = (("agent", "agent"), ("reviewer", "reviewer"), ("tester", "tester"), ("subagents", "sub-agents"))  # in a log, on the screen
SOME = (("btw", "side questions"),)  # in a log only if there were any
MAIN = ("task", "goal_round")
NO_TASK = ("goal_draft", "memory_lint")  # runs that belong to no task: they come before one, or on their own


@dataclass
class Sum:
    """Tasks that were no goals, goals, seconds of work that ended, and new
    tokens (None: no run said how many)."""

    tasks: int = 0
    goals: int = 0
    seconds: float = 0.0
    tokens: int | None = None

    def add_tokens(self, n: int) -> None:
        self.tokens = (self.tokens or 0) + n


@dataclass
class Goal:
    line: str                    # its first line: cut, and safe to print
    when: datetime | None
    again: bool = False          # `:goal continue`: the same goal went on
    over: bool = False           # the log has its end
    why: str = ""                # why it stopped (cut, safe to print); empty: its check passed
    rounds: int | None = None
    seconds: float | None = None
    tokens: int | None = None    # as its limits counted them: without the draft
    split: dict[str, int] | None = None  # by WHO, and by SOME where there is something
    draft: int | None = None     # tokens of the draft it came from; 0: none
    task: str = ""               # the id of its task in the conversation


@dataclass
class Report:
    goals: list[Goal] = field(default_factory=list)       # oldest first
    days: dict[date, Sum] = field(default_factory=dict)   # oldest first
    here: Sum = field(default_factory=Sum)                # this conversation


def _int(value: Any) -> int | None:
    """A count from a log, or None if it is none."""
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 10 ** 15 else None


def _time(rec: dict[str, Any]) -> datetime | None:
    try:
        return datetime.fromisoformat(str(rec.get("ts"))).astimezone()
    except (ValueError, OverflowError, OSError):
        return None


def _between(start: datetime | None, end: datetime | None) -> float | None:
    return max(0.0, (end - start).total_seconds()) if start is not None and end is not None else None


def _cut(text: str, most: int) -> str:
    text = shown(" ".join(text[:MAX_READ].split()))
    return text if len(text) <= most else f"{text[:most]} …"


def first_line(goal: Any) -> str:
    """The first line of a goal with something in it, cut and safe to print."""
    text = goal if isinstance(goal, str) else ""
    return _cut(next((s for s in text[:MAX_READ].splitlines() if s.strip()), ""), MAX_LINE) or "(no text)"


def _new(usage: Any) -> int | None:
    """What the limits count (events.Usage.new): cached tokens that were only read don't."""
    if not isinstance(usage, dict) or usage.get("kind") != "usage":
        return None
    parts = [_int(usage.get(k, 0)) for k in ("input_tokens", "output_tokens", "cache_write_tokens")]
    return None if None in parts else sum(p for p in parts if p is not None)


def _records(path: Path, project: str) -> Iterator[dict[str, Any]]:
    """The records that matter, if this log is about this project."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for n, line in enumerate(fh):
                head = line[:HEAD]
                # Most of a log is tool output and text: not parsed. As log.py writes it; inside a text the quotes are escaped.
                if n and '"kind": "usage"' not in head and ('"type": "event"' in head[:150] or '"what": "event"' in head):
                    continue
                try:
                    rec = json.loads(line)
                except (ValueError, RecursionError):
                    rec = None  # e.g. a line cut off by a hard exit
                if n == 0 and not (isinstance(rec, dict) and rec.get("type") == "start" and rec.get("project") == project):
                    return
                if isinstance(rec, dict):
                    yield rec
    except OSError:
        return


class _Run:
    """One run of an engine: who pays for it, and what it counted so far."""

    def __init__(self, day: Sum | None, task: Sum | None):
        self.sums, self.last = [s for s in (day, task) if s is not None], 0

    def usage(self, new: int) -> None:
        if new >= self.last:  # running totals: only what is new since the last one
            for s in self.sums:
                s.add_tokens(new - self.last)
            self.last = new


class _Task:
    def __init__(self, id_: str, when: datetime | None, goal: Goal | None):
        self.id, self.when, self.goal = id_, when, goal
        self.sum = Sum()   # everything that ran from its start to the next task
        self.day: Sum | None = None
        self.seconds = 0.0  # counted for its day so far


def _file(path: Path, project: str, report: Report, drafts: dict[str, int | None], tasks: dict[str, _Task]) -> None:
    count = 0
    task: _Task | None = None      # the latest
    goal: Goal | None = None       # the open one
    run: _Run | None = None        # the main one: sub-agents run next to it
    main = False                   # it is the task's own
    subs: dict[str, _Run] = {}

    def day_of(when: datetime | None) -> Sum | None:
        return report.days.setdefault(when.date(), Sum()) if when is not None else None

    for rec in _records(path, project):
        typ, when = rec.get("type"), _time(rec)
        if typ == "task":
            count += 1
            task = _Task(str(rec.get("turn") or f"{path.stem}:{count}")[:200], when, goal)  # ids as in transcript._walk
            task.day = day_of(when)
            tasks[task.id] = task
            if goal is None:
                task.sum.tasks = 1
                if task.day is not None:
                    task.day.tasks += 1
            elif not goal.task:
                goal.task = task.id
            run, main = _Run(task.day, task.sum), True
        elif typ == "goal_round":
            run, main = _Run(day_of(when), task.sum if task else None), True
        elif typ in ("subagent", "btw"):
            name, data = f"{typ} {str(rec.get('run'))[:200]}", rec.get("data")
            if not isinstance(data, dict):
                continue
            if "requested_model" in data:
                subs[name] = _Run(day_of(when), task.sum if task else None)
            elif name in subs and (new := _new(data)) is not None:
                subs[name].usage(new)
        elif "requested_model" in rec:
            run, main = _Run(day_of(when), task.sum if task and typ not in NO_TASK else None), False
        elif typ == "event":
            if run is not None and (new := _new(rec)) is not None:
                run.usage(new)
        elif typ == "turn_end":
            # A task that was no goal took from its start to its end; a goal has its own records.
            if main and task is not None and task.goal is None and (took := _between(task.when, when)) is not None:
                for s in (task.sum, task.day):
                    if s is not None:
                        s.seconds += took - task.seconds
                task.seconds = took
        elif typ == "queue_add":
            drafts[str(rec.get("id"))] = _int(rec.get("draft"))
        elif typ == "goal":
            again = rec.get("again") is True
            goal = Goal(first_line(rec.get("goal")), when, again, task=task.id if task and again else "")
            if "id" in rec and (drafts.get(str(rec["id"])) is not None):
                goal.draft = 0 if again else drafts[str(rec["id"])]  # counted once: where it began
            report.goals.append(goal)
            if (day := day_of(when)) is not None:
                day.goals += 1
        elif typ == "goal_end" and goal is not None:
            goal.over = True
            why = rec.get("why")
            goal.why = "" if rec.get("reached") is True else _cut(why if isinstance(why, str) and why.strip() else "it stopped", MAX_WHY)
            goal.rounds, goal.tokens, goal.seconds = _int(rec.get("rounds")), _int(rec.get("tokens")), _between(goal.when, when)
            split = rec.get("split")
            if isinstance(split, dict) and all(_int(split.get(k)) is not None for k, _ in WHO):
                goal.split = {k: split[k] for k, _ in WHO} | {k: split[k] for k, _ in SOME if _int(split.get(k))}
            if goal.seconds is not None and (day := day_of(goal.when)) is not None:
                day.seconds += goal.seconds
            goal = None


def read(log_dir: Path, project: Path, conversation: Iterable[str] = ()) -> Report:
    """Everything the logs of this project hold. conversation: the ids of its
    tasks (transcript.Turn.id). Only reads twinloop's logs."""
    report, name = Report(), str(project.resolve())
    drafts: dict[str, int | None] = {}
    tasks: dict[str, _Task] = {}
    for path in _log_files(log_dir):
        _file(path, name, report, drafts, tasks)
    report.days = dict(sorted(report.days.items()))
    ids, here = set(conversation), report.here
    for id_ in ids:
        if (task := tasks.get(id_)) is not None:
            here.tasks += task.sum.tasks
            here.seconds += task.sum.seconds
            if task.sum.tokens is not None:
                here.add_tokens(task.sum.tokens)
    for goal in report.goals:
        if goal.task in ids:
            here.goals += 1
            here.seconds += goal.seconds or 0
    return report


# -- the screen -----------------------------------------------------------------------------


def minutes(seconds: float | None) -> str:
    if seconds is None:
        return f"minutes {NOT_RECORDED}"
    return f"{seconds / 60:.1f} min" if seconds < 600 else f"{round(seconds / 60):,} min"


def tokens(n: int | None) -> str:
    return f"new tokens {NOT_RECORDED}" if n is None else f"{n:,} new tokens"


def _n(n: int, what: str) -> str:
    return f"{n:,} {what}{'s' * (n != 1)}"


def _sum(s: Sum) -> str:
    return " · ".join([_n(s.tasks, "task"), _n(s.goals, "goal"), minutes(s.seconds), tokens(s.tokens)])


def _goal(goal: Goal) -> list[tuple[str, str]]:
    when = f"{goal.when:%m-%d %H:%M}" if goal.when else "?"
    if not goal.over:
        head, style = "no end in the log (it runs, or twinloop was closed)", "yellow"
    elif goal.why:
        head, style = f"✗ stopped: {goal.why}", "yellow"
    else:
        head, style = "✓ passed", "green"
    facts = [f"rounds {NOT_RECORDED}" if goal.rounds is None else _n(goal.rounds, "round"), minutes(goal.seconds), tokens(goal.tokens)]
    if goal.split is None:
        split = f"who used them: {NOT_RECORDED}"
    else:
        split = " · ".join(f"{label} {goal.split[key]:,}" for key, label in (*WHO, *SOME) if key in goal.split)
    draft = f"draft {NOT_RECORDED}" if goal.draft is None else f"draft {goal.draft:,}" + " (before the goal: not in its tokens)" * bool(goal.draft)
    return [(f"  {when}  {head}", style),
            (f"    {goal.line}" + (" (continued)" if goal.again else ""), ""),
            (f"    {' · '.join(facts)}", ""),
            (f"    {split} · {draft}", "dim")]


def lines(report: Report, everything: bool = False, today: date | None = None, command: str = ":usage") -> list[tuple[str, str]]:
    """What `:usage` prints, as (line, style). everything: every goal and
    day; else the latest GOALS goals and the last DAYS days."""
    today = today or datetime.now().astimezone().date()
    out = [("this conversation: " + (_sum(report.here) if report.here.tasks or report.here.goals else "no task yet"), "bold")]
    goals = report.goals if everything else report.goals[-GOALS:]
    days = {d: s for d, s in report.days.items() if everything or timedelta(0) <= today - d < timedelta(days=DAYS)}
    if not report.goals:
        out.append(("goals: none in the logs of this project", "bold"))
    else:
        some = len(goals) < len(report.goals)
        out.append((f"goals ({f'the latest {len(goals)} of {len(report.goals)}' if some else f'all {len(goals)}'}, oldest first):", "bold"))
        for goal in goals:
            out += _goal(goal)
    out.append(("days (all there are logs for):" if everything else f"days (the last {DAYS}):", "bold"))
    out += [(f"  {d:%Y-%m-%d}  {_sum(s)}", "") for d, s in days.items()] or [("  nothing in the logs", "dim")]
    out.append(("  new tokens: what your limits count (input, output, cache writes), not cached ones that were only read. Tasks: "
                "those that were no goals. Minutes: of tasks and goals that ended, on the day they began.", "dim"))
    if not everything and (len(goals) < len(report.goals) or len(days) < len(report.days)):
        out.append((f"  {command} all shows every goal and day", "dim"))
    return out
