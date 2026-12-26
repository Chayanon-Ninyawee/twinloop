"""The goal queue (`:queue`): several goals, one after another, while you're away.

    you: :queue add ... :queue start
         -> goal 1 (goal.py) -> passed: its work comes out, with its own :undo -> goal 2 ...
                             -> failed, or needs you: the queue stops, or (your setting) its work is
                                set aside (aside.py) and goal 2 starts from your project as it is

- Each goal has its own check and frozen files, as every goal has (goal.py).
  One without a check isn't queued.
- Each goal gets a conversation of its own, and its memory notes leave the box
  only with its work: the next goal and your project get nothing of one that failed.
- The list is kept next to the box, where the agent can't reach it. Nothing
  the agent says or writes is read here. Only ui.py calls command(), with
  what you typed, and only `:queue start` starts anything.
- What a passed goal leaves behind (files that wait for your yes, conflicts)
  is set aside too, and `:waiting` goes through it.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import time
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

from twinloop import aside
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


def _item(data: Any) -> Item:
    texts = {k: str(data.get(k, "")) for k in ("id", "goal", "check", "why")}
    lists = {k: [str(x) for x in data.get(k, [])] for k in ("freeze", "held", "also")}
    if not texts["id"].isalnum():
        raise ValueError("no id")
    return Item(**texts, **lists, state=str(data.get("state") or WAITING), told=int(data.get("told", 0)))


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

LAST_LINE = re.compile(r"[ \t]*(check|freeze):(.*)", re.IGNORECASE)


def split(text: str) -> tuple[str, str | None, list[str] | None]:
    """What you typed: the goal, and its own check and frozen files if the
    last lines are `check: ...` and `freeze: ...`."""
    lines, own = text.rstrip().splitlines(), {}
    while lines and (m := LAST_LINE.fullmatch(lines[-1])):
        name, value = m[1].lower(), m[2].strip()
        if name in own:
            raise ValueError(f"there are two {name}: lines")
        if not value:
            raise ValueError(f"the {name}: line is empty" + (" (freeze: none freezes nothing)" if name == "freeze" else ""))
        own[name] = value
        lines.pop()
        while lines and not lines[-1].strip():
            lines.pop()
    freeze = own.get("freeze")
    return "\n".join(lines).strip(), own.get("check"), None if freeze is None else [] if freeze.lower() == "none" else freeze.split()


async def command(ui: Any, arg: str) -> None:
    """`:queue ...`, as you typed it."""
    r = ui.r
    if not ui._in_box:
        r.warn("goals need the box (you started with --no-box)")
        return
    word, _, rest = arg.strip().partition(" ")
    if "\n" in word:  # `:queue add` with the goal below it
        word, _, rest = arg.strip().partition("\n")
    rest = rest.strip()
    if word in ("", "show"):
        show(ui)
    elif word == "add":
        await _add(ui, rest)
    elif word == "start" and not rest:
        await start(ui)
    elif word == "aside" and not rest:
        await _aside(ui)
    elif word in ("move", "remove", "continue", "out", "drop"):
        number, _, more = rest.partition(" ")
        items = load(ui.gate.box.dir)
        if not number.isascii() or not number.isdigit() or not 1 <= int(number) <= len(items):
            r.warn(f"usage: :queue {word} <number>{' <new place>' if word == 'move' else ''} · :queue shows the numbers")
        elif more and word not in ("move", "continue"):
            r.warn(f"usage: :queue {word} <number>")
        elif word == "move":
            _move(ui, items, int(number) - 1, more.strip())
        elif word == "remove":
            _remove(ui, items, int(number) - 1)
        elif word == "continue":
            await _continue(ui, items[int(number) - 1], more.strip())
        elif word == "out":
            await _out(ui, items[int(number) - 1])
        else:
            await _drop(ui, items[int(number) - 1])
    else:
        r.warn("usage: :queue · add <goal> · move <n> <to> · remove <n> · start · aside · continue <n> · out <n> · drop <n>")


NO_CHECK = ("it has no check. End it with a line check: <command>, which exits with 0 only once the goal is reached (and, if you like, a line "
            "freeze: <files>), or let a model propose one: :goal draft <what you want>")


async def its_own(ui: Any, text: str, fill: bool = True) -> tuple[str, str, list[str]]:
    """The goal you typed, with its check and frozen files. ValueError says
    why it can't be worked on."""
    goal, check, freeze = split(text)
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
    return goal, check, freeze or []


