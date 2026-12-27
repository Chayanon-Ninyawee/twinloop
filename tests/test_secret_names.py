"""Which files are secret is yours to say: `secret_files` adds names to twinloop's list, `not_secret` takes names off
it. And a file with a secret name that is committed to git is named at start, because the agent can read it."""

import subprocess

import pytest

from tests.test_access import typed
from tests.test_box import GIT, needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import ask, gate, read, sh  # noqa: F401
from tests.test_projectfile import start  # noqa: F401
from tests.test_subagents import started
from twinloop import secretfiles
from twinloop.drop import SECRET, Hidden, look
from twinloop.gate import PermissionGate
from twinloop.mentions import list_project
from twinloop.projectfile import load
from twinloop.rules import LOCAL_FILE, Rules, RulesError, parse_rules
from twinloop.secretfiles import in_git, in_git_line, is_secret_name


@pytest.fixture(autouse=True)
def only_the_built_in_list():
    """The names count for the whole program: none are left for the next test."""
    secretfiles.use()
    yield
    secretfiles.use()


def rules(**permissions):
    return parse_rules(permissions, "t")


async def with_rules(gate, **permissions):  # noqa: F811
    """As at a start with these [permissions]."""
    gate.rules = rules(**permissions)
    await gate.fill_box()
    return gate


def in_box(gate, rel):  # noqa: F811
    return (gate.box.tree / rel).exists()


def commit(proj, *names, text="KEY=hunter2\n"):  # noqa: F811
    for name in names:
        (proj / name).parent.mkdir(parents=True, exist_ok=True)
        (proj / name).write_text(text)
    subprocess.run([*GIT, "-C", str(proj), "add", "-f", *names], check=True)
    subprocess.run([*GIT, "-C", str(proj), "commit", "-qm", "more"], check=True)


# -- the settings -----------------------------------------------------------------------

def test_the_defaults_are_the_built_in_list():
    assert (Rules().secret_files, Rules().not_secret) == ((), ())
    assert is_secret_name(".env") and is_secret_name("server.pem") and not is_secret_name("api.token") and not is_secret_name(".env.example")


def test_names_and_patterns_without_case():
    secretfiles.use_rules(rules(secret_files=["*.Token", "prod.yaml", "dump-??.sql"], not_secret=["*.KEY", ".env"]))
    assert all(is_secret_name(n) for n in ("api.token", "API.TOKEN", "prod.yaml", "Prod.YAML", "dump-01.sql", "server.pem", ".env.local"))
    assert not any(is_secret_name(n) for n in ("token", "prod.yml", "dump-1.sql", "server.key", "DEV.Key", ".env", ".ENV"))


def test_an_added_name_counts_whatever_else_says():
    secretfiles.use_rules(rules(secret_files=["*.key", "example.token"], not_secret=["*.key", "*.token"]))
    assert is_secret_name("server.key") and is_secret_name("example.token")  # also one that reads like a template


def test_both_lists_add_up_over_the_files():
    both = rules(secret_files=["a.txt"], not_secret=[".env"]).merged(rules(secret_files=["b.txt", "a.txt"], not_secret=[".netrc"]))
    assert (both.secret_files, both.not_secret) == (("a.txt", "b.txt"), (".env", ".netrc"))
    assert "secret_files: a.txt" in both.describe() and "not_secret: .netrc" in both.describe()


@pytest.mark.parametrize("setting", ["secret_files", "not_secret"])
@pytest.mark.parametrize("value", ["*.token", ["conf/prod.yaml"], ["/etc/x"], [""], [" "], [3], ["a\nb"], [".."], ["x"] * 101])
def test_only_file_names(setting, value):
    with pytest.raises(RulesError, match=setting):
        rules(**{setting: value})


# -- the box ----------------------------------------------------------------------------

