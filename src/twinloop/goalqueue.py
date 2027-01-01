"""The list of goals (`:goal`): one goal, or several, one after another, while you're away.

    you: :goal ...   -> nothing runs: it starts, in this conversation
                     -> something runs, or goals wait: it waits its turn (:goal continue works on them)
         -> goal 1 (goal.py) -> passed: its work comes out, with its own :undo -> goal 2 ...
                             -> failed, or needs you: the list stops, or (your setting) its work is
                                set aside (aside.py) and goal 2 starts from your project as it is

- Each goal has its own check and frozen files (goal.py). One without a check isn't listed.
- A goal that starts when you type it runs in the conversation you're in. One that starts
  after another gets a conversation of its own, and its memory notes leave the box
  only with its work: the next goal and your project get nothing of one that failed.
- The list is kept next to the box, where the agent can't reach it. Nothing
  the agent says or writes is read here. Only ui.py calls these, with
  what you typed, and only `:goal <text>` and `:goal continue` start anything.
- What a passed goal leaves behind (files that wait for your yes, conflicts)
  is set aside too, and `:waiting` goes through it.
- What each goal made: when its commits come out of the box, the branch and
  the commits are noted with it (`note_made`), from what twinloop itself
  brought out (`box_git.came_out`). `branches.json` beside the list says which
  branches twinloop made itself and every place it set them to. `:goal` shows
  for each whether its work is in the project's main branch (mainline.py);
  `:goal merged <n>` is how you say so yourself. All of it is only shown.
- Catching up (catchup.py): before each goal that starts, the unmerged
  branches of the goals before it are rebuilt on the project's main branch
  if that moved. `:goal catch up` does it when you say so.
- One branch per topic (topics.py): a goal's agent is told the unmerged goals
  before it, and `:goal` shows "continues N" or "on its own" for each goal,
  found from the branch its commits came out on.
- Worked again (again.py): when a finished goal's commits no longer fit on
  the moved main branch and the agent can't resolve it, that goal is opened
  again on the new base, and `:goal` shows it as such.
- Together (together.py): when the unmerged goals are on more than one
  branch, all of it is tested as a whole after a goal's own check, and the
  version that passed is the branch twinloop/together.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import time
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

from twinloop import again, aside, box_git, catchup, mainline, together, topics
from twinloop.policy_paths import shown

WAITING, RUNNING, PASSED, FAILED, NEEDS_YOU, STOPPED = "not started", "running", "passed", "failed", "needs you", "stopped"
OUT, DROPPED = "out", "dropped"  # you brought its unfinished work out, or threw it away
EARLIER = "earlier"  # no goal: what was still in the box when the queue started
UNFINISHED = (FAILED, NEEDS_YOU, STOPPED)
MARKS = {PASSED: ("✓", "green"), FAILED: ("✗", "red"), NEEDS_YOU: ("?", "yellow"), STOPPED: ("■", "yellow"), RUNNING: ("▶", "bold")}
ENGINE_FAILED = "the agent stopped with an error"  # as goal.py says it


@dataclass
class Item:
    id: str
    goal: str
    check: str
    freeze: list[str] = field(default_factory=list)
    state: str = WAITING
    why: str = ""
    held: list[str] = field(default_factory=list)  # what stayed behind when it passed
    also: list[str] = field(default_factory=list)  # as in goal.Saved, for work that was set aside
    told: int = 0
    show: list[str] = field(default_factory=list)  # your commands whose real output the report shows, once the check passed
    # What it made, as twinloop brought it out: {"branch", "old" (None: the branch was made), "new", "commits" (oldest first), "at"}.
    made: list[dict] = field(default_factory=list)
    waits: dict[str, str] = field(default_factory=dict)  # branch -> its commit in the box that didn't come out yet
    merged: str = ""                                     # "you": you said its work is merged (:goal merged)
    where: dict = field(default_factory=dict)            # what mainline.where() last found: {"key", "parts": {branch: [state, in main, of]}}
    again: dict = field(default_factory=dict)            # it was worked again on a moved main branch (again.note): how that ended, and why


def _item(data: Any) -> Item:
    texts = {k: str(data.get(k, "")) for k in ("id", "goal", "check", "why")}
    lists = {k: [str(x) for x in data.get(k, [])] for k in ("freeze", "held", "also", "show")}
    if not texts["id"].isalnum():
        raise ValueError("no id")
    return Item(**texts, **lists, state=str(data.get("state") or WAITING), told=int(data.get("told", 0)), made=_made(data.get("made")),
                waits={str(k): str(v) for k, v in _dict(data.get("waits")).items() if box_git.SHA.fullmatch(str(v))},
                merged="you" if data.get("merged") == "you" else "", where=_dict(data.get("where")), again=_dict(data.get("again")))


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _branch(name: Any) -> bool:
    return isinstance(name, str) and f"refs/heads/{name}" in box_git.branches_named([f"refs/heads/{name}"])


def _made(value: Any) -> list[dict]:
    """Only entries as note_made() writes them: a damaged one is left out."""
    out = []
    for e in value if isinstance(value, list) else []:
        if not isinstance(e, dict):
            continue
        branch, old, new, commits = e.get("branch"), e.get("old"), e.get("new"), e.get("commits")
        if (_branch(branch) and isinstance(new, str) and box_git.SHA.fullmatch(new)
                and (old is None or isinstance(old, str) and box_git.SHA.fullmatch(old))
                and isinstance(commits, list) and all(isinstance(c, str) and box_git.SHA.fullmatch(c) for c in commits)):
            out.append({"branch": branch, "old": old, "new": new, "commits": list(commits), "at": int(e.get("at") or 0)})
            if isinstance(e.get("in"), str) and box_git.SHA.fullmatch(e["in"]):  # twinloop found these commits in the base at that commit (catchup.py)
                out[-1]["in"] = e["in"]
    return out


def load(folder: Path) -> list[Item]:
    """In order. Work that was set aside is always listed, even if the list is damaged."""
    items: list[Item] = []
    try:
        for data in json.loads((folder / "queue.json").read_text()):
            items.append(_item(data))
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    known = {i.id for i in items}
    for key in aside.every(folder):
        if key not in known:
            about = {k: v for k, v in aside.info(folder, key).items() if k in {f.name for f in fields(Item)}}
            try:
                items.append(_item({**about, "id": key}))
            except (ValueError, TypeError):
                items.append(Item(key, "(twinloop lost the text of this goal)", "", state=FAILED))
    return items


def save(folder: Path, items: list[Item]) -> None:
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = folder / "queue.json.tmp"
    tmp.write_text(json.dumps([asdict(i) for i in items]))
    os.replace(tmp, folder / "queue.json")


# -- what each goal made -------------------------------------------------------------------

MOST_TIPS = 200


def own_branches(folder: Path) -> dict[str, dict]:
    """branch -> {"own": twinloop made it itself, "tips": every commit twinloop set it to, the newest last}. From catching
    up (catchup.py) also "moved": the branch its work was rebuilt on, and "left": the base for which you took a rebuild back."""
    try:
        data = json.loads((folder / "branches.json").read_text())
    except (OSError, ValueError):
        return {}
    out = {}
    for name, about in _dict(data).items():
        tips = _dict(about).get("tips")
        if _branch(name) and isinstance(tips, list):
            out[name] = {"own": _dict(about).get("own") is True, "tips": [t for t in tips if isinstance(t, str) and box_git.SHA.fullmatch(t)]}
            if _branch(about.get("moved")):
                out[name]["moved"] = about["moved"]
            if isinstance(about.get("left"), str) and box_git.SHA.fullmatch(about["left"]):
                out[name]["left"] = about["left"]
    return out


def note_made(folder: Path, key: str, out: dict) -> None:
    """Commits came out of the box (`out`: box_git.came_out). They are noted
    with the goal `key` whose work that was; "" after a plain task, whose
    commits aren't tracked. A commit of an earlier goal that had to wait
    (for your yes to a file in it) is noted with that goal when it comes.
    Nothing here is the agent's word: only ui.py calls this, with what
    twinloop itself just moved in your repository."""
    moved, waits = _dict(out.get("moved")), _dict(out.get("waits"))
    items = load(folder)
    if not moved and not (key and any(i.id == key for i in items)):
        return
    known, at, noted = own_branches(folder), time.time_ns(), False

    def add(item: Item, branch: str, old: str | None, new: str, commits: list[str]) -> None:
        nonlocal noted
        noted = True
        item.made.append({"branch": branch, "old": old, "new": new, "commits": commits, "at": at})
        item.where = {}
        about = known.setdefault(branch, {"own": old is None, "tips": []})
        about["tips"] = [*about["tips"], new][-MOST_TIPS:]

    for name, (old, new, commits) in sorted(moved.items()):
        branch = name.removeprefix("refs/heads/")
        if not _branch(branch):
            continue
        for item in items:  # first what waited from an earlier goal, up to the commit that goal left in the box
            tip = item.waits.get(name)
            if tip and item.id != key and (tip in commits or tip == new):
                upto = commits.index(tip) + 1 if tip in commits else len(commits)
                if commits[:upto]:
                    add(item, branch, old, tip, commits[:upto])
                old, commits = tip, commits[upto:]
                del item.waits[name]
        item = next((i for i in items if i.id == key and i.state != EARLIER), None) if key else None
        if item is not None and commits:
            add(item, branch, old, new, commits)
    if key and (item := next((i for i in items if i.id == key and i.state != EARLIER), None)) is not None:
        item.waits = {n: s for n, s in waits.items() if box_git.NAME.fullmatch(n) and box_git.SHA.fullmatch(s)}
    save(folder, items)
    if noted:
        tmp = folder / "branches.json.tmp"
        tmp.write_text(json.dumps(known))
        os.replace(tmp, folder / "branches.json")


def unmerged(item: Item) -> bool:
    """It made commits, and neither twinloop found them all in main nor did you say so."""
    if not item.made or item.merged:
        return False
    parts = _dict(item.where.get("parts"))
    return not parts or any(not isinstance(p, list) or not p or p[0] != mainline.IN for p in parts.values()) or set(parts) != {e["branch"] for e in item.made}


def look(ui: Any) -> mainline.Base:
    """Work out, for the goals that made commits, what of them is in the
    project's main branch, and keep it with the list. Only when the main
    branch or the commits changed since it was last worked out. It starts,
    moves and deletes nothing."""
    folder, project = ui.gate.box.dir, ui.gate.project_root
    main = mainline.base(project, getattr(ui.gate, "protected", None))
    items = load(folder)
    chains: dict[str, list[tuple[Item, dict]]] = {}
    for item in items:
        for e in item.made:
            chains.setdefault(e["branch"], []).append((item, e))
    found: dict[str, dict] = {}
    for branch, chain in sorted(chains.items()):
        chain.sort(key=lambda pair: pair[1]["at"])
        key = hashlib.sha256(" ".join([main.sha or main.why, *(c for _, e in chain for c in ["/", e.get("in", ""), *e["commits"]])]).encode()).hexdigest()
        if all(_dict(i.where.get("keys")).get(branch) == key for i, _ in chain):
            continue
        per: dict[str, list[str]] = {}
        inside: dict[str, int] = {}  # commits that catching up found in the base: they are not replayed again
        for item, e in chain:  # one goal can have come out on this branch more than once
            per.setdefault(item.id, []).extend([] if e.get("in") else e["commits"])
            inside[item.id] = inside.get(item.id, 0) + (len(e["commits"]) if e.get("in") else 0)
        try:
            live = [(k, c) for k, c in per.items() if c]
            parts = mainline.where(project, main, [live]) if main.sha and live else {}
            told = {k: [p.state, p.inside, p.of] for k, p in parts.items()}
            why = "" if main.sha else main.why
        except ValueError as exc:
            told, why = {}, str(exc)
        for k in per:
            n = inside[k]
            if not per[k]:
                part = [mainline.IN, n, n]
            else:
                part = list(told.get(k) or [mainline.UNSURE, 0, len(per[k]), why])
                if n:
                    part[:3] = [mainline.PART if part[0] == mainline.NOT else part[0], part[1] + n, part[2] + n]
            found.setdefault(k, {})[branch] = (part, key)
    if found:
        items = load(folder)  # as it is now: working it out took a while
        for item in items:
            if item.id in found:
                parts, keys = _dict(item.where.get("parts")), _dict(item.where.get("keys"))
                for branch, (part, key) in found[item.id].items():
                    parts[branch], keys[branch] = part, key
                item.where = {"parts": parts, "keys": keys}
        save(folder, items)
    return main


def said_merged(ui: Any, item: Item, n: int) -> None:
    """`:goal merged <n>`: you say that this goal's work is merged. Said again, it is taken back. Only what you typed gets here."""
    if not item.made:
        ui.r.warn(f"goal {n} made no commits that twinloop noted, so there is nothing to call merged")
        return
    update(ui.gate.box.dir, item.id, merged="" if item.merged else "you")
    if item.merged:
        ui.r.line(f"  taken back: twinloop looks again whether the work of goal {n} is in main", "green")
    else:
        ui.r.line(f"  noted: the work of goal {n} is merged, as you say · :goal merged {n} again takes that back", "green")


