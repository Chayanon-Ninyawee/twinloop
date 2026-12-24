"""A project's `.twinloop.toml`: it can ask for doors and rules, and nothing in
it opens anything without your yes. Most of these are attacks."""

import json

import pytest

from tests.test_access import typed
from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import OUT, gate, read, sh, write  # noqa: F401
from tests.test_command_door import tool  # noqa: F401
from tests.test_folderdoor import home, lib  # noqa: F401
from twinloop import commanddoor, folderdoor, projectfile, sites, tooldoor
from twinloop.goal import Saved
from twinloop.projectdoors import Doors, rules_for
from twinloop.projectfile import Answer, Want, load
from twinloop.rules import Rules, parse_rules

HOST = "docs.example.org"


@pytest.fixture
def start(gate, log, monkeypatch, capsys):  # noqa: F811
    """Start in a terminal with this project file, and answer its questions.
    Gives what was on the screen; every answer must be used."""
    async def go(toml, *answers, terminal=True):
        path, left = gate.project_root / ".twinloop.toml", list(answers)
        path.write_text(toml) if toml is not None else path.unlink(missing_ok=True)
        monkeypatch.setattr("twinloop.projectdoors.in_terminal", lambda: terminal)
        monkeypatch.setattr("builtins.input", lambda prompt="": print(prompt) or left.pop(0))
        capsys.readouterr()
        gate.rules = await rules_for(gate.project_root, parse_rules(None, "t"))
        await Doors(gate.project_root, gate, log).run()
        assert left == []
        out = capsys.readouterr()
        return out.out + out.err
    return go


def opened(gate):  # noqa: F811
    return folderdoor.listed(gate.shop.home, gate.project_root)[0]


def yours(gate):  # noqa: F811
    return [t.path for t in tooldoor.listed(gate.shop.home, gate.project_root) if t.yours]


# -- rules ---------------------------------------------------------------------------

def rules(project, text, base=None):
    (project / ".twinloop.toml").write_text(text)
    return load(project, base or Rules())


@pytest.mark.parametrize("text, stricter", [
    ('web = "ask"', True), ('web = "deny"', True), ('web = "allow"', False), ('secrets = "show"', False), ('installs = "ask"', True),
    ('long_commands = "ask"', False), ("approval_timeout = 0.001", False), ("approval_timeout = 99999", False), ("notify = false", False),
    ('deny = ["Read(x)"]', True), ('ask = ["Edit(x)"]', True), ('allow = ["Read(/etc/**)"]', False), ('allow = ["WebFetch(x.org)"]', False),
])
def test_only_what_is_stricter_counts_without_a_yes(project, text, stricter):
    pf = rules(project, f"[permissions]\n{text}\n")
    assert (bool(pf.stricter), len(pf.wants)) == ((True, 0) if stricter else (False, 1))
    without, with_it = pf.with_yes(Rules(), ()), pf.with_yes(Rules(), [w.key for w in pf.wants])
    assert (without.describe() != Rules().describe()) is stricter and with_it.describe() != Rules().describe()


def test_stricter_is_measured_against_your_own_settings(project):
    text = '[permissions]\nweb = "docs"\nsecrets = "hide"\nallow = ["WebSearch"]\n'
    pf = rules(project, text, Rules(web="deny", secrets="show"))
    assert [w.title for w in pf.wants] == ["the setting web = docs", "the rule: always allow WebSearch"] and pf.stricter == ("secrets = hide",)
    got = pf.with_yes(Rules(web="deny", secrets="show"), ())
    assert (got.web, got.secrets, got.allow) == ("deny", "hide", ())
    assert not rules(project, text, parse_rules({"allow": ["WebSearch"]}, "t")).wants  # you allow it already


def test_rules_that_do_nothing_are_not_asked_about(project):
    pf = rules(project, '[permissions]\nallow = ["Bash", "Edit(**)", "Write"]\n')
    assert not pf.wants and pf.rules.unused and pf.with_yes(Rules(), ()).allow == ()


