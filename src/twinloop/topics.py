"""One branch per topic: what a goal's agent is told about the goals before it.

    :goal ... -> goal.GoalLoop -> told(ui, key) -> the first message of the goal
         the unmerged goals before it (first line, branch, files) and the base
         -> the agent stays on the branch of the one it continues, or starts a
            new branch from the base ([git] base, mainline.py) as of your last fetch
    :goal     -> goalqueue.show -> relation() -> "continues 2" or "on its own"

- A goal that continues unmerged work stays on its branch. One that stands
  alone starts a new branch from the base. You can say which in the goal's
  text. If you don't, the agent chooses and notes it on the list of what it
  decided for you (questions.py). In doubt it continues.
- All of this is text for the agent. Nothing here moves a branch, opens
  anything or asks you: commits come out as ever (box_git.py), and
  a protected branch stays protected.
- What `:goal` shows comes from the branches twinloop itself brought commits
  out on (goalqueue.note_made). The agent's words are never read for it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from twinloop import box_git, mainline
from twinloop.policy_paths import shown

MOST_BEFORE = 20   # goals named to the agent
MOST_FILES = 20    # of one goal on one branch
LINE = 200         # characters of a goal's first line

HEAD = ("twinloop: the next lines are about git branches, and they matter only if you commit in this goal. One branch holds one topic, "
        "and the user makes one pull request of it.")
BEFORE = "These goals before this one made commits that are not in the project's main branch yet."
ENTRY = "- Goal {n} in the user's list began with this line: {line}\n  Its commits are on the branch {branch}.\n  {files}"
FILES = "It changed these files: {names}"
MORE_FILES = " and {n} more"
NO_FILES = "twinloop couldn't list the files it changed."
MORE_GOALS = "There are {n} more such goals, which are left out here."
CHOOSE = ("Decide before your first commit whether this goal continues one of them. A goal that continues earlier work stays on the "
          "branch of that work, on top of its commits, so change to that branch first. A goal that stands alone starts a new branch "
          "from {base}, with a name that says its topic.")
NONE_BEFORE = ("No goal before this one has commits that wait to get into the project's main branch, so this goal stands alone. "
               "A goal that stands alone starts a new branch from {base}, with a name that says its topic.")
REMOTE = "{name}, which is the project's main branch as of the user's last fetch"
OWN = "{name}, which is the user's own main branch"
NO_BASE = "the commit you find, because twinloop found no main branch for this project"
AS_IT_IS = "You can't fetch, and the user isn't asked to, so take {name} as it is in the box."
WORDS = ("If the goal's text says which it is, follow that and choose nothing. It can say so with words such as \"continues the goal "
         "before\" or \"on its own\", or by naming a branch to work on or to stay on.")
CHOICE = ("If the text says nothing about it, choose yourself. In doubt, continue the earlier work, because a goal that needs it would "
          "not run without it. {note}")
STAY = ("The branch you find can hold work of the user that is not in the main branch yet. If the goal's text says nothing about "
        "branches and the goal needs that work, stay on the branch you find. {note}")
NOTE = ("Note your choice once with the Question tool, with chose and why, so that it stands with its reason on the list of decisions "
        "the user gets.")
NOTE_IN_WORDS = "Say your choice and its reason in your conclusion."
FACTS = ("twinloop shows the user which goal this one continues. It finds that from the branch your commits come out on, and never "
         "from what you say. A protected branch stays protected, so a commit on one stays in the box.")


@dataclass(frozen=True)
class Before:
    """An earlier goal's unmerged work on one branch."""

    n: int                   # the goal's number in your list
    line: str                # the first line of its text
    branch: str
    files: tuple[str, ...]   # what its commits there changed; empty with `unknown`: it couldn't be found out
    unknown: bool = False


def text(before: list[Before], base: mainline.Base | None, can_note: bool = True) -> str:
    """What the agent is told at the start of a goal. Only words: nothing is done by it."""
    if base is not None and base.sha:
        name = shown(base.name)
        where = (REMOTE if base.remote else OWN).format(name=name)
    else:
        name, where = "", NO_BASE
    note = NOTE if can_note else NOTE_IN_WORDS
    lines = [HEAD]
    if before:
        lines.append(BEFORE)
        for b in before[:MOST_BEFORE]:
            names = ", ".join(shown(f) for f in b.files[:MOST_FILES])
            more = MORE_FILES.format(n=len(b.files) - MOST_FILES) if len(b.files) > MOST_FILES else ""
            files = NO_FILES if b.unknown or not b.files else FILES.format(names=names) + more
            lines.append(ENTRY.format(n=b.n, line=_one_line(b.line), branch=shown(b.branch), files=files))
        if len(before) > MOST_BEFORE:
            lines.append(MORE_GOALS.format(n=len(before) - MOST_BEFORE))
        lines += [CHOOSE.format(base=where), WORDS, CHOICE.format(note=note)]
    else:
        lines += [NONE_BEFORE.format(base=where), WORDS, STAY.format(note=note)]
    if name and base is not None and base.remote:
        lines.append(AS_IT_IS.format(name=name))
    lines.append(FACTS)
    return "\n".join(lines)


