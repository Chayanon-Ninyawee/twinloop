"""Protected branches (`[git] protected`): the agent's commits never reach a
branch you name there. twinloop holds them back where commits come out of the
box, from your files outside it, so nothing here depends on the agent. Most of
these are attacks. And the reminder for projects that haven't decided."""

import io
import subprocess

import pytest

from tests.test_box import GIT, make, needs_bwrap, private_state, proj, sh  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_box_gate import sh as gate_sh
from tests.test_ui import scripted
from twinloop import box_git, projectfile, protected
from twinloop.engines.fake import FakeEngine, Say
from twinloop.inputs import PlainInput
from twinloop.protected import Protected, Reader
from twinloop.rules import LOCAL_FILE, PROJECT_FILE, Rules, RulesError
from twinloop.ui import Repl

MAIN = '[git]\nprotected = ["main"]\n'
NONE = "[git]\nprotected = []\n"
WORKFLOW = "on:\n  pull_request:\n    branches: [main]\njobs: {}\n"


def git(proj, *args):
    return subprocess.run([*GIT, "-C", str(proj), *args], capture_output=True, text=True, check=True).stdout.strip()


def commit(proj, change, msg="work"):
    rc, text = sh(f"{change} && git add -A && git commit -qm {msg}", proj)
    assert rc == 0, text


def boxed(proj, names=("main",)):
    """A box whose commits come out under these protected branches, as if your files named them."""
    git(proj, "config", "user.name", "a")
    git(proj, "config", "user.email", "a@example.com")
    return make(proj, protected=lambda: Protected(tuple(names), True))


def out(box, **kw):
    res = box.bring_out(**kw)
    return res, *box.bring_commits()


def settings(tmp_path, text):
    path = tmp_path / "config.toml"
    path.write_text(text)
    return path


# -- the setting ----------------------------------------------------------------------------------


def test_the_setting_is_a_list_of_branch_names():
    assert protected.parse(None, "t") is None and protected.parse({}, "t") is None  # it doesn't say
    assert protected.parse({"protected": []}, "t") == ()                            # it says: none
    assert protected.parse({"protected": ["main", "release/1.x", "main"]}, "t") == ("main", "release/1.x")


@pytest.mark.parametrize("bad", [[], "main", {"protected": "main"}, {"protected": [1]}, {"protected": [""]}, {"protected": ["refs/heads/main"]},
                                 {"protected": ["a..b"]}, {"protected": ["a//b"]}, {"protected": ["-x"]}, {"protected": ["main\n"]},
                                 {"protected": ["a/"]}, {"protected": ["x.lock"]}, {"protected": ["m"] * 51}, {"protect": ["main"]}])
def test_a_wrong_setting_says_so(bad):
    with pytest.raises(RulesError, match="cfg.toml: .*git"):
        protected.parse(bad, "cfg.toml")


def test_each_of_the_two_files_counts_and_their_names_add_up(proj):  # noqa: F811
    read = Reader(proj)
    assert read.now() == Protected()                                                # no file says: as before
    (proj / PROJECT_FILE).write_text('[git]\nprotected = ["release", "main"]\n')
    assert read.now().names == ("release", "main") and read.now().decided
    (proj / LOCAL_FILE).write_text('[git]\nprotected = ["mine", "main"]\n')
    state = read.now()
    assert state.names == ("release", "main", "mine")
    assert state.where == (("release", PROJECT_FILE), ("main", PROJECT_FILE), ("mine", LOCAL_FILE))
    (proj / PROJECT_FILE).unlink()
    assert Reader(proj).now().names == ("mine", "main")                             # each alone counts too


def test_your_user_config_cannot_say_it(tmp_path, proj):  # noqa: F811
    """A branch belongs to one repository: the line is a project's, and your settings for all projects refuse it."""
    import inspect

    from twinloop import cli, configfile

    protected.not_for_all(None, "cfg.toml")                                         # without [git] nothing is said
    for data in ({"protected": ["main"]}, {"protected": []}, {}):
        with pytest.raises(RulesError, match=r"cfg.toml: \[git\] belongs to one project.*\.twinloop\.toml or \.twinloop\.local\.toml"):
            protected.not_for_all(data, "cfg.toml")
    user = settings(tmp_path, MAIN)
    with pytest.raises(RulesError, match="belongs to one project"):
        Repl._user_rules(user)                                                      # :config on your own file says so too
    assert 'protected.not_for_all(own.get("git")' in inspect.getsource(cli.amain)   # and the start stops
    assert "[git]" not in configfile.TEMPLATES[configfile.USER]
    assert "[git]" in configfile.TEMPLATES[PROJECT_FILE] and "[git]" in configfile.TEMPLATES[LOCAL_FILE]
    assert not hasattr(Reader(proj), "user")                                        # and nothing reads it there