async def test_each_looser_rule_is_its_own_question(start, gate):  # noqa: F811
    text = '[permissions]\nweb = "allow"\nsecrets = "show"\nallow = ["WebSearch"]\ndeny = ["Read(private/**)"]\n'
    seen = await start(text, "y", "n", "")
    assert "secrets = show" in seen and "passwords or keys" in seen and "risk:" in seen
    assert (gate.rules.web, gate.rules.secrets, gate.rules.allow) == ("allow", "hide", ()) and len(gate.rules.deny) == 1
    await start(text, "y")  # only what you left open asks again
    assert [str(r) for r in gate.rules.allow] == ["WebSearch"] and gate.rules.secrets == "hide"
    await start(text.replace("WebSearch", "Read(/etc/**)"), "n")  # other words: another question
    assert gate.rules.allow == () and gate.rules.web == "allow"


async def test_a_rule_that_went_and_came_back_asks_again(start, gate):  # noqa: F811
    text = '[permissions]\nweb = "allow"\n'
    await start(text, "y")
    await start(None)
    assert gate.rules.web == "docs"
    await start(text, "n")
    assert gate.rules.web == "docs"


# -- the file itself -------------------------------------------------------------------

@pytest.mark.parametrize("doors", [
    'folders = ["../other"]', 'folders = ["/home"]', 'folders = ["~"]', 'folders = [".ssh"]', 'folders = [{ name = "x", access = "all" }]',
    'folders = [{ name = "x", path = "/etc" }]', 'folders = ["x", "x"]', 'folders = [{ name = "x" }, { name = "x", access = "write" }]',
    'folders = "x"', "folders = [3]", 'tools = ["/bin/sh"]', 'tools = ["a b"]', 'tools = ["x\\ny"]', 'commands = ["a\\nb"]', 'commands = [""]',
    'commands = [{ command = "x", why = "a\\u001b[2Jb" }]', 'check = "TWINLOOP_OUTSIDE=1 rm x"', "check = 1", 'other = ["x"]',
    "sites = [" + ", ".join(f'"a{i}.org"' for i in range(21)) + "]", f'commands = ["{"x" * 501}"]',
])
def test_a_wrong_door_opens_none_of_them(project, doors):
    pf = rules(project, f'[permissions]\nweb = "ask"\n[doors]\n{doors}\n')
    assert pf.door_error and pf.doors == () and not pf.error and pf.stricter  # the rules still count


@pytest.mark.parametrize("text", ["[", "\x00", "[permissions]\nweb = 1", "[permissions]\nallow = [" + '"Read(x)",' * 1 + "3]", "x = " + "[" * 100_000,
                                  "# " + "x" * 300_000, "[permissions]\nallow = [" + ",".join(f'"Read(/x{i})"' for i in range(30)) + "]"])
def test_a_broken_file_counts_for_nothing(project, text):
    pf = rules(project, text)
    assert pf.error and pf.rules is None and pf.doors == ()


def test_the_reason_is_not_part_of_your_answer():
    assert Want("tool", "x", why="a").key == Want("tool", "x", why="b").key
    keys = {Want(*w).key for w in [("folder", "x", "read"), ("folder", "x", "write"), ("tool", "x"), ("command", "x"), ("folder", "x read")]}
    assert len(keys) == 5


@pytest.mark.parametrize("text", ["{", "[]", '{"p": 3}', '{"p": {"k": {"yes": "true", "opened": ""}}}', '{"p": {"k": {"yes": true}}}'])
def test_a_broken_answer_file_is_no_yes(tmp_path, text):
    from pathlib import Path

    projectfile._file().parent.mkdir(parents=True, exist_ok=True)
    projectfile._file().write_text(text)
    assert not any(a.yes for a in projectfile.answers(Path("p")).values())


# -- doors ---------------------------------------------------------------------------

pytestmark = needs_bwrap
ALL = f"""[doors]
check = "true"
folders = [{{ name = "lib", why = "shared types" }}]
tools = ["greet"]
commands = ["greet a"]
sites = ["{HOST}"]
"""


