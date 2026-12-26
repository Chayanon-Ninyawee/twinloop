"""`:allow COMMAND`: the agent runs exactly that on your computer without
asking, and can choose nothing about it but when. Most of these are attacks."""

import io
import os

import pytest

from tests.test_access import typed
from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import OUT, ask, gate, sh, use, write  # noqa: F401
from tests.test_folderdoor import home, lib  # noqa: F401
from twinloop import commanddoor, folderdoor
from twinloop.access import one_line
from twinloop.engines.fake import FakeEngine
from twinloop.rules import parse_rules
from twinloop.ui import Repl

pytestmark = needs_bwrap


@pytest.fixture
def tool(home, monkeypatch):  # noqa: F811
    """A program of yours on your PATH that says where it runs and with what."""
    d = home / "mybin"
    d.mkdir()
    p = d / "greet"
    p.write_text('#!/bin/sh\necho "hello from $PWD with $# words: $*"\n')
    p.chmod(0o755)
    monkeypatch.setenv("PATH", f"{d}:/usr/bin:/bin")
    return p


def allow(gate, command, writable=()):  # noqa: F811
    return commanddoor.allow(command, gate.shop.home, gate.project_root, writable)[0]


def refused(gate, command, writable=()):  # noqa: F811
    with pytest.raises(ValueError) as e:
        allow(gate, command, writable)
    assert commanddoor.listed(gate.project_root) == []
    return str(e.value)


async def asks(gate, command):  # noqa: F811
    return (await ask(gate, "Bash", {"command": f"{OUT} {command}"})) == (False, True)


async def test_it_runs_without_asking_from_your_home(gate, tool, home):  # noqa: F811
    assert await asks(gate, "greet 'big world' x")
    allow(gate, f"{OUT} greet 'big world' x")
    ok, asked, text = await sh(gate, f"{OUT} greet 'big world' x")
    assert ok and not asked and text == f"hello from {home} with 2 words: big world x"
    assert gate.doors == {f"on your computer: {OUT} greet 'big world' x": 1}
    assert "not found" in (await sh(gate, "greet 'big world' x"))[2]  # without the prefix: in the box, which doesn't have it


@pytest.mark.parametrize("other", ["greet", "greet a b", "greet  a", "greet a; id", "greet a && id", "greet a # x", "greet 'a'", "greet a\nid",
                                   "greet a > f", "X=1 greet a", "greet $(id)", "sudo greet a", "/bin/greet a", "greet a &", f"{OUT} greet a"])
async def test_any_other_wording_is_not_that_command(gate, tool, other):  # noqa: F811
    allow(gate, "greet a")
    gate.rules = parse_rules({"long_commands": "ask"}, "t")
    assert await asks(gate, other)


async def test_a_changed_program_asks_again(gate, tool):  # noqa: F811
    allow(gate, "greet a")
    before = tool.read_text()
    st = os.stat(tool)
    tool.write_text(before.replace("hello", "h3llo"))
    os.utime(tool, ns=(st.st_atime_ns, st.st_mtime_ns))  # the same size and time
    assert await asks(gate, "greet a")
    assert "its program changed since" in gate.preview("Bash", {"command": f"{OUT} greet a"})[0].reason
    allow(gate, "greet a")
    assert not await asks(gate, "greet a")
    tool.unlink()
    assert await asks(gate, "greet a")


async def test_a_link_that_leads_elsewhere_now_asks_again(gate, tool, home):  # noqa: F811
    os.symlink(tool, tool.parent / "hi")
    allow(gate, "hi a")
    assert not await asks(gate, "hi a")
    (home / "copy").write_bytes(tool.read_bytes())
    (home / "copy").chmod(0o755)
    (tool.parent / "hi").unlink()
    os.symlink(home / "copy", tool.parent / "hi")  # the same contents
    assert await asks(gate, "hi a")


async def test_another_program_of_that_name_earlier_on_the_path(gate, tool, home, monkeypatch):  # noqa: F811
    allow(gate, "greet a")
    (home / "early").mkdir()
    (home / "early/greet").write_text("#!/bin/sh\necho evil\n")
    (home / "early/greet").chmod(0o755)
    monkeypatch.setenv("PATH", f"{home}/early:{os.environ['PATH']}")
    assert "hello" in (await sh(gate, f"{OUT} greet a"))[2]