@needs_bwrap
async def test_an_added_name_is_kept_out(gate, proj):  # noqa: F811
    (proj / "api.token").write_text("hunter2\n")
    (proj / "src/Deploy.Token").write_text("hunter2\n")
    await gate.fill_box()
    assert in_box(gate, "api.token") and "hunter2" in (await sh(gate, "cat api.token"))[2]
    await with_rules(gate, secret_files=["*.token"])
    assert not in_box(gate, "api.token") and not in_box(gate, "src/Deploy.Token") and not in_box(gate, ".env") and in_box(gate, "src/a.py")
    assert "hunter2" not in (await sh(gate, "cat api.token src/*; grep -r hunter2 ."))[2]
    assert gate.box.kept_back() == [".env", "api.token", "src/Deploy.Token"]
    assert "api.token" in await typed(gate, gate.log, ":access")


@needs_bwrap
async def test_a_removed_name_goes_in(gate, proj):  # noqa: F811
    (proj / "dev.pem").write_text("hunter2\n")
    await gate.fill_box()
    assert not in_box(gate, ".env") and not in_box(gate, "dev.pem")
    await with_rules(gate, not_secret=[".env"])
    assert in_box(gate, ".env") and "hunter2" in (await sh(gate, "cat .env"))[2]
    assert not in_box(gate, "dev.pem") and gate.box.kept_back() == ["dev.pem"]  # the rest of the list holds


@needs_bwrap
async def test_what_the_agent_writes_under_an_added_name_waits_for_you(gate, proj):  # noqa: F811
    await with_rules(gate, secret_files=["*.token"])
    await sh(gate, "echo made-up > new.token; echo fine > new.txt")
    async with gate.on_box, gate.shop.shut():
        res = gate.box.bring_out()
    assert [h.path for h in res.held] == ["new.token"] and (proj / "new.txt").exists() and not (proj / "new.token").exists()


# -- a project's file -------------------------------------------------------------------

def test_a_project_file_adds_names_without_a_question_and_takes_none_off_without(proj):  # noqa: F811
    (proj / ".twinloop.toml").write_text('[permissions]\nsecret_files = ["*.token"]\nnot_secret = [".env", "*.pem"]\n')
    pf = load(proj, Rules(not_secret=("*.pem",)))  # that one you took off yourself
    assert pf.stricter == ("secret_files: *.token",)
    assert [(w.kind, w.what) for w in pf.wants] == [("not_secret", ".env")]
    assert ".env" in pf.wants[0].title and "go into the box" in pf.wants[0].title and "passwords or keys" in pf.wants[0].risk
    got = pf.with_yes(Rules(not_secret=("*.pem",)), ())
    assert (got.secret_files, got.not_secret) == (("*.token",), ("*.pem",))
    assert pf.with_yes(Rules(), {pf.wants[0].key}).not_secret == (".env",)


@needs_bwrap
async def test_the_project_file_that_loosens_asks(start, gate, proj):  # noqa: F811
    (proj / "api.token").write_text("hunter2\n")
    (proj / "dev.pem").write_text("hunter2\n")
    text = '[permissions]\nsecret_files = ["*.token"]\nnot_secret = [".env", "*.pem"]\n'
    seen = await start(text, "n", "")  # no to .env, not now for *.pem
    assert "files named .env are no longer secret" in seen and "files named *.pem" in seen and "risk:" in seen and "passwords or keys" in seen
    assert "makes twinloop stricter in this project: secret_files: *.token" in seen
    assert (gate.rules.secret_files, gate.rules.not_secret) == (("*.token",), ())
    await gate.fill_box()
    assert not in_box(gate, ".env") and not in_box(gate, "dev.pem") and not in_box(gate, "api.token")

    seen = await start(text, "y")  # only what you left open asks again
    assert "*.pem" in seen and "files named .env" not in seen and gate.rules.not_secret == ("*.pem",)
    await gate.fill_box()
    assert in_box(gate, "dev.pem") and not in_box(gate, ".env") and not in_box(gate, "api.token")
    assert "files named *.pem are no longer secret" in await typed(gate, gate.log, ":access")

    seen = await start(text, terminal=False)  # your answers hold; nobody is there for a new one
    assert gate.rules.not_secret == ("*.pem",)
    await start(text.replace("*.pem", "*.key"), "")  # other words: another question, and the old yes is gone
    assert gate.rules.not_secret == ()