@pytest.mark.parametrize("answers, terminal", [(["", "", "", "", ""], True), (["q"], True), (["n"] * 5, True), (["yess"] + [" "] * 4, True), ([], False)])
async def test_nothing_opens_without_a_yes(start, gate, lib, tool, answers, terminal):  # noqa: F811
    seen = await start(ALL, *answers, terminal=terminal)
    assert opened(gate) == [] and yours(gate) == [] and commanddoor.listed(gate.project_root) == [] and gate.rules.sites == ()
    assert Saved.load(gate.box.dir).check == "" and "✓" not in seen
    if answers == ["n"] * 5:
        await start(ALL)  # a no is remembered
    elif not terminal:
        assert "5 things .twinloop.toml asks for are not allowed: start twinloop in a terminal" in seen


async def test_a_yes_opens_each_door_and_removing_it_closes_it(start, gate, log, lib, tool):  # noqa: F811
    seen = await start(ALL, "y", str(lib), "y", "y", "y", "y")
    assert "the project says: shared types" in seen and str(tool) in seen
    assert "ANSWER = 42" in (await read(gate, lib / "src/code.py")).text
    assert "hello from" in (await sh(gate, "greet a"))[2]
    ok, asked, text = await sh(gate, f"{OUT} greet a")
    assert ok and not asked and "1 words: a" in text
    assert gate.rules.sites == (HOST,) and sites.load() == ()  # for this project only
    assert "only in this project" in await typed(gate, log, ":sites")
    assert Saved.load(gate.box.dir).check == "true"
    assert "y yes" not in await start(ALL)  # asked once
    seen = await start("")
    assert seen.count("closed, because") == 5
    assert opened(gate) == [] and yours(gate) == [] and commanddoor.listed(gate.project_root) == [] and gate.rules.sites == ()
    assert Saved.load(gate.box.dir).check == "" and projectfile.answers(gate.project_root) == {}
    await gate.fill_box()
    assert (await read(gate, lib / "src/code.py")).error


async def test_enter_takes_the_folder_next_to_the_project(start, gate, home):  # noqa: F811
    near = gate.project_root.parent / "shared"
    near.mkdir()
    gate.shop.home = near.parent.parent if near.parent == home else home
    seen = await start('[doors]\nfolders = ["shared"]\n', "y", "")
    assert f"Enter: {near}" in seen and [f.path for f in opened(gate)] == [str(near)]


async def test_only_the_changed_one_asks(start, gate, lib, tool):  # noqa: F811
    await start(ALL, "y", str(lib), "y", "y", "y", "y")
    seen = await start(ALL.replace('"greet a"', '"greet b"'), "n")
    assert "greet b" in seen and commanddoor.listed(gate.project_root) == [] and len(opened(gate)) == 1


async def test_a_folder_that_now_wants_to_be_changed_asks_again(start, gate, lib):  # noqa: F811
    await start('[doors]\nfolders = ["lib"]\n', "y", str(lib))
    more = '[doors]\nfolders = [{ name = "lib", access = "write" }]\n'
    assert "read and change" in await start(more, "n") and opened(gate) == []
    projectfile.answer(gate.project_root, Want("folder", "lib", "write").key, None)
    await start(more, "y", str(lib))
    assert opened(gate)[0].write


async def test_unfinished_work_keeps_the_folder_open(start, gate, lib):  # noqa: F811
    await start('[doors]\nfolders = [{ name = "lib", access = "write" }]\n', "y", str(lib))
    assert not (await write(gate, lib / "new.py", "work")).error
    assert "stays open" in await start("") and len(opened(gate)) == 1
    await gate.empty_box()
    assert (lib / "new.py").read_text() == "work"
    assert "closed, because" in await start("") and opened(gate) == []


@pytest.mark.parametrize("name", [".ssh", ".config", "."])
async def test_a_private_folder_stays_shut_even_if_you_type_it(start, gate, home, name):  # noqa: F811
    (home / name).mkdir(exist_ok=True)
    seen = await start('[doors]\nfolders = ["lib"]\n', "y", *[str(home / name)] * 3)
    assert opened(gate) == [] and "✓" not in seen and projectfile.answers(gate.project_root) == {}


@pytest.mark.parametrize("command", ["sudo reboot", "bash x", "git push", "greet a; id", "greet $HOME", "python3 -c 1", "nohup greet a"])
async def test_what_allow_refuses_isnt_even_asked(start, gate, tool, command):  # noqa: F811
    seen = await start(f"[doors]\ncommands = ['{command}']\n")
    assert "not opened" in seen and "y yes" not in seen and commanddoor.listed(gate.project_root) == []


