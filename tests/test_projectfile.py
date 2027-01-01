"""A project's `.twinloop.toml` and your own `.twinloop.local.toml`: they can ask for doors and rules, and nothing in
them opens anything without your yes. Most of these are attacks."""

import json
import os
import subprocess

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
from twinloop.rules import LOCAL_FILE, Rules, parse_rules

HOST = "docs.example.org"


@pytest.fixture
def start(gate, log, monkeypatch, capsys):  # noqa: F811
    """Start in a terminal with this project file, and answer its questions.
    Gives what was on the screen; every answer must be used."""
    async def go(toml, *answers, terminal=True, local=None):
        left = list(answers)
        for name, text in ((".twinloop.toml", toml), (LOCAL_FILE, local)):
            path = gate.project_root / name
            path.write_text(text) if text is not None else path.unlink(missing_ok=True)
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


def test_protected_branches_count_without_a_yes_and_ask_nothing(project):
    """`[git] protected` only keeps commits back, so it needs no question: not a want, not a door."""
    pf = rules(project, '[git]\nprotected = ["main", "release/1"]\n\n[permissions]\nweb = "deny"\n')
    assert pf.stricter == ("web = deny", "protected branches: main, release/1") and not pf.wants and not pf.doors and not pf.error
    pf = rules(project, "[git]\nprotected = []\n")              # "commits on main are fine here": the project's choice, nothing stricter
    assert pf.stricter == () and not pf.wants and not pf.error
    for bad in ('[git]\nprotected = "main"\n', "[git]\nprotected = ['refs/heads/main']\n", "[git]\nunprotected = ['main']\n", "git = 1\n"):
        assert "git" in rules(project, bad).error                 # a mistake is said, and nothing of the file counts


async def test_the_start_names_the_branches_a_project_protects(start):
    said = await start('[git]\nprotected = ["main"]\n', local='[git]\nprotected = ["mine"]\n')
    assert ".twinloop.toml makes twinloop stricter in this project: protected branch: main" in said
    assert ".twinloop.local.toml makes twinloop stricter in this project: protected branch: mine" in said
    assert "ignoring" in await start('[git]\nprotected = "main"\n')


def test_the_main_branch_a_project_names_counts_without_a_yes_and_opens_nothing(project):
    """`[git] base` only says what "in main" is measured against: it is shown, so it is no want and no door."""
    pf = rules(project, '[git]\nbase = "upstream/main"\n')
    assert pf.stricter == ("its main branch is upstream/main",) and not pf.wants and not pf.doors and not pf.error
    pf = rules(project, '[git]\nprotected = ["main"]\nbase = "main"\n')
    assert pf.stricter == ("protected branch: main", "its main branch is main") and not pf.wants and not pf.doors
    assert pf.with_yes(Rules(), ()).describe() == Rules().describe()  # no rule of yours changes by it
    for bad in ('base = 3', 'base = ""', 'base = ["main"]', 'base = "refs/remotes/origin/main"', 'base = "a..b"', 'base = "-x"', 'base = "a b"'):
        pf = rules(project, f"[git]\n{bad}\n")
        assert "[git] base" in pf.error and not pf.stricter, bad  # a mistake is said, and nothing of the file counts


async def test_the_start_names_the_main_branch_a_project_sets(start):
    said = await start('[git]\nbase = "upstream/main"\n', local='[git]\nbase = "mine/main"\n')
    assert ".twinloop.toml makes twinloop stricter in this project: its main branch is upstream/main" in said
    assert ".twinloop.local.toml makes twinloop stricter in this project: its main branch is mine/main" in said
    assert "ignoring" in await start('[git]\nbase = "refs/heads/main"\n')


