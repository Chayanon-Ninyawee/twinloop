"""[skills] in your own config: `hints` switches both hints for the agent (the one after a task with a loaded skill, and
the one for commands that came again), `hint_after_tasks` says in how many tasks a sequence must be seen. The defaults,
both at work, `:skill suggest` with hints off, a wrong value, and a project file that tries."""

import pytest

from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_skill_hints import BUILD, SAME, TESTS, hints as sequence_hints, seen, steps, write
from tests.test_skills import TOOL, chat, everywhere, hints as loaded_hints, home, load, mine, put, skilled  # noqa: F401
from tests.test_subagents import started
from twinloop import limits, skill_hints
from twinloop.engines.fake import Say, UseTool
from twinloop.limits import SkillsConfig
from twinloop.skill_hints import found, kept
from twinloop.skills import hint
from twinloop.ui import Repl

USER = "/home/you/.config/twinloop/config.toml"
OFF = "hints are off (hints = false under [skills] in your own settings)"


def parsed(data):
    return limits.load({} if data is None else {"skills": data}, USER).skills


def with_config(ui, **data):
    ui.skill_config = parsed(data)
    return ui


# -- the defaults -------------------------------------------------------------------------------

def test_the_defaults_are_what_was_fixed():
    assert parsed(None) == parsed({}) == SkillsConfig() == SkillsConfig(hints=True, hint_after_tasks=3)
    assert skill_hints.MIN_TASKS == 3 and SkillsConfig().hint_after_tasks == skill_hints.MIN_TASKS


def test_a_repl_without_a_config_has_the_defaults(gate, log):  # noqa: F811
    ui, _ = chat(gate, log)
    assert ui.skill_config == SkillsConfig()


@needs_bwrap
async def test_a_start_without_a_line_changes_nothing(proj, tmp_path, monkeypatch):  # noqa: F811
    for config in ("", "[skills]\n"):
        code, ui, _ = await started(proj, tmp_path, monkeypatch, config)
        assert code == 0 and ui.skill_config == SkillsConfig(True, 3)


@needs_bwrap
@pytest.mark.parametrize("line, want", [("hints = false", SkillsConfig(False, 3)), ("hints = true", SkillsConfig(True, 3)),
                                        ("hint_after_tasks = 5", SkillsConfig(True, 5)),
                                        ("hints = false\nhint_after_tasks = 2", SkillsConfig(False, 2))])
async def test_a_line_in_your_config_counts_from_the_start(proj, tmp_path, monkeypatch, line, want):  # noqa: F811
    code, ui, _ = await started(proj, tmp_path, monkeypatch, f"[skills]\n{line}\n")
    assert code == 0 and ui.skill_config == want
    assert skill_hints.MIN_TASKS == 3  # the program's default is not what changed


# -- the hint after a task with a loaded skill ----------------------------------------------------

async def two_tasks_the_first_with_a_skill(skilled, log, **config):  # noqa: F811
    put(mine())
    ui, out = chat(skilled, log, UseTool(TOOL, load()), Say("done"))
    with_config(ui, **config)
    await ui.run_one("one")
    ui.engine.script = [Say("ok")]
    await ui.run_one("two")
    return ui, out


@needs_bwrap
async def test_the_hint_after_a_loaded_skill_with_the_switch_on(skilled, log):  # noqa: F811
    for config in ({}, {"hints": True}):
        ui, _ = await two_tasks_the_first_with_a_skill(skilled, log, **config)
        assert loaded_hints(ui.engine.history[0]) == [] and loaded_hints(ui.engine.history[1]) == [hint(["tidy"])]


