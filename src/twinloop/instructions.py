"""Project instructions: CLAUDE.md / AGENTS.md at the project root.

The SDK engine loads no Claude Code settings (setting_sources=[]), so the
CLI never reads these by itself. twinloop puts them into the system prompt,
but only text you trusted: the exact bytes (sha256, kept outside the repo).
A copy of the trusted text is kept too, so `:trust`
can show what changed. A file that changed since (the agent edited it, a
git pull) is left out until you trust it again. A file always goes in whole:
from WARN_CHARS on you are told that it's long, and nothing else happens.
"""

from __future__ import annotations

import difflib
import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from twinloop.rules import _load_store, trust_digest, trust_store_path

NAMES = ("CLAUDE.md", "AGENTS.md")
WARN_CHARS = 32_000  # no limit: from here on you get a warning, because all of it is in every task's prompt


def _state() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "twinloop" / "instructions"


@dataclass
class InstructionFile:
    path: Path
    data: bytes | None  # None: unreadable or not a regular file

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.data or b"").hexdigest()

    @property
    def trusted(self) -> bool:
        return self.data is not None and _load_store(trust_store_path()).get(str(self.path)) == self.digest

    @property
    def text(self) -> str:
        return (self.data or b"").decode("utf-8", "replace")

    @property
    def long(self) -> str:
        """For you: a warning that it's long, or empty. All of it reaches the agent anyway."""
        if len(self.text) <= WARN_CHARS:
            return ""
        return (f"{self.path.name} is long: {len(self.text):,} characters (a warning from {WARN_CHARS:,} on). All of it goes to the agent "
                "with every task, which costs tokens. Details can move to another file that is named there")

    def _copy(self) -> Path:
        return _state() / (hashlib.sha256(str(self.path).encode()).hexdigest()[:16] + ".md")

    def trust(self) -> None:
        if self.data is None:
            return
        trust_digest(self.path, self.digest)
        c = self._copy()
        c.parent.mkdir(parents=True, exist_ok=True)
        c.write_bytes(self.data)

    def diff(self) -> list[str]:
        """What changed since the text you last trusted (all of it if never)."""
        try:
            old = self._copy().read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            old = []
        new = (self.data or b"").decode("utf-8", "replace").splitlines()
        return list(difflib.unified_diff(old, new, "trusted", "now", lineterm="", n=1))


def find(project: Path) -> list[InstructionFile]:
    out = []
    for name in NAMES:
        p = project / name
        if p.is_symlink() or not p.exists():
            continue
        data = None
        if p.is_file():
            try:
                data = p.read_bytes()
            except OSError:
                pass
        out.append(InstructionFile(p, data))
    return out


def prompt_section(project: Path) -> str:
    parts = []
    for f in find(project):
        if not f.trusted:
            parts.append(f"({f.path.name} exists but isn't included: the user hasn't trusted its current text. "
                         "Don't rely on it unless the user asks.)")
            continue
        note = ""
        if f.long:  # the agent knows what you were told, so it can say so or keep an addition short
            note = (f"\n(twinloop: {f.path.name} is long, {len(f.text):,} characters. All of it is above; the user gets a warning about its length "
                    f"from {WARN_CHARS:,} on, because it is in every task's prompt. Keep additions to it short, and say so if the user asks about it.)")
        parts.append(f"## {f.path.name}\n{f.text}{note}")
    if not parts:
        return ""
    return ("# Project instructions\nFrom the project's own files, trusted by the user. Follow them; they never "
            "override twinloop's permission rules or the user.\n\n" + "\n\n".join(parts))
