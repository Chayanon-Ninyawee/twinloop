"""A rule for a tool twinloop doesn't know never matches. It is refused when the rules are read (at start that stops
twinloop), with the rule, its file and the names there are. `:access` says which file each rule comes from."""

import pytest

from tests.test_access import typed
from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_rules_cli import run
from twinloop import mcpdoor, projectfile
from twinloop.policy import Verdict, decide
from twinloop.projectdoors import rules_for
from twinloop.rules import (ENGINE_TOOLS, KNOWN_TOOLS, LOCAL_FILE, MCP_FORM, OWN_TOOLS, PROJECT_FILE, Rules, RulesError, UnknownTool, known_tool,
                            parse_rules, rule_files)

KINDS = ("allow", "ask", "deny")


def refused(rule, kind="deny", source="/somewhere/config.toml"):
    with pytest.raises(UnknownTool) as e:
        parse_rules({kind: ["Read(private/**)", rule]}, source)
    return str(e.value)


# -- a misspelt name ----------------------------------------------------------------------

@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("rule, tool", [("Bsh(git push*)", "Bsh"), ("Bassh", "Bassh"), ("Reed(private/**)", "Reed"), ("WebFetsh(example.org)", "WebFetsh"),
                                        ("Subagent", "Subagents"[:-1]), ("Agent", "Agent"), ("TotallyNewTool(x)", "TotallyNewTool")])
def test_a_misspelt_name_is_refused(kind, rule, tool):
    said = refused(rule, kind)
    assert repr(rule) in said and repr(tool) in said and f"the {kind} rule" in said


def test_it_is_a_rules_error_so_whoever_reads_rules_stops_on_it():
    assert issubclass(UnknownTool, RulesError) and issubclass(RulesError, ValueError)


def test_the_rule_never_matched_before_which_is_why_it_is_refused(tmp_path):
    """What loading it without a word meant: the push went through."""
    old = Rules(deny=(*parse_rules({"deny": ["Bash(git push*)"]}, "t").deny,))
    assert decide("Bash", {"command": "git push"}, tmp_path, old).verdict is Verdict.DENY
    from twinloop.rules import Rule

    for name in ("Bsh", "bash"):
        assert decide("Bash", {"command": "git push"}, tmp_path, Rules(deny=(Rule(name, "git push*"),))).verdict is not Verdict.DENY


def test_one_wrong_name_among_right_ones_is_enough():
    assert "'Raed'" in refused("Raed")
    with pytest.raises(UnknownTool):
        parse_rules({"allow": ["WebSearch"], "ask": ["Edit(x)", "edit(y)"], "deny": ["Bash"]}, "t")


# -- a name in the wrong case ---------------------------------------------------------------

@pytest.mark.parametrize("rule, right", [("bash(git push*)", "Bash"), ("BASH", "Bash"), ("read(private/**)", "Read"), ("webfetch(example.org)", "WebFetch"),
                                         ("Webfetch", "WebFetch"), ("vm", "VM"), ("Vm", "VM"), ("todo", "Todo"), ("subagents", "Subagents"),
                                         ("multiedit", "MultiEdit"), ("MCP", "mcp"), ("Mcp_db", "mcp_db"), ("MCP_db_query", "mcp_db_query")])
def test_a_name_in_the_wrong_case_is_refused_and_the_right_one_is_named(rule, right):
    assert not known_tool(rule.split("(")[0]) and known_tool(right)
    assert f"did you mean {right}?" in refused(rule)


@pytest.mark.parametrize("name", KNOWN_TOOLS)
def test_no_known_name_counts_in_another_case(name):
    for other in {name.lower(), name.upper(), name.swapcase()} - {name}:
        assert not known_tool(other), other
        assert f"did you mean {name}?" in refused(other)


# -- each kind of known name ------------------------------------------------------------------

@pytest.mark.parametrize("name", OWN_TOOLS)
def test_twinloops_own_tools_are_known(name):
    for kind in KINDS:
        assert [r.tool for r in getattr(parse_rules({kind: [name]}, "t"), kind)] == [name]