def _made_lines(ui: Any, item: Item, now: dict[str, str], known: dict[str, dict], main: mainline.Base | None = None) -> list[tuple[str, str]]:
    """For the list: one line for each branch the goal's commits came out on."""
    lines = []
    parts = _dict(item.where.get("parts"))
    for branch in dict.fromkeys(e["branch"] for e in item.made):
        entries = [e for e in item.made if e["branch"] == branch]
        count = sum(len(e["commits"]) for e in entries)
        about = known.get(branch, {})
        tip = now.get("refs/heads/" + branch)
        part = parts.get(branch)
        state, inside, of, why = ([*part, "", "", ""][:4] if isinstance(part, list) and part else ["", 0, 0, ""])
        if item.merged:
            said, style = "merged, as you said", "green"
        elif state == mainline.IN:
            said, style = "in main", "green"
        elif state == mainline.NOT:
            said, style = "not merged", "yellow"
        elif state == mainline.PART:
            said, style = f"{inside} of {of} commits in main, the rest not merged", "yellow"
        elif state == mainline.GONE:
            said, style = "twinloop can't tell: its commits are gone from your repository", "yellow"
        elif state == mainline.UNSURE and why:
            said, style = f"twinloop can't tell: {shown(str(why))[:300]}", "yellow"
        elif state == mainline.UNSURE:
            said, style = ("twinloop can't tell: its commits don't replay on main as it is now (it isn't merged and main changed the same "
                           "lines, or it was changed while merging)"), "yellow"
        else:
            said, style = "not looked at yet", "dim"
        if tip is None:
            branch_now = " · the branch is gone"
        elif tip not in about.get("tips", ()):
            branch_now = " · the branch was changed since twinloop last set it"
        else:
            branch_now = ""
        whose = "twinloop made it" if about.get("own") else "yours"
        hint = "" if item.merged or state in (mainline.IN, "") else f" · :goal merged {ui_number(ui, item)} if it is merged"
        behind = catchup.said(ui.gate.box.dir, branch, tip, main) if main is not None and not item.merged and state != mainline.IN else ""
        lines.append((f"      branch {shown(branch)} ({whose}){branch_now} · {count} commit{'s' * (count != 1)} · {said}"
                      f"{' · ' + behind if behind else ''}{hint}", style))
    return lines


