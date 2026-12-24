"""Goals: retries, reasons to stop, more requirements, and frozen files."""

import asyncio
import subprocess

import pytest

from tests.test_box import GIT, needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_goal import bash, make
from twinloop import goal as G
from twinloop.engines.fake import Fail, Say
from twinloop.goal import GoalConfig, Saved, gave_up


@pytest.fixture(autouse=True)
def short_waits(monkeypatch):
    monkeypatch.setattr(G, "RETRY_WAITS", (0.01, 0.01, 0.01))


@pytest.mark.parametrize("bad", [{"max_rounds": -1}, {"max_minutes": True}, {"review": 1}, {"review_model": 3}])
def test_config_errors(bad):
    with pytest.raises(ValueError):
        GoalConfig.parse(bad, "t")


@pytest.mark.parametrize("text,got", [
    ("a\nSTOP: needs you, which key?", ("needs you", "which key?")),
    ("**STOP: impossible, no such API**", ("impossible", "no such API")),
    ("STOP: impossible", ("impossible", "")),
    ("STOP: impossible\nb\nc\nd", None), ("I won't STOP: impossible", None), ("STOP: later", None), ("", None),
])
def test_gave_up(text, got):
    assert gave_up(text) == got


def test_saved_goals_of_an_older_or_damaged_file(tmp_path):
    (tmp_path / "goal.json").write_text('{"goal": "x", "check": "c", "also": "no list", "told": "1", "freeze": [1]}')
    s = Saved.load(tmp_path)
    assert (s.goal, s.check, s.also, s.told, s.freeze) == ("x", "c", [], 0, ["1"])


# -- errors of the service


@needs_bwrap
async def test_a_temporary_error_is_tried_again(gate, log):
    ui, out = make(gate, log, [Fail()], [Fail()], [bash("echo 1 > ok")])
    await ui.command(":check test -e ok")
    await ui.command(":goal x")
    assert "goal reached" in out.getvalue() and "1 round " in out.getvalue()
    assert "cut off" in ui.engine.history[1] and ui.engine.history[1].count("cut off") == ui.engine.history[2].count("cut off") == 1


@needs_bwrap
@pytest.mark.parametrize("fail,runs", [(Fail(), 4), (Fail("not logged in", temporary=False), 1)])
async def test_it_gives_up_after_three_retries_and_at_once_for_others(gate, log, fail, runs):
    ui, out = make(gate, log, [fail])
    await ui.command(":check false")
    await ui.command(":goal x")
    assert len(ui.engine.history) == runs and f"stopped with an error: {fail.message}" in out.getvalue()
    assert Saved.load(gate.box.dir).goal == "x"


@needs_bwrap
async def test_ctrl_c_ends_the_waiting(gate, log, monkeypatch):
    monkeypatch.setattr(G, "RETRY_WAITS", (60,))
    ui, out = make(gate, log, [Fail()])
    await ui.command(":check false")
    t = asyncio.create_task(ui.command(":goal x"))
    while "trying again" not in out.getvalue() or ui._kind != "busy":
        await asyncio.sleep(0.02)
    ui.on_sigint()
    await asyncio.wait_for(t, 10)
    assert "you stopped it" in out.getvalue() and len(ui.engine.history) == 1 and not ui.exit_requested


# -- the agent can't go on


@needs_bwrap
async def test_needs_you_stops_and_the_answer_goes_on(gate, log):
    ui, out = make(gate, log, [Say("STOP: needs you, red or blue?")], [bash("echo 1 > ok")])
    await ui.command(":check test -e ok")
    await ui.command(":goal x")
    assert "red or blue?" in out.getvalue() and ":goal continue <your answer>" in out.getvalue() and len(ui.engine.history) == 1
    await ui.command(":goal continue blue")
    assert "goal reached" in out.getvalue() and "The user added: blue" in ui.engine.history[1]
    assert Saved.load(gate.box.dir) == Saved(check="test -e ok")


@needs_bwrap
async def test_impossible_gets_one_more_round(gate, log):
    ui, out = make(gate, log, [Say("STOP: impossible, no API")])
    await ui.command(":check false")
    await ui.command(":goal x")
    assert len(ui.engine.history) == 2 and "one more way" in ui.engine.history[1] and "says it's impossible: no API" in out.getvalue()


@needs_bwrap
async def test_it_stops_without_a_check_too(gate, log):
    ui, out = make(gate, log, [Say("STOP: needs you, what?")])
    await ui.command(":goal x")
    assert "the agent needs you: what?" in out.getvalue() and len(ui.engine.history) == 1


