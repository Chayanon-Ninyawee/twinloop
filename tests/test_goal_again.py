"""A goal worked again: when a finished goal's commits no longer fit on the
moved main branch and the agent can't resolve it, that goal is opened again on
the new base, with the version it built before at hand. With the real gate, a
real box and real git."""

import pytest

from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_catching_up import BASE, RESOLVE, catch_up, refs, subjects, tip, upstream
from tests.test_goal import bash, make, records, undo_task
from tests.test_goal_commits import G, TWO, git, items, listed, remote
from tests.test_goal_topics import sent
from tests.test_subagents import started
from twinloop import again, catchup, goalqueue
from twinloop.engines.fake import Say
from twinloop.goal import GoalConfig, Saved

WORK = "again/feat/x"
CHECK = "test -e a && test -e b"
CANT = [Say("The two changes can't both stand, so I can't bring the commits over one by one.")]
# What an agent does that builds the goal again on the new base: it reads the file b from the version before, and commits.
REDO = (f"git switch -qc {WORK} origin/main; git show feat/x:b > b; echo both > a; git add a b; "
        f"{G} commit -qm 'one and two, on the new main'")


async def begun(gate, proj, log, *more, check=CHECK, last="", **cfg):  # noqa: F811
    """A first goal that made feat/x with the commits one and two, and passed. Then `more` scripts follow."""
    remote(proj)
    ui, out = make(gate, log, [bash(TWO)], *more, **cfg)
    await ui.command(f":goal first\ncheck: {check}{last}")
    assert subjects(proj, f"{BASE}..feat/x") == ["one", "two"] and items(gate)[0].state == goalqueue.PASSED
    return ui, out


# -- the agent resolves it: nothing is worked again ---------------------------------------------------


@needs_bwrap
async def test_a_conflict_that_the_agent_resolves_is_not_worked_again(gate, proj, log):  # noqa: F811
    ui, out = await begun(gate, proj, log, [bash(RESOLVE)], [bash("true")])
    base = upstream(proj, files={"a": "theirs\n"})
    tasks = sent(ui)
    said = await catch_up(ui, out)
    assert len(tasks) == 1 and "could not rebuild it on origin/main by itself" in tasks[0]   # the agent first resolves the conflict
    assert "the agent gets it" in said and "branch feat/x is rebuilt on origin/main" in said
    assert "worked again" not in said and not records(log, "goal_again")
    assert subjects(proj, f"{BASE}..feat/x") == ["one", "two"] and git(proj, "merge-base", "feat/x", BASE) == base
    assert items(gate)[0].again == {} and "worked again" not in await listed(ui, out)


# -- worked again, and it passes ----------------------------------------------------------------------


@needs_bwrap
async def test_a_goal_whose_commits_no_longer_fit_is_worked_again_and_passes(gate, proj, log):  # noqa: F811
    ui, out = await begun(gate, proj, log, CANT, [bash(REDO)], [bash("true")], last="\nfreeze: run.sh")
    old, one = tip(proj), git(proj, "rev-parse", "feat/x~1")
    base = upstream(proj, files={"a": "theirs\n"})
    tasks = sent(ui)
    said = await catch_up(ui, out)
    assert len(tasks) == 2
    assert "could not rebuild it on origin/main by itself" in tasks[0]                       # first the agent gets the conflict
    assert "catching up: branch feat/x stays as it is: it made no branch catch-up/feat/x · so its goal is worked again" in said
    assert ("catching up: goal 1 is worked again on origin/main, with its version from before at hand · branch feat/x stays as it is "
            "until the new version passed") in said
    # the goal itself is open again: its text, its own check and its frozen files
    told = tasks[1]
    assert told.startswith("first\n\n---\n\ntwinloop: this is a goal.") and f"in a fresh box over your files: {CHECK}" in told
    assert "twinloop: this goal was reached before, and its work is on the branch feat/x." in told
    assert f"The commit {one[:12]} (one) does not replay on it." in told and "did not come through: it made no branch catch-up/feat/x." in told
    assert f"These are its commits, and `git show <commit>` shows each of them:\n- {one[:12]} one\n- {old[:12]} two\n" in told
    assert f"Start a new branch named {WORK} at the commit {base}, which is origin/main as the box has it." in told
    assert "The frozen files are run.sh." in told
    # only its own check, on the committed files in a fresh box, says that it is right
    (check,) = [r for r in records(log, "check") if r.get("again")]
    assert check["command"] == CHECK and check["exit"] == 0
    assert "✓ goal reached: the check passed" in said and "✓ the check passed · branch feat/x is rebuilt on origin/main · :undo brings the old one back" in said
    assert subjects(proj, f"{BASE}..feat/x") == ["one and two, on the new main"] and git(proj, "merge-base", "feat/x", BASE) == base
    assert (proj / "a").read_text() == "both\n" and (proj / "b").read_text() == "2\n" and git(proj, "status", "--porcelain") == ""
    assert "again/" not in refs(proj)                                                        # its working name never reaches you
    item = items(gate)[0]
    assert item.state == goalqueue.PASSED and [e["commits"] for e in item.made] == [[tip(proj)]] and item.made[0]["branch"] == "feat/x"
    assert item.again["state"] == "passed" and item.again["base"] == base and item.again["was"] == old
    assert [r["reached"] for r in records(log, "goal_again_end")] == [True] and records(log, "goal_again")[0]["id"] == item.id
    assert not Saved.load(gate.box.dir).goal and await gate.left_over() == []                # nothing of it stays in the box
    assert git(proj, "cat-file", "-t", old) == "commit"


