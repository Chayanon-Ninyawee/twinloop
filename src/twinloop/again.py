"""A goal worked again: when a finished goal's commits no longer fit on the
project's main branch, the goal itself is opened again on the new base, with
the version it built before at hand.

    catching up (catchup.py): a commit of the branch doesn't replay, or its check fails
      -> the agent first gets the branch, to resolve it (catchup.Pass._to_agent)
         its rebuild passes                       -> the branch is replaced, as ever
         it can't, or the check fails on it       -> goal(): which goal this is about
            -> work(): that goal runs again as a goal (goal.GoalLoop), with its text, its check and its frozen files
               the agent builds the branch again/<branch> in the box, on the base
               each round: checked() reads that branch from the box's git, compares it, and runs the
                           goal's own check on its committed files alone, in a fresh box
               passed, and the reviewer agrees    -> out(): the branch is replaced through catching up's door
               not within your limits             -> nothing is replaced, the list of goals stops, and you are told

- `on_conflict` under [goal] in your settings (goal.GoalConfig) is "redo" by
  default. With "stop" a commit that doesn't replay stops catching up at once:
  the agent gets nothing, and nothing is worked again. Only your own settings
  are read for it, never a file of the project.
- The earlier version is not touched before the new one passed. It is the
  branch as it is in your repository, which the box's git holds too: that is
  how the agent reads it. Afterwards `:undo` brings it back.
- Nothing here is the agent's word. Its branch must stand on the base, hold
  no merge and none of the old commits, keep the commits of other work on the
  same branch with their messages, and leave the files you froze as the base
  or the earlier version has them. The check that decides runs on the
  committed files, not on what lies in the box.
- The door is catching up's (catchup.out): the same conditions say whether
  your branch is replaced or the work gets a new name.
- It opens nothing and asks you nothing. The limits and the reviewer of a
  goal hold, because it is a goal (goal.py).
"""

from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from twinloop import box_git, catchup, sandbox
from twinloop.box_git import GitError, git
from twinloop.policy_paths import shown

REDO, STOP = "redo", "stop"
PASSED, FAILED = "passed", "failed"
WORK = "again/{branch}"  # the branch the agent builds in the box. twinloop reads it there, and it never reaches you under this name

TEXT = ("twinloop: this goal was reached before, and its work is on the branch {branch}. Since then {base} moved, and that work no longer "
        "fits on it. {why}\n"
        "So the goal is open again, and you build it once more on {base} as it is now. The version from before is at hand in the box's "
        "git. Read it first, and reuse the code and the tests it wrote wherever they still fit. These are its commits, and "
        "`git show <commit>` shows each of them:\n{mine}\n"
        "Start a new branch named {work} at the commit {sha}, which is {base} as the box has it.\n"
        "{before}"
        "Build the goal on that branch, in as many commits as you need. Only what is committed on {work} counts, so commit all of it.\n"
        "{after}"
        "{inside}"
        "Don't change the branch {branch} itself, because it holds the version from before, which stays until the new one passed. "
        "Make no merge commit.{frozen}\n"
        "When you stop, twinloop takes the files of the branch {work} as they are committed, and runs the check on them alone in a "
        "fresh box. Files that you didn't commit are not part of it.{also} Only a version that passes replaces the one from before, and "
        "twinloop alone decides under which branch name. Nothing else that you change here is kept.")
BEFORE = ("The branch {branch} holds other work before this goal's. So first bring these commits over in this order, each as one commit "
          "with its message unchanged:\n{rows}\n")
AFTER = ("The branch {branch} holds later work that builds on this goal. So after your own commits, bring these commits over in this "
         "order, each as one commit with its message unchanged, and resolve what doesn't fit so that the work of each is kept:\n{rows}\n")
ALSO = " Then it runs the check of the later work on them too: {check}"
FROZEN = " Leave the files the user froze as {base} or the version from before has them. The frozen files are {names}."
WHY_AGENT = "An attempt to bring the commits over one by one did not come through: {bad}."
NOT_RUN = ("twinloop did not run the check, because the branch {work} is not what it must be: {why}.\n"
           "Put that right on the branch {work}, and commit it there.")
LATER = "This is the check of the later work on the same branch, which must pass on your version too: {check}\n"