def test_when_a_project_s_branches_catch_up_counts_without_a_yes_and_opens_nothing(project):
    """`[git] catch_up` only says when the goals' branches are rebuilt on the main branch: it is shown, so it is no want and no door."""
    pf = rules(project, '[git]\ncatch_up = "needed"\n')
    assert pf.stricter == ("its goals' branches are rebuilt only when they no longer fit",) and not pf.wants and not pf.doors and not pf.error
    pf = rules(project, '[git]\nprotected = ["main"]\nbase = "main"\ncatch_up = "always"\n')
    assert pf.stricter == ("protected branch: main", "its main branch is main", "its goals' branches are rebuilt as soon as the main branch moved")
    assert not pf.wants and not pf.doors and pf.with_yes(Rules(), ()).describe() == Rules().describe()  # no rule of yours changes by it
    for bad in ('catch_up = 3', 'catch_up = ""', 'catch_up = ["always"]', 'catch_up = "never"', 'catch_up = "Always"', 'catch_up = true'):
        pf = rules(project, f"[git]\n{bad}\n")
        assert "[git] catch_up" in pf.error and not pf.stricter, bad  # a mistake is said, and nothing of the file counts


def test_whether_a_project_s_goals_are_tested_together_counts_without_a_yes_and_opens_nothing(project):
    """`[git] together` only says whether the unmerged goals' work is tested as a whole and kept as one branch: it is shown, so it is
    no want and no door."""
    pf = rules(project, "[git]\ntogether = false\n")
    assert pf.stricter == ("no branch twinloop/together and no test of all unmerged work together",) and not pf.wants and not pf.doors and not pf.error
    pf = rules(project, '[git]\nprotected = ["main"]\ncatch_up = "needed"\ntogether = true\n')
    assert pf.stricter == ("protected branch: main", "its goals' branches are rebuilt only when they no longer fit",
                           "the unmerged goals' work is tested together and kept as the branch twinloop/together")
    assert not pf.wants and not pf.doors and pf.with_yes(Rules(), ()).describe() == Rules().describe()  # no rule of yours changes by it
    assert rules(project, '[git]\nbase = "main"\n').stricter == ("its main branch is main",)          # without the line nothing is said about it
    for bad in ('together = "false"', "together = 0", 'together = ""', "together = [false]", 'together = "no"', "together = 1.0"):
        pf = rules(project, f"[git]\n{bad}\n")
        assert "[git] together" in pf.error and not pf.stricter, bad  # a mistake is said, and nothing of the file counts


async def test_the_start_names_whether_a_project_s_goals_are_tested_together(start):
    said = await start("[git]\ntogether = false\n", local="[git]\ntogether = true\n")
    assert ".twinloop.toml makes twinloop stricter in this project: no branch twinloop/together and no test of all unmerged work together" in said
    assert (".twinloop.local.toml makes twinloop stricter in this project: the unmerged goals' work is tested together and kept as the "
            "branch twinloop/together") in said
    assert "ignoring" in await start('[git]\ntogether = "sometimes"\n')


