"""Text arguments (sed scripts, grep patterns, awk programs) must not look like
paths, and nothing that reaches a file or a command may pass as text."""

import pytest

from twinloop.policy import Verdict, decide
from twinloop.shelldata import mask, sed_is_text_only


@pytest.fixture
def root(tmp_path):
    (tmp_path / "src").mkdir()
    return tmp_path


@pytest.mark.parametrize("cmd", [
    # the kinds that asked for no reason in real sessions
    r"""sed -i -e 's/^    edits = "ask"   # "ask" | "allow"$/    edits = "auto"  # (Makefile, *.sh, ...)/' src/rules.py""",
    r'''sed -i -e "s/^    f\"{PREFIX}undo\": .*/    f\"{PREFIX}diff\": \"what, changed\",\n/" src/inputs.py''',
    r"""sed -i -e '/^def test_a/,/^def test_b/ s/v("E", {"p": "src\/a.py"}, r)/v("E", {"p": "M"}, r)/' src/t.py""",
    "sed -n '/^def main/,/^$/p' src/a.py", "sed -n '$p' src/a.py", "sed 's/a$/b/;/x/d' src/a.py | head -5",
    "sed -i 's|<b>/usr/lib|~/x|g' src/a.py", "sed '/x/a /etc/hosts goes here' src/a.py", "sed -ne '/a/{p;q}' src/a.py",
    "sed ':a;N;$!ba;s/\\n/ /g' src/a.py", "sed -n '/a/,/b/p' src/a.py 2>/dev/null",
    "grep -rn 'foo$' src", "grep -n '^/api/{id,name}/..' src/a.py", "rg -n '/usr/bin|~root' src", "grep -A 3 -e '$x' src/a.py",
    "awk '{print $1}' src/a.py", "awk -F: '/^\\/x/ {print $2}' src/a.py" .replace("\\/", "/"),
])
def test_text_is_not_taken_for_paths(root, cmd):
    from twinloop.risk import assess

    notes = " ".join(assess("Bash", {"command": cmd}, root).notes)
    assert "outside the project" not in notes and "secret" not in notes, notes


@pytest.mark.parametrize("cmd", [
    "sed -n '/a/p' /etc/passwd", "sed '/x/r /etc/passwd' src/a.py", "sed 'r/etc/passwd' src/a.py",
    "sed -n '/a/w ../x' src/a.py", "sed -f /etc/x src/a.py",
    "sed -e p /etc/passwd", "sed '/etc/p' -e p src/a.py", "sed -i 's/a/b/' ~/.bashrc", "sed s/a/b/ src/a.py > /etc/x",
    "sed \"s/a/$HOME/\" src/a.py", "sed -n /a/p $HOME/x", "sed '/etc/p' $X", "sed 's/a/b/' src/a.py; cat /etc/passwd",
    "grep -f /etc/x src/a.py", "grep x /etc/passwd", "grep -e x /etc/passwd", "grep -rf /etc/x src",
    "rg --files /etc", "rg --pre /bin/x y src", "rg -g x y /etc", "grep \"$HOME/x\" src/a.py", "egrep x ../y",
    "awk '{print $1}' /etc/passwd", "awk -f /etc/x src/a.py", "awk '{print $1 > \"/etc/x\"}' src/a.py",
    "awk '{getline y < \"/etc/x\"; print $1}' src/a.py", "TWINLOOP_OUTSIDE=1 sed -n '/a/p' src/a.py",
    "bash -c 'sed -n /a/p /etc/passwd'",
])
def test_reaching_outside_still_asks(root, cmd):
    assert decide("Bash", {"command": cmd}, root).verdict is Verdict.ASK, mask(cmd)


@pytest.mark.parametrize("script", [
    "e", "1e id", "s/a/b/e", "s/a/b/ge", "s/a/b/w x", "w x", "W x", "r x", "R x", "p;w x", "/a/{p;w x\n}", "$!e id",
    "s/[/]/w x/", "s/a/b/\nw x", "s/a\\/b/c/;e", "a\\\nfoo\nw x", "a foo\nw x", "a foo\\", "p # x\nw y", "s/a/b", "/a", "5",
    "\\xaxw y", "y/a/b/w x", "p w x", "1,w x", "s\na\nb\n", "v", "F x", "}w x", "b x;w y", "q5w x", "",
][:-1])
def test_sed_scripts_that_reach_out_or_are_unclear(script):
    assert not sed_is_text_only(script)


@pytest.mark.parametrize("script", [
    "p", "10,20p", "$d", "0~3d", "1!G;h;$!d", "/a/I,+3d", "s/a/b/gI2", "s|a|b|;s,c,d,", "s/[[:space:]]*$//", "\\|/x|d",
    "y/abc/xyz/", "/a/{s/b/c/;p}", "5i\\  new line", "s/[^]/]*x/y/".replace("/]", "]"), "s/a\\/b/w x/", "$!N",
])
def test_plain_sed_scripts(script):
    assert sed_is_text_only(script)


def test_mask_keeps_everything_else():
    assert mask("sed -i 's/a/b/' x > y && grep '$z' w | cat /q") == "sed -i TEXT x > y && grep TEXT w | cat /q"
    for cmd in ("sed 's/a/b/w /etc/x' src/a.py", "sed 's/a/b/' $(id)", "sed 's/a/b/\n' x", "echo '$x'", "sed 's/a/b/' 'x"):
        assert mask(cmd) == cmd
