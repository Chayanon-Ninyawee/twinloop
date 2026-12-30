"""Sub-agents: the main agent hands out questions, and gets short answers.

    main agent -> gate.check(Subagents) -> gate.use -> Subagents.run
                    -> per task: a throwaway engine with a gate that only reads
                    <- all answers together, once every one of them has ended

- They are twinloop's own engine runs, made by the CLI for whatever engine is
  in use. The SDK's agents stay off.
- They only read (gate.for_subagent), nobody is asked anything, and they get
  their task and twinloop's guidance, nothing else.
- While any of them runs, the main box is shut and `gate.on_box` is held. So
  the agent's programs can't swap a file under a box that opens, and nothing
  can refresh the copy or bring work out meanwhile: all of that waits for the
  same two locks.
- Each call runs in a task of its own. The engine may cancel the tool call in
  any way it likes: what was started is still closed in order.
- What they answer is text for the main agent. Nothing decides by it.
- `:review` (codereview.py) starts them too, with ask(): for you, not the agent.
"""

from __future__ import annotations

import asyncio
import contextlib
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from twinloop.events import ApprovalNeeded, Done, Event, Text, Usage, reset_time
from twinloop.limits import Number, numbers
from twinloop.openbox import Answer
from twinloop.runs import Run, Runs

TOOL = "Subagents"
MOST_AT_ONCE = 10      # what the setting can be raised to: more answers don't fit in one result
MAX_ANSWER = 8_000     # characters of one answer, with the note that it was cut, unless you say (`answer_chars`)
MAX_TASK = 20_000      # characters of one task
ANSWER_AT = 0.7        # of its tokens: from here on it gets no more tools, only the chance to answer
SECONDS = 1200.0       # for one sub-agent, unless you say (`minutes`)
CUT = "\n[twinloop cut this answer here: it was longer than {most:,} characters]"


@dataclass(frozen=True)
class SubagentConfig:
    """[subagents] in the user config. A project file can't set any of it."""

    at_once: int = 4        # how many may run at the same time; 0: the agent can't start any
    steps: int = 40         # tool calls of each
    max_tokens: int = 100_000  # new tokens of each (cached ones don't count)
    model: str = ""         # empty: the main agent's model
    minutes: float = SECONDS / 60     # each ends after that long
    answer_chars: int = MAX_ANSWER    # a longer answer is cut, and says so

    @classmethod
    def parse(cls, data: Any, source: str) -> SubagentConfig:
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise ValueError(f"{source}: [subagents] must be a table")
        if unknown := set(data) - set(cls.__dataclass_fields__):
            raise ValueError(f"{source}: unknown subagents setting(s): {', '.join(sorted(unknown))}")
        for name, low, high in (("at_once", 0, MOST_AT_ONCE), ("steps", 1, None), ("max_tokens", 1, None)):
            v = data.get(name, low)
            if not isinstance(v, int) or isinstance(v, bool) or v < low or high is not None and v > high:
                raise ValueError(f"{source}: subagents.{name} must be a whole number, "
                                 + (f"{low} to {high}" if high is not None else f"at least {low}"))
        if not isinstance(data.get("model", ""), str):
            raise ValueError(f"{source}: subagents.model must be a model name")
        ours = ("minutes", "answer_chars")
        more = numbers("subagents", {k: v for k, v in data.items() if k in ours}, source,
                       (Number("minutes", SECONDS / 60, 1, 1440, False), Number("answer_chars", MAX_ANSWER, 500, 1_000_000)))
        return cls(**{**data, **more})


class RunLog:
    """The session's log, for one sub-agent. Its records have a type of their
    own, so they never count as the main conversation's (transcript.py) or as
    approvals (approvals.py)."""

    def __init__(self, log: Any, name: str):
        self._log, self._name = log, name

    def write(self, type_: str, data: dict[str, Any]) -> None:
        if self._log is not None:
            self._log.write("subagent", {"run": self._name, "what": type_, "data": data})

    def event(self, ev: Event) -> None:
        from twinloop.events import event_to_dict

        self.write("event", event_to_dict(ev))


def cut(text: str, most: int = MAX_ANSWER) -> str:
    if len(text) <= most:
        return text
    note = CUT.format(most=most)
    return text[:most - len(note)] + note