def _one_line(goal: str) -> str:
    first = next((line.strip() for line in goal.splitlines() if line.strip()), "")
    first = shown(" ".join(first.split()))
    return first if len(first) <= LINE else first[:LINE] + " (cut)"


def before(ui: Any, key: str) -> tuple[list[Before], mainline.Base] | None:
    """The unmerged work of the goals before the goal `key`, and the base.
    None: the project is no git repository that twinloop uses, so there are
    no branches to speak of. It reads your repository and changes nothing
    but the note of what is in main (goalqueue.look)."""
    from twinloop import goalqueue

    project = ui.gate.project_root
    repo = box_git.find(project)
    if not isinstance(repo, box_git.Repo) or getattr(ui.gate, "box", None) is None:
        return None
    base = goalqueue.look(ui)
    now = box_git.branches(repo.common)
    protected = _protected(ui)
    out: list[Before] = []
    for n, item in enumerate(goalqueue.load(ui.gate.box.dir), 1):
        if item.id == key or item.state == goalqueue.EARLIER or not goalqueue.unmerged(item):
            continue
        parts = item.where.get("parts") if isinstance(item.where.get("parts"), dict) else {}
        for branch in dict.fromkeys(e["branch"] for e in item.made):
            part = parts.get(branch)
            if isinstance(part, list) and part and part[0] == mainline.IN:
                continue  # this part of it is in main already
            if f"refs/heads/{branch}" not in now or protected(branch):
                continue  # nothing to go on with: the branch is gone, or no commit could come out on it
            commits = [c for e in item.made if e["branch"] == branch for c in e["commits"]]
            try:
                out.append(Before(n, item.goal, branch, tuple(mainline.files(project, commits))))
            except ValueError:
                out.append(Before(n, item.goal, branch, (), True))
    return out, base


def _protected(ui: Any) -> Any:
    try:
        return ui.gate.protected.now().holds
    except (OSError, ValueError, AttributeError):
        return lambda branch: None


def told(ui: Any, key: str) -> str:
    """The text for the start of the goal `key`. "": there is nothing to say (no repository)."""
    try:
        found = before(ui, key)
    except (OSError, ValueError, AttributeError):
        return ""
    if found is None:
        return ""
    goals, base = found
    ui.log.write("goal_topics", {"id": key, "base": base.name if base.sha else "", "remote": base.remote,
                                 "before": [{"goal": b.n, "branch": b.branch, "files": len(b.files)} for b in goals]})
    return text(goals, base, getattr(ui.gate, "questions", None) is not None)


# -- what `:goal` shows -------------------------------------------------------------------


def relation(items: list[Any], item: Any) -> dict[str, int]:
    """For each branch this goal's commits came out on: the number in the
    list of the goal it continues there, or 0 if it is on its own. A goal
    continues the one whose commits came out on the same branch last before
    its own. Only what twinloop noted when commits came out is read."""
    out: dict[str, int] = {}
    place = {i.id: n for n, i in enumerate(items, 1)}
    for branch in dict.fromkeys(e["branch"] for e in item.made):
        mine = (min(e["at"] for e in item.made if e["branch"] == branch), place.get(item.id, 0))
        earlier = [((e["at"], place[i.id]), place[i.id]) for i in items if i.id != item.id
                   for e in i.made if e["branch"] == branch and (e["at"], place[i.id]) < mine]
        out[branch] = max(earlier)[1] if earlier else 0
    return out


def relation_line(items: list[Any], item: Any) -> str:
    """One line for the list: "continues 2" or "on its own"; with more than one branch, each named."""
    found = relation(items, item)
    said = {b: f"continues {n}" if n else "on its own" for b, n in found.items()}
    if len(set(said.values())) <= 1:
        return next(iter(said.values()), "")
    return " · ".join(f"{word} ({shown(b)})" for b, word in said.items())