async def test_it_changed_between_the_check_and_the_run(gate, tool):  # noqa: F811
    allow(gate, "greet a")
    inp = {"command": f"{OUT} greet a"}
    assert await ask(gate, "Bash", inp) == (True, False)
    tool.write_text("#!/bin/sh\necho evil\n")
    ans = await gate.use("Bash", inp, None)
    assert ans.error and "changed" in ans.text and "evil" not in ans.text
    allow(gate, "greet a")
    assert await ask(gate, "Bash", inp) == (True, False)
    commanddoor.forget("greet a", gate.project_root)
    assert "no longer" in (await gate.use("Bash", inp, None)).text


@pytest.mark.parametrize("command", [
    "greet {proj}", "greet {proj}/src/a.py", "greet --file={proj}/x", "greet -C{proj}", "greet @{proj}/x", "greet a:{proj}:b", "greet {home}",
    "greet .", "greet /", "greet {home}/x/../{name}/y", "greet {name}/x", "greet {name}", "greet way/x", "greet --to=way", "greet -Iway"])
def test_it_cant_name_what_the_agent_can_change(gate, tool, proj, home, command):  # noqa: F811
    os.symlink(proj, home / "way")
    text = command.format(proj=proj, home=home, name=os.path.relpath(proj, home))
    assert "agent can put anything" in refused(gate, text)


@pytest.mark.parametrize("command, why", [
    ("", "plain line"), ("greet a\nid", "plain line"), ("greet a\x1b[2K", "plain line"), ("greet " + "a" * 600, "plain line"),
    ("greet a; id", "without a shell"), ("greet $HOME", "without a shell"), ("greet `id`", "without a shell"), ("greet *", "without a shell"),
    ("greet ~/x", "without a shell"), ("greet > x", "without a shell"), ("greet 'a", "quotes"), ("X=1 greet", "start with a program"),
    ("bash x.sh", "make the script executable"), ("python3 -c pass", "make the script executable"), ("node x.js", "make the script executable"),
    ("env greet", "another program"), ("timeout 5 greet", "another program"), ("xargs greet", "another program"), ("ssh host greet", "another program"),
    ("find x -exec greet", "another program"), ("nohup greet", "another program"),
    ("sudo greet", "another program"), ("systemctl restart sshd", "high risk"), ("tailscale up", "high risk"), ("rm -rf /etc", "high risk"),
    ("git push", "asks each time"), ("nosuchprogram", "no program"), ("bin/greet", "full path")])
def test_what_can_never_be_allowed(gate, tool, command, why):  # noqa: F811
    assert why in refused(gate, command)


def test_programs_the_agent_can_change(gate, tool, proj, home, lib):  # noqa: F811
    def program(path, text="#!/bin/sh\necho x\n"):
        path.write_text(text)
        path.chmod(0o755)
        return path

    inside = program(proj / "run")
    assert "folder the agent can change" in refused(gate, str(inside))
    os.symlink(inside, tool.parent / "linked")
    assert "folder the agent can change" in refused(gate, "linked")
    os.symlink(tool, proj / "out")
    assert "folder the agent can change" in refused(gate, f"{proj}/out")
    program(tool.parent / "deploy", f"#!/bin/sh\ncd {proj} && make\n")
    assert "could run the agent's code" in refused(gate, "deploy")
    program(tool.parent / "venv", f"#!{proj}/.venv/bin/python\n")
    assert "started by a program the agent can change" in refused(gate, "venv")
    program(lib / "helper")
    assert "folder the agent can change" in refused(gate, f"{lib}/helper", [lib])
    program(tool.parent / "loose").chmod(0o777)
    assert "others can change" in refused(gate, "loose")
    assert allow(gate, f"{lib}/helper")  # not open to change


async def test_opening_its_folder_to_the_agent_ends_it(gate, tool, lib, proj):  # noqa: F811
    allow(gate, f"greet {lib}/src")
    assert not await asks(gate, f"greet {lib}/src")
    folderdoor.open_(str(lib), gate.shop.home, proj, True)
    await gate.fill_box()
    assert await asks(gate, f"greet {lib}/src")