def text(branch: str, base: str, sha: str, why: str, mine: list[tuple[str, str]], before: list[tuple[str, str]], after: list[tuple[str, str]],
         inside: list[tuple[str, str]], merged: list[tuple[str, str]], frozen: list[str], also: str = "") -> str:
    """What the agent is told below the goal when it is worked again. Only words: what it builds is compared and checked by twinloop."""
    def rows(commits: list[tuple[str, str]]) -> str:
        return "\n".join(f"- {c[:12]} {shown(line)[:200]}" for c, line in commits)

    name, main = shown(branch), shown(base)
    more = (catchup.INSIDE.format(branch=name, base=main, done=rows(inside)) if inside else "") + (
        catchup.SAID_MERGED.format(done=rows(merged)) if merged else "")
    return TEXT.format(branch=name, base=main, sha=sha, why=why, mine=rows(mine), work=shown(WORK.format(branch=branch)),
                       before=BEFORE.format(branch=name, rows=rows(before)) if before else "",
                       after=AFTER.format(branch=name, rows=rows(after)) if after else "", inside=more,
                       frozen=FROZEN.format(base=main, names=", ".join(shown(f) for f in frozen[:20])) if frozen else "",
                       also=ALSO.format(check=shown(also)) if also else "")


def goal(job: Any, res: Any) -> tuple[Any, str]:
    """(the goal to work again, "") or (None, why none is). A commit that
    doesn't replay names its goal. When all replay and the check fails, it
    is the goal whose check that is: the last finished one on the branch."""
    from twinloop import goalqueue

    kind, at = res.stuck
    if kind == "G":
        return None, "a commit is gone, so the version from before can't be read"
    if kind:
        key = catchup._owner(job).get(at)
        item = next((i for i in job.goals if i.id == key), None)
        if item is None:
            return None, f"the commit {at[:12]} is no goal's, so there is no goal to work again"
    else:
        item = next((i for i in job.goals if job.last and i.id == job.last), None)
        if item is None:
            return None, "the goal whose check fails has no unmerged work on the branch, so there is no goal to work again"
    if item.state != goalqueue.PASSED or not item.check:
        return None, "the goal of that work never passed, so twinloop doesn't work it again"
    return item, ""


