"""The tester of a goal: someone who uses the finished app, after the check
(and the reviewer) said yes.

    check passed, reviewer: met -> tester: works         -> the work comes out
                                           does not work -> its problems go to the agent, next round

- Off by default: `tester = true` under [goal] in the user config.
- Like the reviewer it can only hold work back. A check that failed is never
  tested, and an answer that isn't clear counts as none.
- It gets your goal and the project. Not the agent's words or notes: no
  conversation, no memory, no git history (commit messages are the agent's
  words too), and not the check or its output either.
- Its box (Workshop.for_tester) starts from the same files, with packages
  installed fresh like the check's. Whatever it changes is thrown away.
- Its gate (gate.for_test) lets it read files, run commands in that box, and
  use the Browser, Screen and VM if there are any. Nobody is asked anything.
- A problem counts only if it can be repeated and seen: steps, what was
  expected, what happened, and a picture. Pictures are named by a number that
  twinloop gave them, so nothing in the box can bring in another file.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from twinloop import reviewer
from twinloop.events import Usage

FIX_STEPS = 20     # more, to complete a report that can't be used
SECONDS = 1800.0   # for one test, unless the caller says (`tester_minutes` under [goal]; its steps: `tester_steps`)
MAX_PROBLEMS = 10  # more are left out, and that is said
MAX_PART = 1_500   # characters of one part of the report
MAX_TRIED = 40

PARTS = ("STEPS", "EXPECTED", "HAPPENED", "SCREENSHOT")
PART_LINE = re.compile(rf"[\s>*_#`-]*(TRIED|PROBLEM|{'|'.join(PARTS)}):[*_`]*(.*)")
PICTURES = re.compile(r"\bpictures? ((?:#?\d+(?:, | and )?)+)", re.IGNORECASE)


@dataclass(frozen=True)
class Problem:
    title: str
    steps: str
    expected: str
    happened: str
    picture: int | None  # its number, from 1
    why_none: str = ""   # why there is no picture


@dataclass(frozen=True)
class Test:
    works: bool | None  # None: no clear answer, see why
    tried: tuple[str, ...] = ()
    problems: tuple[Problem, ...] = ()
    left_out: int = 0  # problems over MAX_PROBLEMS
    pictures: tuple[Path, ...] = ()  # all it took, as twinloop saved them
    why: str = ""
    temporary: bool = False  # the service failed: trying again later can help
    limit: bool = False      # the usage limit was hit: no answer, and never a no
    resets_at: float | None = None
    # What it ran, as twinloop's gate saw it (gate.ran): tool, input, what came out, failed. Never from its words.
    ran: tuple[tuple[str, dict[str, Any], str, bool], ...] = ()

    __test__ = False  # for pytest: not a class of tests

    def named(self) -> list[int]:
        """The pictures its report names, or else all it took."""
        found = {int(n) for t in self.tried for m in PICTURES.findall(t) for n in re.findall(r"\d+", m)}
        found |= {p.picture for p in self.problems if p.picture}
        return sorted(n for n in found if 1 <= n <= len(self.pictures)) or list(range(1, len(self.pictures) + 1))


def _cut(text: str) -> str:
    text = text.strip()
    return text if len(text) <= MAX_PART else text[:MAX_PART] + " [... cut ...]"


def _problem(parts: dict[str, list[str]], n: int, pictures: int, visible: bool) -> tuple[Problem | None, str]:
    """(the problem, "") or (None, what is wrong with it)."""
    got = {k: "\n".join(v).strip() for k, v in parts.items()}
    if lacks := [k for k in ("PROBLEM", *PARTS) if not got.get(k)]:
        return None, f"problem {n} has no {' and no '.join(lacks)}"
    shot, number, why_none = got["SCREENSHOT"], None, ""
    if m := re.match(r"(?:pictures? )?#?(\d{1,6})\b", shot, re.IGNORECASE):
        number = int(m[1])
        if not 1 <= number <= pictures:
            return None, f"problem {n} names picture {number}, and there is none with that number"
    elif m := re.match(r"none\b[\s,:;.\u2013\u2014-]*(\S.*)", shot, re.IGNORECASE | re.DOTALL):
        if visible:
            return None, f"problem {n} has no screenshot, although you could see the app"
        why_none = _cut(m[1])
    else:
        return None, f"the SCREENSHOT of problem {n} is neither the number of a picture nor none with the reason"
    return Problem(*(_cut(got[k]) for k in ("PROBLEM", "STEPS", "EXPECTED", "HAPPENED")), number, why_none), ""


def report(text: str, mark: str, pictures: int = 0, used: bool = True, visible: bool = False) -> Test:
    """Read its answer. used: it ran something. visible: it saw the app in a
    browser, on the screen or in a VM, so it could take pictures. Whatever is
    missing or contradicts itself makes the answer unclear."""
    lines = text.strip().splitlines()
    last = lines[-1].strip().strip("*`").strip() if lines else ""
    if not (m := re.fullmatch(rf"VERDICT {mark}: (WORKS|DOES NOT WORK)", last)):
        return Test(None, why="its answer had no clear verdict")
    works = m[1] == "WORKS"
    tried: list[list[str]] = []
    found: list[dict[str, list[str]]] = []
    part: list[str] | None = None
    for line in lines[:-1]:
        if not (m := PART_LINE.fullmatch(line)):
            if part is not None:
                part.append(line)
            continue
        name, part = m[1], [m[2].strip()]
        if name == "TRIED":
            tried.append(part)
        elif name == "PROBLEM":
            found.append({name: part})
        elif not found:
            return Test(None, why=f"its report has {name} before any PROBLEM")
        elif name in found[-1]:
            return Test(None, why=f"problem {len(found)} has {name} twice")
        else:
            found[-1][name] = part
    did = tuple(_cut(" ".join(" ".join(t).split())) for t in tried if " ".join(t).strip())[:MAX_TRIED]
    if not used:
        return Test(None, did, why="it never used the app")
    if not did:
        return Test(None, why="it didn't say what it tried")
    if works and found:
        return Test(None, did, why="it says that it works, and names problems")
    if not works and not found:
        return Test(None, did, why="it says that it does not work, and names no problem")
    problems = []
    for n, parts in enumerate(found, 1):
        problem, why = _problem(parts, n, pictures, visible)
        if problem is None:
            return Test(None, did, why=why)
        problems.append(problem)
    return Test(works, did, tuple(problems[:MAX_PROBLEMS]), max(0, len(problems) - MAX_PROBLEMS))


def describe(test: Test, where: Callable[[int], str]) -> str:
    """Its problems in words. where: what to say for a picture."""
    out = []
    for n, p in enumerate(test.problems, 1):
        shot = where(p.picture) if p.picture else f"none ({p.why_none})"
        rows = [f"Problem {n}: {p.title}", f"Steps to repeat it: {p.steps}", f"Expected: {p.expected}", f"What happened: {p.happened}",
                f"Screenshot: {shot}"]
        out.append("\n".join(rows))
    if test.left_out:
        out.append(f"({test.left_out} more problems are left out)")
    return "\n\n".join(out)


EYES = {"Browser": "Browser, for web pages", "Screen": "Screen, for programs with windows (and for a terminal, if one is installed)",
        "VM": "VM, for whole systems, if the user registered an image"}


def prompt(goal: str, eyes: list[str], mark: str) -> str:
    if eyes:
        see = ("To see and use the app like a person you have: " + "; ".join(EYES[e] for e in eyes) + ". Use what fits the app. Each screenshot "
               "gets a number. Take one of every result that can be seen, and of every problem.")
        shot = ("<the number of the picture that shows it. Only if you used the app without " + ", ".join(eyes) + ": none, and why; then HAPPENED "
                "quotes the exact output>")
    else:
        see = ("There is no browser, screen or virtual machine here, so use the app from the command line, and requests to its server if it has "
               "one. That you can't see it is no problem of the app.")
        shot = "none, <why>; HAPPENED then quotes the exact output"
    return f"""An app or program was changed to reach a goal. Use the finished result like the person who asked for it would, and find out what doesn't work.