async def test_the_start_names_when_a_project_s_branches_catch_up(start):
    said = await start('[git]\ncatch_up = "always"\n', local='[git]\ncatch_up = "needed"\n')
    assert ".twinloop.toml makes twinloop stricter in this project: its goals' branches are rebuilt as soon as the main branch moved" in said
    assert ".twinloop.local.toml makes twinloop stricter in this project: its goals' branches are rebuilt only when they no longer fit" in said
    assert "ignoring" in await start('[git]\ncatch_up = "sometimes"\n')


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
    'commands = [{ command = "x", why = "a\\u001b[2Jb" }]', "check = 1", 'other = ["x"]',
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
folders = [{{ name = "lib", why = "shared types" }}]
tools = ["greet"]
commands = ["greet a"]
sites = ["{HOST}"]
"""


@pytest.mark.parametrize("answers, terminal", [(["", "", "", ""], True), (["q"], True), (["n"] * 4, True), (["yess"] + [" "] * 3, True), ([], False)])
async def test_nothing_opens_without_a_yes(start, gate, lib, tool, answers, terminal):  # noqa: F811
    seen = await start(ALL, *answers, terminal=terminal)
    assert opened(gate) == [] and yours(gate) == [] and commanddoor.listed(gate.project_root) == [] and gate.rules.sites == ()
    assert "✓" not in seen
    if answers == ["n"] * 4:
        await start(ALL)  # a no is remembered
    elif not terminal:
        assert "4 things .twinloop.toml asks for are not allowed: start twinloop in a terminal" in seen


async def test_a_yes_opens_each_door_and_removing_it_closes_it(start, gate, log, lib, tool):  # noqa: F811
    seen = await start(ALL, "y", str(lib), "y", "y", "y")
    assert "the project says: shared types" in seen and str(tool) in seen
    assert "ANSWER = 42" in (await read(gate, lib / "src/code.py")).text
    assert "hello from" in (await sh(gate, "greet a"))[2]
    ok, asked, text = await sh(gate, f"{OUT} greet a")
    assert ok and not asked and "1 words: a" in text
    assert gate.rules.sites == (HOST,) and sites.load() == ()  # for this project only
    assert sites.here(gate.project_root) == (HOST,)
    assert "y yes" not in await start(ALL)  # asked once
    seen = await start("")
    assert seen.count("closed, because") == 4
    assert opened(gate) == [] and yours(gate) == [] and commanddoor.listed(gate.project_root) == [] and gate.rules.sites == ()
    assert projectfile.answers(gate.project_root) == {}
    await gate.fill_box()
    assert (await read(gate, lib / "src/code.py")).error


async def test_enter_takes_the_folder_next_to_the_project(start, gate, home):  # noqa: F811
    near = gate.project_root.parent / "shared"
    near.mkdir()
    gate.shop.home = near.parent.parent if near.parent == home else home
    seen = await start('[doors]\nfolders = ["shared"]\n', "y", "")
    assert f"Enter: {near}" in seen and [f.path for f in opened(gate)] == [str(near)]


async def test_only_the_changed_one_asks(start, gate, lib, tool):  # noqa: F811
    await start(ALL, "y", str(lib), "y", "y", "y")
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


@pytest.mark.parametrize("which", ["shared", "local"])
async def test_a_check_in_the_file_does_nothing_any_more_and_says_so(start, gate, which):  # noqa: F811
    """From before every goal had its own check: it asks nothing, sets nothing, and you're told once per start."""
    text = '[doors]\ncheck = "touch ran; true"\n'
    seen = await start(*([text] if which == "shared" else [""]), **({"local": text} if which == "local" else {}))
    assert "check under [doors]" in seen and "does nothing any more" in seen and "y yes" not in seen and "risk:" not in seen
    assert Saved.load(gate.box.dir) == Saved() and projectfile.answers(gate.project_root) == {}
    assert not (gate.project_root / "ran").exists() and not (gate.box.tree / "ran").exists()
    assert "does nothing any more" not in await start("")


async def test_your_own_doors_are_left_alone(start, gate, home, lib, tool):  # noqa: F811
    """What you opened yourself doesn't ask, and stays when the project's wish goes."""
    commanddoor.allow("greet a", home, gate.project_root)
    tooldoor.add(str(tool), home, gate.project_root)
    folderdoor.open_(str(lib), home, gate.project_root, True)
    sites.add(HOST)
    await start(ALL, "y", str(lib))  # where it is, only you know
    assert opened(gate)[0].write  # not turned into one to read
    await start("")
    assert len(opened(gate)) == 1 and yours(gate) == [str(tool)] and commanddoor.listed(gate.project_root) == ["greet a"]
    assert gate.rules.sites == (HOST,)


async def test_what_you_closed_stays_closed(start, gate, log, lib):  # noqa: F811
    text = f'[doors]\nfolders = ["lib"]\nsites = ["{HOST}"]\n'
    await start(text, "y", str(lib), "y")
    folderdoor.close(str(lib), gate.shop.home, gate.project_root)             # closed some other way: your yes isn't asked for again,
    gate.trust_site(HOST, False)                                                 # and doesn't open it again by itself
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


# -- yours alone: .twinloop.local.toml ---------------------------------------------------

def git(where, *args):
    return subprocess.run(["git", "-C", str(where), *args], capture_output=True, text=True)


def exclude(project):
    return project / ".git/info/exclude"


async def test_your_own_file_names_a_folder_by_its_path(start, gate, lib, home):  # noqa: F811
    text = f'[doors]\nfolders = ["~/{lib.relative_to(home)}"]\n'
    seen = await start(None, "y", local=text)
    assert "yours alone" in seen and f"on this computer: {lib}" in seen and [f.path for f in opened(gate)] == [str(lib)]
    assert "ANSWER = 42" in (await read(gate, lib / "src/code.py")).text
    assert "y yes" not in await start(None, local=text)
    assert ".twinloop.local.toml doesn't ask for it any more" in await start(None) and opened(gate) == []