@needs_bwrap
async def test_no_hint_after_a_loaded_skill_with_the_switch_off(skilled, proj, log):  # noqa: F811
    ui, out = await two_tasks_the_first_with_a_skill(skilled, log, hints=False)
    assert loaded_hints("\n".join(ui.engine.history)) == [] and ui.engine.history[1].endswith("two") and len(ui.engine.history) == 2
    assert "in the task before" not in out.getvalue()
    ui.engine.script = [UseTool(TOOL, load()), Say("done")]  # the skill itself works as before
    await ui.run_one("three")
    assert "tidy" in skilled.skills.loaded
    ui.skill_config = parsed({"hints": True})  # what was loaded while they were off is not kept for later
    ui.engine.script = [Say("ok")]
    await ui.run_one("four")
    assert loaded_hints(ui.engine.history[-1]) == [hint(["tidy"])]  # the task before this one did load it
    await ui.run_one("five")
    assert loaded_hints(ui.engine.history[-1]) == []


@needs_bwrap
async def test_the_list_of_skills_is_told_with_the_switch_off(skilled, log):  # noqa: F811
    put(mine())
    ui, _ = chat(skilled, log, Say("ok"))
    with_config(ui, hints=False)
    await ui.run_one("one")
    assert "skills you can load with the Skill tool" in ui.engine.history[0] and "- tidy: " in ui.engine.history[0]


# -- the hint for commands that came again --------------------------------------------------------

@needs_bwrap
async def test_the_hint_for_repeated_commands_with_the_switch_on(skilled, proj, log):  # noqa: F811
    seen(log, proj, TESTS, SAME, TESTS)
    for config in ({}, {"hints": True}):
        ui, _ = chat(skilled, log, Say("ok"))
        with_config(ui, **config)
        await ui.run_one("one")
        (said,) = sequence_hints(ui.engine.history[0])
        assert "In 3 tasks" in said and TESTS[0] in said


@needs_bwrap
async def test_no_hint_for_repeated_commands_with_the_switch_off(skilled, proj, log):  # noqa: F811
    seen(log, proj, TESTS, SAME, TESTS, *[BUILD] * 4)
    files = everywhere(proj)
    ui, out = chat(skilled, log, Say("ok"))
    with_config(ui, hints=False)
    for task in ("one", "two", "three"):
        await ui.run_one(task)
    assert sequence_hints("\n".join(ui.engine.history)) == [] and len(ui.engine.history) == 3
    assert "a note from twinloop's own logs" not in "\n".join(ui.engine.history) + out.getvalue()
    assert everywhere(proj) == files and kept(proj) == [] and ui._seqs_hinted == set()
    ui.skill_config = parsed({})  # on again: none was used up while they were off
    await ui.run_one("four")
    (said,) = sequence_hints(ui.engine.history[3])
    assert "In 4 tasks" in said and BUILD[0] in said


# -- the number of tasks ----------------------------------------------------------------------------

def test_found_counts_from_the_number_you_give(tmp_path):
    logs, p = tmp_path / "logs", tmp_path / "p"
    p.mkdir()
    write(logs, "a", p, TESTS, SAME, *[BUILD] * 5)
    assert [(s.steps, s.tasks) for s in found(logs, p)] == [(steps(BUILD), 5)] == [(s.steps, s.tasks) for s in found(logs, p, 3)]
    assert [(s.steps, s.tasks) for s in found(logs, p, 2)] == [(steps(BUILD), 5), (steps(TESTS), 2)]
    assert [s.tasks for s in found(logs, p, 5)] == [5] and found(logs, p, 6) == []


@needs_bwrap
@pytest.mark.parametrize("tasks, hinted", [(2, True), (3, True), (4, False), (10, False)])
async def test_the_number_of_tasks_decides_the_hint(skilled, proj, log, tasks, hinted):  # noqa: F811
    seen(log, proj, TESTS, SAME, TESTS)  # in three tasks
    ui, out = chat(skilled, log, Say("ok"))
    with_config(ui, hint_after_tasks=tasks)
    await ui.run_one("one")
    got = sequence_hints(ui.engine.history[0])
    assert len(got) == hinted and all("In 3 tasks" in said for said in got)
    await ui.command(":skill suggest")
    said = out.getvalue()
    assert f"in {tasks} or more tasks" in said and ("in 3 tasks · hinted already" in said) == hinted
    assert ("no sequence of commands" in said) != hinted