The goal, in the user's words:
<goal-{mark}>
{goal}
</goal-{mark}>

Find out how it is started (its README, its files), start it with Bash, and use it. {see}
Go through the goal point by point: do what a person would do with each. Then try what people really do: leave something empty, type something wrong or very long, do things twice or in another order, reload, go back. Running the project's own tests is not using it. If it's a library or a tool for the command line, use it as its users do.

Report only what is really broken, or not as the goal asks, and only after you saw it happen yourself and could repeat it. Taste, ideas for more, and what this box lacks (network, git history, sound) are no problems. Don't fix anything.

Your last message is your report, and only that is read. First one line for each thing you tried:
TRIED: <what you did, and what came of it, in a short sentence> [picture <number>]

Then for each problem all of these, each beginning on a line of its own:
PROBLEM: <what is wrong, in one line>
STEPS: <every step from starting the app on, exact enough to repeat it>
EXPECTED: <what should have happened>
HAPPENED: <what happened instead>
SCREENSHOT: {shot}

End with exactly one of these as the last line. The second one whenever you name a problem, and only then:
VERDICT {mark}: WORKS
VERDICT {mark}: DOES NOT WORK"""


def fix_prompt(why: str) -> str:
    return (f"twinloop: your report can't be used: {why}. Your box and what you started in it are still there. Do what is missing (you have {FIX_STEPS} "
            "more steps), then send the whole report again in the form you were given, with the verdict as its last line.")


async def run(make_engine: Callable[[Any], Any], gate: Any, goal: str, log: Any, on_usage: Callable[[Usage], bool], next_turn: Callable[[], None],
              tab: Any, seconds: float | None = None) -> Test:
    """One test with a throwaway engine, in the box of `gate` (gate.for_test).
    on_usage: True stops it. next_turn: the engine counts its tokens anew
    from here. tab: the runs.Run to show it in."""
    mark = reviewer.new_mark()
    text = prompt(goal, gate.eyes(), mark)
    eng = make_engine(gate)
    try:
        for again in (False, True):
            said, done, why = await reviewer.turn(eng, text, log, "goal_test", on_usage, tab.event, SECONDS if seconds is None else seconds)
            if why:
                return Test(None, pictures=tuple(gate.pictures), ran=tuple(gate.ran), why=why, temporary=bool(done and done.temporary),
                            limit=bool(done and done.limit), resets_at=done.resets_at if done else None)
            got = replace(report(said, mark, len(gate.pictures), bool(gate.used_app), gate.saw_app), pictures=tuple(gate.pictures), ran=tuple(gate.ran))
            if got.works is not None or again:
                return got
            next_turn()
            text, gate.max_steps, tab.how = fix_prompt(got.why), FIX_STEPS, ""
        raise AssertionError("not reached")
    finally:
        await reviewer.end(eng)
