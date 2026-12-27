"""A conversation's tasks as text for a model: the record that `:rewind`, a
conversation the engine lost and a side question (`:btw`) put in front of
what you say.

    transcript.Turn (what twinloop's own log holds of a task) -> body(): text with headings

- Only what twinloop itself recorded. Never an engine's storage.
- What doesn't fit in `most` characters is left out: first old outputs, then
  old tool calls, then old replies; your messages last. One tool output is at
  most MOST_OUTPUT characters.
- Every heading starts with a mark that nothing in the old text can know
  (new_mark()), so nothing there can pass for a heading.
"""

from __future__ import annotations

import secrets

from twinloop.events import Done, Error, MessageRead, QuestionAsked, Text, ToolRequest, ToolResult
from twinloop.transcript import Turn

MOST_TEXT = 200_000    # characters of the conversation that go to the model
MOST_OUTPUT = 3000     # of one tool output in it
MOST_AGAIN = 300       # of a task's first message, where only what came later is told


def new_mark() -> str:
    return secrets.token_hex(4)


def parts(turn: Turn, start: int = 0, output: int = MOST_OUTPUT) -> list[tuple[int, str, str]]:
    """(needed from which level on, who, text). start: only what came after
    that many of its events, for someone who has the rest."""
    from twinloop.render import summarize_input

    if start:
        task = " ".join(turn.task.split())
        out = [(0, "twinloop", "the task went on that began with: " + (task if len(task) <= MOST_AGAIN else task[:MOST_AGAIN] + " …"))]
    else:
        out = [(0, "the user", turn.task)]
    for ev in turn.events[start:]:
        match ev:
            case MessageRead():
                out.append((0, "the user, while you worked", ev.text))
            case Text():
                out.append((1, "you", ev.text))
            case QuestionAsked():
                out.append((1, "you asked", "\n".join(map(str, [ev.question, *ev.choices]))))
            case ToolRequest():
                out.append((2, "you used a tool", f"{ev.name} {summarize_input(ev.name, ev.input, 2000)}"))
            case ToolResult():
                text = str(ev.output)
                more = f"\n[... {len(text) - output} more characters]" if len(text) > output else ""
                out.append((3, "its output" + (" (it failed)" if ev.is_error else ""), text[:output] + more))
            case Error():
                out.append((1, "error", ev.message))
            case Done() if ev.reason != "completed":
                out.append((0, "twinloop", f"the task ended: {ev.reason}"))
    return out


def body(turns: list[Turn], mark: str, most: int = MOST_TEXT, seen: dict[str, int] | None = None, who: dict[str, str] | None = None,
         output: int = MOST_OUTPUT) -> str:
    """The tasks as text, in at most about `most` characters. seen: how many
    events of a task (by its id) the reader has already: only the rest of it
    is told. output: characters of one tool output. who: other words for a speaker, for a reader who isn't the agent
    whose tasks these are."""
    seen, who = seen or {}, who or {}

    def text(turn: Turn, level: int) -> str:
        found = parts(turn, seen.get(turn.id, 0), output)
        left = sum(need > level for need, _, _ in found)
        return "\n".join([*(f"[{mark}] {who.get(name, name)}:\n{said}" for need, name, said in found if need <= level),
                          *([f"[{mark}] twinloop: {left} more replies, tool calls or outputs of this task are left out"] if left else [])])

    if not turns:
        return ""
    said = [text(t, 0) for t in turns]
    room = most - sum(map(len, said))
    gone: set[int] = set()
    for i in range(1, len(turns)):  # the first message often says what it's all about
        if room >= 0:
            break
        gone.add(i)
        room += len(said[i])
    for level in (3, 2, 1):
        for i in reversed(range(len(turns))):
            if i in gone or len(said[i]) != len(text(turns[i], 0)):
                continue
            if (more := len(new := text(turns[i], level)) - len(said[i])) <= room:
                said[i], room = new, room - more
            else:
                break  # not an older one in more detail than a newer one
    missing = [f"[{mark}] twinloop: {len(gone)} earlier messages of the user are left out here, there was no room"] if gone else []
    return "\n\n".join([said[0], *missing, *(s for i, s in enumerate(said) if i and i not in gone)])
