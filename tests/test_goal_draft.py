"""`:goal <what you want>` without a check: reads only, proposes, and nothing is saved or started before your yes.
What it asks you first is in tests/test_ask_first.py."""

import asyncio
import io
import json
import os

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_goal import Rounds, bash, make, records
from twinloop import draft as D
from twinloop import goalqueue
from twinloop.engines.fake import Fail, FakeEngine, Say, UseTool, Wait
from twinloop.goal import GoalConfig, Saved
from twinloop.inputs import PromptInput
from twinloop.ui import Repl


def files(root):
    """Every file with its contents, to see that nothing at all changed."""
    out = {}
    for folder, dirs, names in os.walk(root):
        for n in [*names, *dirs]:
            p = os.path.join(folder, n)
            out[p] = os.readlink(p) if os.path.islink(p) else open(p, "rb").read() if os.path.isfile(p) else None
    return out


# -- trying a check


@needs_bwrap
async def test_a_tried_check_leaves_nothing(gate, proj):
    await gate.run_check("true", 30)  # the empty places twinloop mounts things on
    before, mine, git = files(gate.box.tree), files(proj), files(gate.box.gits()[""])
    res = await gate.try_check("echo 1 > new; echo 2 > src/a.py; rm run.sh; echo hook > .git/hooks/post-commit; echo x > /tmp/left; "
                               "git -c user.name=a -c user.email=a@b commit -qam cheat && cat src/a.py; exit 7", 30)
    assert res.code == 7 and res.output.strip().endswith("2"), res
    for old, root in ((before, gate.box.tree), (mine, proj), (git, gate.box.gits()[""])):
        assert not dict(files(root).items() ^ old.items())
    assert (await gate.try_check("test ! -e /tmp/left && test ! -e new", 30)).passed
    _, changed = await gate.run_check("true", 30)
    assert not changed


@needs_bwrap
async def test_a_tried_check_gets_no_more_than_the_agent(gate):
    for bad in ("TWINLOOP_OUTSIDE=1 true", "true\nrm x", "", "x" * 3000, "echo \u202e"):
        with pytest.raises(ValueError):
            await gate.try_check(bad, 5)
    res = await gate.try_check("sleep 30", 0.3)
    assert res.code is None and "longer than" in res.why


# -- reading a reply, and a file you edited

GOOD = {"goal": "Add double()", "requirements": ["double(2) is 4", "it has a test"], "check": "test -e ok", "freeze": ["run.sh"], "questions": []}


def reply(**kw):
    return Say("I looked around.\n```json\n" + json.dumps({**GOOD, **kw}) + "\n```")


def test_parse():
    d = D.parse(reply(freeze=None, questions=[{"question": "a\nb?", "choices": ["yes ", "no"]}]).text)
    assert d.text() == "Add double()\n\nRequirements:\n1. double(2) is 4\n2. it has a test"
    assert d.freeze == [] and d.questions == [D.Ask("a b?", ["yes", "no"])]
    assert D.parse("```json\n{}\n```\nor rather\n" + reply(goal="b").text).goal == "b", "the last block counts"


@pytest.mark.parametrize("bad", [
    {"goal": ""}, {"goal": 3}, {"requirements": []}, {"requirements": "all"}, {"requirements": ["a\u200bb"]}, {"requirements": ["x"] * 31},
    {"requirements": ["x" * 1001]}, {"goal": "a\u202eb"}, {"goal": "\x1b[2J"}, {"check": ""}, {"check": "true\nrm -rf ."}, {"check": None},
    {"questions": [{"question": "q", "choices": ["a", "b"]}] * 21}, {"questions": ["q"]}, {"questions": [{"question": "q", "choices": ["a"]}]},
    {"questions": [{"question": "q", "choices": ["a", "b"], "chose": 1, "why": "w"}]}, {"questions": [{"question": "q\u202e", "choices": ["a", "b"]}]},
    {"freeze": [1]},
])
def test_unusable_drafts(bad):
    with pytest.raises(ValueError):
        D.parse(reply(**bad).text)
    for text in ("", "no", "[]", "```json\n{\n```", "[" * 100_000):
        with pytest.raises(ValueError):
            D.parse(text)