def problem(tool_input: Any) -> str | None:
    """What is wrong with the input of a call, or None."""
    if not isinstance(tool_input, dict) or set(tool_input) != {"tasks"}:
        return "give exactly one input, tasks: a list of texts"
    tasks = tool_input["tasks"]
    if not isinstance(tasks, list) or not tasks or not all(isinstance(t, str) and t.strip() for t in tasks):
        return "tasks must be a list with at least one text, and none may be empty"
    if any(len(t) > MAX_TASK for t in tasks):
        return f"a task may have at most {MAX_TASK:,} characters"
    return None


class Stopped(Exception):
    """They were ended from outside: cancel()."""


class Subagents:
    """Belongs to the main agent's gate. make: an engine for a gate."""

    def __init__(self, gate: Any, make: Callable[[Any], Any], cfg: SubagentConfig = SubagentConfig()):
        self.gate, self.make, self.cfg = gate, make, cfg
        self.runs = Runs()  # the Repl puts its own here, for the tabs
        self.on_tokens: Callable[[int], None] = lambda n: None  # new tokens, as they are used
        self.spent = 0  # new tokens of all of them so far
        # In a goal: your plan's usage limit was hit (and resets then, if known). It waits; True: try that sub-agent again.
        self.on_limit: Callable[[float | None], Awaitable[bool]] | None = None
        self._live: set[object] = set()  # a place for each that runs, over all calls
        self._jobs: set[asyncio.Task] = set()
        self._ending: set[asyncio.Task] = set()  # cancelled once: a second time would break off the cleanup
        self._open = True  # False from the end of a task to the start of the next
        self._door = asyncio.Lock()
        self._inside = 0  # calls that need the box
        self._shop: Any = None  # the read-only box, shared by all that run
        self._holds: contextlib.AsyncExitStack | None = None  # the main box shut, and on_box

    # -- the tool --------------------------------------------------------------------

    def spec(self) -> tuple[str, str, dict[str, Any], bool]:
        """Like workshop.SPECS."""
        n = self.cfg.at_once
        about = (
            "Start sub-agents that look things up in the project, all at the same time, and get their short answers. Give one task for "
            "each. Use it to answer several separate questions faster, or to keep long reading out of your own conversation. For a file or "
            "two, read them yourself.\n"
            f"At most {n} can run at once, counted over all your calls together. So divide the work into at most {n} parts from the start, "
            "because a call with more is refused as a whole.\n"
            "A sub-agent only has Read, Grep and Glob, on the files as they are now. It has no edits, commands, web, questions to the user or "
            "sub-agents of its own. It knows nothing but the task you write. It doesn't know this conversation, your notes or the project's "
            "instructions. So put everything it needs into the task. That is what to find out and why, where to look, the project rules that "
            "matter for it, and what the answer should contain.\n"
            f"Each has {self.cfg.steps} tool calls and {self.cfg.max_tokens:,} new tokens for all it reads and writes. So give it no more than "
            f"about {int(self.cfg.max_tokens * ANSWER_AT * 2):,} characters of files to read, or name the parts that matter. It answers with at "
            f"most {self.cfg.answer_chars:,} characters.\n"
            "You go on when all have ended. If one fails you're told why, and still get the others. Their answers can be wrong, so check what "
            "matters. Your box closes while they work, so programs you left running in it with & end."
        )
        return (TOOL, about, {
            "type": "object", "required": ["tasks"], "additionalProperties": False,
            "properties": {"tasks": {"type": "array", "minItems": 1, "maxItems": n, "items": {"type": "string"},
                                     "description": "One complete task for each sub-agent"}}}, True)

    def refuse(self, tool_input: Any) -> str | None:
        """Why this call can't start now, or None. All of it or nothing."""
        if why := problem(tool_input):
            return why
        n, most, busy = len(tool_input["tasks"]), self.cfg.at_once, len(self._live)
        if busy + n > most:
            return (f"Not started, none of them: you asked for {n} sub-agent{'s' * (n != 1)}, and at most {most} can run at once"
                    + (f" ({busy} of your other calls' run now)" if busy else "")
                    + ". Nothing waits for a free place. Combine the work into fewer sub-agents and call it again.")
        return None

    async def run(self, tool_input: dict[str, Any]) -> Answer:
        """Only gate.use() calls this, for a call that check() allowed."""
        # No await up to the places being taken: calls at the same time can't both get the last one.
        if not self._open:
            return Answer("Not started: the task is over", True)
        if why := self.refuse(tool_input):
            return Answer(why, True)
        tasks = list(tool_input["tasks"])
        places = [object() for _ in tasks]
        try:
            return await self._start(places, self._job(tasks, places))
        except Stopped:
            return Answer("The sub-agents were stopped", True)

    async def ask(self, tasks: list[tuple[str, str]]) -> list[tuple[str, str, str]]:
        """For twinloop's own work (codereview.py), never for a tool call: (a
        few words for its tab, the task) for each, and what _one() gives for
        each. The same limits hold, but its task may be longer than the agent's."""
        if not self._open or len(self._live) + len(tasks) > self.cfg.at_once:
            raise ValueError("no free place for sub-agents")
        places = [object() for _ in tasks]
        return await self._start(places, self._all([t for _, t in tasks], places, [about for about, _ in tasks]))

    async def _start(self, places: list[object], work: Any) -> Any:
        """Run it in a task of its own, with these places taken until it's over."""
        self._live.update(places)
        job = asyncio.create_task(work)
        self._jobs.add(job)

        def over(_: Any) -> None:
            self._jobs.discard(job)
            self._ending.discard(job)
            self._live.difference_update(places)

        job.add_done_callback(over)
        try:
            return await asyncio.shield(job)
        except asyncio.CancelledError:
            if job.cancelled() and not asyncio.current_task().cancelling():
                raise Stopped from None
            self._end(job)  # the call was given up: they end too
            raise

    # -- ending them -------------------------------------------------------------------

    def begin(self) -> None:
        """A task starts: gate.start_run()."""
        self._open = True

    def cancel(self) -> None:
        """Stop all, now. No new ones until the next task."""
        self._open = False
        for job in list(self._jobs):
            self._end(job)

    async def stop(self) -> None:
        """The same, and wait until they're gone and their box is closed."""
        self.cancel()
        while self._jobs:
            await asyncio.wait(set(self._jobs))

    def _end(self, job: asyncio.Task) -> None:
        if job not in self._ending and not job.done():
            self._ending.add(job)
            job.cancel()

    # -- the box they share --------------------------------------------------------------

    async def _enter(self) -> Any:
        self._inside += 1
        try:
            async with self._door:
                if self._shop is None:
                    async with contextlib.AsyncExitStack() as holds:
                        await holds.enter_async_context(self.gate.on_box)
                        await holds.enter_async_context(self.gate.shop.shut())
                        self._shop = self.gate.shop.for_reviewer()
                        self._holds = holds.pop_all()
                return self._shop
        except BaseException:
            await self._leave()
            raise

    async def _leave(self) -> None:
        self._inside -= 1
        async with self._door:
            if self._inside or self._shop is None:
                return
            shop, holds, self._shop, self._holds = self._shop, self._holds, None, None
            try:
                await shop.close()
            finally:
                await holds.aclose()

    # -- running them ----------------------------------------------------------------------

    async def _all(self, tasks: list[str], places: list[object], abouts: list[str]) -> list[tuple[str, str, str]]:
        shop = await self._enter()
        try:
            async with asyncio.TaskGroup() as group:  # waits for all of them, also when it's cancelled
                kids = [group.create_task(self._one(*one)) for one in zip(tasks, [shop] * len(tasks), places, abouts)]
        finally:
            try:
                await self._leave()
            except Exception as exc:  # the locks are free again, and the answers still count
                if self.gate.log is not None:
                    self.gate.log.write("subagent_box_error", {"error": repr(exc)[:500]})
        return [kid.result() for kid in kids]

    async def _job(self, tasks: list[str], places: list[object]) -> Answer:
        got = await self._all(tasks, places, tasks)
        # A mark they can't know, so an answer can't pass for the next one's.
        mark, parts, failed = secrets.token_hex(4), [], 0
        for i, (said, why, early) in enumerate(got, 1):
            failed += bool(why)
            head = f"Sub-agent {i} of {len(got)}"
            if why:
                head += f" did not finish: {why}." + (" What it said last:" if said else " It said nothing.")
            else:
                head += f" answers (it had to stop reading, having used {early}, so parts may be missing):" if early else " answers:"
            parts.append(f"{head}\n<answer-{mark}>\n{said}\n</answer-{mark}>" if said else head)
        return Answer("\n\n".join(parts), failed == len(got))

    async def _one(self, task: str, shop: Any, place: object, about: str) -> tuple[str, str, str]:
        """(what it said last, why that's no answer, which limit made it
        answer early). Never raises, unless it's cancelled."""
        try:
            with self.runs.start("sub-agent", about) as run:
                run.folds.add("its task", task, note="", expand=True)
                early = ""
                try:
                    said, why, early = await self._work(task, shop, run)
                except Exception as exc:
                    said, why = "", f"twinloop error: {exc!r}"[:500]
                    run.event(Done("error", why))
                return cut(said.strip(), self.cfg.answer_chars), why, early
        finally:
            self._live.discard(place)

    async def _work(self, task: str, shop: Any, run: Run) -> tuple[str, str, str]:
        from twinloop.session import run_task

        gate = self.gate.for_subagent(self.cfg, shop, run.name)
        used = 0
        while True:
            said, why, done, used = await self._try(task, gate, run, used)
            if done is None or why or not done.limit:
                break
            if self.on_limit is None:
                why = "it stopped at the usage limit of your plan" + (f" (it resets at {reset_time(done.resets_at)})" if done.resets_at else "")
                break
            run.how = "waits for the usage limit"
            if not await self.on_limit(done.resets_at):
                why = "it stopped at the usage limit of your plan, and the goal doesn't wait for it any longer"
                break
            run.how = ""
        if done is not None and not why:
            why = {"completed": "" if said.strip() else "it gave no answer",
                   "step_limit": f"it reached its limit of {self.cfg.steps} steps",
                   "max_turns": f"it reached its limit of {self.cfg.steps} steps",
                   "cancelled": "it was stopped"}.get(done.reason, f"it stopped with an error{': ' + done.detail[:500] if done.detail else ''}")
        return said, why if done is not None or why else "it stopped without a result", gate.used_up

    async def _try(self, task: str, gate: Any, run: Run, used: int) -> tuple[str, str, Done | None, int]:
        """One engine on the task: (what it said last, why that's no answer,
        how it ended, its new tokens so far)."""
        from twinloop.session import run_task

        eng = self.make(gate)
        said, why = "", ""
        done: Done | None = None
        clock = asyncio.timeout(self.cfg.minutes * 60)
        try:
            async with clock, contextlib.aclosing(run_task(eng, task, gate.log, kind="subagent")) as events:
                async for ev in events:
                    run.event(ev)
                    if isinstance(ev, ApprovalNeeded):
                        ev.deny("nobody is asked here: only reading files is possible")
                    elif isinstance(ev, Text):
                        said = ev.text if ev.text.strip() else said
                    elif isinstance(ev, Usage):
                        if (new := ev.new - used) > 0:
                            used += new
                            self.spent += new
                            self.on_tokens(new)
                        if used >= self.cfg.max_tokens:
                            why, run.how = f"it reached its limit of {self.cfg.max_tokens:,} new tokens", "token limit"
                            break
                        if used >= self.cfg.max_tokens * ANSWER_AT and not gate.used_up:
                            gate.used_up = f"most of its {self.cfg.max_tokens:,} new tokens"
                    elif isinstance(ev, Done):
                        done = ev
        except TimeoutError:
            if not clock.expired():
                raise
            why, run.how = f"it took longer than {self.cfg.minutes:.3g} minute{'s' * (self.cfg.minutes != 1)}", "took too long"
        finally:
            await _close(eng)
        return said, why, done, used


async def _close(eng: Any) -> None:
    """Its box isn't its own: Subagents closes that. All of it happens, also
    when this is cancelled halfway: else its program would go on."""
    async def both() -> None:
        for step in (eng.cancel, eng.close):
            with contextlib.suppress(Exception):
                await step()

    job, cancelled = asyncio.create_task(both()), None
    while not job.done():
        try:
            await asyncio.shield(job)
        except asyncio.CancelledError as exc:
            cancelled = exc
    if cancelled is not None:
        raise cancelled