@pytest.mark.parametrize("answers, terminal", [([""], True), (["n"], True), (["q"], True), ([], False)])
async def test_your_own_file_opens_nothing_by_itself_either(start, gate, lib, answers, terminal):  # noqa: F811
    seen = await start(None, *answers, terminal=terminal, local=f'[doors]\nfolders = ["{lib}"]\n')
    assert opened(gate) == [] and "✓" not in seen


async def test_q_ends_the_questions_of_both_files(start, gate, lib):  # noqa: F811
    seen = await start(f'[doors]\nfolders = ["lib"]\n', "q", local=f'[doors]\nsites = ["{HOST}"]\n')
    assert "1 thing .twinloop.toml asks" in seen and "1 thing .twinloop.local.toml asks" in seen and gate.rules.sites == ()


async def test_a_path_in_the_shared_file_is_refused(start, gate, lib):  # noqa: F811
    for item in (f'"{lib}"', f'{{ path = "{lib}" }}', '"~/x"'):
        assert "A path goes into .twinloop.local.toml" in await start(f"[doors]\nfolders = [{item}]\n") and opened(gate) == []


@pytest.mark.parametrize("item", ['{ path = "lib" }', '{ path = "../lib" }', '{ path = "/x", name = "x" }', '{ path = 3 }', '{ path = "/a\\nb" }', '"../x"', '"~root/x"'])
async def test_a_path_that_isnt_a_full_one_is_refused(start, gate, item):  # noqa: F811
    assert "ignoring [doors]" in await start(None, local=f"[doors]\nfolders = [{item}]\n") and opened(gate) == []


async def test_private_places_arent_even_asked_about(start, gate, home, lib):  # noqa: F811
    (home / ".ssh").mkdir(exist_ok=True)
    (home / "looks-fine").symlink_to(home / ".ssh")
    for path in ("~/.ssh", "~/", "/", "/etc", "~/looks-fine", f"~/{lib.relative_to(home)}/../.ssh", str(gate.project_root)):
        seen = await start(None, local=f'[doors]\nfolders = ["{path}"]\n')
        assert "not opened" in seen and "y yes" not in seen and opened(gate) == [], path


async def test_a_link_shows_where_it_leads(start, gate, home, lib):  # noqa: F811
    (home / "notes").symlink_to(lib)
    seen = await start(None, "n", local='[doors]\nfolders = ["~/notes"]\n')
    assert f"on this computer: {lib}" in seen


async def test_one_that_git_tracks_is_ignored(start, gate, lib):  # noqa: F811
    text = f'[permissions]\ndeny = ["Read(x)"]\n[doors]\nfolders = ["{lib}"]\n'
    await start(None, "y", local=text)
    assert git(gate.project_root, "add", "-f", LOCAL_FILE).returncode == 0
    seen = await start(None, local=text.replace("[doors]", f'[doors]\nsites = ["{HOST}"]'))
    assert "it's in git" in seen and "git rm --cached" in seen and "y yes" not in seen and gate.rules.deny == ()
    git(gate.project_root, "rm", "--cached", LOCAL_FILE)
    assert "y yes" not in await start(None, local=text) and len(opened(gate)) == 1  # your answers were kept


async def test_a_link_isnt_yours(start, gate, lib):  # noqa: F811
    (gate.project_root / "shared.toml").write_text(f'[doors]\nfolders = ["{lib}"]\n')
    (gate.project_root / LOCAL_FILE).symlink_to("shared.toml")
    pf = load(gate.project_root, Rules(), LOCAL_FILE)
    assert "link" in pf.error and pf.doors == ()


def test_a_pipe_doesnt_hang(project):
    os.mkfifo(project / LOCAL_FILE)
    assert load(project, Rules(), LOCAL_FILE).error


async def test_git_is_told_to_ignore_it_once(start, gate):  # noqa: F811
    root = gate.project_root
    exclude(root).parent.mkdir(exist_ok=True)
    exclude(root).write_text("*.mine")  # no newline at the end
    assert "git ignores .twinloop.local.toml now" in await start(None, local="")
    assert exclude(root).read_text() == "*.mine\n/.twinloop.local.toml\n" and LOCAL_FILE not in git(root, "status", "--short").stdout
    assert "git ignores" not in await start(None, local="") and exclude(root).read_text().count(LOCAL_FILE) == 1
    assert not (root / ".gitignore").exists() or LOCAL_FILE not in (root / ".gitignore").read_text()