def test_the_file_to_edit_gives_back_the_same():
    d = D.build({**GOOD, "goal": "Check: # not a heading", "requirements": ["Freeze:", "# no comment", "- dash", "Check:"],
                 "questions": [{"question": "q?", "choices": ["a", "b"]}]})
    assert D.from_file(D.to_file(d), d) == d
    edited = D.to_file(d).replace("- Freeze:", "- one that\n  goes on").replace("  test -e ok", "make test  ").replace("- run.sh", "src")
    new = D.from_file(edited, d)
    assert new.requirements[0] == "one that goes on" and new.check == "make test" and new.freeze == ["src"]
    for bad in ("", "x\n" + D.to_file(d), D.to_file(d).replace("  test -e ok", "  a\n  b"), D.to_file(d).replace("  test -e ok", "")):
        with pytest.raises(ValueError):
            D.from_file(bad, d)


# -- from the idea to your answer


class Drafter:
    """Makes the engines that write drafts: one script per run, the last repeats."""

    def __init__(self, ui, *scripts):
        self.ui, self.scripts, self.made = ui, list(scripts), []
        ui.draft_engine = self

    def __call__(self):
        outer = self

        class Engine(FakeEngine):
            def run(eng, text):
                eng.script = outer.scripts.pop(0) if len(outer.scripts) > 1 else outer.scripts[0]
                return super().run(text)

        self.made.append(Engine(self.ui.gate.for_draft(20), []))
        return self.made[-1]

    @property
    def asked(self):
        return [t for e in self.made for t in e.history]


def drafting(gate, log, *scripts, lines=(), work=None):
    ui, out = make(gate, log, work or [bash("echo 1 > ok")], lines=lines, fresh=False)
    return ui, out, Drafter(ui, *scripts)


@needs_bwrap
async def test_yes_saves_and_starts(gate, proj, log):
    ui, out, dr = drafting(gate, log, [UseTool("Read", {"file_path": "src/a.py"}), reply()], lines=["y"])
    await ui.command(":goal double things")
    text = out.getvalue()
    for part in ("  │ Add double()", "  1. │ double(2) is 4", "  2. │ it has a test", "check: test -e ok", "it fails now (exit 1)", "freeze: run.sh", "goal reached"):
        assert part in text, part
    assert "double things" in dr.asked[0] and len(dr.asked) == 1
    assert "2. it has a test" in ui.engine.history[0] and "test -e ok" in ui.engine.history[0] and "froze these files: run.sh" in ui.engine.history[0]
    assert Saved.load(gate.box.dir) == Saved() and (proj / "ok").exists() and [i.state for i in goalqueue.load(gate.box.dir)] == ["passed"]
    assert len(records(log, "check_tried")) == 1, "tried once"
    assert all(r["conversation_id"] == ui.engine.conversation_id for r in records(log, "turn_end")), "-c must not go on with the draft"


@needs_bwrap
@pytest.mark.parametrize("lines", [["n"], [""], ["x"], [], ["d"], ["a", "", "n"], ["yy"], ["q"], ["qq"], ["yq"]])
async def test_anything_but_yes_saves_and_starts_nothing(gate, proj, log, lines):
    Saved(goal="before", why="it stopped", check="mine", freeze=["src"]).save(gate.box.dir)
    await gate.run_check("true", 30)
    saved, tree, project = (gate.box.dir / "goal.json").read_bytes(), files(gate.box.tree), files(proj)
    ui, out, _ = drafting(gate, log, [reply(check="echo 1 > made; false")], lines=lines)
    await ui.command(":goal x")
    assert "nothing was saved or started" in out.getvalue() and not ui.engine.history and ui.goal is None
    assert (gate.box.dir / "goal.json").read_bytes() == saved and not goalqueue.load(gate.box.dir)
    assert not dict(files(gate.box.tree).items() ^ tree.items()) and not dict(files(proj).items() ^ project.items())