@pytest.mark.parametrize("theirs", ["[git]\nprotected = []\n", "[git]\n", "", "[permissions]\nweb = 'deny'\n"])
def test_a_project_file_cannot_take_a_name_of_yours_away(proj, theirs):  # noqa: F811
    (proj / LOCAL_FILE).write_text(MAIN)
    (proj / PROJECT_FILE).write_text(theirs)
    state = Reader(proj).now()
    assert state.names == ("main",) and state.holds("refs/heads/main") == "main"
    (proj / LOCAL_FILE).write_text(NONE)                                            # and your empty list takes none of the project's
    (proj / PROJECT_FILE).write_text(MAIN)
    assert Reader(proj).now().names == ("main",)


def test_the_shared_file_counts_at_once_and_the_start_says_so(proj):  # noqa: F811
    pf = projectfile.parsed(b'[git]\nprotected = ["main", "release"]\n', proj / PROJECT_FILE, Rules())
    assert pf.error == "" and "protected branches: main, release" in pf.stricter and not pf.wants and not pf.doors
    assert projectfile.parsed(NONE.encode(), proj / PROJECT_FILE, Rules()).stricter == ()     # nothing is stricter by an empty list
    assert "[git] protected" in projectfile.parsed(b'[git]\nprotected = "main"\n', proj / PROJECT_FILE, Rules()).error


def test_your_own_file_in_git_is_not_yours_alone(proj):  # noqa: F811
    (proj / LOCAL_FILE).write_text(NONE)
    assert Reader(proj).now().decided
    git(proj, "add", "-f", LOCAL_FILE)
    assert not Reader(proj).now().decided


def test_a_file_with_a_mistake_keeps_what_it_last_said(proj):  # noqa: F811
    (proj / LOCAL_FILE).write_text(MAIN)
    read = Reader(proj)
    assert read.now().names == ("main",)
    (proj / LOCAL_FILE).write_text("[git\nprotected = [")
    state = read.now()
    assert state.names == ("main",) and state.errors and LOCAL_FILE in state.errors[0]
    assert Reader(proj).now().names == ()                                           # a new start: the start itself reports this file


def test_upper_and_lower_case_are_one_name():
    state = Protected(("main", "Release/1"), True)
    assert state.holds("refs/heads/Main") == "main" and state.holds("MAIN") == "main" and state.holds("refs/heads/release/1") == "Release/1"
    assert state.holds("refs/heads/main2") is None and state.holds("refs/heads/x/main") is None


# -- commits never reach a protected branch -------------------------------------------------------------


@needs_bwrap
def test_nothing_changes_without_the_setting(proj):  # noqa: F811
    box = boxed(proj, names=())
    commit(proj, "echo 2 > src/a.py")
    assert out(box)[1:] == (["main"], []) and git(proj, "log", "-1", "--format=%s") == "work"


@needs_bwrap
def test_a_commit_on_a_protected_branch_stays_in_the_box(proj):  # noqa: F811
    box, before = boxed(proj), git(proj, "rev-parse", "main")
    commit(proj, "echo 2 > src/a.py")
    _, moved, waiting = out(box)
    assert moved == [] and git(proj, "rev-parse", "main") == before
    assert waiting == [f"main: it is a protected branch ([git] protected in the settings), so commits on it stay in the box. Yours is at {before[:12]}"]
    assert out(box)[2] == waiting                                                   # and the next time


@needs_bwrap
def test_work_on_a_branch_of_its_own_comes_out_and_you_follow_it(proj):  # noqa: F811
    box, before = boxed(proj), git(proj, "rev-parse", "main")
    commit(proj, "git switch -qc feat/x && echo 2 > src/a.py")
    _, moved, waiting = out(box)
    assert moved == ["feat/x", "now on feat/x"] and not waiting
    assert git(proj, "rev-parse", "main") == before and git(proj, "branch", "--show-current") == "feat/x"


