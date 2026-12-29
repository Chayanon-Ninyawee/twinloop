"""Memory pages that the project commits to git have two ways out of the box:
the file (notes.py) and the commit that holds it (box_git.py). After a task
both say the same, or you are told in one line which page differs and why,
and no page is deleted or emptied without your yes.

The first two tests are the losses that happened; they failed before the fix."""

import dataclasses
import io
import subprocess

import pytest

from tests.test_box import GIT, needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import sh
from tests.test_box_limits import chat
from twinloop.engines.fake import FakeEngine, Say, UseTool
from twinloop.gate import PermissionGate
from twinloop.rules import parse_rules

pytestmark = needs_bwrap
PAGE = ".twinloop/memory/pages/a.md"
BIG = "- fact\n" + "".join(f"- bullet {i} {'x' * 100}\n" for i in range(200))  # 22 KiB: over memory.PAGE_MAX


def git(p, *args):
    return subprocess.run([*GIT, "-C", str(p), *args], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def root(proj):
    """A project that commits its memory pages, as this one does."""
    git(proj, "config", "user.name", "t")
    git(proj, "config", "user.email", "t@example.com")
    git(proj, "branch", "before")  # a branch without any memory
    root = proj / ".twinloop/memory"
    (root / "pages").mkdir(parents=True)
    (root / "index.md").write_text("- [[a]]: a\n- [[b]]: b\n")
    (root / "pages/a.md").write_text("- fact\n")
    (root / "pages/b.md").write_text("- other\n")
    git(proj, "add", "-A")
    git(proj, "commit", "-qm", "notes")
    return root


async def make(proj, log, root, trusted=True):
    rules = dataclasses.replace(parse_rules(None, "t"), memory=(root,) if trusted else ())
    g = PermissionGate(proj, log, approval_timeout=5, rules=rules, box=True)
    await g.fill_box()
    return g


@pytest.fixture
async def gate(proj, log, root):
    g = await make(proj, log, root)
    yield g
    await g.shop.close()


def pages(root):
    return {p.relative_to(root).as_posix(): p.read_text() for p in sorted(root.rglob("*.md"))}


def committed(proj, rel=PAGE, at="HEAD"):
    return git(proj, "show", f"{at}:{rel}")


def told(out, *words):
    """One line of what you were shown that has all of these."""
    return next((line for line in out.getvalue().splitlines() if all(w in line for w in words)), None)


# -- the ordinary case -----------------------------------------------------------


async def test_a_page_the_agent_changed_and_committed_is_the_same_in_both(gate, proj, log, root):
    await sh(gate, f"echo '- agent' >> {PAGE}; git commit -qam more")
    ui, out = chat(gate, log)
    await ui.empty_box()
    assert (root / "pages/a.md").read_text() == "- fact\n- agent\n" == committed(proj)
    assert git(proj, "status", "--short") == ""
    assert not gate.notes_refused and not gate.notes_apart and "memory" not in out.getvalue()
    await ui.cmd_waiting()
    assert "nothing waits for you" in out.getvalue()


# -- loss 1: the commit has the bullets, the file doesn't -------------------------


async def test_a_page_over_the_size_limit_that_is_also_committed(gate, proj, log, root):
    await sh(gate, f"cat > {PAGE} <<'E'\n{BIG}E\ngit commit -qam big")
    ui, out = chat(gate, log, lines=[""])
    await ui.empty_box()
    # The rule holds: it didn't pass memory.write_problem, so it isn't in your folder. The commit is.
    assert (root / "pages/a.md").read_text() == "- fact\n" and committed(proj) == BIG
    # You are told in one line which page, why, and that the commit has it.
    line = told(out, "pages/a.md", "KiB")
    assert line and "commit" in line and "main" in line, out.getvalue()
    assert len([x for x in gate.notes_apart if "pages/a.md" in x]) == 1
    # Before: the next box got your page again, so the bullets were gone there too, and git in it showed them as removed.
    await gate.fill_box()
    _, _, said = await sh(gate, f"git status --short; wc -c < {PAGE}")
    assert said.strip() == str(len(BIG)), said
    # :waiting names it with the reason. It can't be answered with a yes: the checks stay.
    await ui.cmd_waiting()
    assert told(out, "pages/a.md", "KiB") and "nothing waits for you" not in out.getvalue()
    assert (root / "pages/a.md").read_text() == "- fact\n"
    # The agent shortens it: now it comes out, and both say the same.
    await sh(gate, f"printf -- '- fact\\n- short\\n' > {PAGE}; git commit -qam short")
    await ui.empty_box()
    assert (root / "pages/a.md").read_text() == "- fact\n- short\n" == committed(proj)
    assert git(proj, "status", "--short") == "" and not gate.notes_apart
    assert not gate.shop.notes.waiting()


async def test_a_refused_page_is_named_with_its_reason(gate, proj, log, root):
    """Too large, looks like a key, a link: each is named, at the end of the task and in :waiting."""
    key = "AKIA" + "IOSFODNN7EXAMPLE"
    await sh(gate, f"cd .twinloop/memory; echo '- key {key}' > pages/k.md; ln -s /etc/passwd pages/l.md; rm pages/b.md; ln -s a.md pages/b.md; "
                   f"cat > pages/a.md <<'E'\n{BIG}E\n")
    ui, out = chat(gate, log, lines=["", "", "", ""])
    await ui.empty_box()
    for name, why in (("pages/a.md", "KiB"), ("pages/k.md", "secret"), ("pages/b.md", "link")):
        assert told(out, name, why), (name, out.getvalue())
    assert pages(root) == {"index.md": "- [[a]]: a\n- [[b]]: b\n", "pages/a.md": "- fact\n", "pages/b.md": "- other\n"}
    assert not (root / "pages/b.md").is_symlink() and not (root / "pages/l.md").is_symlink()
    seen = len(out.getvalue())
    await ui.cmd_waiting()
    later = io.StringIO(out.getvalue()[seen:])
    for name, why in (("pages/a.md", "KiB"), ("pages/k.md", "secret"), ("pages/b.md", "link")):
        assert told(later, name, why), (name, later.getvalue())
    assert pages(root)["pages/a.md"] == "- fact\n" and key not in "".join(pages(root).values())


# -- a page you changed meanwhile stays yours --------------------------------------


@pytest.mark.parametrize("answer", ["y", "n", ""])
async def test_a_page_you_changed_on_your_side_meanwhile(gate, proj, log, root, answer):
    await sh(gate, f"echo '- agent' >> {PAGE}; git commit -qam more")
    (root / "pages/a.md").write_text("- fact\n- yours\n")
    ui, out = chat(gate, log, lines=[answer])
    await ui.empty_box()
    assert (root / "pages/a.md").read_text() == "- fact\n- yours\n" and committed(proj) == "- fact\n- agent\n"
    line = told(out, "pages/a.md", "you changed it too")
    assert line and "commit" in line, out.getvalue()
    await ui.cmd_waiting()
    assert "+- agent" in out.getvalue() and "-- yours" in out.getvalue()  # both versions were shown before the answer
    mine = (root / "pages/a.md").read_text()
    assert mine == ("- fact\n- agent\n" if answer == "y" else "- fact\n- yours\n")
    await gate.fill_box()
    _, _, inside = await sh(gate, f"cat {PAGE}")
    assert inside == ("- fact\n- yours" if answer == "n" else "- fact\n- agent")
    assert bool(gate.shop.notes.waiting()) is (answer == "")


# -- loss 2: the branch changes outside while the box is open ------------------------


async def test_a_branch_switched_outside_during_a_task(gate, proj, log, root):
    git(proj, "checkout", "-qb", "other")
    (root / "pages/a.md").write_text("- fact\n- of the other branch\n")
    git(proj, "commit", "-qam", "other")
    git(proj, "checkout", "-q", "main")
    await gate.fill_box()
    await sh(gate, f"echo '- agent' >> {PAGE}; git commit -qam more")
    git(proj, "checkout", "-q", "other")  # you, while the task runs
    ui, out = chat(gate, log)
    await ui.empty_box()
    # The agent's commit is on its branch, and what you checked out is untouched.
    assert committed(proj, at="main") == "- fact\n- agent\n"
    assert git(proj, "branch", "--show-current").strip() == "other" and git(proj, "status", "--short") == ""
    assert pages(root)["pages/a.md"] == "- fact\n- of the other branch\n"
    line = told(out, "pages/a.md", "you changed it too")
    assert line and "commit" in line and "main" in line, out.getvalue()
    # The next task: the box follows you to your branch, and its git shows no page as deleted or changed.
    gate.shop.notes.drop(root, "pages/a.md")  # as `n` in :waiting does
    await gate.fill_box()
    _, _, said = await sh(gate, "git branch --show-current; git status --short; ls .twinloop/memory/pages")
    assert said.split() == ["other", "a.md", "b.md"], said
    # Before: this moved your HEAD back to the agent's branch without touching a file, so every difference looked like your change.
    await ui.empty_box()
    assert git(proj, "branch", "--show-current").strip() == "other" and git(proj, "status", "--short") == ""
    assert pages(root)["pages/a.md"] == "- fact\n- of the other branch\n"


async def test_a_branch_without_memory_switched_to_during_a_task(gate, proj, log, root):
    """The loss as it happened: afterwards the memory folder in the box was empty, and git showed every page as deleted."""
    await sh(gate, f"echo '- agent' >> {PAGE}; git commit -qam more")
    git(proj, "checkout", "-q", "before")  # no memory there: your git removes the pages
    ui, out = chat(gate, log)
    await ui.empty_box()
    assert committed(proj, at="main") == "- fact\n- agent\n" and not root.exists()
    assert told(out, "pages/a.md", "commit", "main"), out.getvalue()
    await gate.fill_box()
    _, _, said = await sh(gate, "git branch --show-current; git status --short")
    assert said.split() == ["before"], said
    await sh(gate, "echo more >> src/a.py; git add -A; git commit -qm work")
    await ui.empty_box()
    assert git(proj, "branch", "--show-current").strip() == "before" and git(proj, "status", "--short") == ""
    git(proj, "checkout", "-q", "main")  # and nothing was lost on the branch you left
    assert pages(root) == {"index.md": "- [[a]]: a\n- [[b]]: b\n", "pages/a.md": "- fact\n- agent\n", "pages/b.md": "- other\n"}


# -- an empty memory folder in the box ----------------------------------------------


@pytest.mark.parametrize("how", ["git checkout -q before", "rm -rf .twinloop/memory/*", "git rm -rqf .twinloop/memory; git commit -qm gone"])
async def test_an_empty_memory_folder_in_the_box_deletes_nothing(gate, proj, log, root, how):
    before = pages(root)
    await sh(gate, how)
    ui, out = chat(gate, log)
    await ui.empty_box()
    assert pages(root) == before and len(before) == 3
    assert told(out, "memory", "empty", "nothing was deleted"), out.getvalue()
    assert set(git(proj, "ls-tree", "-r", "--name-only", "main").split()) >= {".twinloop/memory/index.md", PAGE}
    if "commit" in how:  # the commit that deletes them stays in the box, and says why
        assert told(out, "commits still in the box", "deletes", ".twinloop/memory"), out.getvalue()
    # The box gets your pages back, and no question is left over.
    await gate.fill_box()
    _, _, said = await sh(gate, "ls .twinloop/memory/pages")
    assert said.split() == ["a.md", "b.md"] and not gate.shop.notes.waiting()


async def test_memory_that_is_not_in_the_box_is_not_deleted_by_a_commit(proj, log, root):
    """Memory you don't trust now isn't given to the box: its folder is missing there, and the box's git calls every page deleted."""
    gate = await make(proj, log, root, trusted=False)
    try:
        _, _, said = await sh(gate, "git status --short; git commit -qam all")
        assert said.count(" D .twinloop/memory/") == 3
        ui, out = chat(gate, log)
        await ui.empty_box()
        assert len(pages(root)) == 3 and git(proj, "status", "--short") == "" and git(proj, "log", "--format=%s", "-1").strip() == "notes"
        line = told(out, "commits still in the box", ".twinloop/memory")
        assert line and "not in the box" in line, out.getvalue()
    finally:
        await gate.shop.close()


@pytest.mark.parametrize("answer", ["y", "n", ""])
async def test_a_page_the_agent_deleted_or_emptied_waits_for_your_yes(gate, proj, log, root, answer):
    await sh(gate, f"rm {PAGE}; : > .twinloop/memory/pages/b.md; git commit -qam tidy")
    ui, out = chat(gate, log, lines=[answer, answer])
    await ui.empty_box()
    assert pages(root)["pages/a.md"] == "- fact\n" and pages(root)["pages/b.md"] == "- other\n"
    assert told(out, "pages/a.md", "deleted", ":waiting") and told(out, "pages/b.md", "emptied", ":waiting"), out.getvalue()
    assert git(proj, "log", "--format=%s", "-1").strip() == "notes"  # the commit waits with them
    await ui.cmd_waiting()
    if answer == "y":
        assert "pages/a.md" not in pages(root) and pages(root)["pages/b.md"] == ""
        assert git(proj, "log", "--format=%s", "-1").strip() == "tidy" and git(proj, "status", "--short") == ""
    else:
        assert pages(root)["pages/a.md"] == "- fact\n" and pages(root)["pages/b.md"] == "- other\n"
        assert git(proj, "log", "--format=%s", "-1").strip() == "notes"
    await gate.fill_box()
    _, _, said = await sh(gate, f"cat {PAGE} .twinloop/memory/pages/b.md")
    assert ("- fact" in said and "- other" in said) is (answer == "n")
    assert bool(gate.shop.notes.waiting()) is (answer == "")


# -- what is told is kept ------------------------------------------------------------


async def test_what_waits_is_still_there_after_a_restart(proj, log, root):
    gate = await make(proj, log, root)
    try:
        await sh(gate, f"cat > {PAGE} <<'E'\n{BIG}E\nrm .twinloop/memory/pages/b.md")
        await gate.empty_box()
    finally:
        await gate.shop.close()
    gate = await make(proj, log, root)  # twinloop started again
    try:
        assert {(x.rel, x.kind) for x in gate.shop.notes.waiting()} == {("pages/a.md", "fix"), ("pages/b.md", "gone")}
        _, _, said = await sh(gate, f"wc -c < {PAGE}; ls .twinloop/memory/pages")
        assert said.split() == [str(len(BIG)), "a.md"]
        await gate.empty_box()
        assert pages(root)["pages/a.md"] == "- fact\n" and pages(root)["pages/b.md"] == "- other\n"
        assert any("pages/a.md" in x for x in gate.notes_refused) and any("pages/b.md" in x for x in gate.notes_refused)
    finally:
        await gate.shop.close()


async def test_a_change_after_the_commit_is_said_to_be_uncommitted(gate, proj, log, root):
    await sh(gate, f"echo '- agent' >> {PAGE}; git commit -qam more; echo '- later' >> {PAGE}")
    ui, out = chat(gate, log)
    await ui.empty_box()
    assert (root / "pages/a.md").read_text() == "- fact\n- agent\n- later\n" and committed(proj) == "- fact\n- agent\n"
    assert told(out, "pages/a.md", "after", "commit", "uncommitted"), out.getvalue()


async def test_your_own_uncommitted_pages_are_not_reported(gate, proj, log, root):
    """Only pages the agent's commits or the agent's changes touch: yours are your business."""
    (root / "pages/b.md").write_text("- other\n- mine, not committed\n")
    await gate.fill_box()
    await sh(gate, f"echo '- agent' >> {PAGE}; git commit -qm more {PAGE}")
    ui, out = chat(gate, log)
    await ui.empty_box()
    assert not gate.notes_apart and not gate.notes_refused and "pages/b.md" not in out.getvalue()
    assert git(proj, "status", "--short").split() == ["M", ".twinloop/memory/pages/b.md"]


# -- the memory cleanup ---------------------------------------------------------------


async def test_a_cleanup_says_which_committed_pages_it_changed_and_commits_nothing(proj, log, root):
    from tests.test_ui import scripted
    from twinloop import memory as M
    from twinloop import memory_lint as L
    from twinloop.inputs import PlainInput
    from twinloop.rules import Rules
    from twinloop.ui import Repl

    (root / "pages/a.md").write_text("".join(f"- guess {i} <!-- src: inferred · seen: 2020-01-01 -->\n" for i in range(12)))
    (root / "pages/new.md").write_text("- not in git\n")
    git(proj, "commit", "-qam", "guesses")
    store = M.Store.for_project(proj, M.MemoryConfig(user=False))
    store.trust(store.scope("project"))
    gate = PermissionGate(proj, log, approval_timeout=5, rules=Rules(memory=tuple(str(r) for r in store.roots())), box=True)

    def make_cleanup():
        lgate = gate.for_notes(L.lint_rules(Rules(memory=tuple(str(r) for r in store.roots()))), 20)
        return FakeEngine(lgate, [UseTool("Write", {"file_path": str(root / "pages/a.md"), "content": "- checked\n"}),
                                  UseTool("Write", {"file_path": str(root / "pages/new.md"), "content": "- still not in git\n"}),
                                  Say("checked the guesses")])

    out = io.StringIO()
    ui = Repl(FakeEngine(gate, [Say("ok")]), log, PlainInput(scripted(["one", "two", "three"]), out), out, gate=gate, memory=store)
    ui.lint_engine = make_cleanup
    try:
        await ui.loop()
    finally:
        await gate.shop.close()
    assert (root / "pages/a.md").read_text() == "- checked\n"
    line = told(out, "memory cleanup", "pages/a.md", "uncommitted")
    assert line and "pages/new.md" not in line.split("in git")[-1], out.getvalue()
    assert git(proj, "log", "--format=%s", "-1").strip() == "guesses"  # it never commits for you
    assert " M .twinloop/memory/pages/a.md" in git(proj, "status", "--short")


# -- a yes is for what you were shown, and never more than the checks allow ------------


async def test_a_yes_is_only_for_the_two_versions_you_were_shown(gate, proj, log, root):
    await sh(gate, f"echo '- agent' >> {PAGE}; rm .twinloop/memory/pages/b.md")
    (root / "pages/a.md").write_text("- fact\n- yours\n")
    await gate.empty_box()
    for x, _, pair in await gate.notes_waiting():
        assert await gate.answer_note(x, pair)
    await sh(gate, f"echo '- slipped in after your yes' >> {PAGE}")           # the agent's version is another one now
    (root / "pages/b.md").write_text("- other\n- you went on writing\n")      # and so is yours
    await gate.empty_box()
    assert pages(root)["pages/a.md"] == "- fact\n- yours\n" and pages(root)["pages/b.md"] == "- other\n- you went on writing\n"
    assert {x.rel for x in gate.shop.notes.waiting()} == {"pages/a.md", "pages/b.md"}
    await gate.empty_box()                                                     # and a yes is used up: it never counts later
    assert pages(root)["pages/a.md"] == "- fact\n- yours\n"


async def test_a_yes_does_not_get_a_page_past_the_checks(gate, proj, log, root):
    """memory.write_problem is the only way out, also for a page you said yes to."""
    key = "AKIA" + "IOSFODNN7EXAMPLE"
    await sh(gate, f"echo '- key {key}' >> {PAGE}")
    (root / "pages/a.md").write_text("- fact\n- yours\n")
    ui, out = chat(gate, log, lines=["y"])
    await ui.cmd_waiting()
    assert pages(root)["pages/a.md"] == "- fact\n- yours\n" and told(out, "pages/a.md", "secret")
    assert key not in "".join(pages(root).values())


async def test_log_md_and_other_files_still_never_come_out(gate, proj, log, root):
    await sh(gate, "cd .twinloop/memory; echo no > log.md; echo evil > run.py; mkdir .hidden; echo '- x' > .hidden/p.md; echo '- new' > pages/c.md")
    ui, out = chat(gate, log)
    await ui.empty_box()
    assert pages(root) == {"index.md": "- [[a]]: a\n- [[b]]: b\n", "pages/a.md": "- fact\n", "pages/b.md": "- other\n", "pages/c.md": "- new\n"}
    assert not (root / "run.py").exists() and told(out, "log.md", "twinloop only") and told(out, ".hidden/p.md", "hidden")


async def test_the_agent_is_told_once_what_did_not_come_out(gate, proj, log, root):
    await sh(gate, f"cat > {PAGE} <<'E'\n{BIG}E\n")
    ui, out = chat(gate, log, Say("ok"), Say("ok"), Say("ok"))
    await ui.run_one("one")
    await ui.run_one("two")
    await ui.run_one("three")
    heard = [sent for sent in ui.engine.history if "pages/a.md" in sent and "didn't reach the user's memory folder" in sent]
    assert len(heard) == 1 and "KiB" in heard[0]
    assert out.getvalue().count("memory page not brought out: pages/a.md") == 3  # you are told each time: it still waits
    assert ui.waits == 1
