"""Without a box, what a command prints goes to the model: one that could show
a file with passwords or keys asks."""

import pytest

from tests.helpers import git
from twinloop.policy import Verdict, decide
from twinloop.rules import Rules


@pytest.fixture
def proj(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    p = tmp_path / "proj"
    (p / "src").mkdir(parents=True)
    (p / "src/a.py").write_text("x = 1\n")
    (p / "keys").mkdir()
    (p / "keys/id_rsa").write_text("PRIVATE\n")
    (p / ".env").write_text("KEY=hunter2\n")
    (p / "alias").symlink_to(".env")
    (p / "k").symlink_to("keys")
    git(p, "init", "-q")
    return p


SHOWS = ["cat .env", "cat ./.env", "cat .en?", "cat .e*", "cat *", "cat .[e]nv", "cat {.env,x}", "cat .e''nv", 'cat ".env"', r"cat \.env",
         "head -n5 .env", "tail .env", "cat src/../.env", "cat alias", "cat keys/id_rsa", "cat k/id_rsa", "cat keys/*", "cat -- .env",
         "cat .env -", "grep -r KEY .", "grep -R KEY .", "grep KEY .env", "grep KEY *", "grep -n KEY src/a.py .env", "rg KEY", "rg --hidden KEY",
         "rg KEY keys", "grep -r '' keys", "grep -rn x", "grep -d recurse KEY .", "grep --directories=recurse KEY k",
         "grep -h '' src/a.py .env", "sort .env", "sort --files0-from=.env", "wc --files0-from=.env", "diff .env src/a.py", "cut -d= -f2 .env",
         "cat < .env", "ls && cat .env", "ls | cat .env", "sed -n p .env", "awk 1 .env", "cat ~+/.env", "cat $PWD/.env", "nl .env",
         "git diff --no-index /dev/null .env", "git diff --no-index src keys", "git grep --no-index KEY", "git grep --untracked KEY",
         "git grep --no-index KEY -- .env", "git blame --contents .env src/a.py", "git hash-object .env", "find . -name .env -exec cat {} +",
         "git grep -f .env x", "git log --pickaxe-regex -S x --output=y", "cut -b1- .env", "uniq .env", "file -f .env",
         "comm .env src/a.py", "od -c .env", "xxd .env", "strings .env", "base64 .env", "jq . .env", "tac .env", "rev .env", "column .env",
         "cat .ENV* .env", "grep -f.env src/a.py", "date -f .env", "cd keys && cat id_rsa", "cd keys; cat id_rsa", "du --files0-from=.env"]


@pytest.mark.parametrize("cmd", SHOWS)
def test_a_command_that_could_show_a_secret_asks(proj, cmd):
    assert decide("Bash", {"command": cmd}, proj, Rules()).verdict is Verdict.ASK


@pytest.mark.parametrize("cmd", ["cat src/a.py", "ls -la", "git status", "git log --oneline", "grep -n x src/a.py", "head -n 3 src/a.py",
                                 "grep -rn x src", "wc -l src/a.py", "find . -name '*.py'", "git diff"])
def test_ordinary_reading_does_not_ask(proj, cmd):
    d = decide("Bash", {"command": cmd}, proj, Rules())
    assert d.verdict is Verdict.ALLOW, d.reason


def test_the_question_is_gone_when_secrets_are_shown_or_committed(proj):
    assert decide("Bash", {"command": "cat .env"}, proj, Rules(secrets="show")).verdict is Verdict.ALLOW


@pytest.mark.parametrize("inp, verdict", [
    ({"pattern": "x", "type": "py"}, Verdict.ALLOW), ({"pattern": "x", "type": "py", "glob": ".env"}, Verdict.DENY),
    ({"pattern": "x", "type": "py", "glob": "*.env"}, Verdict.DENY), ({"pattern": "x", "glob": "*.{py,env}"}, Verdict.DENY),
    ({"pattern": "x", "glob": "*.py"}, Verdict.ALLOW), ({"pattern": "x"}, Verdict.DENY), ({"pattern": "x", "path": "src"}, Verdict.ALLOW),
    ({"pattern": "x", "path": "alias"}, Verdict.ASK), ({"pattern": "x", "path": "k"}, Verdict.DENY)])
@pytest.mark.parametrize("too_big", [False, True])
def test_searches(proj, monkeypatch, inp, verdict, too_big):
    if too_big:
        monkeypatch.setattr("twinloop.secretfiles.MAX_LOOKED", 0)
    got = decide("Grep", inp, proj, Rules()).verdict
    if too_big and "type" not in inp and inp.get("path") != "alias":
        assert got is Verdict.DENY
    else:
        assert got is verdict
