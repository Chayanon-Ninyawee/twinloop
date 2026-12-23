"""`:perms`: the list of what runs without asking must match what the gate does."""

import io
import subprocess

import pytest

from twinloop import sandbox
from twinloop.abilities import abilities, grouped
from twinloop.gate import PermissionGate
from twinloop.policy import Verdict
from twinloop.rules import one_line, parse_rules

ALLOW, ASK, DENY = Verdict.ALLOW, Verdict.ASK, Verdict.DENY


@pytest.fixture
def repo(project, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    return project


def groups(root, box=True, **settings):
    gate = PermissionGate(root, rules=parse_rules(settings, "t"), sandbox_available=lambda: box)
    found, reasons = grouped(gate.rules, root, gate.preview)
    for n, why in enumerate(reasons, 1):
        found = {v: [t.replace(f"[{n}]", f"[{n}: {why}]") for t in texts] for v, texts in found.items()}
    return found


def where(found, start):
    hits = [(v, t) for v, texts in found.items() for t in texts if t.startswith(start)]
    assert len(hits) == 1, (start, found)
    return hits[0]


FREE = ["read and search", "create and edit", "look around", "build, test", "install packages", "commit to git",
        "open known documentation"]
ASKS = ["read files outside", "change files outside", "open files that may hold", "run a command outside", "use the network",
        "change git history", "change the system", "change files that make", "change tool and hook", "open any other", "search the web"]


def test_with_no_settings(repo):
    found = groups(repo)
    assert [where(found, t)[0] for t in FREE] == [ALLOW] * len(FREE)
    assert [where(found, t)[0] for t in ASKS] == [ASK] * len(ASKS)
    assert where(found, "touch your Claude login")[0] is DENY
    assert sum(map(len, found.values())) == len(FREE) + len(ASKS) + 1
    assert "sandboxed" in where(found, "build, test")[1] and "[1" not in str(found)


@pytest.mark.parametrize("settings, start, verdict", [
    ({"edits": "ask"}, "create and edit", ASK), ({"shell": "ask"}, "build, test", ASK), ({"shell": "ask"}, "look around", ALLOW),
    ({"sandbox": "off"}, "build, test", ASK), ({"installs": "ask"}, "install packages", ASK),
    ({"web": "ask"}, "open known", ASK), ({"web": "allow"}, "open any other", ALLOW), ({"web": "deny"}, "search the web", DENY),
    ({"secrets": "show"}, "open files that may hold", ALLOW), ({"ask": ["Bash(git commit*)"]}, "commit to git", ASK),
    ({"deny": ["Bash(git push*)"]}, "use the network", DENY),
    ({"allow": ["Edit", "Write"], "edits": "allow"}, "change files that make", ASK)])
def test_settings_move_a_line(repo, settings, start, verdict):
    assert where(groups(repo, **settings), start)[0] is verdict


def test_it_says_why_this_project_is_stricter(repo):
    verdict, text = where(groups(repo, box=False), "build, test")
    assert verdict is ASK and "bubblewrap" in text
    hook = repo / ".git/hooks/pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\n")
    hook.chmod(0o755)
    verdict, text = where(groups(repo), "commit to git")
    assert verdict is ASK and "hooks" in text


def test_an_allow_rule_does_not_promise_too_much(repo):
    verdict, text = where(groups(repo, allow=["Bash"]), "run a command outside")
    assert verdict is ALLOW and "only in the sandbox" in text


@pytest.mark.skipif(not sandbox.available(), reason="no bubblewrap here")
@pytest.mark.parametrize("settings", [{}, {"edits": "ask"}, {"shell": "ask"}, {"sandbox": "off"}, {"sandbox": "all"},
                                      {"allow": ["Bash"]}, {"web": "allow"}, {"deny": ["Bash(git *)"]}])
@pytest.mark.parametrize("box", [True, False])
async def test_the_gate_does_what_the_list_says(repo, settings, box):
    rules = parse_rules({**settings, "long_commands": "ask"}, "t")
    for a in abilities(rules, repo):
        for tool, inp in a.examples:
            gate = PermissionGate(repo, rules=rules, sandbox_available=lambda: box)
            asked = []

            async def emit(ev):
                asked.append(ev)
                ev.deny()

            said = gate.preview(tool, inp)[0].verdict
            result = await gate.check("1", tool, inp, emit)
            did = ALLOW if result.allowed else ASK if asked else DENY
            assert said is did, (a.text, inp, result)


def test_the_startup_line_does_not_promise_too_much(repo):
    def line(boxed=True, undoable=True, **settings):
        return one_line(parse_rules(settings, "t"), repo, boxed=boxed, undoable=undoable)

    assert "read, edit (undoable), build and test (sandboxed)" in line()
    assert all("build" not in x for x in (line(boxed=False), line(shell="ask"), line(sandbox="off")))
    assert "edit" not in line(undoable=False) and "edit" not in line(edits="ask")
    assert "1 rule" in line(deny=["Bash(x)"])


def test_perms_shows_the_groups(repo, tmp_path):
    from twinloop.engines.fake import FakeEngine
    from twinloop.log import EventLog
    from twinloop.ui import Repl

    gate = PermissionGate(repo, rules=parse_rules({"deny": ["Bash(git push*)"]}, "t"))
    out = io.StringIO()
    log = EventLog(tmp_path / "logs")
    Repl(FakeEngine(gate, []), log, None, out, gate=gate).show_perms()
    log.close()
    text = out.getvalue()
    assert text.index("Without your approval") < text.index("Only with your") < text.index("It can never") < text.index("this session")
    assert "Bash(git push*)" in text and "No answer" in text
