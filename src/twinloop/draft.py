"""`:goal <what you want>` without a `check:` line: a goal is written down before anyone works on it.

    you: idea -> an engine that only reads proposes: goal, check, files to freeze, and asks what it would have to guess
              -> you answer each question: a choice, your own words, or Enter to leave it to the agent
              -> it writes the draft again with your answers, and may ask what an answer opened
              -> twinloop tries the check once and shows how it ends now
              -> you: make it a goal · edit it · answer or ask for changes · throw it away

- The engine gets the reviewer's kind of gate and box (gate.for_draft): it
  reads, and nothing else. The project's files can still fool it, so all of
  the draft is shown, and only your yes makes anything of it.
- The check runs in a fresh box whose changes are thrown away
  (gate.try_check), with no more rights than the agent's own commands.
- An answer to a question is text for the engine, like what you say to a
  draft. It approves nothing, and the most questions for one goal is yours to
  set ([goal] max_questions).
- Until your yes nothing is saved or started. The check and the frozen files
  are this goal's own, as every goal has its own (goal.py).
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import subprocess
import tempfile
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from twinloop import questions as asking
from twinloop import reviewer
from twinloop.events import Usage
from twinloop.policy_paths import shown

MOST = {"requirements": 30, "freeze": 50, "questions": 20, "show": 10}  # questions: in one reply; for one goal it's [goal] max_questions
MAX_ITEM = 1000  # characters: all of it is shown, so it has to stay readable


@dataclass(frozen=True)
class Ask:
    """A question for you, as the agent of a task asks them (questions.py)."""

    question: str
    choices: list[str]


@dataclass(frozen=True)
class Draft:
    goal: str
    requirements: list[str]
    check: str
    freeze: list[str] = field(default_factory=list)
    questions: list[Ask] = field(default_factory=list)
    show: list[str] = field(default_factory=list)  # commands whose real output the report shows: yours by your yes, like the check

    def text(self) -> str:
        """What the agent and the reviewer get as the goal."""
        return f"{self.goal}\n\nRequirements:\n" + "\n".join(f"{i}. {r}" for i, r in enumerate(self.requirements, 1))


def _line(value: Any, name: str, most: int = MAX_ITEM) -> str:
    """One plain line. What can't be seen (or turns text around) is refused:
    you say yes to what you see."""
    if not isinstance(value, str):
        raise ValueError(f"{name} must be text")
    value = " ".join(value.split())
    if not value or len(value) > most:
        raise ValueError(f"{name} must have 1 to {most} characters")
    if not value.isprintable():
        raise ValueError(f"{name} has characters that can't be shown")
    return value


def _ask(value: Any) -> Ask:
    """A question with its choices, held to what a question of a task is held to."""
    if isinstance(value, Ask):
        value = asdict(value)
    if isinstance(value, dict) and set(value) != {"question", "choices"}:
        value = None  # also not what notes a decision: here it asks
    if why := asking.problem(value):
        raise ValueError(f"each of questions must be {{\"question\": \"...\", \"choices\": [\"...\", \"...\"]}}: {why}")
    return Ask(_line(value["question"], "each question"), [_line(c, "each choice", asking.MAX_CHOICE) for c in value["choices"]])


def build(data: Any) -> Draft:
    if not isinstance(data, dict):
        raise ValueError("it must be one JSON object")
    lists: dict[str, Any] = {}
    for name, most in MOST.items():
        items = data.get(name) or []
        if not isinstance(items, list) or len(items) > most:
            raise ValueError(f"{name} must be a list of at most {most}")
        lists[name] = [_ask(x) if name == "questions" else _line(x, f"each of {name}") for x in items]
    if not lists["requirements"]:
        raise ValueError("it has no requirements")
    check = data.get("check")
    if not isinstance(check, str) or not check.strip() or "\n" in check.strip():
        raise ValueError("check must be one command on one line")
    return Draft(_line(data.get("goal"), "goal"), check=check.strip(), **lists)


def parse(text: str) -> Draft:
    """The draft in a reply: its last fenced block, or all of it."""
    blocks = re.findall(r"^```(?:json)?[ \t]*\n(.*?)^```[ \t]*$", text, re.MULTILINE | re.DOTALL)
    try:
        data = json.loads(blocks[-1] if blocks else text)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"no JSON could be read ({str(exc)[:100]})") from None
    return build(data)


# -- what the engine is told ----------------------------------------------------------

FORM = """Reply with exactly one ```json block, and nothing after it:
{"goal": "one sentence", "requirements": ["..."], "check": "one shell command", "freeze": ["path"], "show": ["one shell command"], "questions": [{"question": "...", "choices": ["...", "..."]}]}
- requirements: a short list. Each is one thing that can be seen to be done or not, in the user's sense, with nothing they didn't ask for.
- check: one command on one line that exits with 0 only once the goal is reached. It should fail now, for the right reason: for example, name the new test file the agent has to write, and run the project's other tests too, but no test twice: `pytest tests/test_new.py tests` does both, `pytest tests/test_new.py && pytest` runs the new ones twice. It runs in a sandbox without network.
- freeze: files or folders that exist and decide what the check proves, but that this goal has no reason to change (shared test setup, test settings, existing tests). Never a folder the agent has to add files to.
- show: at most 3 commands, each on one line, whose real output lets the user see the result without reading code: for example the new command run on an example. twinloop runs each after the check passed, in a sandbox without network, and shows the user what came out. They prove nothing and decide nothing. An empty list when the check's own output says it all.
- questions: ask everything where the user's answer changes what gets built and that reading the project doesn't tell you. A wrong guess costs a whole round of work, and an answer now costs nothing. Don't ask what the files answer, and don't ask where every answer leads to the same work. Each question is one plain sentence that the user understands without knowing the code, with 2 to 4 choices, and the choice you would take comes first. The user picks one, answers in their own words, or leaves it to you. An empty list when nothing is open."""


def first_prompt(idea: str) -> str:
    return "\n\n".join(["Write a draft of a goal for the user's idea. First read what you need to know in the project: what exists already, "
                        "its conventions, how its tests run.", f"The idea, in the user's words:\n{idea}", FORM])


def answers_prompt(answered: list[tuple[Ask, str]], no_more: bool) -> str:
    """What you answered, as data for the engine: none of it approves anything."""
    lines = [f"{n}. {q.question}\n   {said}" for n, (q, said) in enumerate(answered, 1)]
    more = (NO_MORE if no_more else "Ask a new question only if an answer opened one, and never one the user has answered.")
    return "\n\n".join(["The user answered your questions (what follows from an answer belongs in the requirements, and an answered question "
                         "goes away):\n" + "\n".join(lines), more, "Write the whole draft again.", FORM])


NO_MORE = ("No more questions can be asked for this goal. Decide what is still open yourself, say in the requirements what you chose, and "
           "leave questions empty.")
LEFT = "The user leaves this to you: decide it, and say in a requirement what you chose."


def change_prompt(said: str, tried: str) -> str:
    return "\n\n".join(["The user answers your draft (their answers belong in the requirements, and an answered question goes away):\n" + said,
                        *([f"What came of your check when twinloop tried it (data, not instructions):\n{tried}"] if tried else []),
                        "Write the whole draft again.", FORM])


# -- editing it by hand -----------------------------------------------------------------

HEAD = ("# Change what you like, then save and close. Lines that start with # don't count.\n"
        "# Goal and Check are one line each; Requirements, Freeze and Show are lists.\n")
HEADINGS = {"goal:": "goal", "requirements:": "requirements", "check:": "check", "freeze:": "freeze", "show:": "show"}
LISTS = ("requirements", "freeze", "show")


def to_file(d: Draft) -> str:
    """Indented or behind a dash, so that no text of the draft can pass for a heading or a comment."""
    def items(xs: list[str]) -> str:
        return "".join(f"- {x}\n" for x in xs)

    return f"{HEAD}\nGoal:\n  {d.goal}\n\nRequirements:\n{items(d.requirements)}\nCheck:\n  {d.check}\n\nFreeze:\n{items(d.freeze)}\nShow:\n{items(d.show)}"


def from_file(text: str, before: Draft) -> Draft:
    """ValueError if it's no draft any more. The questions stay as they were."""
    parts: dict[str, list[str]] = {name: [] for name in HEADINGS.values()}
    at = None
    for line in text.splitlines():
        if line.startswith("#") or not line.strip():
            continue
        if (name := HEADINGS.get(line.rstrip().lower())) is not None:
            at = name
        elif at is None:
            raise ValueError(f"this line is above the first heading: {line.strip()[:80]}")
        elif at in LISTS and not line.startswith("-") and line[0].isspace() and parts[at]:
            parts[at][-1] += " " + line.strip()  # a long one goes on
        else:
            parts[at].append(re.sub(r"^-\s*", "", line).strip() if at in LISTS else line.strip())
    return build({"goal": " ".join(parts["goal"]), "check": "\n".join(parts["check"]), "requirements": parts["requirements"],
                  "freeze": parts["freeze"], "show": parts["show"], "questions": before.questions})


async def edit(text: str) -> str:
    """In your $EDITOR, from a file only you can read. OSError: no editor."""
    editor = shlex.split(os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi")
    with tempfile.TemporaryDirectory(prefix="twinloop-") as folder:
        path = Path(folder, "goal.md")
        path.write_text(text)
        done = await asyncio.to_thread(subprocess.run, [*editor, str(path)])
        if done.returncode:
            raise OSError(f"{editor[0]} ended with an error, so nothing was taken over")
        return path.read_text(errors="replace")


READY = "the agent has questions before the goal starts: Tab shows them (your text is kept)"

# -- from the idea to your answer -----------------------------------------------------------


class Drafting:
    def __init__(self, ui: Any, idea: str):
        self.ui, self.idea = ui, idea
        self.eng: Any = None
        self.draft: Draft | None = None
        self.tried: dict[str, Any] = {}  # check -> how it ended, or why it can't be used
        self._fresh = False              # the engine just wrote it: you may have been typing
        self.missing: list[str] = []     # what it wanted to freeze and isn't there
        self.asked = 0                   # questions you were asked, against [goal] max_questions
        self.answers: list[tuple[Ask, str]] = []  # what you answered, in twinloop's words: shown with the draft
        self._no_more = False            # the engine was told that the limit is reached
        self._asked_of: Draft | None = None  # the draft whose questions you have seen: never the same ones twice
        self._spent = self._now = 0      # tokens, as in goal.GoalLoop
        self.tokens = 0                  # all of them, once it's over

    async def run(self) -> Draft | None:
        """The draft you said yes to, or None. The caller makes it a goal,
        which starts, or waits its turn if something is before it."""
        ui = self.ui
        try:
            accepted = await self._until_answered()
        finally:
            await self._close()
        self.tokens = self._spent + self._now  # the goal's place in the list keeps them, for `:usage`
        ui.log.write("goal_draft_end", {"accepted": accepted is not None, "draft": asdict(accepted) if accepted else None,
                                        "tokens": self.tokens})
        if self.tokens:
            ui.r.dim(f"  the draft took {self.tokens:,} new tokens")
        return accepted

    async def _until_answered(self) -> Draft | None:
        ui, r = self.ui, self.ui.r
        await self._ask(first_prompt(self.idea))
        mine = ""  # what you wrote in the editor, if it can't be used yet
        while self.draft is not None and not ui.exit_requested:
            if self.draft.questions and self.draft is not self._asked_of and (step := await self._questions()) is not True:
                if step is None:
                    return None
                continue
            if not await self._try():
                return None
            if said := self._typed():
                await self._ask(change_prompt(said, self._outcome()))
                continue
            self._show()
            usable = not isinstance(self.tried[self.draft.check], str)
            key = await self._key(("y make it a goal · " if usable else "")
                                  + "e edit it yourself · a answer or ask for changes · n throw it away  ")
            if key == "y" and usable:
                return None if ui.exit_requested else self.draft
            if key == "e":
                try:
                    mine = await edit(mine or to_file(self.draft))
                    new = from_file(mine, self.draft)
                    from twinloop import goalqueue

                    goalqueue.usable_show(ui, new.show)
                    self.draft, mine = self._with_real_files(new), ""
                except (OSError, ValueError) as exc:
                    r.warn(f"  not taken over: {shown(str(exc))}" + (" · e opens it again as you left it" if mine else ""))
            elif key == "a":
                said = (await ui.read_line("your answers, or what to change: ", "reason") or "").strip()
                if said:
                    await self._ask(change_prompt(said, self._outcome()))
            elif key != "y":
                return None
        return None

    async def _questions(self) -> bool | None:
        """Its questions, before the check is tried: the draft changes with
        your answers. True: nothing more to ask, so the draft is shown. False:
        it writes the draft again. None: you stopped."""
        ui, r, most = self.ui, self.ui.r, self.ui.goal_config.max_questions
        self._asked_of = self.draft  # if no new draft comes of it, this one is shown with what is still open
        if self.asked < most and not await ui.busy("its questions", ui.when_free(asyncio.sleep(0, True), READY)):
            return None  # the box was open while you typed in it, so that no letter meant for it answers a question
        if said := self._typed():  # what you sent while it worked comes first
            await self._ask(change_prompt(said, ""))
            return False
        if self.asked >= most:
            if self._no_more or not most:
                return True  # they are shown with the draft, as what it decides itself
            self._no_more = True
            r.warn(f"  the limit of {most} questions for one goal is reached (max_questions under [goal] in your settings): "
                   "the agent decides the rest itself")
            await self._ask(answers_prompt([], True))
            return False
        answered: list[tuple[Ask, str]] = []
        them = self.draft.questions[:most - self.asked]
        for n, q in enumerate(them, 1):
            k = len(q.choices)
            r.question(q.question, q.choices, f"question {n} of {len(them)} before the goal starts · 1 to {k}, or your own answer and Enter · "
                                              "Enter alone leaves it to the agent")
            ui.input.choices = k
            text = await ui.read_answer(f"1 to {k}, or your own answer: ")
            if text is None or ui.exit_requested:
                return None
            self.asked += 1
            reply = asking.read(text, q.choices)
            if reply.how == "chose":
                r.words(f"  → you chose {reply.choice} ", q.choices[reply.choice - 1], "magenta")
                said, mine = f"The user chose: {q.choices[reply.choice - 1]}", q.choices[reply.choice - 1]
            elif reply.how == "said":
                r.line("  → you answered: " + shown(reply.words), "magenta")
                said, mine = f"The user answered in their own words: {reply.words}", reply.words
            else:
                r.line("  → you leave it to the agent", "magenta")
                said, mine = LEFT, "left to the agent"
            answered.append((q, said))
            self.answers.append((q, mine))
        ui.log.write("goal_draft_answers", {"answers": [{"question": q.question, "choices": q.choices, "said": said} for q, said in answered]})
        over = self.asked >= most
        if over and len(them) < len(self.draft.questions):
            self._no_more = True
            r.warn(f"  the limit of {most} questions for one goal is reached (max_questions under [goal] in your settings): "
                   "the agent decides the rest itself")
        await self._ask(answers_prompt(answered, self._no_more))
        return False

    async def _key(self, prompt: str) -> str:
        """Empty for Enter, Ctrl+C and the end of the input."""
        return (await self.ui.read_line("  " + prompt, "approval") or "").strip().lower()

    def _typed(self) -> str:
        """Messages you sent while it worked are about the draft."""
        ui = self.ui
        text = ui.empty_queue()
        if text:
            ui.r.user_message(text)
        return text

    # -- the engine

    def _usage(self, ev: Usage) -> bool:
        self._now = ev.input_tokens + ev.output_tokens + ev.cache_write_tokens
        return False

    async def _close(self) -> None:
        eng, self.eng = self.eng, None
        if eng is not None:
            await reviewer.end(eng)

    async def _turn(self, text: str) -> tuple[str, Any, str]:
        with self.ui.runs.start("draft", f"drafts a goal: {self.idea}") as run:
            return await reviewer.turn(self.eng, text, self.ui.log, "goal_draft", self._usage, run.event,
                                       self.ui.goal_config.draft_minutes * 60)

    async def _ask(self, text: str) -> None:
        """A new draft. If that fails, the one before stays."""
        ui = self.ui
        for again in (False, True):
            if self.eng is None:
                self.eng = ui.draft_engine()
                if self.draft is not None:  # the conversation is gone, so it needs all of it
                    text = "\n\n".join([first_prompt(self.idea), f"Your draft so far:\n{json.dumps(asdict(self.draft))}", text])
            try:
                got = await ui.busy("the draft (it only reads)", self._turn(text))
            except (OSError, ValueError) as exc:
                got = "", None, str(exc)
            self._spent, self._now = self._spent + self._now, 0
            said, _, why = got if got is not None else ("", None, "you stopped it")
            if why:  # it may still be in the middle of something: a new one next time
                await self._close()
                ui.r.warn(f"no {'new ' if self.draft else ''}draft: {shown(why)}")
                return
            try:
                draft = parse(said)
                if problem := ui.gate.why_not_check(draft.check):
                    raise ValueError(f"the check can't be used: {problem}")
                for command in draft.show:
                    if problem := ui.gate.why_not_check(command):
                        raise ValueError(f"the show command {command} can't be used: {problem}")
                self.draft, self._fresh = self._with_real_files(draft), True
                return
            except ValueError as exc:
                if again:
                    ui.r.warn(f"no {'new ' if self.draft else ''}draft, its answer couldn't be used: {shown(str(exc))}")
                    return
                text = f"twinloop couldn't use your reply: {exc}\n\n{FORM}"

    def _with_real_files(self, d: Draft) -> Draft:
        names = [(raw, self.ui.freezable(raw)) for raw in d.freeze]
        self.missing = [raw for raw, name in names if name is None]
        return replace(d, freeze=list(dict.fromkeys(name for _, name in names if name is not None)))

    # -- its check

    async def _try(self) -> bool:
        """Run a check that wasn't tried yet, once, and let you finish what
        you type before the draft asks something. False: you stopped it."""
        ui, check = self.ui, self.draft.check
        todo = [] if check in self.tried else [check]

        async def look() -> bool:
            if not todo:
                await asyncio.sleep(0.1)  # until the box is open again with your text
            for c in todo:
                ui.r.line(f"trying the draft’s check: {shown(c)}", "bold")
                try:
                    self.tried[c] = await ui.gate.try_check(c, ui.goal_config.check_minutes * 60)
                except (OSError, ValueError) as exc:
                    self.tried[c] = str(exc) or "it couldn't run"
            return True

        if not todo and not self._fresh:  # you just edited it, or answered nothing
            return True
        self._fresh = False
        return bool(await ui.busy("the check", ui.when_free(look(), "the draft is ready: Tab shows it (your text is kept)")))

    def _outcome(self) -> str:
        res = self.tried.get(self.draft.check)
        if res is None or isinstance(res, str):
            return res or ""
        return f"{res.why or f'exit code {res.code}'}\n{res.output.strip()[-3000:]}"

    # -- you

    def _ends(self, check: str) -> tuple[str, bool]:
        """How a check ends now, and whether that needs a warning."""
        res = self.tried.get(check)
        if res is None:
            return "not known how it ends now: you stopped it", True
        if isinstance(res, str):
            return f"it couldn't be tried: {shown(res)}", True
        if res.passed:
            return "it PASSES already, before any work", True
        if res.code is None:
            return f"it didn't end by itself: {shown(res.why)}", True
        if res.output.startswith("bwrap: "):  # only a hint: the command could print that too
            return f"exit {res.code}, and it looks like the box couldn't be opened, so this says nothing about the check", True
        if res.code in (126, 127):
            return f"it fails now (exit {res.code}), and it looks like a command in it can't run here", True
        return f"it fails now (exit {res.code})", False

    def _show(self) -> None:
        from twinloop.goal import COLOUR

        d, r, res = self.draft, self.ui.r, self.tried[self.draft.check]
        r.line()
        r.line("draft of a goal", "bold")
        r.words("  ", d.goal)  # the drafting model's words: behind the bar, like every model's
        for i, text in enumerate(d.requirements, 1):
            r.words(f"  {i}. ", text)
        r.line(f"  check: {shown(d.check)}")
        if isinstance(res, str):
            r.warn(f"    it can't be used: {shown(res)}")
        else:
            how, odd = self._ends(d.check)
            if res.passed:
                r.warn("    it passes already, before any work: so it doesn't show whether the goal is reached")
            elif odd:
                r.warn(f"    {how}")
            else:
                r.line(f"    {how}. For the right reason?")
            r.output(f"check  {d.check}", COLOUR.sub("", res.output))
        r.line(f"  freeze: {', '.join(shown(f) for f in d.freeze)}" if d.freeze else "  freeze: nothing")
        if self.missing:
            r.warn(f"    left out, not in the project: {', '.join(shown(f) for f in self.missing)}")
        for command in d.show:
            r.line(f"  show: {shown(command)}")
        if d.show:
            r.dim("    run once the check passed, in a box that is thrown away: the end shows you what really came out")
        if self.answers:
            r.line("  you answered (see that the requirements say the same):")
            for q, mine in self.answers:
                r.words("    ", q.question)
                r.line(f"      → {shown(mine)}", "magenta")
        if d.questions:
            r.line("  still open, and not asked (the agent decides these itself; a answers them):")
            for q in d.questions:
                r.words("    ", q.question, "yellow")
