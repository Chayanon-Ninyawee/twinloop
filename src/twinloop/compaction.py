"""Earlier auto-compaction, engine-independent.

After a task, if the context is past the threshold (compact_at_tokens,
default 200k, or compact_at of the model's window, whichever is lower),
the Repl:
1. runs a short memory checkpoint task (the agent saves anything lasting),
2. calls engine.compact(KEEP), the engine's own compaction,
3. adds the "session pins" (your own messages of this conversation,
   verbatim, built here without a model) in front of the next task, because
   summaries drop explicit rules.

[context] in the user config:
    compact_at_tokens = 200000
    compact_at = 0.8
    auto = true
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

PINS_MAX = 12000  # characters of your messages carried across a compaction


@dataclass(frozen=True)
class ContextConfig:
    compact_at_tokens: int = 200_000
    compact_at: float = 0.8
    auto: bool = True

    @classmethod
    def parse(cls, data: Any, source: str) -> "ContextConfig":
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise ValueError(f"{source}: [context] must be a table")
        unknown = set(data) - {"compact_at_tokens", "compact_at", "auto"}
        if unknown:
            raise ValueError(f"{source}: unknown context setting(s): {', '.join(sorted(unknown))}")
        tokens = data.get("compact_at_tokens", 200_000)
        if not isinstance(tokens, int) or isinstance(tokens, bool) or tokens < 20_000:
            raise ValueError(f"{source}: context.compact_at_tokens must be a whole number, at least 20000")
        frac = data.get("compact_at", 0.8)
        if not isinstance(frac, (int, float)) or isinstance(frac, bool) or not 0.1 <= frac <= 0.95:
            raise ValueError(f"{source}: context.compact_at must be between 0.1 and 0.95")
        auto = data.get("auto", True)
        if not isinstance(auto, bool):
            raise ValueError(f"{source}: context.auto must be true or false")
        return cls(tokens, float(frac), auto)

    def threshold(self, window: int | None) -> int:
        if window:
            return min(self.compact_at_tokens, int(window * self.compact_at))
        return self.compact_at_tokens

    def due(self, context_tokens: int | None, window: int | None) -> bool:
        return self.auto and context_tokens is not None and context_tokens >= self.threshold(window)


CHECKPOINT = (
    "twinloop: the conversation is about to be compacted (summarized). Before that, save anything lasting from it "
    "to memory: decisions and why, facts you verified, corrections from the user, conventions. Fix notes you found "
    "wrong. Only memory files; no other actions. Keep it brief, and reply with one short line."
)
CHECKPOINT_NO_MEMORY = None  # without memory there is no checkpoint

KEEP = ("Keep every instruction, constraint and preference the user stated, verbatim where possible, and the "
        "current state of the work: what's done, what's left, open decisions.")


def pins(tasks: list[str]) -> str:
    """Your messages of this conversation, verbatim: the first one and as
    many of the latest as fit in PINS_MAX."""
    tasks = [t.strip() for t in tasks if t.strip()]
    if not tasks:
        return ""
    keep: list[str] = []
    used = len(tasks[0])
    for t in reversed(tasks[1:]):
        if used + len(t) > PINS_MAX:
            break
        keep.append(t)
        used += len(t)
    keep.reverse()
    first = tasks[0][:PINS_MAX]
    skipped = len(tasks) - 1 - len(keep)
    body = [f"[1] {first}"]
    if skipped:
        body.append(f"(… {skipped} earlier message{'s' * (skipped != 1)} left out …)")
    body += [f"[{len(tasks) - len(keep) + i + 1}] {t}" for i, t in enumerate(keep)]
    return ("twinloop: the conversation was just compacted. These are the user's own messages so far, verbatim; "
            "their instructions and constraints still apply:\n" + "\n\n".join(body))