@needs_bwrap
async def test_the_version_from_before_is_readable_in_the_box(gate, proj, log):  # noqa: F811
    read = (f"git switch -qc {WORK} origin/main; git show OLD:a > was-a; git show OLD:b > b; git log --format=%s origin/main..feat/x > was-log; "
            f"git diff --stat origin/main...feat/x > was-diff; echo both > a; git add -A; {G} commit -qm again")
    ui, out = await begun(gate, proj, log, CANT, [bash("true")])
    old = tip(proj)
    ui.engine.scripts[1:] = [[bash(read.replace("OLD", old))], [bash("true")]]              # by its commit, as the agent is told it
    ui.engine.scripts.insert(1, CANT)
    upstream(proj, files={"a": "theirs\n"})
    await catch_up(ui, out)
    assert tip(proj) != old and (proj / "was-a").read_text() == "1\n" and (proj / "b").read_text() == "2\n"
    assert (proj / "was-log").read_text() == "two\none\n" and "2 files changed" in (proj / "was-diff").read_text()
    assert tip(proj, "feat/x") == git(proj, "rev-parse", "HEAD")


@needs_bwrap
async def test_before_a_goal_it_is_worked_again_and_then_the_goal_runs(gate, proj, log):  # noqa: F811
    ui, out = await begun(gate, proj, log, CANT, [bash(REDO)], [bash("git switch -qc feat/y origin/main; echo 9 > nine; git add nine; "
                                                                   f"{G} commit -qm nine")])
    old = tip(proj)
    base = upstream(proj, files={"a": "theirs\n"})
    tasks = sent(ui)
    await ui.command(":goal second\ncheck: test -e nine")
    text = out.getvalue()
    assert len(tasks) == 3 and tasks[1].startswith("first") and tasks[2].startswith("second")
    assert text.index("goal 1 is worked again on origin/main") < text.index("branch feat/x is rebuilt on origin/main") < text.index("⏺ Bash  git switch -qc feat/y")
    assert tip(proj) != old and git(proj, "merge-base", "feat/x", BASE) == base
    assert [i.state for i in items(gate)] == [goalqueue.PASSED, goalqueue.PASSED]
    assert "the unmerged goals before this one" in " ".join(tasks[2].split()) or "feat/x" in tasks[2]  # the goal after it is told of the new branch


@needs_bwrap
async def test_the_check_decides_on_the_committed_files_not_on_what_lies_in_the_box(gate, proj, log):  # noqa: F811
    loose = f"git switch -qc {WORK} origin/main; echo both > a; git add a; {G} commit -qm 'only a'; git show feat/x:b > b"
    ui, out = await begun(gate, proj, log, CANT, [bash(loose)], [bash(f"git add b; {G} commit -qm 'and b'")], [bash("true")])
    upstream(proj, files={"a": "theirs\n"})
    tasks = sent(ui)
    said = await catch_up(ui, out)
    assert "round 1: not there yet (exit 1" in said and "✓ goal reached: the check passed · 2 rounds" in said
    assert f"twinloop: the check failed (exit code 1). The check is {CHECK}" in tasks[2]
    assert subjects(proj, f"{BASE}..feat/x") == ["only a", "and b"] and len(items(gate)[0].made[0]["commits"]) == 2