def ui_number(ui: Any, item: Item) -> int:
    return next((n for n, i in enumerate(load(ui.gate.box.dir), 1) if i.id == item.id), 0)


def update(folder: Path, key: str, **values: Any) -> Item | None:
    items = load(folder)
    if (item := next((i for i in items if i.id == key), None)) is None:
        return None
    for name, value in values.items():
        setattr(item, name, value)
    save(folder, items)
    return item


def mark(folder: Path, key: str, state: str, why: str = "") -> None:
    if key:
        update(folder, key, state=state, why=why)


# -- goal.GoalLoop reports here, so the list is right even if twinloop ends --------------


def began(loop: Any) -> None:
    update(loop.folder, loop.queued, state=RUNNING, why="", held=[])


def outcome(loop: Any, why: str) -> tuple[str, str]:
    """(the state, why) of a goal that ended."""
    question = "the agent needs you: "
    if not why:
        return PASSED, why
    if why.startswith(question):
        return NEEDS_YOU, why.removeprefix(question)
    if loop.stopped or loop.ui.exit_requested or why in ("you stopped it", "it was interrupted"):
        return STOPPED, why
    return FAILED, why


def ended(loop: Any, why: str) -> None:
    state, why = outcome(loop, why)
    update(loop.folder, loop.queued, state=state, why=why, also=list(loop.also), told=loop.told)


# -- commands --------------------------------------------------------------------------

LAST_LINE = re.compile(r"[ \t]*(check|freeze|show):(.*)", re.IGNORECASE)
MOST_SHOWN = 10  # show: lines of one goal: each runs in a box of its own, with the check's time limit


def split(text: str) -> tuple[str, str | None, list[str] | None]:
    """What you typed: the goal, and its own check and frozen files if the
    last lines are `check: ...` and `freeze: ...`."""
    return split_all(text)[:3]