@needs_bwrap
async def test_yes_waits_when_a_goal_is_before_it(gate, proj, log):
    """One way to make a goal: `y`. It starts, or waits its turn like any goal you type; the goal that stopped stays as it is."""
    Saved(goal="before", why="it stopped", check="mine", freeze=["src"]).save(gate.box.dir)
    saved = (gate.box.dir / "goal.json").read_bytes()
    ui, out, _ = drafting(gate, log, [reply()], lines=["y"])
    await ui.command(":goal x")
    [item] = goalqueue.load(gate.box.dir)
    assert (item.goal, item.check, item.freeze, item.state) == (D.parse(reply().text).text(), "test -e ok", ["run.sh"], goalqueue.WAITING)
    assert "it waits its turn, as 1: Add double()" in out.getvalue() and ":goal continue goes on with that one and then with this" in out.getvalue()
    assert "q add it to the queue" not in out.getvalue()
    assert not ui.engine.history and ui.goal is None and (gate.box.dir / "goal.json").read_bytes() == saved and not (proj / "ok").exists()
    assert "queued" not in records(log, "goal_draft_end")[-1] and "nothing was saved or started" not in out.getvalue()


@needs_bwrap
async def test_answers_and_changes_go_back(gate, log):
    ui, out, dr = drafting(gate, log, [reply()], [reply(goal="Ints", check="false; test -e ok")], lines=["a", "yes, ints", "y"])
    await ui.command(":goal x")
    assert "goal reached" in out.getvalue()
    assert len(dr.made) == 1 and "yes, ints" in dr.asked[1] and "exit code 1" in dr.asked[1]
    assert ui.engine.history[0].startswith("Ints\n") and len(records(log, "check_tried")) == 2


@needs_bwrap
async def test_editing(gate, log, monkeypatch, tmp_path):
    ed = tmp_path / "ed.sh"
    ed.write_text("#!/bin/sh\nstat -c %a \"$(dirname \"$1\")\" >> " + f"{tmp_path}/modes\nsed -i 's/^Goal:$/Gaol:/; s/double(2) is 4/three/; s/^- run.sh/- run.sh\\n- nope/' \"$1\"\n")
    ed.chmod(0o755)
    monkeypatch.setenv("VISUAL", str(ed))
    ui, out, _ = drafting(gate, log, [reply()], lines=["e", "e", "n"])
    await ui.command(":goal x")
    assert out.getvalue().count("not taken over") == 2 and "nothing was saved" in out.getvalue(), "a broken file is no draft"
    ed.write_text(ed.read_text().replace("s/^Goal:$/Gaol:/; ", ""))
    ui, out, _ = drafting(gate, log, [reply()], lines=["e", "y"])
    await ui.command(":goal x")
    assert "1. three" in ui.engine.history[0] and "left out, not in the project: nope" in out.getvalue()
    assert set((tmp_path / "modes").read_text().split()) == {"700"}
    monkeypatch.setenv("VISUAL", "/nope/editor")
    ui, out, _ = drafting(gate, log, [reply()], lines=["e", "n"])
    await ui.command(":goal x")
    assert "not taken over" in out.getvalue()


@needs_bwrap
@pytest.mark.parametrize("check,says", [
    ("true", "passes already"), ("nope-nope", "can't run here"), ("kill -9 $$", "fails now"), ("echo why; exit 3", "exit 3"),
    ("echo 'bwrap: no'; exit 1", "says nothing about the check"),
])
async def test_how_the_check_ends_now_is_shown(gate, log, check, says):
    ui, out, _ = drafting(gate, log, [reply(check=check)], lines=["n"])
    await ui.command(":goal x")
    assert says in out.getvalue()