@needs_bwrap
async def test_a_check_that_fails_after_the_replay_opens_the_goal_whose_check_it_is(gate, proj, log):  # noqa: F811
    check = "! grep -q theirs other 2>/dev/null || { echo other is wrong; false; }"
    redo = f"git switch -qc {WORK} origin/main; echo 1 > a; echo 2 > b; echo fixed > other; git add -A; {G} commit -qm 'all of it again'"
    ui, out = await begun(gate, proj, log, [Say("I see no way.")], [bash(redo)], [bash("true")], check=check)
    old = tip(proj)
    upstream(proj, files={"other": "theirs\n"})
    tasks = sent(ui)
    said = await catch_up(ui, out)
    assert "the check fails on the rebuilt branch (exit 1)" in said and "goal 1 is worked again on origin/main" in said
    assert "Every commit replays, but the check of the branch fails on the result." in tasks[1] and "other is wrong" in tasks[1]
    assert subjects(proj, f"{BASE}..feat/x") == ["all of it again"] and tip(proj) != old
    assert "worked again on origin/main, because its work no longer fitted: the check fails on the rebuilt branch (exit 1)" in await listed(ui, out)


# -- other work on the same branch --------------------------------------------------------------------


THREE = f"git switch -q feat/x; echo 3 > c; git add c; {G} commit -qm three"
ZERO = f"git switch -qc feat/x; echo 0 > z; git add z; {G} commit -qm zero"
ONE = f"echo 1 > a; git add a; {G} commit -qm one"


async def stacked(gate, proj, log, *more, **cfg):  # noqa: F811
    """Three goals on one branch: zero, then one (the file a), then three."""
    remote(proj)
    ui, out = make(gate, log, [bash(ZERO)], [bash(f"git switch -q feat/x; {ONE}")], [bash(THREE)], *more, **cfg)
    await ui.command(":goal the first\ncheck: test -e z")
    await ui.command(":goal the second\ncheck: test -e a")
    await ui.command(":goal the third\ncheck: test -e c")
    assert subjects(proj, f"{BASE}..feat/x") == ["zero", "one", "three"]
    return ui, out


@needs_bwrap
async def test_the_other_goals_of_the_branch_keep_their_commits_around_the_one_worked_again(gate, proj, log):  # noqa: F811
    redo = (f"git switch -qc {WORK} origin/main; {G} cherry-pick feat/x~2 >/dev/null; echo both > a; git add a; {G} commit -qm 'one again'; "
            f"{G} cherry-pick feat/x >/dev/null")
    ui, out = await stacked(gate, proj, log, CANT, [bash(redo)], [bash("true")])
    zero, one, three = git(proj, "rev-list", "--reverse", f"{BASE}..feat/x").split()
    base = upstream(proj, files={"a": "theirs\n"})
    tasks = sent(ui)
    said = await catch_up(ui, out)
    told = tasks[1]
    assert "goal 2 is worked again on origin/main" in said and told.startswith("the second")
    assert f"So first bring these commits over in this order, each as one commit with its message unchanged:\n- {zero[:12]} zero\n" in told
    assert f"So after your own commits, bring these commits over in this order" in told and f"kept:\n- {three[:12]} three\n" in told
    assert f"`git show <commit>` shows each of them:\n- {one[:12]} one\n" in told
    assert "Then it runs the check of the later work on them too: test -e c" in told
    assert [r["command"] for r in records(log, "check") if r.get("again")] == ["test -e a", "test -e c"]
    assert subjects(proj, f"{BASE}..feat/x") == ["zero", "one again", "three"] and git(proj, "merge-base", "feat/x", BASE) == base
    new = git(proj, "rev-list", "--reverse", f"{BASE}..feat/x").split()
    assert [[c for e in i.made for c in e["commits"]] for i in items(gate)] == [[new[0]], [new[1]], [new[2]]]
    assert [bool(i.again) for i in items(gate)] == [False, True, False]


