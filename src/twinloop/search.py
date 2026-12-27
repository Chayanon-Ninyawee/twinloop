"""Search earlier conversations of a project (`:search`), in twinloop's own
logs only. No model, and only ui.py uses it: the agent has no tool for it,
and what is found never goes to an engine.

Searched: your messages, the agent's replies and questions, and what its
tools were asked to do (commands, paths). Not the tools' output.

Everything in here is old text of anyone: what search() and to_read() return
is safe to print.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from twinloop.events import MessageRead, QuestionAsked, Text, ToolRequest
from twinloop.folds import Fold, Folds
from twinloop.policy_paths import shown
from twinloop.runs import EARLIER, Run
from twinloop.transcript import Turn, _log_files, _records, ended_tasks

# These three are the values in use: yours from [search] in your own config
# (limits.SearchConfig, set by use() before each search), or these.
MOST = 10          # conversations listed
MOST_LINES = 3     # matching lines of each
MOST_CHARS = 160   # of a line
MOST_ENTRIES = 3000          # of a conversation you read
MOST_TO_READ = 20_000_000    # characters of it
WEIGHT = {"you": 3.0, "agent": 2.0, "tool": 1.0}  # who said it


@dataclass
class Found:
    conversation_id: str
    engine: str
    first: str = ""  # your first message, in one line
    when: datetime | None = None  # its latest task ended
    tasks: int = 0
    matched: int = 0  # how many of the words it has
    lines: list[tuple[str, str]] = field(default_factory=list)  # (who, line), as they came
    query: tuple[str, ...] = ()

    @property
    def date(self) -> str:
        return f"{self.when:%Y-%m-%d %H:%M}" if self.when else "date unknown"


def _normal(text: str) -> str:
    return text if text.isascii() else unicodedata.normalize("NFC", text)


def words(query: str) -> list[str]:
    """The words of a query, each once; "a few in quotes" count as one."""
    found = [" ".join((quoted or word).split()) for quoted, word in re.findall(r'"([^"]*)"|([^\s"]+)', _normal(query))]
    return list({w.lower(): w for w in found if w}.values())


class _Pattern:
    def __init__(self, words: list[str]):
        each = [r"\s+".join(map(re.escape, w.split())) for w in words]
        self.any = re.compile("|".join(each), re.I)
        self.each = [re.compile(e, re.I) for e in each]
        self.whole = [re.compile(rf"(?<!\w)(?:{e})(?!\w)", re.I) for e in each]

    def count(self, text: str) -> int:
        """How many of the words are in it."""
        return sum(p.search(text) is not None for p in self.each)


def _parts(turn: Turn) -> Iterator[tuple[str, str]]:
    from twinloop.render import summarize_input

    yield "you", turn.task
    for ev in turn.events:
        match ev:
            case MessageRead():
                yield "you", str(ev.text)
            case Text():
                yield "agent", str(ev.text)
            case QuestionAsked():
                yield "agent", "\n".join(map(str, [ev.question, *ev.choices]))
            case ToolRequest() if isinstance(ev.input, dict):
                yield "tool", f"{ev.name} {summarize_input(ev.name, ev.input, 2000)}"


def use(cfg: Any) -> None:
    """Your limits (limits.SearchConfig) count from now on. ui.py calls this
    before each search: nothing else may import this module."""
    global MOST, MOST_LINES, MOST_CHARS
    MOST, MOST_LINES, MOST_CHARS = cfg.results, cfg.lines, cfg.line_chars


def _one_line(text: str, at: int = 0) -> str:
    """Safe to print, around the character `at` if it's too long."""
    start = max(0, at - MOST_CHARS // 3) if len(text) > MOST_CHARS else 0
    part = text[start:start + MOST_CHARS]
    return "…" * (start > 0) + shown(" ".join(part.split())) + "…" * (start + MOST_CHARS < len(text))


class _Tally:
    """What one conversation has of the words."""

    def __init__(self, found: Found, pattern: _Pattern):
        self.found, self.pattern = found, pattern
        self.best = [0.0] * len(pattern.each)  # by word: who said it, and whether as a whole word
        self.hits = [0] * len(pattern.each)
        self.together = 0  # most words in one line
        self.lines: list[tuple[tuple[float, ...], int, str, str]] = []
        self.seen = 0

    def add(self, turn: Turn) -> None:
        for who, text in _parts(turn):
            text = _normal(text)
            if self.pattern.any.search(text) is None:
                continue
            for line in text.splitlines():
                if (first := self.pattern.any.search(line)) is not None:
                    self._line(who, line, first.start())

    def _line(self, who: str, line: str, at: int) -> None:
        value = 0.0
        distinct = 0
        for i, (some, whole) in enumerate(zip(self.pattern.each, self.pattern.whole)):
            if not (n := len(some.findall(line))):
                continue
            worth = WEIGHT[who] * (1.5 if whole.search(line) else 1.0)
            self.best[i], self.hits[i] = max(self.best[i], worth), self.hits[i] + n
            distinct, value = distinct + 1, value + worth
        self.together = max(self.together, distinct)
        self.seen += 1
        text = _one_line(line, at)
        if all(text != t for *_, t in self.lines):
            self.lines.append(((-distinct, -value, self.seen), self.seen, who, text))
            self.lines = sorted(self.lines)[:MOST_LINES]

    def done(self) -> Found:
        self.found.matched = sum(n > 0 for n in self.hits)
        self.found.lines = [(who, text) for _, _, who, text in sorted(self.lines, key=lambda x: x[1])]
        return self.found

    @property
    def score(self) -> float:
        """More for your words, whole words and words in one line; a little for how often."""
        return sum(self.best) + sum(0.5 * math.log1p(n) for n in self.hits) + 3 * self.together / len(self.hits)


def _time(rec: dict[str, Any]) -> datetime | None:
    try:
        return datetime.fromisoformat(str(rec.get("ts"))).astimezone()
    except (ValueError, OverflowError, OSError):
        return None


def search(log_dir: Path, project: Path, words: list[str], current: str | None = None) -> list[Found]:
    """The conversations of this project with these words, best first. If some
    have all of the words, only those. current: the one to leave out."""
    pattern, where = _Pattern(words), str(project.resolve())
    all_: dict[tuple[str, str], _Tally] = {}
    for path in _log_files(log_dir):
        start = next(_records(path), None)  # so the logs of other projects aren't read
        if start is None or start.get("type") != "start" or start.get("project") != where:
            continue
        tasks: list[tuple[_Tally, Turn]] = []
        for rec, turn in ended_tasks(path, skip=("tool_result", "usage")):
            id_, engine = rec.get("conversation_id"), str(rec.get("engine", ""))
            if not id_ or id_ == current:
                continue
            tally = all_.setdefault((engine, str(id_)), _Tally(Found(str(id_), engine, query=tuple(words)), pattern))
            tally.found.when = _time(rec) or tally.found.when
            if not (tasks and tasks[-1][1] is turn):  # a goal's next round
                tasks.append((tally, turn))
        for tally, turn in tasks:
            tally.found.tasks += 1
            tally.found.first = tally.found.first or _one_line(turn.task.strip())
            tally.add(turn)
    hits = [t for t in all_.values() if any(t.hits)]
    for t in hits:
        t.done()
    hits.sort(key=lambda t: (t.found.matched, t.score, t.found.when.timestamp() if t.found.when else 0.0), reverse=True)
    if hits and hits[0].found.matched == len(words):
        hits = [t for t in hits if t.found.matched == len(words)]
    return [t.found for t in hits]


def to_read(found: Found, turns: list[Turn]) -> tuple[Run, Fold]:
    """The conversation for the viewer, and the entry to start at."""
    from twinloop.render import with_pictures

    run = Run(f"conversation of {found.date}", turns[0].task)
    run.folds = Folds(MOST_TO_READ, MOST_ENTRIES)
    first: Fold | None = None

    def you(text: str, labels: list[str]) -> None:
        nonlocal first
        fold = run.folds.add("you", with_pictures(text, labels), note="", expand=True)
        first = first or fold

    with run:
        for turn in turns:
            you(turn.task, turn.pictures.get("", []))
            for ev in turn.events:
                if isinstance(ev, MessageRead):
                    you(ev.text, turn.pictures.get(ev.id, []))
                elif isinstance(ev, QuestionAsked):
                    run.folds.add("asks", "\n".join([ev.question, *ev.choices]), note="", expand=True)
                else:
                    run.event(ev)
    run.how = EARLIER
    if first not in run.folds.items:
        run.task = f"only its end, it's very long · {run.task}"
    pattern = _Pattern(list(found.query))
    return run, max(run.folds.items, key=lambda f: pattern.count(_normal(f"{f.title}\n{f.text}" if f.expand else f.title)))