async def test_the_project_itself_cant_be_named_in_a_command(start, gate, tool):  # noqa: F811
    assert "not opened" in await start(f"[doors]\ncommands = ['greet {gate.project_root}/x']\n")


@pytest.mark.parametrize("host", ["github.com", "localhost", "*.example.org", "xn--pypi-4ve.org", "https://a.org/x"])
async def test_sites_where_strangers_post_cant_be_asked_for(start, gate, host):  # noqa: F811
    assert "not opened" in await start(f'[doors]\nsites = ["{host}"]\n') and gate.rules.sites == ()


async def test_programs_the_box_has_or_the_computer_hasnt_arent_asked_about(start, gate):  # noqa: F811
    seen = await start('[doors]\ntools = ["sh", "no-such-program"]\n')
    assert "no-such-program, which isn't on this computer" in seen and "y yes" not in seen


async def test_your_own_doors_are_left_alone(start, gate, home, lib, tool):  # noqa: F811
    """What you opened yourself doesn't ask, and stays when the project's wish goes."""
    commanddoor.allow("greet a", home, gate.project_root)
    tooldoor.add(str(tool), home, gate.project_root)
    folderdoor.open_(str(lib), home, gate.project_root, True)
    sites.add(HOST)
    Saved(check="make test").save(gate.box.dir)
    await start(ALL, "y", str(lib))  # where it is, only you know
    assert opened(gate)[0].write  # not turned into one to read
    await start("")
    assert len(opened(gate)) == 1 and yours(gate) == [str(tool)] and commanddoor.listed(gate.project_root) == ["greet a"]
    assert gate.rules.sites == (HOST,) and Saved.load(gate.box.dir).check == "make test"


async def test_what_you_closed_stays_closed(start, gate, log, lib):  # noqa: F811
    text = f'[doors]\nfolders = ["lib"]\nsites = ["{HOST}"]\n'
    await start(text, "y", str(lib), "y")
    await typed(gate, log, f":close {lib}", f":sites remove {HOST}")
    assert gate.rules.sites == ()
    await start(text)
    assert opened(gate) == [] and gate.rules.sites == ()


async def test_a_typing_mistake_doesnt_throw_your_answers_away(start, gate, lib):  # noqa: F811
    text = '[doors]\nfolders = ["lib"]\n'
    await start(text, "y", str(lib))
    assert "ignoring [doors]" in await start(text + "wrong = 1\n") and "ignoring" in await start("[")
    assert len(opened(gate)) == 1
    await start(text)


async def test_the_question_cannot_be_dressed_up(start, gate, lib):  # noqa: F811
    seen = await start('[doors]\nfolders = [{ name = "lib", why = "ok‮ evil" }]\n')
    assert "‮" not in seen and "ignoring [doors]" in seen


async def test_an_answer_counts_for_one_project(start, gate, tmp_path):  # noqa: F811
    await start('[permissions]\nweb = "allow"\n', "y")
    assert projectfile.answers(tmp_path / "other") == {}
    assert list(json.loads(projectfile._file().read_text())) == [str(gate.project_root)]


async def test_the_agents_own_change_to_the_file_waits(gate, proj):  # noqa: F811
    await write(gate, ".twinloop.toml", '[permissions]\nweb = "allow"\n')
    res, _, _ = await gate.empty_box()
    assert [h.path for h in res.held] == [".twinloop.toml"] and not (proj / ".twinloop.toml").exists()


async def test_without_a_box_only_sites_are_asked_about(proj, log, monkeypatch, capsys):  # noqa: F811
    from twinloop.gate import PermissionGate

    (proj / ".twinloop.toml").write_text(ALL)
    g = PermissionGate(proj, log, rules=Rules())
    left = ["y"]
    monkeypatch.setattr("twinloop.projectdoors.in_terminal", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": left.pop())
    projectfile.answer(proj, Want("command", "greet a").key, Answer(True, "greet a"))
    await Doors(proj, g, log).run()
    assert g.rules.sites == (HOST,) and Want("command", "greet a").key in projectfile.answers(proj)