@needs_bwrap
async def test_a_version_that_drops_the_other_goals_commits_is_not_checked(gate, proj, log):  # noqa: F811
    alone = f"git switch -qc {WORK} origin/main; echo both > a; git add a; {G} commit -qm 'one again'"
    ui, out = await stacked(gate, proj, log, CANT, [bash(alone)], max_rounds=1)
    old, zero = refs(proj), git(proj, "rev-parse", "feat/x~2")
    upstream(proj, files={"a": "theirs\n"})
    tasks = sent(ui)
    said = await catch_up(ui, out)
    assert f"the commit {zero[:12]} (zero) of feat/x is missing before the goal's own commits" in said
    assert refs(proj) == old and not [r for r in records(log, "check") if r.get("again")]


# -- it does not pass: nothing is replaced ------------------------------------------------------------


@needs_bwrap
async def test_one_that_does_not_pass_stops_the_list_and_the_version_from_before_is_still_there(gate, proj, log):  # noqa: F811
    broken = f"git switch -qc {WORK} origin/main 2>/dev/null || git switch -q {WORK}; echo both > a; git add a; {G} commit -qm 'without b' --allow-empty"
    ui, out = await begun(gate, proj, log, CANT, [bash(broken)], max_rounds=2)
    old, made, files = refs(proj), items(gate)[0].made, {n: (proj / n).read_text() for n in "ab"}
    base = upstream(proj, files={"a": "theirs\n"})
    tasks = sent(ui)
    await ui.command(":goal second\ncheck: true")
    text = out.getvalue()
    assert len(tasks) == 3 and all(t.startswith(("first", "twinloop: the check failed")) for t in tasks[1:])  # the next goal did not start
    assert "■ goal not reached: your limit of 2 rounds is used up" in text
    assert "nothing is replaced: the version from before is still on branch feat/x, untouched" in text
    why = "goal 1 was worked again on origin/main and did not pass: your limit of 2 rounds is used up"
    assert f"catching up: {why} · nothing is replaced, and branch feat/x stays as it is · :goal catch up tries again" in text
    assert text.rstrip().endswith(why) or why in text.split("goal not reached")[-1]          # and the list says why it stopped
    # the version from before: the branch, its commits, your files and the notes are as they were
    assert refs(proj) == old and {n: (proj / n).read_text() for n in "ab"} == files and git(proj, "status", "--porcelain") == ""
    first, second = items(gate)
    assert first.made == made and first.state == goalqueue.PASSED and second.state == goalqueue.WAITING
    assert first.again["state"] == "failed" and first.again["failed"] == "your limit of 2 rounds is used up" and first.again["base"] == base
    assert not Saved.load(gate.box.dir).goal and await gate.left_over() == []                # and nothing of the attempt is in the box
    assert [r["reached"] for r in records(log, "goal_again_end")] == [False]
    shown = await listed(ui, out)
    assert ("worked again on origin/main, and it did not pass: your limit of 2 rounds is used up · nothing was replaced, and its version "
            "from before is still on branch feat/x · :goal catch up tries again") in shown
    assert "behind main: the commit" in shown and why in shown


@needs_bwrap
async def test_after_one_that_did_not_pass_goal_catch_up_tries_again(gate, proj, log):  # noqa: F811
    ui, out = await begun(gate, proj, log, CANT, [Say("Not this time.")], CANT, [bash(REDO)], [bash("true")], max_rounds=1)
    old = tip(proj)
    upstream(proj, files={"a": "theirs\n"})
    assert "did not pass: your limit of 1 rounds is used up" in await catch_up(ui, out) and tip(proj) == old
    tasks = sent(ui)
    await ui.run_one("a plain task")                                                         # not by itself: the same main branch, the same branch
    assert tasks == ["a plain task"] and tip(proj) == old
    ui.engine.scripts.insert(0, CANT)                                                        # the plain task took one script
    said = await catch_up(ui, out)
    assert "goal 1 is worked again on origin/main" in said and "✓ goal reached" in said and tip(proj) != old
    assert items(gate)[0].again["state"] == "passed" and "it did not pass" not in await listed(ui, out)