def split_all(text: str) -> tuple[str, str | None, list[str] | None, list[str] | None]:
    """The same, with its `show: <command>` lines in your order: there can be
    several. None: it has none; `show: none`: an empty list."""
    lines, own, show = text.rstrip().splitlines(), {}, []
    while lines and (m := LAST_LINE.fullmatch(lines[-1])):
        name, value = m[1].lower(), m[2].strip()
        if name in own:
            raise ValueError(f"there are two {name}: lines")
        if not value:
            raise ValueError(f"the {name}: line is empty" + (" (freeze: none freezes nothing)" if name == "freeze" else
                                                             " (show: none shows nothing)" if name == "show" else ""))
        if name == "show":
            show.insert(0, value)
        else:
            own[name] = value
        lines.pop()
        while lines and not lines[-1].strip():
            lines.pop()
    freeze = own.get("freeze")
    none = [s for s in show if s.lower() == "none"]
    if none and len(show) > 1:
        raise ValueError("show: none stands alone, without other show: lines")
    if len(show) > MOST_SHOWN:
        raise ValueError(f"there are {len(show)} show: lines, and a goal can have at most {MOST_SHOWN}")
    return ("\n".join(lines).strip(), own.get("check"), None if freeze is None else [] if freeze.lower() == "none" else freeze.split(),
            None if not show else [] if none else show)


def usable_show(ui: Any, show: list[str] | None) -> list[str]:
    """Your show: commands as they will run. ValueError: one can't run in the
    box. They get what a check gets: the agent's rights and no more."""
    for command in show or []:
        if command.startswith("TWINLOOP_OUTSIDE="):
            raise ValueError(f"a show: command only runs in the box: {shown(command)}")
        if why := ui.gate.why_not_check(command):
            raise ValueError(f"the show: command {shown(command)} can't be used: {why}")
    return list(show or [])


def show_lines(r: Any, show: list[str], lead: str, dim: bool = False) -> None:
    """A goal's show: commands, each on its own line: they are yours, so no bar."""
    for command in show:
        (r.dim if dim else r.line)(f"{lead}show: {shown(command)}")


NEXT_GOAL = re.compile(r"^:goal(?:[ \t]+|$)", re.MULTILINE)  # as you paste it: each goal is a command of its own
MOST_AT_ONCE = 30
ONLY_ALONE = ("also", "move", "remove", "continue", "out", "drop", "aside", "draft", "always", "merged")
CATCH_UP = "catch up"  # `:goal catch up`, these two words alone: every branch that is behind the base is rebuilt now (catchup.py)


def blocks(text: str) -> list[str]:
    """What follows `:goal`, as several goals if further lines start with
    `:goal`: the text of each. One: it's a single goal, as ever."""
    return [part.strip() for part in NEXT_GOAL.split(text)]


async def several(ui: Any, parts: list[str], fill: bool = True) -> list[tuple[str, str, list[str], list[str]]]:
    """Each with its own check and frozen files, or a ValueError that names
    the one that can't be worked on: then none of them is taken."""
    if len(parts) > MOST_AT_ONCE:
        raise ValueError(f"these are {len(parts)} goals, and at most {MOST_AT_ONCE} can be sent at once")
    out = []
    for n, part in enumerate(parts, 1):
        word = part.split(None, 1)[0] if part.strip() else ""
        try:
            if word in ONLY_ALONE:
                raise ValueError(f"it starts with the command word {word!r}, and only new goals can be sent together")
            out.append(await its_own(ui, part, fill=fill and not any(g[2] for g in out)))  # your files are taken in once
        except ValueError as exc:
            raise ValueError(f"goal {n} of {len(parts)} ({_short(part) or 'empty'}): {exc}") from None
    return out


def show_several(ui: Any, goals: list[tuple[str, str, list[str], list[str]]]) -> None:
    """Each goal's first line, and its check and frozen files in full: what a yes is for."""
    ui.r.line(f"{len(goals)} goals, as twinloop read them:", "bold")
    for n, (goal, check, freeze, show) in enumerate(goals, 1):
        lines = goal.splitlines()
        ui.r.line(f"  {n}  {_short(lines[0])}" + (f"  ({len(lines)} lines)" if len(lines) > 1 else ""))
        ui.r.line(f"      check: {shown(check)}")
        ui.r.line(f"      frozen: {ui._some(freeze, 20) or 'nothing'}")
        show_lines(ui.r, show, "      ")


def put_several(ui: Any, goals: list[tuple[str, str, list[str], list[str]]], starts: bool) -> list[Item]:
    """To the end of the list, in your order. starts: the first is worked on right away."""
    items = [put(ui, *goal, starts=True) for goal in goals]  # quiet: one line for all of them
    total = len(load(ui.gate.box.dir))
    first = total - len(items) + 1 + bool(starts)
    waiting = len(items) - bool(starts)
    ui.r.line(f"  {waiting} goal{'s' * (waiting != 1)} wait{'s' * (waiting == 1)} their turn, as {first} to {total}" if waiting > 1 else
              f"  1 goal waits its turn, as {total}", "green")
    if ui.drops.kept:
        ui.r.dim("  goals that wait can't keep files you dropped: each starts a new conversation. Copy what they need into the project")
    for freeze in dict.fromkeys(tuple(i.freeze) for i in items):  # once for goals that freeze the same
        ui.hint_unfrozen(list(freeze))
    ui.r.dim("  :goal shows the list · :goal move <n> <to> · :goal remove <n>" + ("" if starts or ui.queue_run is not None else " · :goal continue works on them"))
    return items


def number(ui: Any, text: str) -> Item | None:
    """The goal with that number in the list, or None."""
    items = load(ui.gate.box.dir)
    if text.isascii() and text.isdigit() and 1 <= int(text) <= len(items):
        return items[int(text) - 1]
    return None


NO_CHECK = ("it has no check. End it with a line check: <command>, which exits with 0 only once the goal is reached (and, if you like, a line "
            "freeze: <files>). Or send it alone without a check: line: then the agent reads the project, asks you and proposes one")

