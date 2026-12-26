"""[approvals] in the user config: how often and how long twinloop asks, and
the line in a question that says how to end it for one exact command. None
of it may allow anything."""

import asyncio
import io
import itertools
import os

import pytest

from tests.config_help import config
from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import OUT, Asked, gate, sh  # noqa: F401
from tests.test_command_door import tool  # noqa: F401
from tests.test_folderdoor import home, lib  # noqa: F401
from tests.test_subagents import started
from twinloop import commanddoor, configfile, sandbox
from twinloop.gate import PermissionGate
from twinloop.render import Renderer
from twinloop.rules import Approvals, Rules, RulesError, parse_rules

MAKE = {"command": "make test"}
_ids = itertools.count()


def _asker(yes):
    async def emit(ev):
        emit.seen.append(ev)
        ev.approve() if yes else ev.deny()

    emit.seen = []
    return emit


# -- the numbers ------------------------------------------------------------------------------------

def test_the_defaults_are_what_they_were():
    a = Approvals.parse(None, "c")
    assert (a.nudge_after, a.chain, a.reading, a.max_reading) == (3, 4, 300.0, 1800.0)


@pytest.mark.parametrize("data, why", [
    ({"nudge_after": -1}, "nudge_after must be a whole number, 0 to 1000"),
    ({"nudge_after": True}, "nudge_after"),
    ({"chain": 0}, "chain must be a whole number, 1 to 100"),
    ({"chain": 2.5}, "chain"),
    ({"reading_minutes": 0}, "reading_minutes"),
    ({"reading_minutes": 10, "max_reading_minutes": 5}, "max_reading_minutes must be at least reading_minutes (10)"),
    ({"max_reading_minutes": 100000}, "max_reading_minutes"),
    ({"timeout": 5}, "unknown approvals setting(s): timeout"),
    ("no", "[approvals] must be a table"),
])
def test_a_wrong_value_is_named(data, why):
    with pytest.raises(RulesError) as e:
        Approvals.parse(data, "c")
    assert why in str(e.value)


@pytest.mark.parametrize("after, sent_back_at", [(1, 2), (3, 4), (5, 6)])
async def test_how_many_questions_before_one_goes_back(tmp_path, after, sent_back_at):
    g = PermissionGate(tmp_path, rules=Rules(), approvals=Approvals(nudge_after=after))
    emit = _asker(True)
    got = [(await g.check(f"t{n}", "WebSearch", {"query": str(n)}, emit)) for n in range(1, sent_back_at + 2)]
    assert [r.allowed for r in got] == [True] * (sent_back_at - 1) + [False, True]
    assert "Not run yet" in got[sent_back_at - 1].reason and len(emit.seen) == sent_back_at  # sent back once, never refused for good


async def test_zero_never_sends_one_back_and_still_asks_each_time(tmp_path):
    g = PermissionGate(tmp_path, rules=Rules(), approvals=Approvals(nudge_after=0))
    emit = _asker(False)
    got = [(await g.check(f"t{n}", "WebSearch", {"query": str(n)}, emit)) for n in range(12)]
    assert not any(r.allowed for r in got) and len(emit.seen) == 12              # no count ever answers for you


async def test_how_many_chained_commands_are_split(tmp_path):
    five = {"command": "make a && make b && make c && make d && make e"}
    emit = _asker(True)
    res = await PermissionGate(tmp_path, rules=Rules()).check("t1", "Bash", five, emit)
    assert not res.allowed and "chains 5 commands" in res.reason and not emit.seen
    res = await PermissionGate(tmp_path, rules=Rules(), approvals=Approvals(chain=5)).check("t1", "Bash", five, emit)
    assert res.allowed and len(emit.seen) == 1                                   # it asks instead: more is never allowed by this
    res = await PermissionGate(tmp_path, rules=Rules(), approvals=Approvals(chain=1)).check("t1", "Bash", {"command": "make a && make b"}, emit)
    assert not res.allowed and "chains 2 commands" in res.reason
    nested = {"command": "make $(cat x)"}
    res = await PermissionGate(tmp_path, rules=Rules(), approvals=Approvals(chain=100)).check("t1", "Bash", nested, emit)
    assert not res.allowed and "inside other commands" in res.reason             # that isn't a number


async def test_reading_time_is_yours_and_still_never_a_yes(tmp_path):
    a = Approvals(reading_minutes=1, max_reading_minutes=2)
    g = PermissionGate(tmp_path, approval_timeout=0.1, approvals=a)
    assert (g.reading, g.max_reading) == (60.0, 120.0)
    seen = []

    async def emit(ev):
        seen.append(ev)

    task = asyncio.create_task(g.check("t1", "Bash", MAKE, emit))
    await asyncio.sleep(0.05)
    assert 59 < seen[0].reading() <= 60.1
    assert 59 < seen[0].reading() <= 60.1                                        # each v: at least a minute from now
    assert not task.done()
    seen[0].deny()
    assert not (await task).allowed