@needs_bwrap
def test_a_protected_branch_is_never_made(proj):  # noqa: F811
    box = boxed(proj, names=("release",))
    commit(proj, "git switch -qc release && echo 2 > src/a.py")
    _, moved, waiting = out(box)
    assert moved == [] and "refs/heads/release" not in box_git.branches(proj / ".git")
    assert waiting == ["release: it is a protected branch ([git] protected in the settings), so commits on it stay in the box. "
                       "You have no such branch, and it isn't made"]
    assert git(proj, "branch", "--show-current") == "main"


@needs_bwrap
@pytest.mark.parametrize("names,follows", [((), True), (("main",), False)])
def test_your_checkout_never_follows_the_agent_to_a_protected_branch(proj, names, follows):  # noqa: F811
    git(proj, "switch", "-qc", "work")
    box = boxed(proj, names=names)
    assert sh("git switch -q main", proj)[0] == 0
    _, moved, waiting = out(box)
    assert not waiting and (moved == ["now on main"]) is follows
    assert git(proj, "branch", "--show-current") == ("main" if follows else "work")


@needs_bwrap
def test_the_agent_cannot_take_the_name_out_of_the_project_file(proj):  # noqa: F811
    """The setting in force is your file outside the box. The agent's change to it waits, like every change to that file."""
    (proj / PROJECT_FILE).write_text(MAIN)
    git(proj, "add", "-A")
    git(proj, "commit", "-qm", "protect main")
    git(proj, "config", "user.name", "a")
    git(proj, "config", "user.email", "a@example.com")
    box, before = make(proj, protected=Reader(proj).now), git(proj, "rev-parse", "main")
    for text in ("", NONE, "[git]\nprotected = ['other']\n"):
        commit(proj, f"printf '%s' \"{text}\" > {PROJECT_FILE} && echo x >> src/a.py")
        res, moved, waiting = out(box)
        assert PROJECT_FILE in {h.path for h in res.held} and (proj / PROJECT_FILE).read_text() == MAIN
        assert moved == [] and "main: it is a protected branch" in waiting[0] and git(proj, "rev-parse", "main") == before


@needs_bwrap
def test_the_agents_change_to_the_file_counts_only_after_your_yes(proj):  # noqa: F811
    (proj / PROJECT_FILE).write_text(MAIN)
    read = Reader(proj)
    box = make(proj, protected=read.now)
    (box.tree / PROJECT_FILE).write_text(NONE)
    res = box.bring_out()
    assert [h.path for h in res.held] == [PROJECT_FILE] and read.now().names == ("main",)      # it asked you: nothing counts yet
    (proj / PROJECT_FILE).unlink()                             # and with no line of yours, its empty list ends no reminder
    (proj / "release-please-config.json").write_text("{}")
    assert not read.now().decided and protected.reminder(proj, read.now())
    (proj / PROJECT_FILE).write_text(MAIN)
    box.bring_out(approved={h.path: h.entry for h in res.held})                                 # your yes
    assert read.now() == Protected((), True)


@needs_bwrap
def test_a_renamed_branch_leaves_yours_where_it_was(proj):  # noqa: F811
    box, before = boxed(proj), git(proj, "rev-parse", "main")
    commit(proj, "git branch -m main work && echo 2 > src/a.py")
    _, moved, waiting = out(box)
    assert git(proj, "rev-parse", "main") == before and not waiting
    assert moved == ["work", "now on work"] and git(proj, "rev-parse", "work") != before    # its work is on a branch of its own


@needs_bwrap
def test_a_protected_branch_made_anew_stays_in_the_box(proj):  # noqa: F811
    box, before = boxed(proj), git(proj, "rev-parse", "main")
    commit(proj, "git switch -qc tmp && echo 2 > src/a.py")
    assert sh("git branch -D main && git branch -m tmp main", proj)[0] == 0
    _, moved, waiting = out(box)
    assert git(proj, "rev-parse", "main") == before and moved == []
    assert len(waiting) == 1 and waiting[0].startswith("main: it is a protected branch")