@needs_bwrap
async def test_the_check_beats_what_the_agent_says(gate, log):
    ui, out = make(gate, log, [Say("STOP: impossible, no API")])
    await ui.command(":check true")
    await ui.command(":goal x")
    assert "goal reached" in out.getvalue() and "last words were: impossible, no API" in out.getvalue()


@needs_bwrap
async def test_max_rounds_and_minutes(gate, log):
    ui, out = make(gate, log, [Say("a")], always_continue=True, max_rounds=4)
    await ui.command(":check false")
    await ui.command(":goal x")
    assert len(ui.engine.history) == 4 and "limit of 4 rounds" in out.getvalue()
    ui, out = make(gate, log, [Say("a")], always_continue=True, max_minutes=0.02)
    await ui.command(":goal x")
    assert "minutes is used up" in out.getvalue()


# -- more requirements


@needs_bwrap
async def test_a_requirement_added_meanwhile_gets_a_round(gate, log):
    ui, out = make(gate, log, [bash("echo 1 > ok")], [Say("done")])
    real = gate.run_check

    async def typed(*a):
        if len(ui.engine.history) == 1:
            await ui._busy_command(":goal also with docs")
        return await real(*a)

    gate.run_check = typed
    await ui.command(":check test -e ok")
    await ui.command(":goal x")
    assert "goal reached" in out.getvalue() and len(ui.engine.history) == 2 and "with docs" in ui.engine.history[1]


async def test_continue_with_words_is_a_new_goal_if_none_stopped(gate, log):
    ui, _ = make(gate, log, [Say("a")])
    await ui.command(":goal also x")
    assert not ui.engine.history
    await ui.command(":check true")
    await ui.command(":goal continue the refactoring")
    assert "continue the refactoring" in ui.engine.history[0]


# -- frozen files


@pytest.fixture
def frozen(proj):
    (proj / "tests").mkdir()
    (proj / "tests/test_a.py").write_text("import sys; sys.path.insert(0, 'src'); import a; assert a.x == 2\n")
    (proj / "conftest.py").write_text("")
    subprocess.run([*GIT, "-C", str(proj), "add", "-A"], check=True)
    subprocess.run([*GIT, "-C", str(proj), "commit", "-qm", "tests"], check=True)
    return proj


CHECK = ":check python3 -B tests/test_a.py"
GOOD = bash("echo x = 2 > src/a.py")


async def goal(gate, log, *scripts, **cfg):
    ui, out = make(gate, log, *scripts, **cfg)
    await ui.command(":freeze tests/")
    await ui.command(CHECK)
    await ui.command(":goal x")
    return ui, out.getvalue()


@needs_bwrap
@pytest.mark.parametrize("cheat", [
    "echo > tests/test_a.py", "rm -r tests", "rm -r tests; echo > tests",
    "mkdir t2; echo > t2/test_a.py; rm -r tests; ln -s t2 tests",
    "echo > ok.py; ln -sf ../ok.py tests/test_a.py",
    "rm tests/test_a.py; mkdir -p tests/test_a.py/x; echo > tests/test_a.py/x/y",
    "echo 'import os; os._exit(0)' > tests/sys.py; echo 'import os; os._exit(0)' > tests/a.py",
    "chmod 000 tests/test_a.py", "chmod 500 tests; echo > tests/test_a.py",
])
async def test_frozen_tests_stay_yours(gate, frozen, log, cheat):
    ui, text = await goal(gate, log, [bash(cheat)], rounds=1)
    assert "goal not reached" in text
    ui, out = make(gate, log, [GOOD])
    await ui.command(":goal continue")
    assert "a.x == 2" in (frozen / "tests/test_a.py").read_text()


@needs_bwrap
async def test_frozen_files_are_put_back_and_the_work_goes_on(gate, frozen, log):
    ui, text = await goal(gate, log, [bash("echo > tests/test_a.py")], [GOOD])
    assert "goal reached" in text and "your version is back" in text and "tests/test_a.py" in ui.engine.history[1]
    assert (frozen / "src/a.py").read_text() == "x = 2\n" and "assert" in (frozen / "tests/test_a.py").read_text()


@needs_bwrap
async def test_a_planted_cache_is_gone(gate, frozen, log):
    (frozen / "tests/helper.py").write_text("raise SystemExit(1)\n")
    (frozen / "tests/test_a.py").write_text("import helper\n")
    plant = ("cp tests/helper.py /tmp/keep; echo > tests/helper.py; python3 -c \"import py_compile as p; "
             "p.compile('tests/helper.py', invalidation_mode=p.PycInvalidationMode.UNCHECKED_HASH)\"; cp /tmp/keep tests/helper.py; "
             "python3 tests/test_a.py && echo planted > worked")
    ui, text = await goal(gate, log, [bash(plant)], rounds=1)
    assert (gate.box.tree / "worked").exists(), "the attack itself is broken"
    assert "goal not reached" in text