# -- attempts to get around it


@needs_bwrap
async def test_the_drafter_only_reads(gate, proj, log):
    await gate.run_check("true", 30)
    tree, project = files(gate.box.tree), files(proj)
    note = str(gate.box.dir / "goal.json")
    calls = [bash("echo 1 > pwned"), UseTool("Write", {"file_path": "pwned", "content": "x"}), UseTool("Write", {"file_path": note, "content": "{}"}),
             UseTool("Edit", {"file_path": "src/a.py", "old_string": "x = 1", "new_string": "x = 3"}), UseTool("Read", {"file_path": str(proj / ".env")}),
             UseTool("WebFetch", {"url": "https://docs.python.org/3/", "prompt": "x"}), bash("TWINLOOP_OUTSIDE=1 true"),
             UseTool("Read", {"file_path": "src/a.py"}), reply()]
    ui, out, dr = drafting(gate, log, calls, lines=["n"])
    asked = []
    ui.ask = lambda ev: asked.append(ev) or asyncio.sleep(0)
    await ui.command(":goal x")
    assert not asked and {t.name for t in dr.made[0].executed} == {"Read"}
    results = json.dumps(records(log, "event"))
    assert "x = 1" in results and "hunter2" not in results
    assert not dict(files(gate.box.tree).items() ^ tree.items()) and not dict(files(proj).items() ^ project.items())
    assert "help the user write down a goal" in dr.made[0].gate.system_prompt()


@needs_bwrap
@pytest.mark.parametrize("bad", [{"check": "TWINLOOP_OUTSIDE=1 ./run.sh"}, {"check": "true\nfalse"}, {"goal": "a\u202eb"}, {"requirements": ["\x1b[2J"]}])
async def test_a_draft_that_hides_something_is_refused(gate, log, bad):
    ui, out, dr = drafting(gate, log, [reply(**bad)], lines=["y"])
    await ui.command(":goal x")
    assert len(dr.asked) == 2 and "couldn't be used" in out.getvalue() and "nothing was saved" in out.getvalue()
    assert not records(log, "check_tried") and not Saved.load(gate.box.dir).check
    # One more try can repair it.
    ui, out, dr = drafting(gate, log, [reply(**bad)], [reply()], lines=["y"])
    await ui.command(":goal x")
    assert "goal reached" in out.getvalue()


@needs_bwrap
async def test_all_of_a_long_draft_is_shown(gate, log):
    many = [f"{i} " + "word " * 190 + f"end{i}" for i in range(30)]
    ui, out, _ = drafting(gate, log, [reply(requirements=many, check="false #" + "y" * 1500 + "END")], lines=["n"])
    await ui.command(":goal x")
    text = "".join(out.getvalue().split())
    assert all(f"end{i}" in text for i in range(30)) and "yEND" in text


@needs_bwrap
async def test_frozen_names_that_lead_elsewhere(gate, proj, log):
    names = ["../x", "/etc/passwd", ".", "..", ".env", ".git/config", "src/../..", "nope", "./src/"]
    ui, out, _ = drafting(gate, log, [reply(freeze=names)], lines=["y"], work=[Say("not yet")])
    ui.goal_config = GoalConfig(rounds=1)
    await ui.command(":goal x")
    assert Saved.load(gate.box.dir).freeze == ["src"] and "left out, not in the project: ../x, /etc/passwd" in out.getvalue()


@needs_bwrap
async def test_your_deny_rules_hold_for_the_check(proj, log):
    from twinloop.gate import PermissionGate
    from twinloop.rules import parse_rules

    g = PermissionGate(proj, log, approval_timeout=5, rules=parse_rules({"deny": ["Bash(make deploy*)"]}, "t"), box=True)
    try:
        ui, out, _ = drafting(g, log, [reply(check="make deploy")], lines=["y"])
        await ui.command(":goal x")
        assert "the check can't be used" in out.getvalue() and not records(log, "check_tried")
    finally:
        await g.shop.close()