@needs_bwrap
def test_a_symbolic_ref_in_the_box_moves_nothing_of_yours(proj):  # noqa: F811
    """A branch that is only another name for main: a commit on it moves main in the box, and nothing outside."""
    box, before = boxed(proj), git(proj, "rev-parse", "main")
    commit(proj, "git symbolic-ref refs/heads/alias refs/heads/main && git symbolic-ref HEAD refs/heads/alias && echo 2 > src/a.py")
    assert sh("git rev-parse main", proj)[1] != before                               # it did move main, in the box
    _, moved, waiting = out(box)
    assert git(proj, "rev-parse", "main") == before and moved == [] and "refs/heads/alias" not in box_git.branches(proj / ".git")
    assert [w.split(":")[0] for w in waiting] == ["main"]


@needs_bwrap
def test_a_symbolic_ref_of_yours_is_not_a_way_around(proj):  # noqa: F811
    """You have a branch that is another name for main. The agent makes it a real branch with its commit: moving
    yours would move main."""
    git(proj, "symbolic-ref", "refs/heads/alias", "refs/heads/main")
    box, before = boxed(proj), git(proj, "rev-parse", "main")
    commit(proj, "git switch -qc side && echo 2 > src/a.py")
    new = sh("git rev-parse side", proj)[1]
    assert sh(f"git symbolic-ref -d refs/heads/alias; git update-ref --no-deref refs/heads/alias {new}", proj)[0] == 0
    _, moved, waiting = out(box)
    assert git(proj, "rev-parse", "main") == before and git(proj, "symbolic-ref", "refs/heads/alias") == "refs/heads/main"
    assert "alias" not in " ".join(moved) and any(w.startswith("alias: in your repository it is another name for main") for w in waiting)


@needs_bwrap
def test_a_link_among_the_refs_moves_nothing_of_yours(proj):  # noqa: F811
    box, before = boxed(proj), git(proj, "rev-parse", "main")
    commit(proj, "git switch -qc side && echo 2 > src/a.py")
    assert sh("git pack-refs --all; rm -f .git/refs/heads/main; ln -s side .git/refs/heads/main; ln -s ../heads .git/refs/heads/deep", proj)[0] == 0
    out(box)
    assert git(proj, "rev-parse", "main") == before and not (proj / ".git/refs/heads/main").is_symlink()
    assert not (proj / ".git/refs/heads/deep").exists()


@needs_bwrap
def test_a_packed_ref_is_read_too(proj):  # noqa: F811
    box, before = boxed(proj), git(proj, "rev-parse", "main")
    commit(proj, "echo 2 > src/a.py")
    assert sh("git pack-refs --all --prune && test ! -e .git/refs/heads/main", proj)[0] == 0
    _, moved, waiting = out(box)
    assert git(proj, "rev-parse", "main") == before and moved == [] and waiting[0].startswith("main: it is a protected branch")


@needs_bwrap
@pytest.mark.parametrize("names,branch", [(("main",), "Main"), (("MAIN",), "mAiN"), (("Release",), "release")])
def test_a_name_that_differs_only_in_case_is_protected_too(proj, names, branch):  # noqa: F811
    """On a disk that doesn't tell upper from lower case, refs/heads/Main is the file of main."""
    box, before = boxed(proj, names=names), git(proj, "rev-parse", "main")
    commit(proj, f"git switch -qc {branch} && echo 2 > src/a.py")
    _, moved, waiting = out(box)
    assert moved == [] and f"refs/heads/{branch}" not in box_git.branches(proj / ".git") and git(proj, "rev-parse", "main") == before
    assert waiting[0].startswith(f"{branch}: it is a protected branch") and f"(it is {names[0]} but for upper and lower case)" in waiting[0]


@needs_bwrap
@pytest.mark.parametrize("branch", ["heads/main", "refs/heads/main", "main.", "main/../main", "x/main"])
def test_a_slash_trick_moves_no_protected_branch(proj, branch):  # noqa: F811
    """Names that look like main to a reader. Whatever git in the box made of them, yours stays."""
    box, before = boxed(proj), git(proj, "rev-parse", "main")
    sh(f"git switch -qc {branch} 2>/dev/null; echo 2 > src/a.py; git add -A; git commit -qm work", proj)
    _, moved, _ = out(box)
    assert git(proj, "rev-parse", "main") == before and "main" not in moved
    assert box_git.branches(proj / ".git")["refs/heads/main"] == before


# -- what you and the agent are told -----------------------------------------------------------------------