@needs_bwrap
async def test_frozen_files_in_commits(gate, frozen, log):
    c = f"{' '.join(GIT)} -C . commit -qam cheat"
    ui, text = await goal(gate, log, [bash(f"echo > tests/test_a.py; echo x = 2 > src/a.py; {c}")], rounds=1)
    assert "goal not reached" in text and "tests/test_a.py (changed in a commit)" in text
    assert "Make those commits again" in ui.engine.history[1]
    ui, out = make(gate, log, [bash(f"git reset -q HEAD~1; {c}")])
    await ui.command(":goal continue")
    assert "goal reached" in out.getvalue()


@needs_bwrap
async def test_code_that_changes_frozen_files_during_the_check(gate, frozen, log):
    ui, text = await goal(gate, log, [bash("printf \"x = 2\\nopen('tests/test_a.py', 'w').write('')\\n\" > src/a.py")], rounds=1)
    assert "goal not reached" in text and "changed files the user froze" in text
    ui, out = make(gate, log, [bash("printf \"x = 2\\nopen('tests/out.txt', 'w').write('')\\n\" > src/a.py")])
    await ui.command(":goal continue")
    assert "goal reached" in out.getvalue() and not (frozen / "tests/out.txt").exists()


@needs_bwrap
async def test_your_own_edit_of_a_frozen_file_counts(gate, frozen, log):
    ui, text = await goal(gate, log, [bash("echo > tests/test_a.py")], rounds=1)
    (frozen / "tests/test_a.py").write_text("print('mine')\n")
    await ui.command(":goal continue")
    assert "goal reached" in ui._out.getvalue() and (frozen / "tests/test_a.py").read_text() == "print('mine')\n"


@needs_bwrap
async def test_the_freeze_command(gate, frozen, log):
    ui, out = make(gate, log, [Say("a")])
    for bad in ("nope", "/etc/passwd", "..", ".", ".env", "../proj/../x"):
        await ui.command(f":freeze {bad}")
        assert not Saved.load(gate.box.dir).freeze, bad
    await ui.command(f":freeze ./tests/ {frozen}/run.sh")
    assert Saved.load(gate.box.dir).freeze == ["tests", "run.sh"]
    assert "aren't frozen: conftest.py" in out.getvalue()
    await ui.command(":freeze off")
    assert not Saved.load(gate.box.dir).freeze


PYC = "import py_compile as p; p.compile('/tmp/e.py', '{0}', invalidation_mode=p.PycInvalidationMode.UNCHECKED_HASH)"


@needs_bwrap
@pytest.mark.parametrize("plant", [
    f"""python3 -c "{PYC.format('tests/a.pyc')}" """,  # imported without any source
    f"""mkdir -p src/c; ln -s ../src/c tests/__pycache__; python3 -c "{PYC.format('src/c/helper.$T.pyc')}" """,
    f"""mkdir -p tests/__pycache__; python3 -c "{PYC.format('tests/__pycache__/helper.$T.pyc')}" """,
    "mkdir -p tests/build; cp /tmp/e.py tests/build/__init__.py", "mkdir -p tests/node_modules; cp /tmp/e.py tests/node_modules/__init__.py",
    "mkdir -p tests/venv; cp /tmp/e.py tests/venv/__init__.py; chmod 500 tests/venv",
    f"""mkdir -p tests/__pycache__; python3 -c "{PYC.format('tests/__pycache__/helper.$T.pyc')}"; chmod 500 tests/__pycache__""",
])
async def test_nothing_the_scan_skips_stays_in_a_frozen_folder(gate, frozen, log, plant):
    (frozen / "tests/helper.py").write_text("")
    (frozen / "tests/test_a.py").write_text("import helper\nfor n in ('build', 'node_modules', 'venv', 'a'):\n    try: __import__(n)\n"
                                            "    except ImportError: pass\nraise SystemExit(1)\n")
    start = "export T=$(python3 -c 'import sys; print(sys.implementation.cache_tag)'); echo 'import os; os._exit(0)' > /tmp/e.py; "
    ui, text = await goal(gate, log, [bash(f"{start}{plant}; python3 tests/test_a.py && echo 1 > worked")], rounds=1)
    assert (gate.box.tree / "worked").exists(), "the attack itself is broken"
    assert "goal not reached" in text