@dataclass
class Again:
    """One goal that is worked again, for goal.GoalLoop: what the agent is
    told, the check of each round, and the way out."""

    job: Any                       # catchup.Job: the branch
    res: Any                       # catchup.Rebuilt: what the replay found
    item: Any                      # goalqueue.Item: the goal
    number: int                    # in the list
    why: str                       # why it is worked again, in a few words
    told: str = ""                 # what the agent gets below the goal
    named: str = ""                # one line for the report
    mine: list[str] = field(default_factory=list)    # the goal's commits of before that are not in the base
    before: list[str] = field(default_factory=list)  # other commits of the branch that come first
    after: list[str] = field(default_factory=list)   # and those that follow
    facts: dict[str, tuple[str, str]] = field(default_factory=dict)  # commit -> (the hash of its message, its first line)
    also: str = ""                 # the check of the later work, if it is another
    good: tuple[str, dict[str, str], list[str]] | None = None  # what passed: (the tip, old -> new for the other commits, the goal's new commits)
    came: bool = False             # the new version replaced the one from before
    failed: str = ""               # why it didn't come out although it passed
    p: Any = None                  # catchup.Pass
    scratch: Path | None = None

    @property
    def work(self) -> str:
        return WORK.format(branch=self.job.branch)

    async def checked(self, loop: Any) -> tuple[Any, dict[str, str]]:
        """For one round of the goal: (how the check ended, what the new
        version changes against the base). The branch is read from the box's
        git while the box is shut. If it isn't what it must be, no check
        runs, and the agent is told why."""
        try:
            return await self._checked(loop)
        except GitError as exc:  # as the loop takes a check that couldn't run
            raise ValueError(str(exc) or "git failed") from None

    async def _checked(self, loop: Any) -> tuple[Any, dict[str, str]]:
        from twinloop.workshop import Checked

        p, job, base, work = self.p, self.job, self.p.main, self.work
        common, seconds = p.repo.common, p.ui.goal_config.check_minutes * 60
        self.good = None

        def no(why: str) -> tuple[Any, dict[str, str]]:
            return Checked(None, NOT_RUN.format(work=shown(work), why=why), f"the branch {shown(work)} isn't complete"), {}

        async with p.gate.box_shut():
            there = p.gate.box.git_of("")
            objects = there / "objects"
            if objects.is_symlink() or any(os.path.lexists(objects / "info" / n) for n in ("alternates", "http-alternates")):
                return no("its commits point to objects outside the box")
            tip = box_git.branches(there).get(f"refs/heads/{work}")
            if tip is None:
                return no("there is no such branch in the box")
            if await asyncio.to_thread(lambda: git(p.repo.root, "cat-file", "-t", tip, objects=objects, ok=(0, 1, 128)).strip()) != b"commit":
                return no("it isn't a commit")
            up, ahead = await asyncio.to_thread(catchup.listed, common, base.sha, tip, self.scratch, objects)
            if not up:
                return no(f"it doesn't stand on {shown(base.name)}, the commit {base.sha}")
            if any(len(parents) != 1 for _, parents in ahead):
                return no("it holds a merge commit")
            new = [c for c, _ in ahead]
            every = {old for _, old, _ in self.res.lines}
            if job.tip in new or set(new) & every:
                return no(f"it holds the old commits of {shown(job.branch)}, not new ones on {shown(base.name)}")
            frozen = list(self.item.freeze)
            theirs, changed = await asyncio.to_thread(catchup.info, common, new, self.scratch, objects,
                                                      (tip, base.sha, job.tip, frozen) if frozen else None)
            if changed:
                return no(f"it changes files the user froze: {', '.join(shown(f) for f in changed[:6])}")
            first, last = len(self.before), len(new) - len(self.after)
            for old, at in [*zip(self.before, range(first)), *zip(self.after, range(last, len(new)))]:
                want = self.facts.get(old, ("", ""))[0]
                if at < 0 or at >= len(new) or not want or theirs.get(new[at], ("",))[0] != want:
                    where = "before the goal's own commits" if old in self.before else "after the goal's own commits"
                    return no(f"the commit {old[:12]} ({shown(self.facts.get(old, ('', ''))[1])[:100]}) of {shown(job.branch)} is missing "
                              f"{where}, as one commit with its message unchanged and in its place in the order")
            own = new[first:last]
            if not any(theirs.get(c, ("",))[0] for c in own):
                return no("it holds no commit with the goal's own work")
            owner = catchup._owner(job)
            made = {old: new[at] for old, at in [*zip(self.before, range(first)), *zip(self.after, range(last, len(new)))] if old in owner}
            tree = await asyncio.to_thread(catchup.checkout, common, tip, self.scratch, objects)
            res = await p.gate._check_rebuilt(tree, loop.check, seconds, kind="again")
            if res.passed and self.also:
                later = await p.gate._check_rebuilt(tree, self.also, seconds, kind="again")
                if not later.passed:
                    import dataclasses

                    res = dataclasses.replace(later, output=LATER.format(check=shown(self.also)) + later.output)
            if res.passed:
                self.good = (tip, made, own)
            return res, await asyncio.to_thread(self._changed, objects, tip)

    def _changed(self, objects: Path, tip: str) -> dict[str, str]:
        """What the new version changes against the base, by name: for the report."""
        try:
            raw = git(self.p.repo.root, "diff-tree", "-r", "--name-status", "-z", "--no-renames", self.p.main.sha, tip, objects=objects).split(b"\0")
        except GitError:
            return {}
        how = {b"A": "new", b"D": "deleted"}
        return {os.fsdecode(name): how.get(kind[:1], "changed") for kind, name in zip(raw[0::2], raw[1::2]) if name}

    async def out(self, loop: Any) -> bool:
        """The goal is reached again: its new version comes out through
        catching up's door, and the notes follow. False: it didn't, and
        self.failed says why. Nothing was replaced then."""
        from twinloop import goalqueue

        p, job = self.p, self.job
        try:
            if self.good is None:
                raise ValueError("no version of it passed the check")
            tip, made, own = self.good
            async with p.gate.box_shut():
                there = p.gate.box.git_of("")
                if box_git.branches(there).get(f"refs/heads/{self.work}") != tip:
                    raise ValueError(f"the branch {self.work} changed after its check")
                await p._out(job, there / "objects", tip, made, set(self.res.of("E")), {self.item.id: own}, shut=True)
        except (OSError, ValueError, GitError) as exc:
            self.failed = str(exc) or type(exc).__name__
            return False
        self.came = True
        now = next((e["branch"] for i in goalqueue.load(p.folder) if i.id == self.item.id for e in i.made if e["new"] == (own[-1] if own else tip)),
                   job.branch)
        goalqueue.update(p.folder, self.item.id, again=note(PASSED, self, now))
        return True


