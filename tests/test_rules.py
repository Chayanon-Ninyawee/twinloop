import pytest

from twinloop.policy import Verdict, decide
from twinloop.rules import PROJECT_FILE, Rule, Rules, RulesError, load_project_file, parse_rules, trust_digest


@pytest.fixture
def root(tmp_path):
    p = tmp_path / "proj"
    (p / "src").mkdir(parents=True)
    (p / ".git" / "hooks").mkdir(parents=True)
    return p


def R(**kw):
    return parse_rules(kw, "test")


def v(tool, inp, root, rules):
    return decide(tool, inp, root, rules)


def test_rule_parsing():
    assert Rule.parse("Bash") == Rule("Bash", None)
    assert Rule.parse("Bash(npm test*)") == Rule("Bash", "npm test*")
    assert str(Rule.parse("WebFetch( docs.python.org )")) == "WebFetch(docs.python.org)"
    for bad in ["", "Bash(", "Bash()", "(x)", "Ba sh", 3]:
        with pytest.raises(RulesError):
            Rule.parse(bad)


@pytest.mark.parametrize("data", [
    {"edits": "yes"}, {"web": "maybe"}, {"allow": "Bash"}, {"allow": ["Bash("]}, {"bogus": 1},
    {"approval_timeout": 0}, {"approval_timeout": True}, {"notify": "yes"},
])
def test_bad_settings_rejected(data):
    with pytest.raises(RulesError):
        parse_rules(data, "x")


def test_default_verdicts(root):
    r = Rules()
    assert v("Edit", {"file_path": ".husky/pre-commit"}, root, r).verdict is Verdict.ASK
    assert v("WebFetch", {"url": "https://x.org"}, root, r).verdict is Verdict.ASK
    assert v("Bash", {"command": "git commit -qm x"}, root, r).verdict is Verdict.ASK
    d = v("Bash", {"command": "make"}, root, r)  # needs nothing outside: sandboxed, no prompt
    assert d.verdict is Verdict.ALLOW and d.sandbox
    assert v("Bash", {"command": "make"}, root, R(shell="ask")).verdict is Verdict.ASK
    assert v("Bash", {"command": "make"}, root, R(sandbox="off")).verdict is Verdict.ASK


def test_allow_rule_for_test_command(root):
    r = R(allow=["Bash(python3 -m unittest*)"], shell="ask")
    assert v("Bash", {"command": "python3 -m unittest -q"}, root, r).verdict is Verdict.ALLOW
    assert v("Bash", {"command": "python3 -m unittest && git status"}, root, r).verdict is Verdict.ALLOW
    # every piece must be covered: an allowed prefix doesn't smuggle in rm
    assert v("Bash", {"command": "python3 -m unittest; rm -rf ~"}, root, r).verdict is Verdict.ASK
    assert v("Bash", {"command": "python3 -m unittest > out"}, root, r).verdict is Verdict.ASK
    assert v("Bash", {"command": "python3 -m unittest $(rm x)"}, root, r).verdict is Verdict.ASK
    assert v("Bash", {"command": "python3 evil.py"}, root, r).verdict is Verdict.ASK


def test_whole_bash_rule_allows_everything_but_deny_and_protected(root):
    r = R(allow=["Bash"], deny=["Bash(git push*)"])
    assert v("Bash", {"command": "make && echo $(date) > x"}, root, r).verdict is Verdict.ALLOW
    assert v("Bash", {"command": "git push origin main"}, root, r).verdict is Verdict.DENY
    assert v("Bash", {"command": "echo x >> .git/hooks/pre-commit"}, root, r).verdict is Verdict.ASK


@pytest.mark.parametrize("cmd", ["git push", "make && git push -f", "echo hi; git push", "x=$(git push)"])
def test_deny_beats_everything(root, cmd):
    r = R(allow=["Bash"], deny=["Bash(git push*)"])
    assert v("Bash", {"command": cmd}, root, r).verdict is Verdict.DENY