def chat(gate, log, *script, lines=()):  # noqa: F811
    text = io.StringIO()
    return Repl(FakeEngine(gate, list(script)), log, PlainInput(scripted(list(lines)), text), text, gate=gate), text


BOXGIT = "git -c user.name=a -c user.email=a@b.c"


@needs_bwrap
async def test_you_and_the_agent_hear_why_the_commit_stayed(gate, proj, log):  # noqa: F811
    (proj / PROJECT_FILE).write_text(MAIN)
    ok, _, text = await gate_sh(gate, f"echo 2 > src/a.py && {BOXGIT} commit -qam work")
    assert ok, text
    ui, said = chat(gate, log, Say("ok"), lines=[":waiting"])
    await ui.run_one("one")
    assert "commits still in the box: main: it is a protected branch ([git] protected in the settings)" in said.getvalue()
    await ui.run_one("two")
    sent = ui.engine.history[1]
    assert "[twinloop: these commits of yours didn't come out of the box after the last task" in sent
    assert "main: it is a protected branch ([git] protected in the settings), so commits on it stay in the box" in sent
    await ui.cmd_waiting()
    assert said.getvalue().count("commits still in the box: main: it is a protected branch") >= 3    # after each task, and in :waiting


@needs_bwrap
async def test_the_agent_is_told_at_the_start_which_branches_are_protected(gate, proj):  # noqa: F811
    assert "Protected branches" not in gate.system_prompt() and gate.protected_told == ()
    (proj / PROJECT_FILE).write_text('[git]\nprotected = ["main", "release"]\n')
    text = gate.system_prompt()
    assert "# Protected branches\nThe user protects these branches: main, release." in text and "Work on a branch of your own." in text
    assert "a commit you make on one stays in the box" in text and gate.protected_told == ("main", "release")
    assert "Protected branches" not in gate.for_review(5).system_prompt() and "Protected branches" not in gate.for_draft(5).system_prompt()


@needs_bwrap
async def test_the_agent_hears_once_when_the_list_changes(gate, proj, log):  # noqa: F811
    gate.system_prompt()                                       # as the engine does when it starts
    ui, _ = chat(gate, log, Say("ok"))
    await ui.run_one("one")
    assert "protected" not in ui.engine.history[0]
    (proj / PROJECT_FILE).write_text(MAIN)
    await ui.run_one("two")
    assert "[twinloop: the protected branches changed. The user protects the branch main." in ui.engine.history[1]
    await ui.run_one("three")
    assert "the protected branches changed" not in ui.engine.history[2]
    (proj / PROJECT_FILE).write_text(NONE)
    await ui.run_one("four")
    assert "[twinloop: the protected branches changed. No branch is protected any more" in ui.engine.history[3]


def test_the_texts_for_the_agent_say_what_they_must():
    about = protected.prompt_section(Protected(("main",), True))
    assert "never moves or creates a protected branch" in about and "make a new branch before your first commit" in about
    assert protected.prompt_section(Protected()) == "" and protected.prompt_section(Protected((), True)) == ""
    assert "\n" not in protected.news(Protected(("a\nb",), True))                  # a name can't draw a line of its own


# -- the push question ----------------------------------------------------------------------------------------


@needs_bwrap
async def test_the_push_question_names_a_protected_branch(gate, proj, tmp_path):  # noqa: F811
    from tests.test_push_door import push

    there = tmp_path / "server.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(there)], check=True)
    git(proj, "remote", "add", "origin", str(there))
    git(proj, "push", "-q", "-u", "origin", "main")
    git(proj, "commit", "-q", "--allow-empty", "-m", "yours")
    git(proj, "branch", "side")
    await gate.fill_box()
    [ev], _ = await push(gate, "git push origin main", ok=False)
    assert "protect" not in "\n".join(ev.about) and ev.risk == "medium"            # without the setting: as before
    (proj / PROJECT_FILE).write_text(MAIN)
    [ev], _ = await push(gate, "git push origin main", ok=False)
    assert "main is a branch you protect ([git] protected): this sends commits straight to it on origin" in ev.about
    assert ev.risk == "high" and git(there, "log", "--format=%s", "main") == "one"
    [ev], _ = await push(gate, "git push origin side", ok=False)
    assert "protect" not in "\n".join(ev.about) and ev.risk == "medium"            # another branch: as before