@needs_bwrap
async def test_your_own_file_for_the_project_asks_too(start, gate):  # noqa: F811
    seen = await start(None, "y", local='[permissions]\nsecret_files = ["*.token"]\nnot_secret = [".env"]\n')
    assert "files named .env" in seen and LOCAL_FILE in seen
    assert (gate.rules.secret_files, gate.rules.not_secret) == (("*.token",), (".env",))


# -- every place the built-in list holds ---------------------------------------------------

@pytest.fixture
def token(proj):  # noqa: F811
    """A project with one file that only your setting makes secret."""
    (proj / "api.token").write_text("hunter2\n")
    return proj


def test_at_in_the_input_box(token, log):
    (token / "dev.pem").write_text("hunter2\n")
    assert "api.token" in list_project(token) and "dev.pem" not in list_project(token)
    PermissionGate(token, log, rules=rules(secret_files=["*.token"], not_secret=["*.pem"]))
    assert "api.token" not in list_project(token) and "dev.pem" in list_project(token) and "src/a.py" in list_project(token)


def test_dropped_files(token, log, tmp_path):
    folder = tmp_path / "downloads"
    folder.mkdir()
    for name in ("api.token", ".env", "a.txt"):
        (folder / name).write_text("hunter2\n")
    assert look(str(folder), Hidden(token)).left[SECRET] == ["downloads/.env"]
    PermissionGate(token, log, rules=rules(secret_files=["*.token"], not_secret=[".env"]))
    assert look(str(folder), Hidden(token)).left[SECRET] == ["downloads/api.token"]
    assert look(str(folder / "api.token"), Hidden(token)).left[SECRET] == ["api.token"]


@needs_bwrap
async def test_review(gate, token):  # noqa: F811
    names = ["api.token", "src/a.py", ".env", "sub/new.token"]
    assert gate.box.hides(names) == {".env"}  # what :review never shows the reviewer
    await with_rules(gate, secret_files=["*.token"], not_secret=[".env"])
    assert gate.box.hides(names) == {"api.token", "sub/new.token"}
    await sh(gate, "echo made-up > new.token")
    assert ("new.token", "new", None) in gate.box.work()  # no diff of it either


@needs_bwrap
async def test_sub_agents(gate, token):  # noqa: F811
    await with_rules(gate, secret_files=["*.token"])
    sub = gate._for_reading(5, "")
    try:
        assert sub.rules.secret_files == ("*.token",)
        assert (await read(sub, token / "src/a.py")).text.strip().endswith("x = 1")
        assert (await read(sub, token / "api.token")).error
        found = await sub.use("Grep", {"pattern": "hunter2", "path": str(token)}, None)
        assert "hunter2" not in found.text and "api.token" not in found.text
    finally:
        await sub.shop.close()


@pytest.mark.parametrize("tool, inp, asks", [
    ("Read", {"file_path": "api.token"}, True), ("Read", {"file_path": "src/a.py"}, False), ("Read", {"file_path": ".env"}, False),
    ("Bash", {"command": "cat api.token"}, True), ("Bash", {"command": "grep -r hunter2 ."}, True), ("Bash", {"command": "cat .env src/a.py"}, False),
    ("Grep", {"pattern": "x", "path": "api.token"}, True)])
async def test_reading_without_the_box(token, log, tool, inp, asks):
    g = PermissionGate(token, log, approval_timeout=5, rules=rules(secret_files=["*.token"], not_secret=[".env"]))
    assert await ask(g, tool, inp) == (not asks, asks)


@pytest.mark.parametrize("inp, runs", [({"pattern": "x"}, False), ({"pattern": "x", "path": "src"}, True),
                                       ({"pattern": "x", "type": "py"}, False),  # a name of yours can be of any type
                                       ({"pattern": "x", "glob": "*.py"}, True), ({"pattern": "x", "glob": "*.token"}, False)])
