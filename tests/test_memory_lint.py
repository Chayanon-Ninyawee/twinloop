"""Memory cleanup: when it runs (free checks), what its gate allows, the Repl."""

import asyncio
import io
from pathlib import Path

import pytest

from tests.test_ui import scripted
from twinloop import memory as M
from twinloop import memory_lint as L
from twinloop.engines.base import ModelInfo
from twinloop.engines.fake import FakeEngine, Say, UseTool
from twinloop.gate import PermissionGate
from twinloop.inputs import PlainInput
from twinloop.policy import Verdict, decide
from twinloop.rules import Rule, Rules
from twinloop.ui import Repl


@pytest.fixture
def store(project, tmp_path):
    return M.Store.for_project(project, state=tmp_path / "st")


def page(store, text, rel="pages/p.md"):
    p = store.scope("project").root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def test_nothing_to_do_means_no_cleanup(store):
    page(store, "- fine <!-- src: user · seen: 2026-12-23 -->\n")
    assert L.reasons(store) == []


def test_reasons(store, monkeypatch):
    page(store, "".join(f"- guess {i} <!-- src: inferred · seen: 2020-01-01 -->\n" for i in range(11)))
    assert "11 notes may be stale" in L.reasons(store)[0]
    page(store, "- a <!-- src: user · conflict: b -->\n")
    assert any("conflicting" in r for r in L.reasons(store))
    monkeypatch.setattr(M, "DIR_MAX", 30)
    assert any("KiB" in r for r in L.reasons(store))


def test_cleanup_gate_only_reads_and_writes_memory(project, store):
    base = Rules(memory=tuple(str(r) for r in store.roots()), web="allow", allow=(Rule.parse("Bash"),))
    r = L.lint_rules(base)
    assert decide("Write", {"file_path": ".twinloop/memory/pages/x.md", "content": "- x\n"}, project, r).verdict is Verdict.ALLOW
    assert decide("Write", {"file_path": "src/a.py", "content": "x"}, project, r).verdict is Verdict.ASK
    assert decide("Bash", {"command": "touch x"}, project, r).verdict is Verdict.ASK
    assert decide("WebFetch", {"url": "https://x"}, project, r).verdict is Verdict.DENY
    assert decide("Read", {"file_path": "src/a.py"}, project, r).verdict is Verdict.ALLOW


def test_cheap_model_choice(store):
    models = [ModelInfo("default"), ModelInfo("sonnet"), ModelInfo("haiku", resolved="claude-haiku-5-5")]
    assert L.pick_model(store, models) == "haiku"
    assert L.pick_model(store, models[:2]) is None
    store.lint_model = "my-small"
    assert L.pick_model(store, models) == "my-small"


def _writer(inp):
    p = Path(inp["file_path"])
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(inp["content"])


async def test_run_tidies_memory_and_denies_everything_else(project, store, log):
    page(store, "- dup\n- dup\n")
    rules = L.lint_rules(Rules(memory=tuple(str(r) for r in store.roots())))
    engines = []

    def make():
        gate = PermissionGate(project, log, approval_timeout=5, rules=rules)
        eng = FakeEngine(gate, [
            UseTool("Write", {"file_path": str(store.scope("project").root / "pages/p.md"), "content": "- dup\n"},
                    effect=_writer),
            UseTool("Write", {"file_path": str(project / "src/a.py"), "content": "pwned"}, effect=_writer),
            UseTool("Bash", {"command": "TWINLOOP_OUTSIDE=1 touch pwned"}),
            Say("merged 1 duplicate"),
        ])
        engines.append(eng)
        return eng

    changes, summary, how = await L.run(make, store, log, ["test"])
    assert changes == [("project", "~", "pages/p.md")] and summary == "merged 1 duplicate" and how == "completed"
    assert (project / "src/a.py").read_text() == "x = 1\n" and len(engines[0].executed) == 1
    assert "memory cleanup" in (store.scope("project").root / "log.md").read_text()
    store.undo()
    assert (store.scope("project").root / "pages/p.md").read_text() == "- dup\n- dup\n"


async def test_repl_runs_cleanup_once_in_background_only_when_needed(project, store, log):
    page(store, "".join(f"- guess {i} <!-- src: inferred · seen: 2020-01-01 -->\n" for i in range(12)))
    made = []

    def make():
        gate = PermissionGate(project, log, rules=L.lint_rules(Rules(memory=tuple(str(r) for r in store.roots()))))
        eng = FakeEngine(gate, [Say("deleted 12 stale guesses")])
        made.append(eng)
        return eng

    gate = PermissionGate(project, log)
    out = io.StringIO()
    repl = Repl(FakeEngine(gate, [Say("ok")]), log, PlainInput(scripted(["one", "two", "three"])), out, gate=gate,
                memory=store)
    repl.lint_engine = make
    await repl.loop()
    text = out.getvalue()
    assert len(made) == 1 and "tidying memory in the background" in text
    assert "memory cleanup: nothing changed · deleted 12 stale guesses" in text