def test_ask_beats_allow(root):
    r = R(allow=["Bash(git commit*)"], ask=["Bash(git commit*)"])
    d = v("Bash", {"command": "git commit -m x"}, root, r)
    assert d.verdict is Verdict.ASK and d.remember is None


def test_ask_rule_beats_builtin_safe(root):
    r = R(ask=["Bash(git log*)"])
    assert v("Bash", {"command": "git log"}, root, r).verdict is Verdict.ASK


def test_edits_allow_only_inside_project(root):
    r = R(edits="allow")
    assert v("Edit", {"file_path": "src/a.py"}, root, r).verdict is Verdict.ALLOW
    assert v("Write", {"file_path": str(root.parent / "x")}, root, r).verdict is Verdict.ASK


@pytest.mark.parametrize("path", [".twinloop.toml", ".git/hooks/pre-commit", ".git/config", ".claude/settings.json",
                                  ".envrc", "sub/.envrc"])
def test_protected_files_always_ask_even_with_edits_allow(root, path):
    r = R(edits="allow", allow=["Edit"])
    d = v("Edit", {"file_path": path}, root, r)
    assert d.verdict is Verdict.ASK and d.remember is None


def test_protected_files_readable(root):
    assert v("Read", {"file_path": ".twinloop.toml"}, root, Rules()).verdict is Verdict.ALLOW
    assert v("Bash", {"command": "cat .twinloop.toml"}, root, Rules()).verdict is Verdict.ALLOW


def test_edit_rule_by_glob(root):
    r = R(allow=["Edit(docs/**)"], edits="ask")
    assert v("Write", {"file_path": "docs/a/b.md"}, root, r).verdict is Verdict.ALLOW
    assert v("Write", {"file_path": "src/a.py"}, root, r).verdict is Verdict.ASK


def test_read_outside_with_rule(root):
    r = R(allow=["Read(/usr/share/doc/**)"])
    assert v("Read", {"file_path": "/usr/share/doc/x/README"}, root, r).verdict is Verdict.ALLOW
    assert v("Read", {"file_path": "/etc/passwd"}, root, r).verdict is Verdict.ASK


def test_web_settings_and_domains(root):
    fetch = {"url": "https://docs.python.org/3/library/os.html"}
    assert v("WebFetch", fetch, root, R(web="deny")).verdict is Verdict.DENY
    assert v("WebFetch", fetch, root, R(web="allow")).verdict is Verdict.ALLOW
    r = R(allow=["WebFetch(python.org)"])
    assert v("WebFetch", fetch, root, r).verdict is Verdict.ALLOW
    assert v("WebFetch", {"url": "https://evilpython.org/x"}, root, r).verdict is Verdict.ASK
    assert v("WebSearch", {"query": "x"}, root, r).verdict is Verdict.ASK
    assert v("WebSearch", {"query": "x"}, root, R(allow=["WebSearch"])).verdict is Verdict.ALLOW


def test_unknown_tool_rule(root):
    assert v("mcp__x__y", {}, root, R(allow=["mcp__x__y"])).verdict is Verdict.ALLOW
    assert v("mcp__x__z", {}, root, R(allow=["mcp__x__y"])).verdict is Verdict.ASK


def test_credentials_still_denied_with_allow_everything(root):
    r = R(allow=["Bash", "Read", "Edit"], edits="allow", web="allow")
    assert v("Read", {"file_path": "~/.claude/.credentials.json"}, root, r).verdict is Verdict.DENY
    assert v("Bash", {"command": "cat ~/.claude/.credentials.json"}, root, r).verdict is Verdict.DENY


def test_remember_keys(root):
    assert v("Bash", {"command": " git commit -qm x "}, root, Rules()).remember == "Bash:git commit -qm x"
    assert v("Edit", {"file_path": "src/a.py"}, root, Rules()).remember == f"Edit:{(root / 'src/a.py').resolve()}"
    assert v("WebFetch", {"url": "https://a.b/x"}, root, Rules()).remember == "WebFetch:a.b"


