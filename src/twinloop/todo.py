"""The main agent's short task list for longer work, which you see too.

    main agent -> gate.check(Todo) -> gate.use -> TodoList.run -> the live line, :todo, Ctrl+O
                    <- text: where it stands                   \\-> the log -> load() when you continue

- Only for watching: nothing is decided by it. A goal's report shows what is
  still open, and that never makes a goal reached or not reached.
- It lives here and not in the conversation, so a compaction can't lose it; the
  agent gets it again with the next task after one (note()).
- Only the main agent's gate has it (set by the CLI).
- The text of an item is a model's: every way out of here for you goes through shown().
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from twinloop.openbox import Answer
from twinloop.policy_paths import shown

TOOL = "Todo"
MOST = 30        # items
MAX_TEXT = 200   # characters of one
OPEN, DOING, DONE = "open", "doing", "done"
MARKS = {OPEN: "☐", DOING: "▸", DONE: "✓"}
Items = list[dict[str, str]]  # {"text", "state"}

ABOUT = (
    "Your task list, which the user sees while you work. Use it for longer work, with three steps or more, and not for a question or a small "
    "change. Send the whole list each time, because it replaces the one before. "
    f"It holds at most {MOST} items, in the order you do them. Each item has a short text and a state. The text is plain, on one line, and at "
    f"most {MAX_TEXT} characters long. The state is {OPEN}, {DOING} or {DONE}. At most one item is {DOING}, and it is what you work on now. "
    f"Update the list when you start or finish a step, in the same turn as your next action. Mark a step {DONE} only when it really is, and add "
    "steps you find on the way. "
    "An empty list removes it, and a call without items gives you the list as it is. The list stays when the conversation is compacted or "
    "continued later. It is only for overview. It approves nothing, and doesn't decide whether a goal is reached."
)


def problem(tool_input: Any) -> str | None:
    """What is wrong with the input of a call, or None."""
    if not isinstance(tool_input, dict) or not set(tool_input) <= {"items"}:
        return "give one input: items, a list (or none, to see the list)"
    if "items" not in tool_input:
        return None
    items = tool_input["items"]
    if not isinstance(items, list) or len(items) > MOST:
        return f"items must be a list of at most {MOST}"
    for n, item in enumerate(items, 1):
        if not isinstance(item, dict) or set(item) != {"text", "state"}:
            return f"item {n} must have a text and a state, and nothing else"
        if not isinstance(item["text"], str) or not item["text"].strip():
            return f"the text of item {n} must be a text, and not empty"
        if len(item["text"]) > MAX_TEXT:
            return f"the text of item {n} may have at most {MAX_TEXT} characters"
        if item["state"] not in (OPEN, DOING, DONE):
            return f"the state of item {n} must be {OPEN}, {DOING} or {DONE}"
    if sum(i["state"] == DOING for i in items) > 1:
        return f"only one item can be {DOING}"
    return None


def at(items: Items) -> int:
    """The current step, from 1: the one it works on, else the first open one. 0: all are done."""
    for state in (DOING, OPEN):
        for n, item in enumerate(items, 1):
            if item["state"] == state:
                return n
    return 0


def step(items: Items) -> str:
    """`3 of 7: write the tests`, or empty if nothing is open. Safe to show."""
    n = at(items)
    return f"{n} of {len(items)}: {shown(items[n - 1]['text'])}" if n else ""


def count(items: Items) -> str:
    return f"{sum(i['state'] == DONE for i in items)} of {len(items)} done"


def brief(tool_input: Any) -> str | None:
    """A call in one line, safe to show. None: it's no proper call."""
    if problem(tool_input):
        return None
    if "items" not in tool_input:
        return "looks at the list"
    items = _tidy(tool_input["items"])
    return step(items) or (count(items) if items else "removes the list")


def _tidy(items: Items) -> Items:
    return [{"text": " ".join(i["text"].split()), "state": i["state"]} for i in items]


class TodoList:
    """Belongs to the main agent's gate."""

    def __init__(self, gate: Any):
        self.gate = gate
        self.items: Items = []
        self.changed: Callable[[], None] = lambda: None  # the screen follows (set by the Repl)
        self.tell = False  # the agent may not know the list any more: note() goes with its next task

    def spec(self) -> tuple[str, str, dict[str, Any], bool]:
        """Like workshop.SPECS."""
        item = {"type": "object", "required": ["text", "state"], "additionalProperties": False,
                "properties": {"text": {"type": "string", "maxLength": MAX_TEXT}, "state": {"type": "string", "enum": [OPEN, DOING, DONE]}}}
        return (TOOL, ABOUT, {"type": "object", "additionalProperties": False,
                              "properties": {"items": {"type": "array", "maxItems": MOST, "items": item}}}, False)

    async def run(self, tool_input: dict[str, Any], emit: Callable[[Any], Awaitable[None]] | None = None) -> Answer:
        """Only gate.use() calls this, for a call that check() allowed."""
        if why := problem(tool_input):
            return Answer(f"The list is as it was: {why}", True)
        if "items" not in tool_input:
            return Answer(self.text() or "The list is empty.", False)
        self._set(_tidy(tool_input["items"]))
        if not self.items:
            return Answer("The list is empty now.", False)
        now = step(self.items)
        return Answer(count(self.items) + (f" · now {now}" if now else ""), False)

    def _set(self, items: Items) -> None:
        self.items = items
        if self.gate.log:
            self.gate.log.write("todo", {"items": items})
        self.changed()

    def clear(self) -> None:
        """A new conversation. Its log record is "reset"."""
        self.items, self.tell = [], False
        self.changed()

    def restore(self, items: Items) -> None:
        """You continue a conversation. Logged again: this log is now the latest that has it."""
        if items:
            self._set(items)
            self.tell = True

    # -- in words

    def step(self) -> str:
        return step(self.items)

    def rows(self, open_only: bool = False) -> list[tuple[str, str]]:
        """(mark and number, text) of each item, safe to show."""
        return [(f"{MARKS[i['state']]} {n:>2}", shown(i["text"])) for n, i in enumerate(self.items, 1) if not (open_only and i["state"] == DONE)]

    def text(self) -> str:
        return "\n".join(f"{n}. [{i['state']}] {shown(i['text'])}" for n, i in enumerate(self.items, 1))

    def note(self) -> str:
        """For the agent, once, when it may have lost the list. Empty: nothing to say."""
        if not self.tell:
            return ""
        self.tell = False
        return f"twinloop: your task list ({TOOL}), as you left it:\n{self.text()}" if at(self.items) else ""


def load(log_dir: Path, conversation_id: str) -> Items:
    """The latest list of a conversation, from twinloop's own logs. A list
    belongs to the conversation its task ended in; one that changed after
    that, in a task that never ended, to the one that went on."""
    from twinloop.transcript import _log_files, _records

    found: Items = []
    for path in _log_files(log_dir):
        here: Any = None  # the conversation, once known
        items: Items | None = None  # None: this file doesn't say
        for rec in _records(path):
            match rec.get("type"):
                case "todo":
                    said = {"items": rec.get("items")}
                    items = _tidy(said["items"]) if problem(said) is None else []
                case "reset":
                    here, items = None, None
                case "resume" | "turn_end":
                    here = rec.get("conversation_id")
                case _:
                    continue
            if items is not None and here == conversation_id:
                found = items
    return found