def put(ui: Any, goal: str, check: str, freeze: list[str]) -> None:
    """A goal with its check goes to the end of the queue. Only for what you typed, or said yes to."""
    r, folder = ui.r, ui.gate.box.dir
    items = load(folder)
    if not any(i.state in (WAITING, RUNNING) or i.id == ui._saved_goal().queued for i in items):  # those before are all over
        items = [i for i in items if aside.kept(folder, i.id)]
    item = Item(str(time.time_ns()), goal, check, list(freeze))
    items.append(item)
    save(folder, items)
    ui.log.write("queue_add", {"id": item.id, "goal": goal, "check": check, "frozen": item.freeze})
    r.line(f"  queued as {len(items)}: {_short(goal)}", "green")
    if ui.attached:
        r.dim("  goals in the queue can't keep pictures: yours stay attached, for your next message")
    if ui.drops.kept:
        r.dim("  goals in the queue can't keep files you dropped: each starts a new conversation. Copy what they need into the project")
    r.line(f"    check: {shown(check)}")
    r.line(f"    frozen: {ui._some(item.freeze, 20) or 'nothing'}")
    ui.hint_unfrozen(item.freeze)
    if ui.queue_run is None:
        r.dim("    :queue start works on the queue")


async def _add(ui: Any, text: str) -> None:
    r = ui.r
    if not text and hasattr(ui.input, "take_draft"):  # what you typed in the box is the goal
        text = ui.input.take_draft()
        if text:
            r.user_message(text)
    try:
        goal, check, freeze = await its_own(ui, text, fill=ui.queue_run is None)
    except ValueError as exc:
        r.warn(f"not queued: {exc}")
        if text and hasattr(ui.input, "put_back"):
            ui.input.put_back(text)
        return
    put(ui, goal, check, freeze)


def _short(goal: str, most: int = 200) -> str:
    from twinloop.render import cut

    return cut(shown(" ".join(goal.split())), most)


def _in_box(ui: Any, item: Item) -> bool:
    """Its unfinished work is what the box holds now."""
    return ui._saved_goal().queued == item.id


def _move(ui: Any, items: list[Item], at: int, to: str) -> None:
    if not to.isascii() or not to.isdigit() or not 1 <= int(to) <= len(items):
        ui.r.warn("usage: :queue move <number> <new place>")
        return
    items.insert(int(to) - 1, items.pop(at))
    save(ui.gate.box.dir, items)
    show(ui)


def _remove(ui: Any, items: list[Item], at: int) -> None:
    item = items[at]
    if item.state == RUNNING and ui.queue_run is not None:
        ui.r.warn("it's being worked on: Ctrl+C stops it")
    elif aside.kept(ui.gate.box.dir, item.id):
        ui.r.warn(f"its work is kept: :queue drop {at + 1} throws that away first")
    elif _in_box(ui, item):
        ui.r.warn("its work is in the box: :goal out or :goal drop first")
    else:
        del items[at]
        save(ui.gate.box.dir, items)
        ui.r.line(f"  removed: {_short(item.goal)}", "green")


def show(ui: Any) -> None:
    r, folder = ui.r, ui.gate.box.dir
    items = load(folder)
    if not items:
        r.dim("  the queue is empty · :queue add <goal> · :queue start works on its goals one after another")
        return
    for n, item in enumerate(items, 1):
        _show_one(ui, n, item)
        if item.state != EARLIER:
            r.dim(f"      check: {shown(item.check)}")
            r.dim(f"      frozen: {ui._some(item.freeze, 20) or 'nothing'}")
    if ui.queue_run is None:
        if any(i.state == WAITING or _in_box(ui, i) for i in items):
            r.dim("  :queue start works on them · :queue move <n> <to> · :queue remove <n>")
        r.dim("  when one fails or needs you: " + ("the next one starts, and its work is set aside" if ui.goal_config.queue == "skip" else
                                                   "the queue stops") + ' ([goal] queue = "stop" or "skip")')