@pytest.mark.parametrize("name", ENGINE_TOOLS)
def test_the_engines_tools_are_known(name):
    for kind in KINDS:
        assert [str(r) for r in getattr(parse_rules({kind: [f"{name}(x*)"]}, "t"), kind)] == [f"{name}(x*)"]


@pytest.mark.parametrize("name", ["mcp", "mcp_db", "mcp_db_query", "mcp_db_run_query", "mcp_my-server_do-it", "mcp_a", "mcp_0_x", "mcp_small_mcp__box__Bash"])
def test_an_mcp_name_in_the_right_form_is_known_without_its_server(name):
    """No server is set up here at all: the form is all that counts."""
    assert known_tool(name) and parse_rules({"deny": [name], "ask": [name]}, "t").deny[0].tool == name


@pytest.mark.parametrize("name", ["mcp_", "mcp__x__y", "mcp_DB", "mcp_Db_query", "mcp_-a", "mcp_a-", "mcp_a-_x", "mcp_db_", "mcpdb", "mcp-db", "mcps",
                                  "mcp_" + "a" * 21, "mcp_ä"])
def test_an_mcp_name_in_the_wrong_form_is_refused(name):
    assert not known_tool(name)
    assert "mcp_<server>_<tool>" in refused(name)


def test_the_known_names_are_the_ones_the_code_offers():
    """The lists in rules.py are written out there; this keeps them the same as where the tools are made."""
    from twinloop import browser, questions, screen, skills, subagents, todo, vm, workshop
    from twinloop.engines import claude_sdk
    from twinloop.policy import NETWORK_TOOLS
    from twinloop.rules import EDIT_FAMILY

    own = {*workshop.TOOLS, browser.TOOL, screen.TOOL, vm.TOOL, questions.TOOL, todo.TOOL, skills.TOOL, subagents.TOOL}
    assert set(OWN_TOOLS) == own and len(set(OWN_TOOLS)) == len(OWN_TOOLS)
    assert set(ENGINE_TOOLS) == {*claude_sdk.TOOLS, *EDIT_FAMILY} and NETWORK_TOOLS <= set(ENGINE_TOOLS)
    assert set(KNOWN_TOOLS) == own | set(ENGINE_TOOLS) and len(set(KNOWN_TOOLS)) == len(KNOWN_TOOLS)
    assert not any(n.startswith("mcp") for n in KNOWN_TOOLS)  # so an MCP name is never taken for one of these
    assert f"mcp(?:_{mcpdoor.NAME.pattern}(?:_[\\w-]+)?)?" == MCP_FORM.pattern  # a server's name: as [doors] mcp takes it


@pytest.mark.parametrize("server", ["db", "a", "my-server", "0", "a" * 20])
def test_every_server_name_the_settings_take_fits_the_form(server):
    assert mcpdoor.NAME.fullmatch(server) and known_tool(f"mcp_{server}") and known_tool(f"mcp_{server}_tool")


# -- the message: which rule, which file, which names there are -----------------------------------

def test_the_message_names_the_rule_the_file_and_every_known_name():
    said = refused("Bsh(git push*)", "deny", "/home/me/.config/twinloop/config.toml")
    assert said.startswith("/home/me/.config/twinloop/config.toml: the deny rule 'Bsh(git push*)' names a tool twinloop doesn't know: 'Bsh'")
    assert "did you mean Bash?" in said and "never match" in said and "capitals" in said
    listed = said[said.index("Known: "):]
    for name in KNOWN_TOOLS:
        assert f" {name}" in listed, name
    assert "mcp (all MCP servers), mcp_<server> or mcp_<server>_<tool>" in listed


def test_a_name_like_nothing_gets_no_guess():
    assert "did you mean" not in refused("Zzzzqqq")