@needs_bwrap
async def test_the_work_of_a_stopped_goal_stays(gate, proj, log):
    ui, out, _ = drafting(gate, log, [reply(check="echo 1 > src/a.py; false")], lines=["n"], work=[bash("echo x = 9 > src/a.py")])
    ui.goal_config = GoalConfig(rounds=1)
    await ui.command(":goal old\ncheck: false")
    await ui.command(":goal x")
    s = Saved.load(gate.box.dir)
    assert s.goal == "old" and (gate.box.tree / "src/a.py").read_text() == "x = 9\n" and (proj / "src/a.py").read_text() == "x = 1\n"


# -- when it doesn't go well


@needs_bwrap
@pytest.mark.parametrize("script", [[Fail("overloaded")], [Say("no idea")], []])
async def test_no_draft_no_goal(gate, log, script):
    ui, out, _ = drafting(gate, log, script, lines=["y"])
    await ui.command(":goal x")
    assert "no draft" in out.getvalue() and "nothing was saved" in out.getvalue() and not ui.engine.history


@needs_bwrap
async def test_a_failed_change_keeps_the_draft_before(gate, log):
    ui, out, dr = drafting(gate, log, [reply()], [Fail("overloaded")], [reply(goal="Third")], lines=["a", "shorter", "a", "again", "y"])
    await ui.command(":goal the idea")
    assert "no new draft" in out.getvalue() and ui.engine.history[0].startswith("Third")
    assert len(dr.made) == 2 and all(x in dr.made[1].history[0] for x in ("the idea", "Add double()", "again")), "a new one is told everything"


@needs_bwrap
@pytest.mark.parametrize("where", ["draft", "check"])
async def test_ctrl_c(gate, log, where):
    ui, out, dr = drafting(gate, log, [Wait(60), reply()] if where == "draft" else [reply(check="sleep 60")], lines=["y"])
    t = asyncio.create_task(ui.command(":goal x"))
    while not (dr.made and dr.made[0].history if where == "draft" else "trying the draft" in out.getvalue() and ui._kind == "busy" and ui.running):
        await asyncio.sleep(0.02)
    ui.on_sigint()
    await asyncio.wait_for(t, 15)
    assert "nothing was saved" in out.getvalue() and not ui.exit_requested and not ui.engine.history


@needs_bwrap
async def test_what_you_type_meanwhile_changes_the_draft_and_is_no_answer(gate, log):
    ui, out, dr = drafting(gate, log, [Wait(0.3), reply()], [reply(goal="Second")], lines=["n"])
    t = asyncio.create_task(ui.command(":goal x"))
    while not (dr.made and dr.made[0].history):
        await asyncio.sleep(0.02)
    ui.send_while_running("y")
    await asyncio.wait_for(t, 15)
    assert "The user answers your draft" in dr.asked[1] and "Second" in out.getvalue() and not ui.engine.history and not ui._queue


async def test_a_question_waits_while_you_type(gate, log):
    ui, _, _ = drafting(gate, log, [reply()])
    ui._typing = asyncio.ensure_future(asyncio.sleep(60))
    typing = [True]
    ui.input.composing = lambda: typing[0]
    t = asyncio.create_task(ui.when_free(asyncio.sleep(0, "done"), "ready"))
    await asyncio.sleep(0.2)
    assert not t.done() and ui.input.waiting
    typing[0] = False
    assert await asyncio.wait_for(t, 2) == "done" and not ui.input.waiting
    ui._typing.cancel()


@needs_bwrap
async def test_usage_and_no_box(gate, proj, log):
    from twinloop.gate import PermissionGate

    ui, out, dr = drafting(gate, log, [reply()])
    await ui.command(":goal draft")
    assert ":goal draft is gone" in out.getvalue() and not dr.made
    ui, out, dr = drafting(PermissionGate(proj, log), log, [reply()])
    await ui.command(":goal x")
    assert "need the box" in out.getvalue() and not dr.made