async def test_the_engine_waits_as_long_as_your_reading_time(tmp_path, log):
    from pathlib import Path

    from twinloop.engines.claude_sdk import ClaudeSDKEngine

    g = PermissionGate(tmp_path, log, approvals=Approvals(reading_minutes=60, max_reading_minutes=120))
    hook = ClaudeSDKEngine(g, tmp_path, cli_path=Path("/x")).build_options().hooks["PreToolUse"][0]
    assert hook.timeout > 2 * g.approval_timeout + 7200 and hook.on_failure == "block"


def test_a_project_file_cant_set_them(tmp_path):
    from twinloop import projectfile

    for name in projectfile.FILES:
        pf = projectfile.parsed(b"[approvals]\nnudge_after = 0\nchain = 100\n", tmp_path / name, Rules(), name)
        assert not pf.wants and not pf.stricter and pf.rules == Rules(sources=pf.rules.sources)


@needs_bwrap
async def test_twinloop_stops_at_start_with_a_wrong_value(proj, tmp_path, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setattr(sandbox, "SANDBOX_PATH", None)
    monkeypatch.setenv("PATH", os.environ["PATH"])
    code, ui, _ = await started(proj, tmp_path, monkeypatch, "[approvals]\nchain = 0\n")
    assert code == 2 and ui is None and "approvals.chain must be a whole number, 1 to 100" in capsys.readouterr().err


def test_the_template_names_them():
    assert all(f"# {name} = " in configfile.TEMPLATES[configfile.USER] for name in Approvals.__dataclass_fields__)


# -- the line that ends a question ------------------------------------------------------------------

async def asked(gate, command, yes=False):  # noqa: F811
    a = Asked(yes)
    gate._asked = 0
    res = await gate.check(f"q{next(_ids)}", "Bash", {"command": command}, a)
    return res, (a.seen[0] if a.seen else None)


@needs_bwrap
async def test_a_command_that_could_be_allowed_says_its_line(gate, tool):  # noqa: F811
    res, ev = await asked(gate, f"{OUT} greet 'big world' x")
    assert ev.line == 'commands = ["greet \'big world\' x"]'
    assert not res.allowed and commanddoor.listed(gate.project_root) == []       # a hint: it allows nothing, and a no is a no
    res, ev = await asked(gate, f"{OUT} greet 'big world' x", yes=True)
    assert res.allowed and commanddoor.listed(gate.project_root) == []           # and a yes is for once
    assert (await asked(gate, f"{OUT} greet 'big world' x"))[1] is not None


@needs_bwrap
async def test_the_line_is_the_one_that_works(gate, log, tool):  # noqa: F811
    _, ev = await asked(gate, f'{OUT} greet "a b"')
    assert "you wrote" not in ev.line
    await config(gate, log, f"[doors]\n{ev.line}\n")
    ok, was_asked, text = await sh(gate, f'{OUT} greet "a b"')
    assert ok and not was_asked and "with 1 words: a b" in text


@needs_bwrap
@pytest.mark.parametrize("command", ["sh -c 'greet a'", "greet a && id", "env greet a", "git status", "nosuchprogram x", "sudo greet a",
                                     "greet " + "a" * 300, "greet a\\b"])
async def test_one_that_couldnt_be_allowed_has_none(gate, tool, command):  # noqa: F811
    _, ev = await asked(gate, f"{OUT} {command}")
    assert ev is None or ev.line is None


@needs_bwrap
async def test_no_line_for_the_project_or_a_program_the_agent_can_change(gate, tool):  # noqa: F811
    assert (await asked(gate, f"{OUT} greet {gate.project_root}/x"))[1].line is None
    mine = gate.project_root / "run.sh"
    mine.write_text("#!/bin/sh\n")
    mine.chmod(0o755)
    assert (await asked(gate, f"{OUT} {mine}"))[1].line is None


@needs_bwrap
async def test_none_in_the_box_for_the_web_or_a_push(gate, tool):  # noqa: F811
    a = Asked()
    await gate.check("t", "WebFetch", {"url": "https://example.org/x"}, a)
    assert a.seen and a.seen[0].line is None
    assert (await asked(gate, "greet a"))[1] is None                              # in the box: nothing asks


async def test_none_without_a_box(tmp_path):
    g = PermissionGate(tmp_path, rules=parse_rules(None, "t"))
    a = Asked()
    await g.check("t", "Bash", {"command": f"{OUT} hostname"}, a)
    assert all(ev.line is None for ev in a.seen)


@needs_bwrap
async def test_the_question_shows_it_and_cant_be_made_to_show_another(gate, tool):  # noqa: F811
    _, ev = await asked(gate, f"{OUT} greet a")
    out = io.StringIO()
    Renderer(out).approval(ev)
    assert 'to never be asked for exactly this command: commands = ["greet a"] under [doors] in your' in " ".join(out.getvalue().split()).replace(" │ │ ", " ")
    _, ev = await asked(gate, f"{OUT} greet '[red]x[/red]' ok")
    out = io.StringIO()
    Renderer(out).approval(ev)
    assert "[red]x[/red]" in out.getvalue()                                       # the agent's words are never markup