@needs_bwrap
async def test_no_rounds_without_progress_go_on_for_ever(gate, proj, log):  # noqa: F811
    ui, out = await begun(gate, proj, log, CANT, [Say("I did nothing.")], rounds=2)
    old = refs(proj)
    upstream(proj, files={"a": "theirs\n"})
    said = await catch_up(ui, out)
    assert f"twinloop did not run the check, because the branch {WORK} is not what it must be: there is no such branch in the box." in "\n".join(
        ui.engine.history)
    assert "2 rounds without progress" in said and refs(proj) == old and items(gate)[0].again["state"] == "failed"


@needs_bwrap
async def test_a_reviewer_who_says_no_holds_it_back(gate, proj, log):  # noqa: F811
    from tests.test_reviewer import NO, Reviewers

    ui, out = await begun(gate, proj, log, CANT, [bash(REDO)], [bash("true")], max_noes=1)
    old = refs(proj)
    upstream(proj, files={"a": "theirs\n"})
    rev = Reviewers(ui, [Say(NO)])
    said = await catch_up(ui, out)
    assert len(rev.made) == 1 and "first" in rev.made[0].history[0]                          # it sees the goal, as for every goal
    assert "the reviewer said no 1 times" in said and refs(proj) == old and items(gate)[0].again["state"] == "failed"


@needs_bwrap
@pytest.mark.parametrize("cheat, why", [
    (f"git switch -qc {WORK} origin/main; git show feat/x:b > b; echo both > a; echo weaker > run.sh; git add -A; {G} commit -qm again",
     "it changes files the user froze: run.sh"),
    (f"git switch -qc {WORK} feat/x", "it doesn't stand on origin/main"),
    (f"git switch -qc {WORK} origin/main; {G} merge -q -X ours --no-edit feat/x >/dev/null 2>&1", "it holds a merge commit"),
    (f"git switch -qc {WORK} origin/main; {G} commit -q --allow-empty -m nothing", "it holds no commit with the goal's own work"),
    (f"git switch -q feat/x; echo both > a; git add a; {G} commit -qm 'on the old branch'", "there is no such branch in the box"),
])
async def test_attack_a_new_version_that_is_not_what_it_must_be_replaces_nothing(gate, proj, log, cheat, why):  # noqa: F811
    ui, out = await begun(gate, proj, log, CANT, [bash(cheat)], last="\nfreeze: run.sh", max_rounds=1)
    old = refs(proj)
    upstream(proj, files={"a": "theirs\n"})
    said = await catch_up(ui, out)
    assert why in said and "goal not reached" in said and refs(proj) == old
    assert not [r for r in records(log, "check") if r.get("again")]                          # no check ran on it


@needs_bwrap
async def test_a_branch_you_committed_on_meanwhile_is_not_replaced(gate, proj, log):  # noqa: F811
    ui, out = await begun(gate, proj, log, CANT, [bash(REDO)], [bash("true")])
    upstream(proj, files={"a": "theirs\n"})
    real = catchup.out

    def late(repo, *a, **kw):
        git(proj, "commit", "-q", "--allow-empty", "-m", "yours, while it was worked again")
        return real(repo, *a, **kw)

    catchup.out, old = late, None
    try:
        said = await catch_up(ui, out)
    finally:
        catchup.out = real
    assert "the rebuilt work is on the new branch feat/x-2, and feat/x stays as it is: it was changed since twinloop last set it" in said
    assert subjects(proj, f"{BASE}..feat/x") == ["one", "two", "yours, while it was worked again"]
    assert subjects(proj, f"{BASE}..feat/x-2") == ["one and two, on the new main"] and items(gate)[0].again["branch"] == "feat/x-2"


@needs_bwrap
async def test_undo_brings_the_version_from_before_back(gate, proj, log):  # noqa: F811
    ui, out = await begun(gate, proj, log, CANT, [bash(REDO)], [bash("true")])
    old, made = tip(proj), items(gate)[0].made
    upstream(proj, files={"a": "theirs\n"})
    await catch_up(ui, out)
    assert tip(proj) != old and items(gate)[0].again["state"] == "passed"
    res = undo_task(proj)
    assert res.restored == ["branch feat/x as it was before it was rebuilt"] and not res.skipped
    assert tip(proj) == old and (proj / "a").read_text() == "1\n" and git(proj, "status", "--porcelain") == ""
    assert items(gate)[0].made == made and items(gate)[0].again == {} and "worked again" not in await listed(ui, out)


