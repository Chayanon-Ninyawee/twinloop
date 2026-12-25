"""How the things you must tell apart at a glance are drawn: your messages,
the ones the agent hasn't read, and what is selected.

Each has a background and a text color of its own, so it reads the same on
light and dark terminals. With NO_COLOR it's reverse video. The words and
marks next to it ("you", "queued", ">", "[ ]") say the same without either.
Nothing else that twinloop prints may have a background.
"""

from __future__ import annotations

import os

BLOCKS = {  # text, background, more, and what it is with NO_COLOR
    "mine": ("#ffffff", "#005f87", "bold", "bold reverse"),
    "queued": ("#d0d0d0", "#444444", "", "dim reverse"),
    "selected": ("#ffffff", "#5f5f87", "bold", "bold reverse"),
}


def no_color() -> bool:
    return bool(os.environ.get("NO_COLOR"))


def for_rich(what: str) -> str:
    text, back, more, plain = BLOCKS[what]
    return plain if no_color() else f"{more} {text} on {back}".strip()


def for_prompt(what: str) -> str:
    """The same for prompt_toolkit."""
    text, back, more, plain = BLOCKS[what]
    return plain if no_color() else f"{more} {text} bg:{back}".strip()