# What `:goal <text>` will do, said before you send it and once more after. Only words: ui.cmd_goal decides.
ASKS_FIRST = "no check: line, so the agent reads the project, asks you and proposes the goal with a check · nothing starts before your yes"
AS_WRITTEN = "taken as written, and nothing is asked first · check: "
OTHER_WORD = re.compile(r"(also|draft|continue)(\s.*)?|move \d+ \d+|remove \d+|merged \d+|aside|(out|drop)( \d+)?|always (on|off)|catch up", re.DOTALL)


def will(text: str, short: bool = False) -> str:
    """One line on what the text after `:goal` leads to, or nothing for the
    other words of the command. It reads the text as cmd_goal does, and
    starts or decides nothing. short: for the line under the input, where
    the first words are all that fits."""
    text = text.strip()
    if re.fullmatch(r"draft(\s.*)?", text, re.DOTALL):
        return "the word draft is gone: leave it out, and the agent asks you first"
    if not text or OTHER_WORD.fullmatch(text):
        return ""
    parts = blocks(text)
    try:
        if len(parts) == 1:
            goal, check, _ = split(text)
            if not goal:
                return "not a goal yet: there is no goal above the check: line"
            if not check:
                return "asks you first: no check: line, so the agent reads the project and proposes one" if short else ASKS_FIRST
            return ("as written · check: " if short else AS_WRITTEN) + shown(check)
        for n, part in enumerate(parts, 1):
            goal, check, _ = split(part)
            if not goal or not check:
                return (f"goal {n} of {len(parts)} has no {'check: line' if goal else 'text'}: sent together, each needs its own check "
                        "(sent alone, the agent asks you first)")
        if short:
            return f"{len(parts)} goals, as written, each with its own check"
        return f"{len(parts)} goals, taken as written, each with its own check, and nothing is asked first"
    except ValueError as exc:
        return f"not a goal yet: {exc}"


async def its_own(ui: Any, text: str, fill: bool = True) -> tuple[str, str, list[str], list[str]]:
    """The goal you typed, with its check, frozen files and show: commands.
    ValueError says why it can't be worked on."""
    goal, check, freeze, show = split_all(text)
    if not goal:
        raise ValueError("there is no goal. Write what you want, and below it a line check: <command> and, if you like, a line freeze: <files>")
    if not check:
        raise ValueError(NO_CHECK)
    if check.startswith("TWINLOOP_OUTSIDE="):
        raise ValueError("the check only runs in the box")
    if freeze:
        if fill:
            await ui.fill_box()  # also makes it, before the first task
        freeze = ui.frozen_names(freeze)
    return goal, check, freeze or [], usable_show(ui, show)


def put(ui: Any, goal: str, check: str, freeze: list[str], show: list[str] | tuple[str, ...] = (), starts: bool = False, draft: int = 0) -> Item:
    """A goal with its check goes to the end of the list. Only for what you
    typed, or said yes to. starts: it's worked on right away, so nothing is said.
    draft: the new tokens its draft took (0: you typed it); only the log keeps them, for `:usage`."""
    r, folder = ui.r, ui.gate.box.dir
    items = load(folder)
    if not any(i.state in (WAITING, RUNNING) or i.id == ui._saved_goal().queued for i in items):  # those before are all over
        items = [i for i in items if aside.kept(folder, i.id) or unmerged(i)]  # work that isn't in main yet stays listed
    item = Item(str(time.time_ns()), goal, check, list(freeze), show=list(show))
    items.append(item)
    save(folder, items)
    ui.log.write("queue_add", {"id": item.id, "goal": goal, "check": check, "frozen": item.freeze, "show": item.show, "draft": draft})
    if starts:
        return item
    r.line(f"  it waits its turn, as {len(items)}: {_short(goal)}", "green")
    if ui.drops.kept:
        r.dim("  goals that wait can't keep files you dropped: each starts a new conversation. Copy what they need into the project")
    r.line(f"    check: {shown(check)}")
    r.line(f"    frozen: {ui._some(item.freeze, 20) or 'nothing'}")
    show_lines(r, item.show, "    ")
    ui.hint_unfrozen(item.freeze)
    if ui.queue_run is None:
        if ui._saved_goal().goal:
            r.dim("    a goal stopped with its work in the box: :goal continue goes on with that one and then with this · :goal shows the list")
        else:
            r.dim("    :goal continue works on the goals that wait · :goal shows the list")
    return item


def _short(goal: str, most: int = 200) -> str:
    from twinloop.render import cut

    return cut(shown(" ".join(goal.split())), most)


def _in_box(ui: Any, item: Item) -> bool:
    """Its unfinished work is what the box holds now."""
    return ui._saved_goal().queued == item.id


def _move(ui: Any, items: list[Item], at: int, to: str) -> None:
    if not to.isascii() or not to.isdigit() or not 1 <= int(to) <= len(items):
        ui.r.warn("usage: :goal move <number> <new place> · :goal shows the numbers")
        return
    items.insert(int(to) - 1, items.pop(at))
    save(ui.gate.box.dir, items)
    show(ui)


def _remove(ui: Any, items: list[Item], at: int) -> None:
    item = items[at]
    if item.state == RUNNING and ui.queue_run is not None:
        ui.r.warn("it's being worked on: Ctrl+C stops it")
    elif aside.kept(ui.gate.box.dir, item.id):
        ui.r.warn(f"its work is kept: :goal drop {at + 1} throws that away first")
    elif _in_box(ui, item):
        ui.r.warn("its work is in the box: :goal out or :goal drop first")
    else:
        del items[at]
        save(ui.gate.box.dir, items)
        ui.r.line(f"  removed: {_short(item.goal)}", "green")