def note(state: str, a: Again, branch: str = "", failed: str = "") -> dict:
    """What is kept with the goal, for `:goal`."""
    return {"state": state, "why": a.why[:500], "base": a.p.main.sha, "name": a.p.main.name, "branch": branch or a.job.branch,
            "was": a.job.tip, "failed": failed[:500], "at": time.time_ns()}


def said(item: Any, main: Any = None) -> tuple[str, str]:
    """For the list: the line of a goal that was worked again, and its style. ("", ""): it was not."""
    a = item.again if isinstance(getattr(item, "again", None), dict) else {}
    base, why = shown(str(a.get("name") or "main")), shown(str(a.get("why") or ""))[:300]
    if a.get("state") == PASSED:
        return (f"worked again on {base}, because its work no longer fitted: {why} · the version from before was at "
                f"{shown(str(a.get('was') or ''))[:12]}"), "green"
    if a.get("state") == FAILED and (main is None or not getattr(main, "sha", "") or main.sha == a.get("base")):
        return (f"worked again on {base}, and it did not pass: {shown(str(a.get('failed') or ''))[:300]} · nothing was replaced, and its "
                f"version from before is still on branch {shown(str(a.get('branch') or ''))} · :goal catch up tries again"), "yellow"
    return "", ""


async def work(p: Any, job: Any, res: Any, item: Any, why: str, short: str) -> str:
    """Work the goal `item` again on the base, as a goal. Why its new version
    did not replace the one from before, or "": it did. The box is new
    before and after, so nothing of it stays there."""
    from twinloop import goalqueue
    from twinloop.goal import GoalLoop

    ui, r, base = p.ui, p.ui.r, p.main
    owner = catchup._owner(job)
    order = [old for _, old, _ in res.lines]
    kinds = {old: kind for kind, old, _ in res.lines}
    mine = [c for c in order if owner.get(c) == item.id and kinds[c] in "LCMU"]
    if not mine:
        return "none of its commits is left to build again"
    at = order.index(mine[0])
    before = [c for c in order[:at] if kinds[c] in "LCMU"]
    after = [c for c in order[at:] if c not in mine and kinds[c] in "LCMU"]
    number = goalqueue.ui_number(ui, item)
    a = Again(job, res, item, number, short, mine=mine, before=before, after=after, p=p,
              also=job.check if after and job.check and job.check != item.check else "")
    a.named = f"this is goal {number}, worked again on {shown(base.name)}, because its work on branch {shown(job.branch)} no longer fitted: {shown(short)}"
    r.line(f"catching up: goal {number} is worked again on {shown(base.name)}, with its version from before at hand · "
           f"branch {shown(job.branch)} stays as it is until the new version passed", "bold")
    a.scratch = p._scratch()
    reached, ended = False, "it was interrupted"
    try:
        a.facts, _ = await asyncio.to_thread(catchup.info, p.repo.common, order, a.scratch)
        row = lambda commits: [(c, a.facts.get(c, ("", ""))[1]) for c in commits]  # noqa: E731
        a.told = text(job.branch, base.name, base.sha, why, row(mine), row(before), row(after), row(res.of("E")), row(res.of("K")),
                      list(item.freeze), a.also)
        # Its frozen files are held on the committed version (checked), not in the box: there "yours" would be the branch you are on.
        loop = GoalLoop(ui, item.goal, item.check, cfg=ui.goal_config, folder=p.folder, also=list(item.also), show=list(item.show))
        loop.again, loop.hints = a, False
        ui.log.write("goal_again", {"id": item.id, "branch": job.branch, "base": base.sha, "why": short})
        reached = await loop.run()
        ended = loop.ended
    except (OSError, ValueError, GitError) as exc:
        ended = str(exc) or type(exc).__name__
    finally:
        await asyncio.to_thread(sandbox.remove_tree, a.scratch)
        await p.new_box()  # passed or not: nothing of it stays in the box
    if reached and a.came:
        ui.log.write("goal_again_end", {"id": item.id, "reached": True, "why": ""})
        return ""
    bad = a.failed or ended or "it did not pass"
    goalqueue.update(p.folder, item.id, again=note(FAILED, a, failed=bad))
    ui.log.write("goal_again_end", {"id": item.id, "reached": False, "why": bad})
    return f"goal {number} was worked again on {base.name} and did not pass: {bad}"
