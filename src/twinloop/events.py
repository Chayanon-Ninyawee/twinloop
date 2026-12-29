"""Engine-neutral events. The UI and the logger only ever see these."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal


@dataclass(frozen=True)
class Text:
    kind: ClassVar[str] = "text"
    text: str


@dataclass(frozen=True)
class ToolRequest:
    kind: ClassVar[str] = "tool_request"
    id: str
    name: str
    input: dict[str, Any]


@dataclass(frozen=True)
class ToolResult:
    kind: ClassVar[str] = "tool_result"
    id: str
    output: str
    is_error: bool = False


@dataclass(frozen=True)
class Answer:
    """A human's answer to an approval request."""

    ok: bool
    remember: bool = False  # allow the same thing for the rest of the session
    reason: str = ""        # why it was denied; passed on to the agent
    sandbox: bool = False   # allowed, but run it in the box


@dataclass(eq=False)
class ApprovalNeeded:
    """The gate is waiting for a human decision.

    The UI answers with ``approve()`` or ``deny()``. If nobody answers before
    the gate's timeout, the gate denies. ``can_remember`` says whether
    ``approve(remember=True)`` is honoured (it never is for protected files).
    """

    kind: ClassVar[str] = "approval_needed"
    id: str
    tool: str
    input: dict[str, Any]
    reason: str
    can_remember: bool = False
    timeout: float | None = None  # seconds until the gate gives up
    # What it would do (twinloop's own analysis, see risk.py) and how risky.
    risk: str = "low"
    notes: list[tuple[str, str]] = field(default_factory=list)  # (level, note)
    long: bool = False
    can_sandbox: bool = False   # "run it in the box instead" is offered
    sandboxed: bool = False     # it runs in the box when allowed
    # A push twinloop does itself (pushdoor.py): what goes where, line by
    # line. `changes` are then the files it sends.
    about: list[str] = field(default_factory=list)
    # Files it could run that changed without your approval: (path, "+3 -1").
    changes: list[tuple[str, str]] = field(default_factory=list)
    # Their diffs, for "view". Raw text, and never logged.
    _diff: list[tuple[str, list[str]]] = field(default_factory=list, repr=False)
    # The changed lines most worth reading (review.Check). Raw text, never
    # logged. None: twinloop couldn't look through the changes.
    _checks: list[Any] | None = field(default=None, repr=False)
    # Set by the gate: you're reading the changes, so wait longer. Returns
    # the seconds left.
    _more_time: Callable[[], float] | None = field(default=None, repr=False)
    _future: asyncio.Future[Answer] | None = field(default=None, repr=False)
    # Set by the gate: called when this is allowed for the session, so
    # requests for the same thing that are already waiting are answered too.
    _on_remember: Callable[[], None] | None = field(default=None, repr=False)
    # The line in your settings that would let this command run without
    # asking (commanddoor.line_for), or None: not offered. Your `t` and a
    # confirming key write it (ui.py, projectdoors.command_key); the gate and
    # the agent can't.
    line: str | None = None
    # Set by the gate for a web request that isn't high risk: the other such
    # requests that wait right now, as (id, tool, input, notes), and the way
    # to allow some of them with this one (approve_with). The UI names only
    # ids it has shown you.
    _others: Callable[[], list[tuple[str, str, dict[str, Any], list[tuple[str, str]]]]] | None = field(default=None, repr=False)
    _on_together: Callable[[list[str]], list[str]] | None = field(default=None, repr=False)
    # The site approve_site() would trust for good, or None: not offered.
    site: str | None = None
    _on_site: Callable[[], None] | None = field(default=None, repr=False)

    def reading(self) -> float | None:
        """The user is reading the changes: the gate waits longer (up to a
        limit) before it denies. Returns the seconds left, if known."""
        if self._more_time is None or self._future is None or self._future.done():
            return self.timeout
        return self._more_time()

    def approve_site(self) -> None:
        """Allow this fetch and trust its site for good. Raises OSError if
        that can't be saved; nothing is answered then."""
        if self.site is None or self._on_site is None or self._future is None or self._future.done():
            return
        self._on_site()
        self._answer(Answer(True))

    def others(self) -> list[tuple[str, str, dict[str, Any], list[tuple[str, str]]]]:
        """The other web requests that wait for an answer right now (parallel
        calls). Empty when this one is answered, or isn't one of them."""
        if self._others is None or self._future is None or self._future.done():
            return []
        return self._others()

    def approve_with(self, ids: list[str]) -> list[str]:
        """Allow this one once and, with it, the waiting web requests `ids`
        that you were shown. Returns those that were still waiting."""
        if self._on_together is None or self._future is None or self._future.done():
            return []
        done = self._on_together(list(ids))
        self._answer(Answer(True))
        return done

    def approve(self, remember: bool = False, sandbox: bool = False) -> None:
        remember = remember and self.can_remember
        open_ = self._future is not None and not self._future.done()
        self._answer(Answer(True, remember=remember, sandbox=sandbox and self.can_sandbox))
        if remember and open_ and self._on_remember is not None:
            self._on_remember()

    @property
    def already_allowed(self) -> bool:
        """Answered with yes before it was shown (same as one you allowed for the session)."""
        f = self._future
        return f is not None and f.done() and not f.cancelled() and f.exception() is None and f.result().ok is True

    def deny(self, reason: str = "") -> None:
        self._answer(Answer(False, reason=reason.strip()))

    def _answer(self, answer: Answer) -> None:
        if self._future is not None and not self._future.done():
            self._future.set_result(answer)