def _show_one(ui: Any, n: int, item: Item) -> None:
    """One goal and how it ended: for the list and the summary."""
    state, why = item.state, item.why
    if state == RUNNING and ui.queue_run is None and ui.goal is None:
        state, why = STOPPED, "twinloop ended while it worked on it"
    sign, style = MARKS.get(state, ("·", ""))
    ui.r.line(f"  {n} {sign} {'left from before the queue' if state == EARLIER else state}{': ' + shown(why)[:500] if why else ''}", style)
    if state != EARLIER:
        ui.r.line(f"      {_short(item.goal)}")
    if _in_box(ui, item) and ui.goal is None:
        answer = "continue <your answer>" if state == NEEDS_YOU else "continue"
        ui.r.line(f"      its work is in the box: :goal {answer} · :goal out · :goal drop · :queue aside, to go on without it", "yellow")
    elif aside.kept(ui.gate.box.dir, item.id):
        if state in UNFINISHED:
            ui.r.line(f"      its work is set aside: :queue continue {n} · :queue out {n} · :queue drop {n}", "yellow")
        else:
            ui.r.line(f"      not in your project: {ui._some(item.held) or 'some of its work'} · :waiting shows files that need your yes · "
                      f":queue drop {n}", "yellow")
            ui.r.line(f"      the goal's versions of them: {shown(str(aside.place(ui.gate.box.dir, item.id) / 'tree'))}")


def at_start(ui: Any) -> None:
    """One line when twinloop starts. It never starts the queue."""
    items = load(ui.gate.box.dir)
    waiting = sum(i.state == WAITING for i in items)
    kept = sum(aside.kept(ui.gate.box.dir, i.id) for i in items)
    if waiting or kept:
        parts = [f"{waiting} goal{'s' * (waiting != 1)} not started"] * bool(waiting) + [f"work of {kept} set aside"] * bool(kept)
        ui.r.line(f"queue: {' · '.join(parts)} · :queue shows it" + (" · :queue start works on it" if waiting else ""), "yellow")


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
        ui.r.dim(f"  still set aside: {ui._some(left)} · :queue")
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
        ui.r.warn("a goal stopped with its work in the box. First: :goal continue · :goal out · :goal drop" +
                  (" · :queue aside" if ui._saved_goal().queued else ""))
        return True
    return False


def _kept_goal(ui: Any, item: Item) -> bool:
    if item.state in UNFINISHED and aside.kept(ui.gate.box.dir, item.id):
        return True
    ui.r.warn("no unfinished work of that goal is set aside" + (" · it's in the box: see :goal" if _in_box(ui, item) else
              " · :waiting shows what waits for your yes" if aside.kept(ui.gate.box.dir, item.id) else ""))
    return False


async def _continue(ui: Any, item: Item, answer: str) -> None:
    if not _kept_goal(ui, item) or _other_goal(ui) or not await _free_box(ui):
        return
    try:
        await ui.gate.back_in(item.id)
    except (OSError, ValueError) as exc:
        ui.r.warn(f"it stays set aside: {shown(str(exc))}")
        return
    await ui.new_conversation()  # the one so far is about other goals
    saved = ui._saved_goal()
    await ui._work_on_goal(saved.goal, saved.check or item.check, saved.freeze if saved.check else item.freeze, True, answer)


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
        ui.r.warn("no work of that goal is set aside" + (" · :goal drop throws away what is in the box" if _in_box(ui, item) else ""))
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
    """`:queue aside`: go on without the goal that stopped."""
    key = ui._saved_goal().queued
    if not key or not await _put_away(ui, key):
        if not key:
            ui.r.warn("no goal of the queue has stopped in the box")
        return
    ui.r.line("  set aside: the box is a fresh copy of your project · :queue shows it · :queue start goes on with the next goal", "green")


async def _put_away(ui: Any, key: str) -> bool:
    """The unfinished work of a goal leaves the box, and the agent forgets it."""
    folder, saved = ui.gate.box.dir, ui._saved_goal()
    if saved.queued == key and saved.goal:  # as it is now: you may have added to it
        item = update(folder, key, also=saved.also, told=saved.told)
        if item is not None and item.state not in UNFINISHED:  # twinloop ended in the middle of it
            item = update(folder, key, state=STOPPED, why=saved.why)
        about = asdict(item or Item(key, saved.goal, saved.check, saved.freeze, FAILED, saved.why, also=saved.also, told=saved.told))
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