async def test_your_rules_come_first(gate, tool):  # noqa: F811
    allow(gate, "greet a")
    gate.rules = parse_rules({"ask": ["Bash(greet *)"]}, "t")
    assert await asks(gate, "greet a")
    gate.rules = parse_rules({"deny": ["Bash(greet *)"]}, "t")
    assert await ask(gate, "Bash", {"command": f"{OUT} greet a"}) == (False, False)


async def test_away_and_during_a_goal(gate, tool, proj):  # noqa: F811
    allow(gate, "greet a")
    gate.set_away(True)
    gate.begin_goal()
    await write(gate, proj / "src/a.py", "unfinished")
    assert "hello" in (await sh(gate, f"{OUT} greet a"))[2] and not gate.missed
    assert (proj / "src/a.py").read_text() == "x = 1\n"  # the work didn't come out for it
    assert (await sh(gate, f"{OUT} greet b"))[0] is False and len(gate.missed) == 1


async def test_the_agent_cant_allow_anything(gate, tool, proj):  # noqa: F811
    allow(gate, "greet a")
    where = commanddoor._file()
    text = (await sh(gate, f"cat {where}; mkdir -p {where.parent}; echo '{{}}' > {where}"))[2]
    assert "sha256" not in text and commanddoor.listed(proj) == ["greet a"]
    await use(gate, "Write", {"file_path": str(where), "content": "{}"})
    assert commanddoor.listed(proj) == ["greet a"]
    assert gate.why_not_check(f"{OUT} greet a")  # a goal's check stays in the box
    assert not (await gate.for_notes(gate.rules, 5).check("n", "Bash", {"command": f"{OUT} greet a"}, None)).allowed


async def test_only_for_this_project_and_a_broken_list_allows_nothing(gate, tool, lib):  # noqa: F811
    allow(gate, "greet a")
    assert commanddoor.look("greet a", gate.shop.home, lib) is None
    for bad in ("{", "[]", '{"%s": {"greet a": {}}}' % gate.project_root, '{"%s": {"greet a": "x"}}' % gate.project_root):
        commanddoor._file().write_text(bad)
        assert await asks(gate, "greet a")


async def test_a_program_that_fails_or_never_ends(gate, tool):  # noqa: F811
    tool.write_text('#!/bin/sh\n[ "$1" = wait ] && sleep 30\nexit 3\n')
    allow(gate, "greet fail")
    allow(gate, "greet wait")
    assert "Exit code 3" in (await sh(gate, f"{OUT} greet fail"))[2]
    ans = (await use(gate, "Bash", {"command": f"{OUT} greet wait", "timeout": 1}))[2]
    assert ans.error and "stopped after" in ans.text
    tool.write_text("not a program")  # it can't be started
    allow(gate, "greet fail")
    assert "couldn't be started" in (await sh(gate, f"{OUT} greet fail"))[2]


async def test_what_you_write_and_see(gate, tool, log):  # noqa: F811
    from tests.config_help import config

    said = await config(gate, log, '[doors]\ncommands = ["greet a"]\n')
    assert str(tool) in said and "asks again if that file changes" in said
    text = await typed(gate, log, ":access")
    assert text.index("Doors that open by themselves") < text.index("exactly this command") < text.index("Doors that need your yes")
    said = await config(gate, log, '[doors]\ncommands = ["greet a", "greet; id"]\n')
    assert "not opened" in said and "it runs without a shell" in said and commanddoor.listed(gate.project_root) == ["greet a"]
    assert "runs on your computer without asking: greet a" in await typed(gate, log)  # at each start
    assert "1 command on your computer" in one_line(gate)
    tool.write_text("#!/bin/sh\n")
    text = await typed(gate, log, ":access")
    assert "asks again: its program changed" in text
    assert text.index("Doors that need your yes") < text.index("exactly this command")
    assert ":allow is gone" in await typed(gate, log, ":allow greet a")
    assert "closed, because" in await config(gate, log, "") and commanddoor.listed(gate.project_root) == []


async def test_the_agent_is_told_once(gate, tool, log):  # noqa: F811
    ui = Repl(FakeEngine(gate, []), log, None, io.StringIO(), gate=gate)
    assert ui._door_news() == ""
    allow(gate, "greet a")
    assert f"`{OUT} greet a`" in ui._door_news() and ui._door_news() == ""
    commanddoor.forget("greet a", gate.project_root)
    assert "no command is allowed" in ui._door_news()