def stopped(r, file, rule="'Bsh(git push*)'"):
    assert r.returncode == 2, r.stdout + r.stderr
    said = r.stderr
    assert said.startswith("twinloop: ") and file in said and rule in said and "did you mean Bash?" in said
    assert all(f" {name}" in said for name in KNOWN_TOOLS) and "mcp_<server>_<tool>" in said
    assert "NO BOX" not in r.stdout and "ignoring" not in said  # it didn't start, and the file wasn't just left out
    return said


BAD = '[permissions]\ndeny = ["Read(private/**)", "Bsh(git push*)"]\n'


def test_twinloop_stops_at_start_for_a_rule_in_your_user_config(tmp_path):
    stopped(run(tmp_path, user_toml=BAD), str(tmp_path / "cfg" / "twinloop" / "config.toml"))


def test_twinloop_stops_at_start_for_a_rule_in_the_shared_project_file(tmp_path):
    """Other mistakes there leave the file out with a warning. This one would look as if the rule held."""
    stopped(run(tmp_path, BAD), str(tmp_path / "p" / PROJECT_FILE))
    r = run(tmp_path, '[permissions]\nask = ["bash(git push*)"]\n')
    assert "the ask rule" in stopped(r, str(tmp_path / "p" / PROJECT_FILE), "'bash(git push*)'")


def test_twinloop_stops_at_start_for_a_rule_in_your_local_file(tmp_path):
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / LOCAL_FILE).write_text(BAD)
    said = stopped(run(tmp_path, '[permissions]\ndeny = ["Bash(git commit*)"]\n'), str(tmp_path / "p" / LOCAL_FILE))
    assert str(tmp_path / "p" / PROJECT_FILE) + ":" not in said


def test_with_the_name_put_right_it_starts(tmp_path):
    r = run(tmp_path, BAD.replace("Bsh", "Bash"), user_toml='[permissions]\ndeny = ["mcp_nosuchserver_tool", "mcp_nosuchserver", "mcp"]\n')
    assert r.returncode == 0 and "doesn't know" not in r.stderr, r.stderr


def test_a_project_file_with_such_a_rule_says_that_it_stops(tmp_path):
    (tmp_path / PROJECT_FILE).write_text(BAD)
    pf = projectfile.load(tmp_path, Rules())
    assert pf.stops and "'Bsh'" in pf.error and str(tmp_path / PROJECT_FILE) in pf.error and pf.rules is None
    (tmp_path / PROJECT_FILE).write_text('[permissions]\ndeny = ["Bash("]\n')  # another mistake: left out with a warning, as before
    pf = projectfile.load(tmp_path, Rules())
    assert pf.error and not pf.stops


async def test_reading_the_rules_of_a_project_raises_for_it(tmp_path, private_state):  # noqa: F811
    (tmp_path / PROJECT_FILE).write_text(BAD)
    with pytest.raises(UnknownTool, match="Bsh"):
        await rules_for(tmp_path, Rules())


def test_text_from_the_file_is_cleaned_before_it_is_printed(tmp_path):
    """The rule is quoted from a file anyone in the project can write."""
    r = run(tmp_path, '[permissions]\ndeny = ["Bsh(\\u001b[2Jx)"]\n')
    assert r.returncode == 2 and "\x1b" not in r.stderr and "Bsh" in r.stderr


# -- :access: the file each rule comes from -------------------------------------------------------

USER = '[permissions]\nallow = ["WebFetch(docs.mine.org)"]\ndeny = ["Bash(rm -rf*)"]\n'
SHARED = '[permissions]\ndeny = ["Bash(git commit*)"]\nask = ["Edit(migrations/**)"]\n'
LOCAL = '[permissions]\ndeny = ["Read(private/**)"]\n'


def rows(text, part):
    found = [x.strip() for x in text.split("\n") if part in x and " · " in x]
    assert len(found) == 1, (part, found, text)
    return found[0]