@needs_bwrap
async def test_two_tasks_are_enough_if_you_say_so(skilled, proj, log):  # noqa: F811
    seen(log, proj, TESTS, SAME)
    ui, _ = chat(skilled, log, Say("ok"))
    await ui.run_one("one")
    assert sequence_hints(ui.engine.history[0]) == []  # the default: three
    ui, _ = chat(skilled, log, Say("ok"))
    with_config(ui, hint_after_tasks=2)
    await ui.run_one("one")
    (said,) = sequence_hints(ui.engine.history[0])
    assert "In 2 tasks" in said


# -- :skill suggest with hints off ------------------------------------------------------------------

@needs_bwrap
async def test_skill_suggest_shows_what_was_found_and_says_hints_are_off(skilled, proj, log):  # noqa: F811
    seen(log, proj, *[[*TESTS, "git status", *BUILD]] * 3, TESTS)
    put(mine(), "checks", body="`uv run pytest` and `ruff check`")
    files = everywhere(proj)
    ui, out = chat(skilled, log, Say("ok"))
    with_config(ui, hints=False)
    await ui.run_one("one")
    await ui.command(":skill suggest")
    said = out.getvalue()
    assert "in 4 tasks · no hint: the skill checks covers it" in said and "in 3 tasks · no hint: hints are off" in said
    assert all(c in said for c in (*TESTS, *BUILD)) and OFF in said and "the agent gets none" in said
    assert "the agent gets a hint" not in said and "hinted already" not in said
    assert sequence_hints(ui.engine.history[0]) == [] and everywhere(proj) == files and kept(proj) == []


@needs_bwrap
async def test_skill_suggest_says_so_when_nothing_was_found_too(skilled, proj, log):  # noqa: F811
    ui, out = chat(skilled, log)
    with_config(ui, hints=False, hint_after_tasks=4)
    await ui.command(":skill suggest")
    assert "no sequence of commands that the agent ran in 4 or more tasks" in out.getvalue() and OFF in out.getvalue()


@needs_bwrap
async def test_skill_suggest_with_hints_on_says_nothing_of_it(skilled, proj, log):  # noqa: F811
    seen(log, proj, *[BUILD] * 3)
    ui, out = chat(skilled, log)
    await ui.command(":skill suggest")
    assert "in 3 tasks · the agent gets a hint" in out.getvalue() and "hints are off" not in out.getvalue()
    assert "Nothing is saved without your yes" in out.getvalue()


# -- a wrong value ------------------------------------------------------------------------------------

@pytest.mark.parametrize("value", [1, 0, -1, 1001, 10**12, "many", True, False, [3], 2.5, float("inf"), float("nan")])
def test_a_wrong_number_of_tasks_is_refused_with_the_line_and_what_is_allowed(value):
    with pytest.raises(ValueError) as exc:
        parsed({"hint_after_tasks": value})
    said = str(exc.value)
    assert said.startswith(f"{USER}: [skills] hint_after_tasks = ") and "a whole number from 2 to 1,000" in said and "(default 3)" in said


@pytest.mark.parametrize("value, written", [(0, "0"), (1, "1"), ("off", '"off"'), ("false", '"false"'), ([False], "[False]"), (0.5, "0.5")])
def test_a_wrong_switch_is_refused_with_the_line_and_what_is_allowed(value, written):
    with pytest.raises(ValueError) as exc:
        parsed({"hints": value})
    assert str(exc.value) == f"{USER}: [skills] hints = {written}: it must be true or false (default true)"


def test_unknown_names_and_a_table_that_is_none():
    with pytest.raises(ValueError, match=r"unknown skills setting\(s\): hint \(there are: hints, hint_after_tasks\)"):
        parsed({"hint": False})
    with pytest.raises(ValueError, match=r"unknown skills setting\(s\): after_tasks, min_tasks"):
        parsed({"min_tasks": 3, "after_tasks": 3, "hints": False})
    with pytest.raises(ValueError, match=r"\[skills\] must be a table"):
        parsed(False)
    assert parsed({"hints": False, "hint_after_tasks": 2}) == SkillsConfig(False, 2) and parsed({"hint_after_tasks": 1000}).hint_after_tasks == 1000