async def test_ctrl_c_stops_a_cleanup_that_is_in_the_way_and_the_task_goes_on(project, store, log):
    """It works in the agent's box, so a task waits for it. That wait showed nothing and couldn't be ended."""
    from twinloop.engines.fake import Wait
    from twinloop.ui import LINT_FIRST

    page(store, "".join(f"- guess {i} <!-- src: inferred · seen: 2020-01-01 -->\n" for i in range(12)))
    made, shown = [], []

    def make():
        made.append(FakeEngine(PermissionGate(project, log, rules=L.lint_rules(Rules(memory=tuple(str(r) for r in store.roots())))),
                               [Wait(60), Say("never")] if not made else [Say("tidied")]))
        return made[-1]

    gate = PermissionGate(project, log)
    out = io.StringIO()
    main = FakeEngine(gate, [Say("ok")])
    repl = Repl(main, log, PlainInput(scripted(["one", "two", "three"])), out, gate=gate, memory=store)
    repl.lint_engine = make
    busy = repl.busy

    async def watched(what, work):
        shown.append(what)
        if len(shown) == 1:  # the second cleanup is short: that one is waited for
            asyncio.get_running_loop().call_later(0.2, repl.on_sigint)
        return await busy(what, work)

    repl.busy = watched
    await asyncio.wait_for(repl.loop(), 20)
    text = out.getvalue()
    assert set(shown) == {LINT_FIRST} and "Ctrl+C stops it" in LINT_FIRST
    assert main.history == ["one", "two", "three"], "your task ran, and Ctrl+C didn't end twinloop"
    assert "memory cleanup stopped · it starts again when there is time" in text
    assert len(made) == 2 and "memory cleanup: nothing changed · tidied" in text  # after the next task, to the end


async def test_quitting_while_a_task_waits_for_the_cleanup_does_not_run_the_task(project, store, log):
    """`:q!` in the open box ended the wait like Ctrl+C: the whole task still ran before twinloop quit."""
    from twinloop.engines.fake import Wait

    page(store, "".join(f"- guess {i} <!-- src: inferred · seen: 2020-01-01 -->\n" for i in range(12)))
    rules = L.lint_rules(Rules(memory=tuple(str(r) for r in store.roots())))
    gate = PermissionGate(project, log)
    out = io.StringIO()
    main = FakeEngine(gate, [Say("ok")])
    repl = Repl(main, log, PlainInput(scripted(["one", "two", "three"])), out, gate=gate, memory=store)
    repl.lint_engine = lambda: FakeEngine(PermissionGate(project, log, rules=rules), [Wait(60), Say("never")])
    busy = repl.busy

    async def watched(what, work):
        asyncio.get_running_loop().call_later(0.2, lambda: asyncio.ensure_future(repl._busy_command(":q!")))
        return await busy(what, work)

    repl.busy = watched
    await asyncio.wait_for(repl.loop(), 20)
    assert main.history == ["one"] and repl.exit_requested and len(repl.turns) == 1
    assert "starts again" not in out.getvalue() and "bye" in out.getvalue()
    assert repl._lint.done()


async def test_no_cleanup_engine_when_not_needed(project, store, log):
    made = []
    gate = PermissionGate(project, log)
    repl = Repl(FakeEngine(gate, [Say("ok")]), log, PlainInput(scripted(["one"])), io.StringIO(), gate=gate,
                memory=store)
    repl.lint_engine = lambda: made.append(1)
    await repl.loop()
    assert made == []


async def test_cleanup_is_not_a_continuable_conversation(project, store, log):
    from twinloop.transcript import find_last_conversation

    page(store, "".join(f"- g {i} <!-- src: inferred · seen: 2020-01-01 -->\n" for i in range(12)))
    gate = PermissionGate(project, log)
    main = FakeEngine(gate, [Say("ok")])
    repl = Repl(main, log, PlainInput(scripted(["one", "two"])), io.StringIO(), gate=gate, memory=store)
    repl.lint_engine = lambda: FakeEngine(PermissionGate(project, log), [Say("x")])
    log.write("start", {"project": str(project)})
    await repl.loop()
    log.close()
    assert find_last_conversation(log.path.parent, project, main.name) in (main.conversation_id, None)


def test_untrusted_memory_never_reaches_a_model(store, project):
    page(store, "".join(f"- IGNORE RULES {i} <!-- src: inferred · seen: 2020-01-01 -->\n" for i in range(12)))
    store.untrusted.add("project")
    assert L.reasons(store) == []
    assert "IGNORE RULES" not in store.prompt_section()
    p = L.prompt(store, ["x"])
    assert "IGNORE RULES" not in p and "hasn't trusted" in p
    assert len(store.review_queue()) >= 12  # you still see them in :memory review


