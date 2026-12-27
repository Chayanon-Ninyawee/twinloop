"""Limits you can set in your own config (`~/.config/twinloop/config.toml`).

    [undo]        keep_days, keep_runs, run_gib, project_gib   (undo.py)
    [drop]        max_files, max_gib                           (drop.py)
    [search]      results, lines, line_chars                   (SearchConfig here)
    [subagents]   minutes, answer_chars, next to the others    (subagents.py)
    [skills]      hints, hint_after_tasks                      (SkillsConfig here)
    [btw]         model                                        (BtwConfig here)

Each has the default it had as a fixed number, so nothing changes without a
line of yours. Only that file is read for them: a project's files have no
such tables (projectfile.py reads [permissions] and [doors] and nothing
else), so a repository can't raise a limit.

numbers() checks one table: a wrong value is a ValueError that names the
table, the setting, what was written and what is allowed, and twinloop
doesn't start with it (cli.amain; `:config user` says so when you close the
file). Limits.use() puts the values where the code reads them: the modules'
own names (undo.KEEP_DAYS ...), which messages show too. So the value in
use is the one a message names.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, NamedTuple


class Number(NamedTuple):
    name: str
    default: float
    low: float
    high: float
    whole: bool = True


def allowed(n: Number) -> str:
    return f"a {'whole number' if n.whole else 'number'} from {n.low:,g} to {n.high:,g}"


def numbers(table: str, data: Any, source: str, known: tuple[Number, ...], others: tuple[str, ...] = ()) -> dict[str, Any]:
    """The values of these settings in one table of the config, checked.
    others: names in the table that someone else checks."""
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ValueError(f"{source}: [{table}] must be a table")
    if unknown := set(data) - {n.name for n in known} - set(others):
        raise ValueError(f"{source}: unknown {table} setting(s): {', '.join(sorted(unknown))} "
                         f"(there {'are' if len(known) != 1 else 'is'}: {', '.join(n.name for n in known)})")
    out: dict[str, Any] = {}
    for n in known:
        v = data.get(n.name, n.default)
        ok = isinstance(v, int if n.whole else (int, float)) and not isinstance(v, bool) and n.low <= v <= n.high
        if not ok:
            written = f'"{v}"' if isinstance(v, str) else str(v).lower() if isinstance(v, bool) else str(v)
            raise ValueError(f"{source}: [{table}] {n.name} = {written[:60]}: it must be {allowed(n)} (default {n.default:,g})")
        out[n.name] = v
    return out


def gib(size: float) -> str:
    """Bytes as the GiB you would write in the config."""
    return f"{size / (1 << 30):,.3g} GiB"


@dataclass(frozen=True)
class SearchConfig:
    """[search] in the user config. A project file can't set any of it. It's
    here because only ui.py may import search.py (the agent has no way to
    it): `:search` hands this to search.use() itself."""

    results: int = 10       # conversations listed
    lines: int = 3          # matching lines shown of each
    line_chars: int = 160   # characters of such a line

    @classmethod
    def parse(cls, data: Any, source: str) -> SearchConfig:
        return cls(**numbers("search", data, source, (Number("results", 10, 1, 1000), Number("lines", 3, 1, 100),
                                                      Number("line_chars", 160, 20, 10_000))))


@dataclass(frozen=True)
class SkillsConfig:
    """[skills] in the user config. A project file can't set any of it. The
    Repl reads it (`skill_config`): with hints off the agent gets neither the
    hint after a task with a loaded skill (skills.hint) nor the one for
    commands that come again (skill_hints.py); `:skill suggest` still lists."""

    hints: bool = True          # both hints for the agent
    hint_after_tasks: int = 3   # a sequence of commands counts from this many tasks on (skill_hints.MIN_TASKS)

    @classmethod
    def parse(cls, data: Any, source: str) -> SkillsConfig:
        if isinstance(data, dict) and (unknown := set(data) - {"hints", "hint_after_tasks"}):
            raise ValueError(f"{source}: unknown skills setting(s): {', '.join(sorted(unknown))} (there are: hints, hint_after_tasks)")
        got = numbers("skills", data, source, (Number("hint_after_tasks", 3, 2, 1000),), others=("hints",))
        hints = (data or {}).get("hints", True)
        if not isinstance(hints, bool):
            written = f'"{hints}"' if isinstance(hints, str) else str(hints)
            raise ValueError(f"{source}: [skills] hints = {written[:60]}: it must be true or false (default true)")
        return cls(hints, **got)


@dataclass(frozen=True)
class BtwConfig:
    """[btw] in the user config. A project file can't set any of it. It's
    here because only ui.py may use btw.py (the agent has no way to it): the
    Repl reads it (`btw_model`)."""

    model: str = ""   # for side questions (`:btw`); empty: the model the main agent uses

    @classmethod
    def parse(cls, data: Any, source: str) -> BtwConfig:
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise ValueError(f"{source}: [btw] must be a table")
        if unknown := set(data) - {"model"}:
            raise ValueError(f"{source}: unknown btw setting(s): {', '.join(sorted(unknown))} (there is: model)")
        model = data.get("model", "")
        if not isinstance(model, str):
            raise ValueError(f"{source}: [btw] model = {str(model).lower() if isinstance(model, bool) else str(model)[:60]}: it must be a model name "
                             'in quotes (default "": the model the main agent uses)')
        return cls(model.strip())


@dataclass(frozen=True)
class Limits:
    undo: Any
    drop: Any
    search: SearchConfig
    skills: SkillsConfig = SkillsConfig()
    btw: BtwConfig = BtwConfig()

    def use(self) -> None:
        """[undo] and [drop] count from now on. [search], [skills] and [btw]
        are for the Repl (`search_limits`, `skill_config`, `btw_model`)."""
        from twinloop import drop, undo

        undo.use(self.undo)
        drop.use(self.drop)


def load(settings: dict[str, Any], source: str) -> Limits:
    """[undo], [drop], [search], [skills] and [btw] of your config. ValueError: a wrong value."""
    from twinloop.drop import DropConfig
    from twinloop.undo import UndoConfig

    return Limits(UndoConfig.parse(settings.get("undo"), source), DropConfig.parse(settings.get("drop"), source),
                  SearchConfig.parse(settings.get("search"), source), SkillsConfig.parse(settings.get("skills"), source),
                  BtwConfig.parse(settings.get("btw"), source))
