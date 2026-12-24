"""`:access`: the list of what runs without asking must match what the gate does."""

import io

import pytest

from tests.helpers import check, git
from twinloop import sandbox
from twinloop.abilities import abilities, doors, grouped
from twinloop.gate import PermissionGate
from twinloop.policy import Verdict
from twinloop.rules import no_box_line, parse_rules

ALLOW, ASK, DENY = Verdict.ALLOW, Verdict.ASK, Verdict.DENY


@pytest.fixture
def repo(project, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    git(project, "init", "-q")
    return project


def groups(root, **settings):
    gate = PermissionGate(root, rules=parse_rules(settings, "t"))
    return grouped(gate.rules, root, gate.preview)[0]


def where(found, start):
    hits = [v for v, texts in found.items() for t in texts if t.startswith(start)]
    assert len(hits) == 1, (start, found)
    return hits[0]


FREE = ["read and search", "look around", "look at git's state", "open known documentation"]
ASKS = ["read files outside", "open files that may hold", "create or change any file", "change files that make", "run any other command",
        "open any other", "search the web"]


def test_without_a_box_and_settings(repo):
    found = groups(repo)
    assert [where(found, t) for t in FREE] == [ALLOW] * len(FREE)
    assert [where(found, t) for t in ASKS] == [ASK] * len(ASKS)
    assert where(found, "touch your Claude login") is DENY
    assert sum(map(len, found.values())) == len(FREE) + len(ASKS) + 1


@pytest.mark.parametrize("settings, start, verdict", [
    ({"web": "ask"}, "open known", ASK), ({"web": "allow"}, "open any other", ALLOW), ({"web": "deny"}, "search the web", DENY),
    ({"secrets": "show"}, "open files that may hold", ALLOW), ({"ask": ["Bash(git status*)"]}, "look at git's state", ASK),
    ({"deny": ["Bash(git push*)"]}, "run any other command", DENY),  # the strictest example counts
    # from when edits and commands were contained: these no longer loosen anything
    ({"allow": ["Edit", "Write"], "edits": "allow"}, "create or change", ASK), ({"allow": ["Bash"]}, "run any other command", ASK)])
def test_settings_move_a_line(repo, settings, start, verdict):
    assert where(groups(repo, **settings), start) is verdict


def test_reading_with_git_moves_when_this_repository_could_run_something(repo):
    git(repo, "config", "core.fsmonitor", "./x")
    assert where(groups(repo), "look at git's state") is ASK


SETTINGS = [{}, {"allow": ["Bash", "Edit"]}, {"web": "allow"}, {"web": "deny"}, {"deny": ["Bash(git *)"]}, {"ask": ["Edit"]}, {"installs": "ask"}]


@pytest.mark.parametrize("settings", SETTINGS)
@pytest.mark.parametrize("box", [False, pytest.param(True, marks=pytest.mark.skipif(not sandbox.available(), reason="no bubblewrap"))])
async def test_the_gate_does_what_the_list_says(repo, settings, box):
    rules = parse_rules({**settings, "long_commands": "ask"}, "t")
    gate = PermissionGate(repo, rules=rules, box=box)
    await gate.fill_box()
    for a in (doors if box else abilities)(rules, repo):
        for tool, inp in a.examples:
            said = gate.preview(tool, inp)[0].verdict
            result, asked = await check(gate, tool, inp)
            did = ALLOW if result.allowed else ASK if asked else DENY
            assert said is did, (a.text, inp, result)
    if box:
        await gate.shop.close()


def test_the_startup_line_does_not_promise_too_much(repo):
    line = no_box_line(parse_rules({}, "t"), repo)
    assert line.startswith("NO BOX") and str(repo) in line and "asks" in line and "documentation sites are open" in line
    assert "documentation sites are open" not in no_box_line(parse_rules({"web": "ask"}, "t"), repo)


async def test_access_shows_the_groups(repo, tmp_path):
    from twinloop.engines.fake import FakeEngine
    from twinloop.log import EventLog
    from twinloop.ui import Repl

    gate = PermissionGate(repo, rules=parse_rules({"deny": ["Bash(git push*)"]}, "t"))
    out = io.StringIO()
    log = EventLog(tmp_path / "logs")
    await Repl(FakeEngine(gate, []), log, None, out, gate=gate).show_access()
    log.close()
    text = out.getvalue()
    assert text.index("NO BOX") < text.index("Without your approval") < text.index("Only with your") < text.index("It can never")
    assert text.index("It can never") < text.index("this session") and "Bash(git push*)" in text and "No answer" in text