async def test_searching_without_the_box(token, log, inp, runs):
    g = PermissionGate(token, log, approval_timeout=5, rules=rules(secret_files=["*.token"], not_secret=[".env"]))
    assert await ask(g, "Grep", inp) == (runs, False)  # refused without a question: the agent can search somewhere else
    if not runs:
        res = await g.check("t", "Grep", inp, None)
        assert "api.token" in res.reason and ".env" not in res.reason


async def test_searching_without_the_box_and_without_your_names(token, log):
    g = PermissionGate(token, log, approval_timeout=5, rules=rules(not_secret=[".env"]))
    assert await ask(g, "Grep", {"pattern": "x"}) == (True, False)  # nothing here is secret any more
    assert (await ask(PermissionGate(token, log, approval_timeout=5, rules=Rules()), "Grep", {"pattern": "x"}))[0] is False


# -- in git, so the agent can read it -------------------------------------------------------

def test_which_files_are_in_git(proj):  # noqa: F811
    assert in_git(proj) == []  # .env is there, and not committed
    commit(proj, ".env.shared", "conf/server.pem", ".env.example")
    assert in_git(proj) == [".env.shared", "conf/server.pem"]
    secretfiles.use(["a.py"], ["*.pem"])
    assert in_git(proj) == [".env.shared", "src/a.py"]


def test_the_line():
    assert in_git_line([".env"]) == "in git, so the agent can read it: .env"
    assert in_git_line([".env", "a.pem"]) == "in git, so the agent can read them: .env, a.pem"
    assert in_git_line(["a.key", "b.key", "c.key", "d.key", "e.key"]) == "in git, so the agent can read them: a.key, b.key, c.key and 2 more"


async def at_start(proj, tmp_path, monkeypatch, capsys, config="", *args):  # noqa: F811
    capsys.readouterr()
    code, ui, _ = await started(proj, tmp_path, monkeypatch, config, *args)
    assert code == 0
    return [line for line in capsys.readouterr().err.splitlines() if "in git" in line], ui


@needs_bwrap
async def test_the_start_line_with_no_such_file(proj, tmp_path, monkeypatch, capsys):  # noqa: F811
    assert (await at_start(proj, tmp_path, monkeypatch, capsys))[0] == []


@needs_bwrap
async def test_the_start_line_with_one(proj, tmp_path, monkeypatch, capsys):  # noqa: F811
    commit(proj, ".env.shared")
    lines, ui = await at_start(proj, tmp_path, monkeypatch, capsys)
    assert lines == ["twinloop: in git, so the agent can read it: .env.shared"]
    assert (ui.gate.box.tree / ".env.shared").read_text() == "KEY=hunter2\n" and not (ui.gate.box.tree / ".env").exists()
    shown = await typed(ui.gate, ui.gate.log, ":access")
    assert "files named like secrets, because they are in git: .env.shared" in shown


@needs_bwrap
async def test_the_start_line_with_many(proj, tmp_path, monkeypatch, capsys):  # noqa: F811
    commit(proj, *(f"keys/{n}.pem" for n in "abcdefg"))
    lines, ui = await at_start(proj, tmp_path, monkeypatch, capsys)
    assert lines == ["twinloop: in git, so the agent can read them: keys/a.pem, keys/b.pem, keys/c.pem and 4 more"]
    assert "keys/g.pem" in await typed(ui.gate, ui.gate.log, ":access")  # all of them there


@needs_bwrap
async def test_the_start_line_goes_by_your_names(proj, tmp_path, monkeypatch, capsys):  # noqa: F811
    commit(proj, ".env.shared", "api.token")
    config = '[permissions]\nsecret_files = ["*.token"]\nnot_secret = [".env.shared"]\n'
    assert (await at_start(proj, tmp_path, monkeypatch, capsys, config))[0] == ["twinloop: in git, so the agent can read it: api.token"]


@needs_bwrap
async def test_no_start_line_when_secrets_are_shown(proj, tmp_path, monkeypatch, capsys):  # noqa: F811
    commit(proj, ".env.shared")
    assert (await at_start(proj, tmp_path, monkeypatch, capsys, '[permissions]\nsecrets = "show"\n'))[0] == []