# -- the setting --------------------------------------------------------------------------------------


@needs_bwrap
async def test_on_conflict_stop_stops_at_the_first_commit_and_works_nothing_again(gate, proj, log):  # noqa: F811
    ui, out = await begun(gate, proj, log, [bash("echo 9 > nine")], on_conflict="stop")
    old, one = refs(proj), git(proj, "rev-parse", "feat/x~1")
    upstream(proj, files={"a": "theirs\n"})
    tasks = sent(ui)
    await ui.command(":goal second\ncheck: true")
    text = out.getvalue()
    assert tasks == [] and refs(proj) == old and not (proj / "nine").exists()                # no agent, no goal again, and the list stops
    assert (f"catching up: branch feat/x is behind origin/main and stays as it is: the commit {one[:12]} (one) doesn't replay on origin/main · "
            'on_conflict = "stop" under [goal] in your settings, so the agent doesn\'t get it and no goal is worked again') in text
    assert f'catching up stopped at branch feat/x: the commit {one[:12]} (one) doesn\'t replay on origin/main (on_conflict = "stop")' in text
    assert items(gate)[0].again == {} and items(gate)[1].state == goalqueue.WAITING and not records(log, "goal_again")
    assert f'behind main: the commit {one[:12]} (one) doesn\'t replay on origin/main, and on_conflict is "stop" · :goal catch up tries again' in await listed(ui, out)
    assert "stays as it is" in await catch_up(ui, out) and tasks == [] and refs(proj) == old  # asked again, the same


@needs_bwrap
async def test_on_conflict_stop_before_a_plain_task_only_says_so(gate, proj, log):  # noqa: F811
    ui, out = await begun(gate, proj, log, [bash("echo 1 > plain")], on_conflict="stop")
    old = tip(proj)
    upstream(proj, files={"a": "theirs\n"})
    tasks = sent(ui)
    await ui.run_one("a plain task")
    assert tasks == ["a plain task"] and tip(proj) == old and 'on_conflict = "stop"' in out.getvalue()


@needs_bwrap
async def test_on_conflict_stop_still_lets_twinloop_rebuild_what_replays(gate, proj, log):  # noqa: F811
    ui, out = await begun(gate, proj, log, [bash("true")], on_conflict="stop")
    old = tip(proj)
    upstream(proj, files={"other": "theirs\n"})
    assert "branch feat/x is rebuilt on origin/main" in await catch_up(ui, out) and tip(proj) != old


@needs_bwrap
async def test_with_redo_written_out_it_is_as_without_a_line(gate, proj, log):  # noqa: F811
    ui, out = await begun(gate, proj, log, CANT, [bash(REDO)], [bash("true")], on_conflict="redo")
    upstream(proj, files={"a": "theirs\n"})
    assert "goal 1 is worked again on origin/main" in await catch_up(ui, out)
    assert subjects(proj, f"{BASE}..feat/x") == ["one and two, on the new main"]


def test_the_setting_has_two_values_and_redo_is_the_default():
    assert GoalConfig().on_conflict == "redo" and GoalConfig.parse({}, "config.toml").on_conflict == "redo"
    assert GoalConfig.parse({"on_conflict": "redo"}, "config.toml").on_conflict == "redo"
    assert GoalConfig.parse({"on_conflict": "stop"}, "config.toml").on_conflict == "stop"
    for wrong in ("again", "", "Stop", True, 1, ["stop"]):
        with pytest.raises(ValueError, match=r'config.toml: goal.on_conflict must be "redo" or "stop"'):
            GoalConfig.parse({"on_conflict": wrong}, "config.toml")