async def start(ui: Any) -> None:
    folder, saved = ui.gate.box.dir, ui._saved_goal()
    items = load(folder)
    first = next((i for i in items if i.id == saved.queued), None) if saved.goal else None
    if saved.goal and first is None:
        _other_goal(ui)
        return
    if first is None and not any(i.state == WAITING for i in items):
        ui.r.dim("no goal in the queue is waiting · :queue add <goal>")
        return
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(folder / "queue.lock", "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            ui.r.warn("another twinloop is working on this project's queue")
            return
        await Run(ui).run(first)


class Run:
    def __init__(self, ui: Any):
        self.ui, self.folder = ui, ui.gate.box.dir
        self.stopped = False  # Ctrl+C, set by the Repl
        self.at = ""          # for the bottom bar
        self.tokens = 0       # of all its goals

    @property
    def _over(self) -> bool:
        return self.stopped or self.ui.exit_requested

    async def run(self, first: Item | None) -> None:
        """first: a goal that stopped with its work in the box, which goes on."""
        ui = self.ui
        ui.queue_run, self.at = self, "starting"
        ui.log.write("queue", {"skip": ui.goal_config.queue == "skip"})
        note, began = "it was interrupted", time.monotonic()
        try:
            note = await self._goals(first)
        finally:
            ui.queue_run = None
            if not ui.exit_requested:
                ui._interrupt.clear()
            self._summary(note)
            if not self._over:
                ui.mail.queue([i for i in load(self.folder) if i.state != EARLIER], time.monotonic() - began, self.tokens)
        await ui.tell("the queue ended")
        ui._maybe_lint()

    async def _goals(self, first: Item | None) -> str:
        """Why the queue stopped before its end, or empty."""
        ui, broken = self.ui, 0
        if first is None and not await _free_box(ui):
            return "the box isn't ready"
        while not self._over:
            items = load(self.folder)
            item = first or next((i for i in items if i.state == WAITING), None)
            if item is None:
                return ""
            self.at = f"{next((n for n, i in enumerate(items, 1) if i.id == item.id), 0)} of {len(items)}"
            again, first = first is not None, None
            ui.r.line()
            ui.r.line(f"queue: goal {self.at}: {_short(item.goal)}", "bold")
            try:
                loop = await self._ready(item, again)
            except (OSError, ValueError) as exc:
                return f"the box isn't ready: {exc}"
            try:
                reached = await loop.run(again)
            finally:
                self.tokens += loop.tokens
            self._unread()
            if reached:
                broken = 0
                if not await self._leave_nothing(item.id):
                    return "its last goal passed, but its work couldn't be brought out"
                continue
            if self._over or loop.stopped:
                break
            if ui.goal_config.queue != "skip":
                return "a goal needs you" if self._state(item.id) == NEEDS_YOU else "a goal failed"
            if not await _put_away(ui, item.id):
                return "the work of a goal that failed couldn't be set aside"
            # One goal can break the engine. If the next breaks too, it's the
            # service, or your usage limit: the others would only burn up.
            broken = broken + 1 if (self._why(item.id)).startswith(ENGINE_FAILED) else 0
            if broken == 2:
                return "the agent couldn't work twice in a row, so the rest would fail too"
        return "you stopped it"

    async def _ready(self, item: Item, again: bool) -> Any:
        """The box and the conversation, for this goal and with its own check."""
        from twinloop.goal import GoalLoop

        ui = self.ui
        saved = ui._saved_goal()
        if not again:
            await ui.new_conversation()
            await ui.gate.fill_box()
        await ui.gate.hold_notes()
        loop = GoalLoop(ui, item.goal, item.check, cfg=ui.goal_config, folder=self.folder, also=saved.also if again else [],
                        told=saved.told if again else 0, frozen=item.freeze)
        loop.queued, loop.hints = item.id, False
        ui.r.dim(f"check: {shown(loop.check)}")
        if loop.frozen:
            ui.r.dim(f"frozen: {ui._some(loop.frozen)}")
        return loop

    def _unread(self) -> None:
        """Messages this goal's agent never read aren't for the next one."""
        self.ui._last_done = None
        self.ui.take_queued()

    async def _leave_nothing(self, key: str) -> bool:
        """The goal passed. What didn't come out isn't for the next goal."""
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
        passed = sum(i.state == PASSED for i in goals)
        r.line()
        r.line(f"queue {'stopped' if note else 'finished'}: {passed} of {len(goals)} goal{'s' * (len(goals) != 1)} passed"
               + (f" · {shown(note)}" if note else ""), "bold green" if passed == len(goals) else "bold yellow")
        for n, item in enumerate(items, 1):
            if item.state != EARLIER:
                _show_one(self.ui, n, item)
        if any(i.state == WAITING for i in items):
            r.dim("  :queue start goes on")
        self.ui.log.write("queue_end", {"why": note, "goals": [{"id": i.id, "state": i.state, "why": i.why, "held": i.held} for i in goals]})