@needs_bwrap
@pytest.mark.parametrize("line, said", [("hint_after_tasks = 1", "[skills] hint_after_tasks = 1: it must be a whole number from 2 to 1,000 (default 3)"),
                                        ("hint_after_tasks = 1001", "[skills] hint_after_tasks = 1001: it must be a whole number from 2 to 1,000"),
                                        ('hint_after_tasks = "many"', '[skills] hint_after_tasks = "many": it must be a whole number'),
                                        ('hints = "off"', '[skills] hints = "off": it must be true or false (default true)'),
                                        ("hints = 0", "[skills] hints = 0: it must be true or false"),
                                        ("hint = false", "unknown skills setting(s): hint")])
async def test_a_wrong_value_stops_the_start_with_the_reason(proj, tmp_path, monkeypatch, capsys, line, said):  # noqa: F811
    capsys.readouterr()
    code, ui, made = await started(proj, tmp_path, monkeypatch, f"[skills]\n{line}\n")
    err = capsys.readouterr().err
    assert code == 2 and ui is None and not made  # no task ran, and no engine was made
    assert err.startswith("twinloop: ") and f"config.toml: {said}" in err, err


def test_config_user_checks_them_when_you_close_the_file(tmp_path):
    user = tmp_path / "config.toml"
    user.write_text("[skills]\nhints = false\nhint_after_tasks = 4\n")
    Repl._user_rules(user)
    user.write_text("[skills]\nhint_after_tasks = 0\n")
    with pytest.raises(ValueError, match=r"\[skills\] hint_after_tasks = 0: it must be a whole number from 2 to 1,000"):
        Repl._user_rules(user)
    user.write_text('[skills]\nhints = "no"\n')
    with pytest.raises(ValueError, match=r'\[skills\] hints = "no": it must be true or false'):
        Repl._user_rules(user)


# -- a project's file -----------------------------------------------------------------------------------

@needs_bwrap
@pytest.mark.parametrize("file", [".twinloop.toml", ".twinloop.local.toml"])
@pytest.mark.parametrize("line", ["hints = false", "hint_after_tasks = 2", "hint_after_tasks = 900"])
async def test_a_project_file_cannot_set_them(proj, tmp_path, monkeypatch, file, line):  # noqa: F811
    (proj / file).write_text(f"[skills]\n{line}\n")
    code, ui, _ = await started(proj, tmp_path, monkeypatch, "")
    assert code == 0 and ui.skill_config == SkillsConfig(True, 3)
    (proj / file).write_text('[skills]\nhints = "wrong"\nhint_after_tasks = 0\n')  # nor stop your start with a wrong one
    code, ui, _ = await started(proj, tmp_path, monkeypatch, "[skills]\nhints = false\nhint_after_tasks = 7\n")
    assert code == 0 and ui.skill_config == SkillsConfig(False, 7)  # yours counts, beside it


@needs_bwrap
async def test_a_project_file_cannot_switch_your_hints_back_on_or_off_at_work(skilled, proj, log):  # noqa: F811
    seen(log, proj, TESTS, SAME, TESTS)
    for file in (".twinloop.toml", ".twinloop.local.toml"):
        (proj / file).write_text("[skills]\nhints = false\nhint_after_tasks = 100\n")
    ui, _ = chat(skilled, log, Say("ok"))
    await ui.run_one("one")
    assert len(sequence_hints(ui.engine.history[0])) == 1  # still hinted, after 3 tasks


@pytest.mark.parametrize("line", ["hints = false", "hint_after_tasks = 2"])
def test_nor_as_a_rule_or_a_door(proj, line):  # noqa: F811
    from twinloop.projectfile import load
    from twinloop.rules import Rules

    for section in ("permissions", "doors"):
        (proj / ".twinloop.toml").write_text(f"[{section}]\n{line}\n")
        pf = load(proj, Rules())
        assert (pf.error or pf.door_error) and not pf.wants and not pf.doors