def test_merge_user_then_project():
    user = R(allow=["Bash(make*)"], deny=["Bash(git push*)"], edits="allow")
    proj = parse_rules({"allow": ["Bash(npm test)"]}, "proj", base=user)
    m = user.merged(proj)
    assert [str(r) for r in m.allow] == ["Bash(make*)", "Bash(npm test)"]
    assert [str(r) for r in m.deny] == ["Bash(git push*)"]
    assert m.edits == "allow"  # project didn't set it, so the user's value stays


def test_project_file_trust_follows_content(root, tmp_path):
    store = tmp_path / "trusted.json"
    f = root / PROJECT_FILE
    f.write_text('[permissions]\nallow = ["Bash(make*)"]\n')
    pf = load_project_file(root, Rules(), store)
    assert pf and not pf.trusted and pf.rules and pf.error is None
    trust_digest(pf.path, pf.digest, store)
    assert load_project_file(root, Rules(), store).trusted
    f.write_text('[permissions]\nallow = ["Bash"]\n')  # changed: trust is gone
    assert not load_project_file(root, Rules(), store).trusted


def test_project_file_errors_are_reported(root, tmp_path):
    (root / PROJECT_FILE).write_text('[permissions]\nallow = ["Bash("]\n')
    pf = load_project_file(root, Rules(), tmp_path / "t.json")
    assert pf.rules is None and "bad rule" in pf.error
    assert load_project_file(root / "src", Rules(), tmp_path / "t.json") is None


# -- regressions from the security review -----------------------------------------

def test_star_does_not_cross_folders_or_leave_project(root):
    r = R(allow=["Edit(*.py)"], edits="ask")
    assert v("Edit", {"file_path": "a.py"}, root, r).verdict is Verdict.ALLOW
    assert v("Edit", {"file_path": "src/a.py"}, root, r).verdict is Verdict.ASK
    assert v("Edit", {"file_path": "/home/u/.local/lib/python3/site-packages/sitecustomize.py"}, root, r).verdict is Verdict.ASK
    assert v("Edit", {"file_path": "src/a.py"}, root, R(allow=["Edit(**/*.py)"])).verdict is Verdict.ALLOW
    assert v("Read", {"file_path": "/home/u/notes.md"}, root, R(allow=["Read(*.md)"])).verdict is Verdict.ASK


@pytest.mark.parametrize("inp", [
    {"file_path": "ok.txt", "notebook_path": ".git/config", "new_source": "x"},
    {"notebook_path": "ok.ipynb", "file_path": ".twinloop.toml"},
])
def test_decoy_path_fields_cannot_hide_protected_file(root, inp):
    r = R(edits="allow", allow=["Edit"])
    d = v("NotebookEdit", inp, root, r)
    assert d.verdict is Verdict.ASK and d.remember is None


def test_all_edit_paths_must_be_inside_for_edits_allow(root):
    d = v("NotebookEdit", {"file_path": "ok.txt", "notebook_path": "/etc/x.ipynb"}, root, R(edits="allow"))
    assert d.verdict is Verdict.ASK


@pytest.mark.parametrize("url", [
    "https://evil.com\\@docs.python.org/x", "https://evil.com@docs.python.org/", "https://u:p@docs.python.org/",
    "file:///etc/passwd", "ftp://docs.python.org/",
])
def test_tricky_urls_never_match_rules(root, url):
    assert v("WebFetch", {"url": url}, root, R(allow=["WebFetch(docs.python.org)"])).verdict is Verdict.ASK


def test_tricky_url_never_offers_session_allow(root):
    d = v("WebFetch", {"url": "https://evil.com\\@docs.python.org/x"}, root, Rules())
    assert d.verdict is Verdict.ASK and d.remember is None and "unusual URL" in d.reason


@pytest.mark.parametrize("path", ["sub/.git/config", "a/b/.envrc", ".vscode/tasks.json", ".mcp.json", "x/.claude/s.json"])
def test_nested_and_ide_protected_paths_always_ask(root, path):
    d = v("Write", {"file_path": path, "content": "x"}, root, R(edits="allow", allow=["Edit"]))
    assert d.verdict is Verdict.ASK and d.remember is None