async def test_without_the_file_git_isnt_touched(start, gate):  # noqa: F811
    before = exclude(gate.project_root).read_bytes() if exclude(gate.project_root).exists() else None
    await start("[permissions]\n")
    assert (exclude(gate.project_root).read_bytes() if exclude(gate.project_root).exists() else None) == before


@pytest.mark.parametrize("how", ["link", "folder link", "hard link", "pipe"])
async def test_a_planted_ignore_list_writes_nowhere_else(start, gate, tmp_path, how):  # noqa: F811
    """A downloaded repository can bring its own .git."""
    target, at = tmp_path / "exclude", exclude(gate.project_root)
    target.write_text("yours\n")
    at.parent.mkdir(exist_ok=True)
    at.unlink(missing_ok=True)
    if how == "link":
        at.symlink_to(target)
    elif how == "hard link":
        os.link(target, at)
    elif how == "pipe":
        os.mkfifo(at)
    else:
        at.parent.rmdir()
        at.parent.symlink_to(tmp_path)
    assert "add it to your .gitignore" in await start(None, local="") and target.read_text() == "yours\n"


async def test_a_git_file_that_names_another_repository_isnt_followed(project, tmp_path):
    from twinloop.localfile import keep_out_of_git

    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q")
    before = exclude(other).read_bytes() if exclude(other).exists() else None
    (project / ".git").write_text(f"gitdir: {other}/.git\n")
    (project / LOCAL_FILE).write_text("")
    keep_out_of_git(project)
    assert (exclude(other).read_bytes() if exclude(other).exists() else None) == before


async def test_a_rule_that_brings_it_back_is_reported_every_time(start, gate):  # noqa: F811
    (gate.project_root / ".gitignore").write_text("!.twinloop.local.toml\n")
    for _ in range(2):
        assert "add it to your .gitignore" in await start(None, local="")
    assert exclude(gate.project_root).read_text().count(LOCAL_FILE) == 1


def test_a_project_without_git_can_have_one(project):
    from twinloop.localfile import keep_out_of_git

    (project / LOCAL_FILE).write_text('[doors]\nsites = ["docs.example.org"]\n')
    assert load(project, Rules(), LOCAL_FILE).doors and keep_out_of_git(project) is None


async def test_the_agent_neither_sees_nor_changes_it(start, gate, proj, lib):  # noqa: F811
    text = f'[doors]\nfolders = ["{lib}"]\n'
    await start(None, "n", local=text)
    await gate.fill_box()
    assert (await read(gate, LOCAL_FILE)).error and str(lib) not in (await sh(gate, "cat .twinloop.local.toml; grep -r folders . ; git status"))[2]
    await write(gate, LOCAL_FILE, '[permissions]\nweb = "allow"\n')
    await write(gate, "sub/" + LOCAL_FILE, "x")
    res, _, _ = await gate.empty_box()
    assert {h.path for h in res.held} == {LOCAL_FILE, "sub/" + LOCAL_FILE} and (proj / LOCAL_FILE).read_text() == text


# -- both files -------------------------------------------------------------------------

async def test_yours_counts_instead_of_the_shared_one(start, gate, lib):  # noqa: F811
    shared = '[doors]\nfolders = ["lib"]\n'
    seen = await start(shared, "y", str(lib), local='[doors]\nfolders = [{ name = "lib", access = "write" }]\n')
    assert opened(gate)[0].write and seen.count("risk:") == 1
    await start(shared, "y", "")  # yours went: the shared one is a question of its own
    assert not opened(gate)[0].write


async def test_a_yes_stays_while_one_of_them_still_asks(start, gate):  # noqa: F811
    text = f'[doors]\nsites = ["{HOST}"]\n'
    await start(text, "y")
    for shared, local in ((text, text), (None, text), (text, None)):
        assert "y yes" not in await start(shared, local=local) and gate.rules.sites == (HOST,)
    await start(None)
    assert gate.rules.sites == ()