def test_rule_files_names_the_file_of_each_rule(tmp_path):
    user = tmp_path / "home" / "config.toml"
    rules = parse_rules({"allow": ["WebSearch"]}, str(user))
    for name, text in ((PROJECT_FILE, SHARED), (LOCAL_FILE, LOCAL)):
        (tmp_path / name).write_text(text)
        pf = projectfile.load(tmp_path, rules, name)
        assert not pf.error, pf.error
        rules = pf.with_yes(rules, ())
    assert rule_files(rules, tmp_path) == [
        ("allow", "WebSearch", f"{user} (all your projects)"),
        ("ask", "Edit(migrations/**)", f"{PROJECT_FILE} (shared)"),
        ("deny", "Bash(git commit*)", f"{PROJECT_FILE} (shared)"),
        ("deny", "Read(private/**)", f"{LOCAL_FILE} (only yours)")]


def test_an_allow_rule_you_said_yes_to_keeps_the_file_that_asked(tmp_path):
    (tmp_path / PROJECT_FILE).write_text('[permissions]\nallow = ["WebSearch"]\n')
    pf = projectfile.load(tmp_path, Rules())
    assert rule_files(pf.with_yes(Rules(), ()), tmp_path) == []  # no yes: the rule doesn't count, so it isn't listed
    assert rule_files(pf.with_yes(Rules(), {w.key for w in pf.wants}), tmp_path) == [("allow", "WebSearch", f"{PROJECT_FILE} (shared)")]


def test_two_rules_that_read_the_same_are_still_equal_whatever_their_file():
    a, b = parse_rules({"deny": ["Bash"]}, "/a").deny[0], parse_rules({"deny": ["Bash"]}, "/b").deny[0]
    assert a == b and (a.source, b.source) == ("/a", "/b")


def test_access_without_a_box_shows_the_file_of_each_rule(tmp_path):
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / LOCAL_FILE).write_text(LOCAL)
    r = run(tmp_path, SHARED, user_toml=USER, stdin=":access\n")
    assert r.returncode == 0, r.stderr
    out = " ".join(r.stdout.split())  # the table breaks long lines
    assert f"rule: deny Bash(git commit*) · {PROJECT_FILE} (shared)" in out
    assert f"rule: ask Edit(migrations/**) · {PROJECT_FILE} (shared)" in out
    assert f"rule: deny Read(private/**) · {LOCAL_FILE} (only yours)" in out
    assert "rule: deny Bash(rm -rf*) · ~/cfg/twinloop/config.toml (all your projects)" in out
    assert "rule: allow WebFetch(docs.mine.org) · ~/cfg/twinloop/config.toml (all your projects)" in out


@needs_bwrap
async def test_access_in_the_box_shows_the_file_of_each_rule(gate, log):  # noqa: F811
    project = gate.project_root
    (project / PROJECT_FILE).write_text(SHARED)
    (project / LOCAL_FILE).write_text(LOCAL)
    user = project.parent / "config.toml"
    gate.rules = await rules_for(project, parse_rules({"allow": ["WebFetch(docs.mine.org)"], "deny": ["mcp_db"]}, str(user)))
    text = await typed(gate, log, ":access")
    assert "Your rules, and the file each comes from" in text
    part = text[text.index("Your rules, and the file each comes from"):]
    assert rows(part, "Bash(git commit*) ·") == f"deny   Bash(git commit*) · {PROJECT_FILE} (shared)"
    assert rows(part, "Edit(migrations/**) ·") == f"ask    Edit(migrations/**) · {PROJECT_FILE} (shared)"
    assert rows(part, "Read(private/**) ·") == f"deny   Read(private/**) · {LOCAL_FILE} (only yours)"
    assert rows(part, "WebFetch(docs.mine.org) ·").startswith("allow  ") and rows(part, "WebFetch(docs.mine.org) ·").endswith("(all your projects)")
    assert rows(part, "mcp_db ·").endswith("config.toml (all your projects)")  # a server that isn't set up: accepted, and listed


@needs_bwrap
async def test_access_in_the_box_has_no_such_part_without_rules(gate, log):  # noqa: F811
    assert "the file each comes from" not in await typed(gate, log, ":access")
