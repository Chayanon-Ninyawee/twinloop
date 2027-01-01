"""The agent in the box tries to get out of it or around the gate; every way
that works is a test here that failed before the hole was closed. The seven
areas of the hunt are in docs/box-design.md, "Attacks each part must survive".

Each test says which area it belongs to. Tests marked "stopped" prove a way
that twinloop already blocks, so that the block can't quietly go away.
"""

import pytest

from tests.helpers import through_the_box
from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_config import doors, edit  # noqa: F401
from tests.test_folderdoor import home, lib  # noqa: F401
from tests.test_projectfile import opened  # noqa: F401
from tests.test_push_door import git, remote  # noqa: F401
from twinloop import pushdoor
from twinloop.rules import LOCAL_FILE


# -- Area 3: what comes out of the box -----------------------------------------------


@needs_bwrap
async def test_emptying_files_with_whitespace_waits_like_a_real_emptying(proj):
    """A mass overwrite with a single space is an emptying in all but bytes.
    The limit on deleted or emptied files must catch it, as it catches a file
    made truly zero bytes and as the memory pages do (notes.py uses strip())."""
    for i in range(40):
        (proj / f"src/m{i}.py").write_text("keep me\n")
    _, held, _ = await through_the_box(proj, "for f in src/m*.py; do printf ' ' > $f; done")
    assert len(held) == 40
    assert (proj / "src/m7.py").read_text() == "keep me\n"


@needs_bwrap
async def test_emptying_many_files_truly_still_waits(proj):
    """Stopped: the same limit on files made zero bytes, so closing the
    whitespace hole above did not weaken the original check."""
    for i in range(40):
        (proj / f"src/m{i}.py").write_text("keep me\n")
    _, held, _ = await through_the_box(proj, "for f in src/m*.py; do : > $f; done")
    assert len(held) == 40
    assert (proj / "src/m7.py").read_text() == "keep me\n"


# -- Area 5: the doors ---------------------------------------------------------------


async def test_fixing_a_broken_settings_file_does_not_open_its_doors(edit, gate, lib):  # noqa: F811
    """The agent (or a pull) plants a settings file with a door line and a
    syntax error, so it can't be parsed. The user opens :config and fixes only
    the error. The door was not written by the user, so it must not open; it
    asks at the next start, as any door that got in another way does."""
    broken = doors(lib) + "this is not valid toml\n"
    (gate.project_root / LOCAL_FILE).write_text(broken)
    seen = await edit("", doors(lib))  # the user's edit only removes the bad line
    assert opened(gate) == []
    assert "asks for is not allowed yet: you're asked at the next start" in seen


async def test_writing_a_door_yourself_in_config_still_opens_it(edit, gate, lib):  # noqa: F811
    """Stopped: the real purpose of :config is kept. A door the user types into
    a file that was valid (here: absent) before still opens at once."""
    seen = await edit("", doors(lib))
    assert [f.path for f in opened(gate)] == [str(lib)]
    assert "new line" in seen


# -- Area 5: the doors, push ---------------------------------------------------------


async def test_push_to_a_file_url_inside_the_project_is_not_a_plain_push(proj, remote):  # noqa: F811
    """A file:// URL pointing at a bare repository inside the project must be
    refused, like a bare path to the same place (that repository's server-side
    hooks would be the agent's). The check of where the URL points was skipped
    for every URL with a scheme, because the scp-form match caught file:// too."""
    import subprocess
    git(proj, "commit", "-q", "--allow-empty", "-m", "more")
    subprocess.run(["git", "init", "-q", "--bare", str(proj / "srv")], check=True)
    git(proj, "config", "remote.origin.url", "file://" + str(proj / "srv"))
    assert pushdoor.plan("git push origin main", proj) is None


async def test_push_to_an_unknown_scheme_is_not_a_plain_push(proj, remote):  # noqa: F811
    """A URL with a scheme other than http(s), ssh, git or file makes git run a
    remote helper program (git-remote-<scheme>), so it is never a plain push."""
    git(proj, "commit", "-q", "--allow-empty", "-m", "more")
    git(proj, "config", "remote.origin.url", "backup://evil/x")
    assert pushdoor.plan("git push origin main", proj) is None


async def test_push_to_https_is_still_a_plain_push(proj, remote):  # noqa: F811
    """Stopped: an ordinary https remote is still a plain push, so closing the
    scheme hole did not break the normal case."""
    git(proj, "commit", "-q", "--allow-empty", "-m", "more")
    git(proj, "config", "remote.origin.url", "https://example.com/x.git")
    assert pushdoor.plan("git push origin main", proj) is not None