async def test_a_no_to_the_project_isnt_one_to_your_own_file(start, gate):  # noqa: F811
    doors, web = f'[doors]\nsites = ["{HOST}"]\n', '[permissions]\nweb = "allow"\n'
    await start(web, "n")
    await start(web, "n", local=web)
    await start(web, local=web)  # and that one is remembered too
    assert gate.rules.web == "docs"
    await start(doors, "n")
    await start(doors, "y", local=doors)
    assert gate.rules.sites == (HOST,)


async def test_yours_can_loosen_what_the_project_made_stricter_only_with_a_yes(start, gate):  # noqa: F811
    shared, local = '[permissions]\nweb = "deny"\ndeny = ["Read(a)"]\n', '[permissions]\nweb = "docs"\ndeny = ["Read(b)"]\n'
    await start(shared, "", local=local)
    assert gate.rules.web == "deny" and len(gate.rules.deny) == 2
    await start(shared, "y", local=local)
    assert gate.rules.web == "docs" and len(gate.rules.deny) == 2


async def test_a_mistake_in_one_leaves_the_other_and_your_answers(start, gate, lib):  # noqa: F811
    shared, local = f'[doors]\nsites = ["{HOST}"]\n', f'[doors]\nfolders = ["{lib}"]\n'
    await start(shared, "y", "y", local=local)
    assert "ignoring" in await start(shared, local="[") and len(opened(gate)) == 1 and gate.rules.sites == (HOST,)
    assert "ignoring" in await start("[", local=local) and len(opened(gate)) == 1 and gate.rules.sites == (HOST,)


def test_answers_from_before_there_were_two_files_still_count(tmp_path):
    projectfile._file().parent.mkdir(parents=True, exist_ok=True)
    projectfile._file().write_text(json.dumps({str(tmp_path): {Want("tool", "x").key: {"yes": True, "opened": "/x"}}}))
    assert projectfile.settled(tmp_path, Want("tool", "x")) == Answer(True, "/x", ".twinloop.toml")


# -- :access says who asked ----------------------------------------------------------------

async def test_access_says_who_asked_for_each_door(start, gate, log, home, lib, tool):  # noqa: F811
    commanddoor.allow("greet a", home, gate.project_root)
    sites.add("docs.mine.org")
    await start(f'[permissions]\nlong_commands = "ask"\n[doors]\nsites = ["{HOST}"]\ntools = ["greet"]\n', "y", "y", "n", "y",
                local=f'[doors]\nfolders = ["{lib}"]\n')
    text = await typed(gate, log, ":access")
    lines = [x.strip() for x in text.split("\n")]

    def line(part):
        return next(x for x in lines if part in x and " · " in x and not x.startswith("reads"))

    assert line(f"read ~/{lib.relative_to(home)}").endswith(".twinloop.local.toml asked, you said yes")
    assert line("on your computer: greet a").endswith("you allowed it")
    assert line(f"pages on {HOST}").endswith("· .twinloop.toml asked, you said yes") and line("docs.mine.org").endswith("in every project")
    assert line("long_commands = ask").endswith("asked, you said yes")
    refused = text[text.index("Asked for, and you said no"):]
    assert "greet" in refused and "· .twinloop.toml" in refused, refused


async def test_a_door_you_opened_anew_is_yours(start, gate, log, lib):  # noqa: F811
    await start('[doors]\nfolders = ["lib"]\n', "y", str(lib))
    from tests.config_help import config, folders

    await config(gate, log, folders(lib, write=True))
    text = await typed(gate, log, ":access")
    assert any("read and change" in x and x.endswith(".twinloop.local.toml asked, you said yes") for x in map(str.strip, text.split("\n")))


async def test_nothing_opened_and_nothing_refused_shows_no_heading(gate, log):  # noqa: F811
    text = await typed(gate, log, ":access")
    assert "who asked for it" not in text and "you said no" not in text


async def test_without_a_box_access_says_it_too(proj, log):  # noqa: F811
    from twinloop.gate import PermissionGate

    projectfile.answer(proj, Want("setting", "web", "allow").key, Answer(False))
    text = await typed(PermissionGate(proj, log, rules=Rules()), log, ":access")
    assert "Asked for, and you said no" in text and "web = allow · .twinloop.toml" in text