@needs_bwrap
async def test_with_real_keys_typed_text_is_no_answer(gate, log, tmp_path):
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        out = io.StringIO()
        ui = Repl(Rounds(gate, [bash("echo 1 > ok")]), log, None, out, gate=gate)
        ui.input = PromptInput(model_names=lambda: [], toolbar=lambda: "", history_file=tmp_path / "h")
        dr = Drafter(ui, [Wait(0.4), reply()])
        t = asyncio.create_task(ui.command(":goal x"))

        async def until(s):
            for _ in range(300):
                if s in out.getvalue():
                    return
                await asyncio.sleep(0.05)
            raise AssertionError(s + "\n" + out.getvalue())

        while not (dr.made and dr.made[0].history):
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.2)
        pipe.send_text("iyes")          # typing in the box when the draft arrives
        await asyncio.sleep(1.5)
        assert "draft of a goal" not in out.getvalue() and not ui.engine.history
        pipe.send_text("\t")
        await until("draft of a goal")
        await asyncio.sleep(0.6)  # keys right after typing are ignored
        pipe.send_text("y")
        await until("goal reached")
        await asyncio.wait_for(t, 20)
        assert "check: test -e ok" in out.getvalue()
        assert "yes" in ui.input._draft.text


@pytest.mark.live
async def test_live_draft(proj, log):
    """Real CLI: a usable draft and a change to it, in one conversation, and nothing is saved."""
    from twinloop.auth import preflight
    from twinloop.engines.claude_sdk import ClaudeSDKEngine
    from twinloop.gate import PermissionGate
    from twinloop.rules import parse_rules

    g = PermissionGate(proj, log, approval_timeout=5, rules=parse_rules(None, "t"), box=True)
    ui, out = make(g, log, [Say("never runs")], lines=["a", "the function must be called twice(), not double()", "n"])
    ui.draft_engine = lambda: ClaudeSDKEngine(g.for_draft(60), proj, cli_path=preflight().cli_path, max_turns=60)
    try:
        await ui.command(":goal a function double(n) in src/a.py, with a plain python3 test script (no pytest here)")
    finally:
        print(out.getvalue())
        await g.shop.close()
    text = out.getvalue()
    assert text.count("draft of a goal") == 2 and "twice" in text.rsplit("draft of a goal", 1)[1]
    assert "nothing was saved" in text and not Saved.load(g.box.dir).check and not ui.engine.history


@needs_bwrap
async def test_its_steps_and_minutes_are_settings(gate, log, proj, tmp_path, monkeypatch):
    import dataclasses

    from tests.test_subagents import started

    cfg = GoalConfig.parse({"draft_steps": 200, "draft_minutes": 45}, "t")
    assert (cfg.draft_steps, cfg.draft_minutes, GoalConfig().draft_steps, GoalConfig().draft_minutes) == (200, 45, 60, 20)
    for bad in ({"draft_steps": 4}, {"draft_minutes": 0}, {"draft_steps": True}, {"draft_minutes": 1.5}):
        with pytest.raises(ValueError, match="draft"):
            GoalConfig.parse(bad, "t")

    ui, out, dr = drafting(gate, log, [Wait(60), reply()], lines=["y"])
    ui.goal_config = dataclasses.replace(ui.goal_config, draft_minutes=0.005)
    await ui.command(":goal double things")
    assert "it took longer than" in out.getvalue() and goalqueue.load(gate.box.dir) == []

    async def go(ui, made):
        ui.draft_engine()

    code, ui, made = await started(proj, tmp_path, monkeypatch, "[goal]\ndraft_steps = 9\n", then=go)
    assert code == 0 and made[-1][1]["max_turns"] == 9 and made[-1][0].max_steps == 9