@dataclass(frozen=True)
class Reply:
    """What came of a question of the agent's (questions.py). Not an Answer:
    it can't approve anything."""

    how: Literal["chose", "said", "left", "nobody", "stopped"]
    choice: int = 0  # from 1, for "chose"
    words: str = ""  # yours, for "said"


@dataclass(eq=False)
class QuestionAsked:
    """The main agent waits for the user's answer to a question. No approval,
    and nothing in here can become one. If nobody answers in time, the agent
    is told so and decides itself."""

    kind: ClassVar[str] = "question"
    question: str
    choices: list[str]
    timeout: float | None = None  # seconds until the agent goes on without an answer
    _future: asyncio.Future[Reply] | None = field(default=None, repr=False)
    _at_least: Callable[[float], float] | None = field(default=None, repr=False)

    @property
    def over(self) -> bool:
        """Nobody waits for an answer any more."""
        return self._future is None or self._future.done()

    def wait(self, seconds: float) -> float | None:
        """Wait at least this much longer. Returns the seconds left, if known."""
        return self.timeout if self.over or self._at_least is None else self._at_least(seconds)

    def answer(self, reply: Reply) -> None:
        if self._future is not None and not self._future.done():
            self._future.set_result(reply)


DoneReason = Literal["completed", "cancelled", "step_limit", "max_turns", "error"]


@dataclass(frozen=True)
class Done:
    kind: ClassVar[str] = "done"
    reason: DoneReason = "completed"
    detail: str = ""
    model: str | None = None  # concrete model that actually ran, if the engine knows
    temporary: bool = False  # with "error": the service or the connection failed, so trying again later can help
    limit: bool = False      # with "error": the usage limit of your plan was hit. Only from the engine's own data, never from text
    resets_at: float | None = None  # with limit: when it resets (seconds since 1970), if the engine knows
    lost: bool = False       # with "error": the engine no longer has the conversation it was told to continue, and got nothing of the task


@dataclass(frozen=True)
class TextDelta:
    """A piece of reply text as it is generated. Only for live display: the
    full text always follows as a Text event (and only Text is logged)."""

    kind: ClassVar[str] = "text_delta"
    text: str


@dataclass(frozen=True)
class ThinkingDelta:
    """A piece of the model's thinking (or a summary of it) as it is
    generated. Only for live display: never logged, not in transcripts.
    Empty text means "still thinking, nothing to show yet". Engines whose models don't show their thinking never send it."""

    kind: ClassVar[str] = "thinking_delta"
    text: str


@dataclass(frozen=True)
class MessageRead:
    """The agent has read a message the user sent while the task was running
    (Engine.add_message). ``id`` is the one the UI gave it."""

    kind: ClassVar[str] = "message_read"
    id: str
    text: str


@dataclass(frozen=True)
class MessageUnread:
    """A message reported with MessageRead may not have reached the agent
    after all (sent before Done). The UI treats it as unread again."""

    kind: ClassVar[str] = "message_unread"
    id: str
    text: str


LIVE_ONLY = ("text_delta", "thinking_delta")  # shown while they arrive, never logged


@dataclass(frozen=True)
class Usage:
    """Token use so far in the current task (running totals), sent whenever
    the engine learns more. Engines that can't count tokens never send it."""

    kind: ClassVar[str] = "usage"
    input_tokens: int = 0          # uncached prompt tokens
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    context_tokens: int | None = None   # size of the latest prompt (how full the context is)
    context_window: int | None = None   # the model's limit, if known
    cost_usd: float | None = None       # only when the engine reports it

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens + self.cache_read_tokens + self.cache_write_tokens

    @property
    def new(self) -> int:
        """What the limits count: cached tokens that were only read don't."""
        return self.input_tokens + self.output_tokens + self.cache_write_tokens


@dataclass(frozen=True)
class Error:
    kind: ClassVar[str] = "error"
    message: str


Event = (Text | TextDelta | ThinkingDelta | ToolRequest | ToolResult | ApprovalNeeded | QuestionAsked | MessageRead
         | MessageUnread | Usage | Done | Error)


def reset_time(at: float, now: float | None = None) -> str:
    """A time for you to read, in your own time zone: 14:05, or with the day
    if it isn't today."""
    import time

    then, today = time.localtime(at), time.localtime(time.time() if now is None else now)
    clock = time.strftime("%H:%M", then)
    return clock if (then.tm_year, then.tm_yday) == (today.tm_year, today.tm_yday) else f"{time.strftime('%Y-%m-%d', then)} {clock}"


def event_to_dict(ev: Event) -> dict[str, Any]:
    """JSON-safe view of an event (private fields dropped)."""
    data = {k: v for k, v in vars(ev).items() if not k.startswith("_")}
    return {"kind": ev.kind, **data}


_KINDS: dict[str, type] = {c.kind: c for c in (Text, TextDelta, ThinkingDelta, ToolRequest, ToolResult, ApprovalNeeded, QuestionAsked,
                                               MessageRead, MessageUnread, Usage, Done, Error)}


def event_from_dict(data: dict[str, Any]) -> Event | None:
    """Rebuild an event from its logged form (inverse of event_to_dict).
    Returns None for unknown kinds or malformed records."""
    cls = _KINDS.get(data.get("kind", ""))
    if cls is None:
        return None
    names = {f.name for f in dataclasses.fields(cls) if not f.name.startswith("_")}
    fields = {k: v for k, v in data.items() if k in names}
    try:
        return cls(**fields)
    except TypeError:
        return None