@pytest.mark.parametrize("command,kept", [
    ("git push origin feat:main", "main"), ("git push -f origin main", "main"), ("git merge feat && git branch -f Main feat", "main"),
    ("/usr/bin/git update-ref refs/heads/main abc", "main"), ("git push origin HEAD:refs/heads/main", "main"), ("git push origin feat", None),
    ("git rebase origin/main", "main"), ("echo main", None), ("git switch maintenance", None), ("make main", None)])
def test_another_git_command_that_names_a_protected_branch_is_noticed(command, kept):
    assert protected.named_in(command, Protected(("main",), True)) == kept
    assert protected.named_in(command, Protected()) is None


@needs_bwrap
async def test_the_question_for_such_a_command_says_so(gate, proj):  # noqa: F811
    """Not a plain push, so it asks as a command on your computer. The question names the branch; nothing else changes."""
    from tests.test_push_door import push

    [ev], _ = await push(gate, "git push origin feat:main", ok=False)
    assert "protect" not in str(ev.notes)
    (proj / PROJECT_FILE).write_text(MAIN)
    [ev], _ = await push(gate, "git push origin feat:main", ok=False)
    assert any("a git command that names main, a branch you protect ([git] protected)" in note for _, note in ev.notes)


# -- :access ------------------------------------------------------------------------------------------------------


@needs_bwrap
async def test_access_shows_the_protected_branches(gate, proj, log):  # noqa: F811
    async def access():
        ui, said = chat(gate, log, lines=[":access"])
        await ui.loop()
        return said.getvalue()

    assert "you protect" not in await access()
    (proj / PROJECT_FILE).write_text('[git]\nprotected = ["main", "release"]\n')
    text = " ".join((await access()).split())
    never, asks = text.index("Never"), text.index("Doors that need your yes")
    assert text.index("commits on the branches you protect (main, release): they stay in the box") > never
    assert asks < text.index("a push to a branch you protect (main, release): the question says so") < never


def test_the_line_in_access_is_sorted_by_the_gate(proj):  # noqa: F811
    """Where the push line stands is what preview() says about a push to that branch, not written by hand."""
    from twinloop.abilities import doors, grouped
    from twinloop.policy import Decision, Verdict

    seen = []

    def preview(tool, inp):
        seen.append(inp.get("command") or inp.get("url") or inp.get("query"))
        return Decision(Verdict.DENY, "x"), None

    found, _ = grouped(Rules(), proj, preview, doors(Rules(), proj, ("main", "rel")))
    assert "TWINLOOP_OUTSIDE=1 git push origin main" in seen and "TWINLOOP_OUTSIDE=1 git push origin rel" in seen
    assert any("a push to a branch you protect (main, rel)" in line for line in found[Verdict.DENY])
    assert not any("protect" in a.text for a in doors(Rules(), proj))


# -- the reminder ---------------------------------------------------------------------------------------------------