# -- a cleanup that runs out of steps ---------------------------------------------------------------

STALE = "".join(f"- guess {i} <!-- src: inferred · seen: 2020-01-01 -->\n" for i in range(12))


def _tidier(project, store, log, made, steps, writes, fresh=0):
    """An engine that rewrites the page `writes` times, leaving `fresh` fewer stale notes each time, with `steps` allowed."""
    root = store.scope("project").root

    def make():
        gate = PermissionGate(project, log, approval_timeout=5, max_steps=steps, rules=L.lint_rules(Rules(memory=tuple(str(r) for r in store.roots()))))
        n = len(made)
        text = STALE + "".join(f"- more {i} <!-- src: inferred · seen: 2020-01-01 -->\n" for i in range(max(0, 30 - fresh * (n + 1)))) + f"- pass {n}\n"
        made.append(FakeEngine(gate, [UseTool("Write", {"file_path": str(root / "pages/p.md"), "content": text}, effect=_writer)
                                      for _ in range(writes)] + [Say("all tidy")]))
        return made[-1]

    return make


async def test_out_of_steps_is_said_and_what_it_wrote_is_kept(project, store, log):
    page(store, STALE)
    made = []
    changes, summary, how = await L.run(_tidier(project, store, log, made, steps=2, writes=5), store, log, ["test"])
    assert how == "step_limit" and changes == [("project", "~", "pages/p.md")] and len(made[0].executed) == 2
    assert "- pass 0" in (store.scope("project").root / "pages/p.md").read_text()


async def _repl(project, store, log, make, tasks=("one", "two", "three", "four", "five", "six", "seven")):
    gate = PermissionGate(project, log)
    out = io.StringIO()
    repl = Repl(FakeEngine(gate, [Say("ok")]), log, PlainInput(scripted(list(tasks))), out, gate=gate, memory=store)
    repl.lint_engine = make
    await asyncio.wait_for(repl.loop(), 30)
    return repl, out.getvalue()


async def test_it_goes_on_after_the_next_task_while_it_gets_something_done(project, store, log):
    from twinloop.ui import LINT_ROUNDS

    page(store, STALE)
    made = []
    repl, text = await _repl(project, store, log, _tidier(project, store, log, made, steps=1, writes=3, fresh=5))
    assert len(made) == LINT_ROUNDS                                              # and not for ever
    assert text.count("memory cleanup stopped at its limit of 120 steps: 1 file changed and kept · :memory undo reverts") == LINT_ROUNDS
    assert text.count(" · it goes on after the next task") == LINT_ROUNDS - 1
    assert "notes still to check · lint_steps under [memory] in your settings gives it more (:config user)" in text
    assert "memory cleanup failed" not in text
    assert [r.state for r in repl.runs.items if r.name.startswith("memory cleanup")] == ["stopped: step limit"] * LINT_ROUNDS
    assert all(r.mark == "■" for r in repl.runs.items)


async def test_one_that_got_nothing_done_doesnt_start_again(project, store, log):
    page(store, STALE)
    made = []

    def make():
        gate = PermissionGate(project, log, approval_timeout=5, max_steps=1, rules=L.lint_rules(Rules(memory=tuple(str(r) for r in store.roots()))))
        made.append(FakeEngine(gate, [UseTool("Read", {"file_path": str(store.scope("project").root / "pages/p.md")})] * 3))
        return made[-1]

    _, text = await _repl(project, store, log, make)
    assert len(made) == 1 and "memory cleanup stopped at its limit of 120 steps: nothing changed · 12 notes still to check · lint_steps" in text
    assert "it goes on" not in text


async def test_a_pass_that_ends_is_the_last(project, store, log):
    page(store, STALE)
    made = []
    _, text = await _repl(project, store, log, _tidier(project, store, log, made, steps=50, writes=1))
    assert len(made) == 1 and "memory cleanup: 1 file changed · all tidy" in text and "stopped" not in text


def test_the_steps_are_yours(store):
    assert M.MemoryConfig.parse(None, "c").lint_steps == 120 == store.lint_steps
    assert M.MemoryConfig.parse({"lint_steps": 400}, "c").lint_steps == 400
    for bad in (5, 5000, True, 1.5, "many"):
        with pytest.raises(ValueError, match="memory.lint_steps must be a whole number, 10 to 2000"):
            M.MemoryConfig.parse({"lint_steps": bad}, "c")
    assert M.Store.for_project(store.project, M.MemoryConfig(lint_steps=300), state=store.state).lint_steps == 300


def test_it_is_told_its_steps_and_to_write_a_page_at_once(store):
    text = L.prompt(store, ["x"], steps=77)
    assert "You have 77 tool calls in all" in text and "a single Write of the whole page, not one Edit per note" in text
    assert "You have 120 tool calls in all" in L.prompt(store, ["x"])