def show(ui: Any, main: mainline.Base | None = None) -> None:
    """main: what look() found the project's main branch to be; without it the list says nothing about "in main"."""
    r, folder = ui.r, ui.gate.box.dir
    items = load(folder)
    if not items:
        r.dim("  no goals are listed")
        return
    made = main is not None and any(i.made for i in items)
    now = _branches_now(ui) if made else {}
    known = own_branches(folder) if made else {}
    for n, item in enumerate(items, 1):
        _show_one(ui, n, item)
        if (line := again.said(item, main))[0]:  # twinloop's own note: what the agent said of it is not read
            r.line(f"      {line[0]}", line[1])
        if made and item.made:  # from the branches its commits came out on, never from what the agent said (topics.py)
            r.line(f"      {topics.relation_line(items, item)}")
        for line, style in (_made_lines(ui, item, now, known, main) if made else []):
            r.line(line, style)
        if item.state != EARLIER:
            r.dim(f"      check: {shown(item.check)}")
            r.dim(f"      frozen: {ui._some(item.freeze, 20) or 'nothing'}")
            show_lines(r, item.show, "      ", dim=True)
    if made and main is not None:
        for line in catchup.old_branches(folder, now):  # after catching up: twinloop deletes none of them
            r.line(f"  {line}", "yellow")
        for line, style in together.said(ui, now, main):  # the branch of all unmerged work, and the last test of it
            r.line(f"  {line}", style)
        r.dim(f"  {main.about(time.time())}")
    if ui.queue_run is None:
        if any(i.state == WAITING or _in_box(ui, i) for i in items):
            r.dim("  :goal continue works on them · :goal move <n> <to> · :goal remove <n>")
        r.dim("  when one fails or needs you: " + ("the next one starts, and its work is set aside" if ui.goal_config.queue == "skip" else
                                                   "the goals after it wait") + ' ([goal] queue = "stop" or "skip")')


def _branches_now(ui: Any) -> dict[str, str]:
    repo = box_git.find(ui.gate.project_root)
    return box_git.branches(repo.common) if isinstance(repo, box_git.Repo) else {}


def _show_one(ui: Any, n: int, item: Item) -> None:
    """One goal and how it ended: for the list and the summary."""
    state, why = item.state, item.why
    if state == RUNNING and ui.queue_run is None and ui.goal is None:
        state, why = STOPPED, "twinloop ended while it worked on it"
    sign, style = MARKS.get(state, ("·", ""))
    ui.r.line(f"  {n} {sign} {'left from before these goals' if state == EARLIER else state}{': ' + shown(why)[:500] if why else ''}", style)
    if state != EARLIER:
        ui.r.line(f"      {_short(item.goal)}")
    if _in_box(ui, item) and ui.goal is None:
        answer = "continue <your answer>" if state == NEEDS_YOU else "continue"
        ui.r.line(f"      its work is in the box: :goal {answer} · :goal out · :goal drop · :goal aside, to go on without it", "yellow")
    elif aside.kept(ui.gate.box.dir, item.id):
        if state in UNFINISHED:
            ui.r.line(f"      its work is set aside: :goal continue {n} · :goal out {n} · :goal drop {n}", "yellow")
        else:
            ui.r.line(f"      not in your project: {ui._some(item.held) or 'some of its work'} · :waiting shows files that need your yes · "
                      f":goal drop {n}", "yellow")
            ui.r.line(f"      the goal's versions of them: {shown(str(aside.place(ui.gate.box.dir, item.id) / 'tree'))}")


def at_start(ui: Any) -> None:
    """One line when twinloop starts. It never starts a goal."""
    items = load(ui.gate.box.dir)
    waiting = sum(i.state == WAITING for i in items)
    kept = sum(aside.kept(ui.gate.box.dir, i.id) for i in items)
    if waiting or kept:
        parts = [f"{waiting} goal{'s' * (waiting != 1)} not started"] * bool(waiting) + [f"work of {kept} set aside"] * bool(kept)
        ui.r.line(f"goals: {' · '.join(parts)} · :goal shows them" + (" · :goal continue works on them" if waiting else ""), "yellow")


# -- work that was set aside --------------------------------------------------------------


def answerable(folder: Path) -> list[Item]:
    """What `:waiting` goes through: not the work of goals that failed."""
    return [i for i in load(folder) if i.state not in UNFINISHED and aside.kept(folder, i.id)]


async def tidy(ui: Any, key: str) -> None:
    """After some of it came out: what is still only there."""
    try:
        left = await ui.gate.tidy_aside(key)
    except (OSError, ValueError) as exc:
        ui.r.warn(f"it stays set aside: {shown(str(exc))}")
        return
    update(ui.gate.box.dir, key, held=left)
    if left:
        ui.r.dim(f"  still set aside: {ui._some(left)} · :goal")
    else:
        items = load(ui.gate.box.dir)
        save(ui.gate.box.dir, [i for i in items if i.id != key or i.state != EARLIER])


async def _free_box(ui: Any) -> bool:
    """Before other work goes into the box: what is still in it comes out like
    after any task, and what can't is set aside. False: that failed."""
    try:
        await ui.gate.fill_box()
        if not await ui.gate.left_over():
            return True
        ui.gate.start_run()  # its own step for :undo
        await ui.empty_box()
        ui.show_changes()
        if left := await ui.gate.left_over():
            item = Item(str(time.time_ns()), "(what was still in the box)", "", state=EARLIER, held=left)
            await ui.gate.set_aside(item.id, asdict(item))
            save(ui.gate.box.dir, [i for i in load(ui.gate.box.dir) if i.id != item.id] + [item])
            ui.r.dim(f"set aside, because it isn't part of these goals: {ui._some(left)} · :waiting")
        return True
    except (OSError, ValueError) as exc:
        ui.r.warn(f"the box isn't ready: {shown(str(exc))}")
        return False


def _other_goal(ui: Any) -> bool:
    if ui._saved_goal().goal:
        ui.r.warn("a goal stopped with its work in the box. First: :goal continue · :goal out · :goal drop · :goal aside")
        return True
    return False


def _kept_goal(ui: Any, item: Item) -> bool:
    if item.state in UNFINISHED and aside.kept(ui.gate.box.dir, item.id):
        return True
    ui.r.warn("no unfinished work of that goal is set aside" + (" · it's in the box: :goal continue, :goal out or :goal drop, without a number" if _in_box(ui, item) else
              " · :waiting shows what waits for your yes" if aside.kept(ui.gate.box.dir, item.id) else ""))
    return False