def origin(proj, *branches):  # noqa: F811
    """What a fetch leaves behind: the remote's branches, and which one it calls HEAD."""
    sha = git(proj, "rev-parse", "HEAD")
    for b in ("main", *branches):
        git(proj, "update-ref", f"refs/remotes/origin/{b}", sha)
    git(proj, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")


def remind(proj):  # noqa: F811
    return protected.reminder(proj, Reader(proj).now())


def test_without_a_sign_of_pull_requests_nothing_is_said(proj):  # noqa: F811
    assert remind(proj) == ""
    origin(proj)                                               # a remote with only the main branch is no sign
    assert remind(proj) == ""
    (proj / ".github/workflows").mkdir(parents=True)
    (proj / ".github/workflows/test.yml").write_text("on:\n  push:\n    branches: [main]\n")
    assert remind(proj) == ""


@pytest.mark.parametrize("sign,said", [
    ("workflow", "its tests run on pull requests (.github/workflows/test.yml)"),
    ("gitlab", "its tests run on pull requests (.gitlab-ci.yml)"),
    ("release-please", "release-please makes its releases from what is merged (release-please-config.json)"),
    ("manifest", "release-please makes its releases from what is merged (.release-please-manifest.json)"),
    ("branches", "its remote has other branches (origin/feat/x and 1 more)"),
    ("packed", "its remote has other branches (origin/fix-1)"),
])
def test_each_sign_brings_the_reminder(proj, sign, said):  # noqa: F811
    if sign == "workflow":
        (proj / ".github/workflows").mkdir(parents=True)
        (proj / ".github/workflows/test.yml").write_text(WORKFLOW)
    elif sign == "gitlab":
        (proj / ".gitlab-ci.yml").write_text("test:\n  rules:\n    - if: $CI_PIPELINE_SOURCE == 'merge_request_event'\n")
    elif sign == "release-please":
        (proj / "release-please-config.json").write_text("{}")
    elif sign == "manifest":
        (proj / ".release-please-manifest.json").write_text("{}")
    elif sign == "branches":
        origin(proj, "feat/x", "fix-1")
    else:
        origin(proj, "fix-1")
        git(proj, "pack-refs", "--all", "--prune")
    text = remind(proj)
    assert text.startswith("[twinloop: this project's settings don't say whether your commits belong on its main branch, main.")
    assert f"It looks like a project that works by pull requests. {said[0].upper()}{said[1:]}. If you are about to commit on main" in text
    assert '`protected = ["main"]` keeps your commits off main, and `protected = []` says that commits on it are fine.' in text
    assert "each in a code block of its own" in text and "Ask nothing, change no setting unless the user asks you to" in text


def test_the_reminder_names_the_branch_the_remote_calls_main(proj):  # noqa: F811
    (proj / "release-please-config.json").write_text("{}")
    git(proj, "branch", "-m", "main", "trunk")
    assert remind(proj) == ""                                  # no main or master, and no remote that says
    git(proj, "update-ref", "refs/remotes/origin/trunk", "HEAD")
    git(proj, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
    assert 'main branch, trunk.' in remind(proj) and '`protected = ["trunk"]`' in remind(proj)


def test_on_another_branch_nothing_is_said(proj):  # noqa: F811
    (proj / "release-please-config.json").write_text("{}")
    assert remind(proj)
    git(proj, "switch", "-qc", "feat/x")
    assert remind(proj) == ""


@pytest.mark.parametrize("where", [PROJECT_FILE, LOCAL_FILE])
@pytest.mark.parametrize("line", [MAIN, NONE])
def test_either_line_in_either_file_of_the_project_ends_it(proj, where, line):  # noqa: F811
    (proj / "release-please-config.json").write_text("{}")
    assert remind(proj)
    (proj / where).write_text(line)
    assert remind(proj) == ""


def test_the_signs_are_read_as_text_and_start_no_program(proj, monkeypatch):  # noqa: F811
    origin(proj, "feat/x")
    (proj / ".github/workflows").mkdir(parents=True)
    (proj / ".github/workflows/test.yml").write_text(WORKFLOW)
    (proj / ".github/workflows/evil.yml").symlink_to("/etc/passwd")
    state = Reader(proj).now()

    def refuse(*a, **kw):
        raise AssertionError("a program was started")

    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    assert "Its tests run on pull requests (.github/workflows/test.yml). Its remote has other branches" in protected.reminder(proj, state)
    assert protected.default_branch(proj) == "main"
    assert protected.signs(proj, "main") == ["its tests run on pull requests (.github/workflows/test.yml)",
                                             "its remote has other branches (origin/feat/x)"]


@needs_bwrap
async def test_the_reminder_comes_with_every_task_until_the_line_is_written(gate, proj, log):  # noqa: F811
    (proj / "release-please-config.json").write_text("{}")
    ui, _ = chat(gate, log, Say("ok"))
    for n, task in enumerate(("one", "two")):
        await ui.run_one(task)
        sent = ui.engine.history[n]
        assert "[twinloop: this project's settings don't say whether your commits belong on its main branch, main." in sent
        assert sent.endswith(task)
    (proj / PROJECT_FILE).write_text(NONE)                     # the project's choice: commits on main are fine here
    await ui.run_one("three")
    assert "don't say whether your commits belong" not in ui.engine.history[2]
    assert "protected branches changed" not in ui.engine.history[2]      # nothing is protected, as before
    ok, _, text = await gate_sh(gate, f"echo 2 > src/a.py && {BOXGIT} commit -qam work")
    assert ok, text
    await ui.run_one("four")
    assert git(proj, "log", "-1", "--format=%s", "main") == "work"        # and commits on main come out