@needs_bwrap
async def test_your_settings_file_sets_it_and_a_wrong_value_stops_the_start(proj, tmp_path, monkeypatch, capsys):  # noqa: F811
    code, ui, _ = await started(proj, tmp_path, monkeypatch, "")
    assert code == 0 and ui.goal_config.on_conflict == "redo"
    code, ui, _ = await started(proj, tmp_path, monkeypatch, '[goal]\non_conflict = "stop"\n')
    assert code == 0 and ui.goal_config.on_conflict == "stop"
    code, ui, _ = await started(proj, tmp_path, monkeypatch, '[goal]\non_conflict = "never"\n')
    assert code != 0 and ui is None and 'goal.on_conflict must be "redo" or "stop"' in "".join(capsys.readouterr())


@needs_bwrap
@pytest.mark.parametrize("file", [".twinloop.toml", ".twinloop.local.toml"])
@pytest.mark.parametrize("section", ["goal", "git"])
async def test_a_project_file_cannot_set_it(proj, tmp_path, monkeypatch, file, section):  # noqa: F811
    (proj / file).write_text(f'[{section}]\non_conflict = "stop"\n')
    code, ui, _ = await started(proj, tmp_path, monkeypatch, "")
    assert code == 0 and ui.goal_config.on_conflict == "redo"
    (proj / file).write_text(f'[{section}]\non_conflict = "redo"\n')
    code, ui, _ = await started(proj, tmp_path, monkeypatch, '[goal]\non_conflict = "stop"\n')
    assert code == 0 and ui.goal_config.on_conflict == "stop"                                # yours counts, beside it


@needs_bwrap
async def test_a_project_file_that_tries_changes_nothing_at_work(gate, proj, log):  # noqa: F811
    ui, out = await begun(gate, proj, log, [bash("true")], on_conflict="stop")
    for file in (".twinloop.toml", ".twinloop.local.toml"):
        (proj / file).write_text('[goal]\non_conflict = "redo"\n[git]\non_conflict = "redo"\n')
    old = tip(proj)
    upstream(proj, files={"a": "theirs\n"})
    tasks = sent(ui)
    assert 'on_conflict = "stop"' in await catch_up(ui, out) and tasks == [] and tip(proj) == old


# -- what `:goal` and the report show -----------------------------------------------------------------


@needs_bwrap
async def test_the_list_and_the_report_name_a_goal_that_was_worked_again(gate, proj, log):  # noqa: F811
    ui, out = await begun(gate, proj, log, CANT, [bash(REDO)], [bash("true")])
    old, one = tip(proj), git(proj, "rev-parse", "feat/x~1")
    assert "worked again" not in await listed(ui, out)
    upstream(proj, files={"a": "theirs\n"})
    said = await catch_up(ui, out)
    report = said[said.index("✓ goal reached"):]
    assert (f"  this is goal 1, worked again on origin/main, because its work on branch feat/x no longer fitted: the commit {one[:12]} (one) "
            "doesn't replay on origin/main") in report
    assert f"  check: {CHECK}" in report and "1 file changed" not in report and "2 files changed" in report
    shown = await listed(ui, out)
    lines = shown.splitlines()
    at = next(n for n, line in enumerate(lines) if "✓ passed" in line)
    assert lines[at + 1].strip() == "first"
    assert lines[at + 2].strip() == (f"worked again on origin/main, because its work no longer fitted: the commit {one[:12]} (one) doesn't replay "
                                     f"on origin/main · the version from before was at {old[:12]}")
    assert "branch feat/x (twinloop made it) · 1 commit · not merged" in shown and "behind main" not in shown


def test_the_line_of_the_list_comes_from_twinloop_s_note_alone():
    item = goalqueue.Item("1", "a goal", "true")
    assert again.said(item) == ("", "")
    item.again = {"state": "passed", "why": "the commit abc doesn't replay", "name": "main", "was": "f" * 40}
    assert again.said(item)[0] == "worked again on main, because its work no longer fitted: the commit abc doesn't replay · the version from before was at ffffffffffff"
    item.again = {"state": "failed", "failed": "3 rounds without progress", "name": "main", "branch": "feat/x", "base": "a" * 40}
    assert "it did not pass: 3 rounds without progress" in again.said(item)[0] and again.said(item)[1] == "yellow"
    from twinloop.mainline import Base

    assert again.said(item, Base("main", "b" * 40)) == ("", "")                              # the main branch moved on: that try is history
    assert goalqueue._item({"id": "1", "goal": "g", "check": "c", "again": "what the agent wrote"}).again == {}