async def _continue(ui: Any, item: Item, answer: str) -> None:
    """`:goal continue <n>`: work that was set aside goes back into the box, and on."""
    if not _kept_goal(ui, item) or _other_goal(ui) or not await _free_box(ui):
        return
    try:
        await ui.gate.back_in(item.id)
    except (OSError, ValueError) as exc:
        ui.r.warn(f"it stays set aside: {shown(str(exc))}")
        return
    await ui.new_conversation()  # the one so far is about other goals
    saved = ui._saved_goal()
    if saved.check:
        update(ui.gate.box.dir, item.id, check=saved.check, freeze=list(saved.freeze), show=list(saved.show))
    await start(ui, answer=answer)


async def _out(ui: Any, item: Item) -> None:
    if not _kept_goal(ui, item):
        return
    ui.gate.start_run()  # its own step for :undo
    await ui.empty_with_notes(item.goal, item.id)
    if ui.last_out is None:
        return
    update(ui.gate.box.dir, item.id, state=OUT, why="")
    ui.show_changes()
    await tidy(ui, item.id)


async def _drop(ui: Any, item: Item) -> None:
    folder = ui.gate.box.dir
    if not aside.kept(folder, item.id):
        ui.r.warn("no work of that goal is set aside" + (" · :goal drop, without a number, throws away what is in the box" if _in_box(ui, item) else ""))
        return
    ans = await ui.read_line("  d throw away the work that was set aside · Enter keep it ", "approval")
    if (ans or "").strip().lower() != "d":
        ui.r.dim("  kept")
        return
    try:
        await ui.gate.drop_aside(item.id)
    except OSError as exc:
        ui.r.warn(f"couldn't drop it: {shown(str(exc))}")
        return
    if item.state == EARLIER:
        save(folder, [i for i in load(folder) if i.id != item.id])
    else:
        update(folder, item.id, held=[], **({"state": DROPPED, "why": ""} if item.state in UNFINISHED else {}))
    ui.r.line("  dropped", "green")


async def _aside(ui: Any) -> None:
    """`:goal aside`: go on without the goal that stopped."""
    key = ui._saved_goal().queued
    if not key or not await _put_away(ui, key):
        if not key:
            ui.r.warn("no goal has stopped with its work in the box")
        return
    ui.r.line("  set aside: the box is a fresh copy of your project · :goal shows it · :goal continue goes on with the next goal", "green")


async def _put_away(ui: Any, key: str) -> bool:
    """The unfinished work of a goal leaves the box, and the agent forgets it."""
    folder, saved = ui.gate.box.dir, ui._saved_goal()
    if saved.queued == key and saved.goal:  # as it is now: you may have added to it
        item = update(folder, key, also=saved.also, told=saved.told)
        if item is not None and item.state not in UNFINISHED:  # twinloop ended in the middle of it
            item = update(folder, key, state=STOPPED, why=saved.why)
        about = asdict(item or Item(key, saved.goal, saved.check, saved.freeze, FAILED, saved.why, also=saved.also, told=saved.told, show=saved.show))
    else:
        about = next((asdict(i) for i in load(folder) if i.id == key), {"id": key})
    try:
        await ui.gate.set_aside(key, about)
    except (OSError, ValueError) as exc:
        ui.r.warn(f"the work couldn't be set aside: {shown(str(exc))}")
        return False
    await ui.new_conversation()
    return True


# -- working on it ------------------------------------------------------------------------


QUIET = ("", "a goal needs you", "a goal failed", "you stopped it", "it was interrupted")  # the goal's own report says it


async def start(ui: Any, here: Item | None = None, answer: str = "") -> None:
    """Work on the list. A goal that stopped with its work in the box goes on
    first (answer: yours, for it). here: the goal you just typed, when nothing
    is before it: it runs in this conversation."""
    folder, saved = ui.gate.box.dir, ui._saved_goal()
    items = load(folder)
    first = next((i for i in items if i.id == saved.queued), None) if saved.goal else None
    if saved.goal and first is None:  # stopped before goals were a list: it joins, as the first
        first = Item(str(time.time_ns()), saved.goal, saved.check, list(saved.freeze), STOPPED, saved.why, also=list(saved.also), told=saved.told,
                     show=list(saved.show))
        save(folder, [first, *items])
        saved.queued = first.id
        saved.save(folder)
    if first is None and here is None and not any(i.state == WAITING for i in items):
        ui.r.dim("no goal is waiting")
        return
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(folder / "queue.lock", "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            ui.r.warn("another twinloop is working on this project's goals")
            return
        await Run(ui).run(first or here, again=first is not None, here=first is None and here is not None, answer=answer)


class Run:
    def __init__(self, ui: Any):
        self.ui, self.folder = ui, ui.gate.box.dir
        self.stopped = False  # Ctrl+C, set by the Repl
        self.at = ""          # for the bottom bar: empty while it's one goal
        self.tokens = 0       # of all its goals
        self.count = 0        # goals it worked on
        self.single = True    # one goal and none that waits: its own report says everything

    @property
    def _over(self) -> bool:
        return self.stopped or self.ui.exit_requested

    async def run(self, first: Item | None, again: bool = False, here: bool = False, answer: str = "") -> None:
        """first: the goal to begin with. again: it stopped with its work in
        the box, and goes on. here: you just typed it, and it runs in this
        conversation. Else the goals that wait, each in a conversation of its own."""
        ui = self.ui
        ui.queue_run = self
        ui.log.write("queue", {"skip": ui.goal_config.queue == "skip"})
        note, began = "it was interrupted", time.monotonic()
        try:
            note = await self._goals(first, again, here, answer)
        finally:
            ui.queue_run = None
            if not ui.exit_requested:
                ui._interrupt.clear()
            self._summary(note)
            if not self._over and not self.single:
                ui.mail.queue([i for i in load(self.folder) if i.state != EARLIER], time.monotonic() - began, self.tokens)
        if not self.single:
            await ui.tell("the goals ended")
        ui._maybe_lint()

    def _waits(self, but: str = "") -> bool:
        return any(i.state == WAITING and i.id != but for i in load(self.folder))

    async def _goals(self, first: Item | None, again: bool, here: bool, answer: str) -> str:
        """Why it stopped before the end of the list, or empty."""
        ui, broken = self.ui, 0
        if first is None and not await _free_box(ui):
            return "the box isn't ready"
        while not self._over:
            items = load(self.folder)
            item = first or next((i for i in items if i.state == WAITING), None)
            if item is None:
                return ""
            again, here, answer = again and first is not None, here and first is not None, answer if first is not None else ""
            first = None
            if self.count or self._waits(item.id):
                self.single = False
            self.count += 1
            self.at = "" if self.single else f"{next((n for n, i in enumerate(items, 1) if i.id == item.id), 0)} of {len(items)}"
            if not self.single:
                ui.r.line()
                ui.r.line(f"goal {self.at}: {_short(item.goal)}", "bold")
            if not again:  # the base may have moved: the branches of the goals before this one are rebuilt on it first (catchup.py)
                if why := await catchup.run(ui, agent=True):
                    return why
                await together.refresh(ui)  # the branches may have been rebuilt: all of them together, again
            try:
                loop = await self._ready(item, again, here, answer)
            except (OSError, ValueError) as exc:
                return f"the box isn't ready: {exc}"
            try:
                reached = await loop.run(again)
            finally:
                self.tokens += loop.tokens
            if self._state(item.id) in (WAITING, RUNNING):  # the loop always says how it ended; if not, never work on it twice
                update(self.folder, item.id, state=PASSED if reached else FAILED)
            if self._waits():
                self._unread()
            elif not reached:
                ui._last_done = None  # unread messages go back to the box: a new task would bring the work out
            if reached:
                broken = 0
                if self._waits() and not await self._leave_nothing(item.id):
                    return "a goal passed, but its work couldn't be brought out"
                continue
            if self._over or loop.stopped:
                break
            if ui.goal_config.queue != "skip" or not self._waits():  # nothing to go on with: the work stays where you can continue it
                return "a goal needs you" if self._state(item.id) == NEEDS_YOU else "a goal failed"
            if not await _put_away(ui, item.id):
                return "the work of a goal that failed couldn't be set aside"
            # One goal can break the engine. If the next breaks too, it's the
            # service, or your usage limit: the others would only burn up.
            broken = broken + 1 if (self._why(item.id)).startswith(ENGINE_FAILED) else 0
            if broken == 2:
                return "the agent couldn't work twice in a row, so the rest would fail too"
        return "you stopped it"

    async def _ready(self, item: Item, again: bool, here: bool, answer: str) -> Any:
        """The box and the conversation, for this goal and with its own check."""
        from twinloop.goal import GoalLoop

        ui = self.ui
        saved = ui._saved_goal()
        if not again and not here:
            await ui.new_conversation()
            await ui.gate.fill_box()
        if not here:
            await ui.gate.hold_notes()
        loop = GoalLoop(ui, item.goal, item.check, cfg=ui.goal_config, folder=self.folder,
                        also=[*saved.also, *([answer] if answer else [])] if again else [], told=saved.told if again else 0, frozen=item.freeze,
                        show=item.show)
        loop.queued, loop.hints = item.id, self.single
        ui.r.dim(f"check: {shown(loop.check)}")
        if loop.frozen:
            ui.r.dim(f"frozen: {ui._some(loop.frozen)}")
        show_lines(ui.r, loop.show, "", dim=True)
        if loop.frozen:
            if here:
                ui.hint_unfrozen(loop.frozen)
        if here:
            ui.drops.sent()
        return loop

    def _unread(self) -> None:
        """Messages this goal's agent never read aren't for the next one."""
        self.ui._last_done = None
        self.ui.take_queued()

    async def _leave_nothing(self, key: str) -> bool:
        """The goal passed, and another follows. What didn't come out isn't for that one."""
        ui, came = self.ui, self.ui.last_out
        if came is None:  # nothing came out: it isn't done
            update(self.folder, key, state=FAILED, why="the check passed, but its work couldn't be brought out")
            await _put_away(ui, key)
            return False
        try:
            left = await ui.gate.left_over()
        except (OSError, ValueError):
            left = ["(twinloop couldn't look)"]
        res, commits = came
        names = [*(h.path for h in res.held), *res.conflicts, *res.failed, *(f"commits on {c}" for c in commits)]
        if not left and not names:
            return True
        update(self.folder, key, held=list(dict.fromkeys(names or left)))
        return await _put_away(ui, key)

    def _state(self, key: str) -> str:
        return next((i.state for i in load(self.folder) if i.id == key), "")

    def _why(self, key: str) -> str:
        return next((i.why for i in load(self.folder) if i.id == key), "")

    def _summary(self, note: str) -> None:
        r, items = self.ui.r, load(self.folder)
        goals = [i for i in items if i.state != EARLIER]
        self.ui.log.write("queue_end", {"why": note, "goals": [{"id": i.id, "state": i.state, "why": i.why, "held": i.held} for i in goals]})
        if self.single:
            if note not in QUIET:
                r.warn(shown(note))
            return
        passed = sum(i.state == PASSED for i in goals)
        r.line()
        r.line(f"goals {'stopped' if note else 'finished'}: {passed} of {len(goals)} passed"
               + (f" · {shown(note)}" if note else ""), "bold green" if passed == len(goals) else "bold yellow")
        for n, item in enumerate(items, 1):
            if item.state != EARLIER:
                _show_one(self.ui, n, item)
        if any(i.state == WAITING for i in items):
            r.dim("  :goal continue goes on")
