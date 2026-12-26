"""`:config`: your editor on twinloop's own files. A line that is new after your editor closed is one you wrote, so it
counts without a question; whatever got into a file another way still asks at start."""

import io
import os
import stat

import pytest

from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import OUT, gate, read, sh  # noqa: F401
from tests.test_command_door import tool  # noqa: F401
from tests.test_folderdoor import home, lib  # noqa: F401
from tests.test_projectfile import HOST, opened, start, yours  # noqa: F401
from tests.test_ui import scripted
from twinloop import commanddoor, configfile, projectfile
from twinloop.engines.fake import FakeEngine
from twinloop.inputs import COMMANDS, SUBCOMMANDS, PlainInput
from twinloop.projectfile import PROJECT_FILE
from twinloop.rules import LOCAL_FILE
from twinloop.ui import Repl

pytestmark = needs_bwrap


@pytest.fixture
def edit(gate, log, tmp_path, monkeypatch):  # noqa: F811
    """Run `:config <which>` with an editor that writes these texts, one for each time it is opened. A text of None
    leaves the file as the editor found it. Gives what was on the screen."""
    monkeypatch.setenv("TWINLOOP_CONFIG", str(tmp_path / "user.toml"))
    folder = tmp_path / "editor"
    folder.mkdir()
    script = folder / "ed.sh"
    script.write_text(f'#!/bin/sh\ncd {folder}\nn=$(cat n)\necho $((n+1)) > n\ncp "$1" seen$n\npwd -P > cwd\n[ -f text$n ] && cp text$n "$1"\nexit 0\n')
    script.chmod(0o755)
    monkeypatch.setenv("EDITOR", str(script))
    monkeypatch.delenv("VISUAL", raising=False)

    async def go(which, *texts, lines=()):
        (folder / "n").write_text("0\n")
        for old in folder.glob("text*"):
            old.unlink()
        for n, text in enumerate(texts):
            if text is not None:
                (folder / f"text{n}").write_text(text)
        out = io.StringIO()
        ui = Repl(FakeEngine(gate, []), log, PlainInput(scripted(list(lines)), out), out, gate=gate)
        await ui.command(f":config {which}".strip())
        assert int((folder / "n").read_text()) == len(texts)  # opened as often as expected
        return out.getvalue()
    go.folder = folder
    return go


def doors(lib=None, tool=False, command=False, site=False, write=False):  # noqa: F811
    return "[doors]\n" + (f'folders = [{{ path = "{lib}"{", access = \"write\"" if write else ""} }}]\n' if lib else "") + (
        'tools = ["greet"]\n' if tool else "") + ('commands = ["greet a"]\n' if command else "") + (f'sites = ["{HOST}"]\n' if site else "")


async def test_what_you_write_opens_at_once(edit, gate, lib, tool):  # noqa: F811
    seen = await edit("", doors(lib, tool=True, command=True, site=True))
    assert "y yes" not in seen and seen.count("✓") == 4 and "4 new lines of yours count now" in seen
    assert [f.path for f in opened(gate)] == [str(lib)] and yours(gate) and commanddoor.listed(gate.project_root) == ["greet a"]
    assert gate.rules.sites == (HOST,)
    assert "ANSWER = 42" in (await read(gate, lib / "src/code.py")).text            # in the box without a restart
    ok, asked, text = await sh(gate, f"{OUT} greet a")
    assert ok and not asked and "1 words: a" in text
    assert (gate.project_root / LOCAL_FILE).read_text() == doors(lib, tool=True, command=True, site=True)


async def test_taking_a_line_out_closes_it(edit, gate, lib):  # noqa: F811
    await edit("", doors(lib))
    seen = await edit("", "# nothing\n")
    assert "closed, because .twinloop.local.toml doesn't ask for it any more" in seen and opened(gate) == []
    assert (await read(gate, lib / "src/code.py")).error


async def test_a_line_that_was_there_before_is_not_yours_by_that(edit, gate, lib, tool):  # noqa: F811
    """Planted, pulled or written by the agent: opening the editor and saving something else approves none of it."""
    (gate.project_root / LOCAL_FILE).write_text(doors(lib))
    seen = await edit("", doors(lib, tool=True))
    assert opened(gate) == [] and yours(gate)                                      # only the tool is new
    assert "1 thing .twinloop.local.toml asks for is not allowed yet: you're asked at the next start" in seen
    assert projectfile.answers(gate.project_root).keys() == {k for k in projectfile.answers(gate.project_root) if "greet" in k}


async def test_saving_without_a_change_does_nothing(edit, gate, lib):  # noqa: F811
    (gate.project_root / LOCAL_FILE).write_text(doors(lib))
    seen = await edit("", None)
    assert "nothing changed" in seen and opened(gate) == []


async def test_a_new_file_starts_with_examples_that_open_nothing(edit, gate):  # noqa: F811
    seen = await edit("", None)
    assert "nothing changed" in seen and not (gate.project_root / LOCAL_FILE).exists()
    shown = (edit.folder / "seen0").read_text()
    assert "# [doors]" in shown and all(line.startswith("#") or not line.strip() for line in shown.splitlines())
    for name, text in configfile.TEMPLATES.items():
        assert all(line.startswith("#") or not line.strip() for line in text.splitlines()), name
        body = "\n".join(line.removeprefix("# ").removeprefix("#") for line in text.splitlines()[2:])
        if name != configfile.USER:
            pf = projectfile.parsed(body.encode(), gate.project_root / name, gate.rules, name)
            assert not pf.error and not pf.door_error, (name, pf.error, pf.door_error)  # the examples are right


async def test_a_mistake_saves_nothing_and_you_can_go_on(edit, gate, lib):  # noqa: F811
    (gate.project_root / LOCAL_FILE).write_text("# old\n")
    seen = await edit("", "[doors\n", lines=[""])
    assert "can't be used like this" in seen and "nothing was saved" in seen and (gate.project_root / LOCAL_FILE).read_text() == "# old\n"
    seen = await edit("", "[doors]\nfolders = 3\n", doors(lib), lines=["e"])
    assert "folders must be a list" in seen and [f.path for f in opened(gate)] == [str(lib)]
    assert (edit.folder / "seen1").read_text() == "[doors]\nfolders = 3\n"         # your text, to go on with


async def test_the_shared_file_counts_for_you_and_still_asks_everyone_else(edit, gate, tool):  # noqa: F811
    seen = await edit("shared", doors(tool=True, site=True))
    assert seen.count("✓") == 2 and yours(gate) and gate.rules.sites == (HOST,)
    assert (gate.project_root / PROJECT_FILE).read_text() == doors(tool=True, site=True)
    said = projectfile.answers(gate.project_root)                                  # your yes is kept outside the project, as at start:
    assert len(said) == 2 and all(a.yes and a.file == PROJECT_FILE for a in said.values())  # nobody else gets it with the file


async def test_a_path_cant_be_shared(edit, gate, lib):  # noqa: F811
    seen = await edit("shared", doors(lib), lines=[""])
    assert "only a name can be shared" in seen and not (gate.project_root / PROJECT_FILE).exists()


async def test_a_no_from_before_goes_when_you_write_the_line_yourself(edit, start, gate, tool):  # noqa: F811
    await start(None, "n", local=doors(tool=True))
    assert not yours(gate)
    await edit("", "# out\n")
    await edit("", doors(tool=True))
    assert yours(gate)


async def test_rules_you_write_count_at_once(edit, gate):  # noqa: F811
    assert gate.rules.web == "docs"
    seen = await edit("", '[permissions]\nweb = "allow"\ndeny = ["Read(private/**)"]\n')
    assert gate.rules.web == "allow" and [str(r) for r in gate.rules.deny] == ["Read(private/**)"] and "y yes" not in seen
    await edit("", "# gone\n")
    assert gate.rules.web == "docs" and gate.rules.deny == ()


@pytest.mark.parametrize("how", ["link", "tracked"])
async def test_a_file_that_isnt_yours_alone_is_not_edited(edit, gate, tmp_path, how):  # noqa: F811
    import subprocess

    path = gate.project_root / LOCAL_FILE
    if how == "link":
        (tmp_path / "other.toml").write_text("")
        path.symlink_to(tmp_path / "other.toml")
    else:
        path.write_text("")
        subprocess.run(["git", "-C", str(gate.project_root), "add", "-f", LOCAL_FILE], check=True)
    seen = await edit("")
    assert ("a link" if how == "link" else "it's in git") in seen
    assert (tmp_path / "other.toml").read_text() == "" if how == "link" else True


async def test_it_is_written_as_a_file_of_yours_and_git_ignores_it(edit, gate, lib):  # noqa: F811
    seen = await edit("", doors(lib))
    path = gate.project_root / LOCAL_FILE
    assert stat.S_IMODE(os.lstat(path).st_mode) == 0o600 and "git ignores .twinloop.local.toml now" in seen
    assert not [n for n in os.listdir(gate.project_root) if n.endswith(".tmp")]


async def test_the_editor_doesnt_start_in_the_project(edit, gate):  # noqa: F811
    await edit("", None)
    assert (edit.folder / "cwd").read_text().strip() != str(gate.project_root)


async def test_the_user_file_is_checked_and_counts_from_the_next_start(edit, gate, tmp_path):  # noqa: F811
    seen = await edit("user", '[permissions]\nweb = "deny"\n')
    assert "applies from the next start" in seen and gate.rules.web == "docs" and "web" in (tmp_path / "user.toml").read_text()
    seen = await edit("user", "[box]\nmax_deletes = -1\n")
    assert "twinloop won't start with a mistake in this file" in seen


async def test_an_unknown_word_shows_the_three_files(edit, gate):  # noqa: F811
    seen = await edit("everything")
    assert ":config shared" in seen and ":config user" in seen


async def test_an_editor_that_fails_changes_nothing(edit, gate, monkeypatch):  # noqa: F811
    monkeypatch.setenv("EDITOR", "false")
    out = io.StringIO()
    await Repl(FakeEngine(gate, []), None, PlainInput(scripted([]), out), out, gate=gate).command(":config")
    assert "ended with an error" in out.getvalue() and not (gate.project_root / LOCAL_FILE).exists()


def test_it_is_in_the_help_and_completion():
    assert ":config" in COMMANDS and set(SUBCOMMANDS[":config"]) == {"shared", "user"}


# -- images for virtual machines, and KVM: only in your own file -----------------------------------


@pytest.fixture
def image(home):  # noqa: F811
    file = home / "vms" / "small.img"
    file.parent.mkdir()
    file.write_bytes(b"\0" * 510 + b"\x55\xaa" + b"\0" * 512)
    return file


def vms(gate):  # noqa: F811
    from twinloop import vmdoor

    return [(i.name, i.path, i.format) for i in vmdoor.listed(gate.shop.home, gate.project_root)]


async def test_an_image_you_write_is_registered_and_one_you_take_out_is_gone(edit, gate, image):  # noqa: F811
    seen = await edit("", f'[doors]\nimages = [{{ name = "small", path = "{image}" }}]\n')
    assert "✓" in seen and vms(gate) == [("small", str(image), "raw")]
    assert any(m.dst.endswith("/images/small") for m in gate.shop.plan()[0])
    await edit("", "# none\n")
    assert vms(gate) == [] and image.exists()


async def test_an_image_that_was_in_the_file_already_asks_at_start(start, gate, image):  # noqa: F811
    text = f'[doors]\nimages = [{{ name = "small", path = "{image}" }}]\n'
    seen = await start(None, "", local=text)
    assert "start virtual machines from your disk image" in seen and "the agent can read everything in the image" in seen and vms(gate) == []
    await start(None, "y", local=text)
    assert vms(gate) == [("small", str(image), "raw")]


@pytest.mark.parametrize("doors_text, why", [
    ('images = [{ name = "small", path = "vms/small.img" }]', "must be a full path"),
    ('images = [{ name = "small" }]', "expected { name"),
    ('images = "small"', "must be a list"),
    ('kvm = "yes"', "must be true or false"),
])
async def test_a_wrong_image_line_is_not_saved(edit, gate, doors_text, why):  # noqa: F811
    seen = await edit("", f"[doors]\n{doors_text}\n", lines=[""])
    assert why in seen and "nothing was saved" in seen


async def test_what_isnt_an_image_is_not_registered(edit, gate, home):  # noqa: F811
    (home / "notes.txt").write_text("hello")
    seen = await edit("", f'[doors]\nimages = [{{ name = "n", path = "{home}/notes.txt" }}]\n')
    assert "not opened" in seen and "not a disk image" in seen and vms(gate) == []


@pytest.mark.parametrize("line", ['images = [{ name = "small", path = "/x/small.img" }]', "kvm = true"])
async def test_images_and_kvm_cant_be_shared(edit, start, gate, line):  # noqa: F811
    seen = await edit("shared", f"[doors]\n{line}\n", lines=[""])
    assert "can't be shared" in seen and not (gate.project_root / PROJECT_FILE).exists()
    assert "can't be shared" in await start(f"[doors]\n{line}\n")                  # and one that came with the project opens nothing


async def test_kvm_is_a_line_of_its_own_with_its_risk(edit, start, gate, monkeypatch):  # noqa: F811
    from twinloop import vmdoor

    monkeypatch.setattr(vmdoor, "no_kvm", lambda: None)
    seen = await start(None, "", local="[doors]\nkvm = true\n")
    assert "with a bug in it, one could get out of the box" in seen and not vmdoor.kvm(gate.project_root)
    await edit("", "# off\n")
    await edit("", "[doors]\nkvm = true\n")
    assert vmdoor.kvm(gate.project_root)
    await edit("", "[doors]\nkvm = false\n")
    assert not vmdoor.kvm(gate.project_root)


async def test_no_kvm_on_this_computer_says_so(edit, gate, monkeypatch):  # noqa: F811
    from twinloop import vmdoor

    monkeypatch.setattr(vmdoor, "no_kvm", lambda: "there is no /dev/kvm on this computer")
    seen = await edit("", "[doors]\nkvm = true\n")
    assert "not opened" in seen and "there is no /dev/kvm" in seen and not vmdoor.kvm(gate.project_root)


# -- once: what you opened by command, before doors were lines in a file ---------------------------


async def moved(gate, log=None):  # noqa: F811
    from twinloop import projectdoors

    said = []
    done = await projectdoors.move(gate.project_root, gate, log, lambda text, err=False: said.append(text))
    return done, "\n".join(said)


async def test_what_you_opened_by_command_becomes_lines_and_stays_open(start, gate, lib, tool, image, home, monkeypatch):  # noqa: F811
    from twinloop import folderdoor, mcpdoor, sites, tooldoor, vmdoor

    project = gate.project_root
    folderdoor.open_(str(lib), home, project, True)
    tooldoor.add(str(tool.parent), home, project, everywhere=True)
    commanddoor.allow("greet a", home, project)
    mcpdoor.add("db", "greet serve", project)
    vmdoor.add("small", str(image), home, project)
    sites.add(HOST)                                                              # trusted in every project, as it was
    done, said = await moved(gate)
    assert len(done) == 6 and "6 things you opened by command are lines" in said and ":config edits it" in said
    text = (project / LOCAL_FILE).read_text()
    for part in (f'path = "{lib}"', 'access = "write"', f'path = "{tool.parent}"', '"greet a"', 'name = "db"', f'path = "{image}"', HOST):
        assert part in text, part
    seen = await start(None, local=text)                                         # the next start: nothing asks, nothing closes
    assert "y yes" not in seen and "closed" not in seen
    assert [f.path for f in opened(gate)] == [str(lib)] and yours(gate) == [str(tool.parent)] and gate.rules.sites == (HOST,)
    assert await moved(gate) == ([], "")                                         # once
    seen = await start(None, local="# all gone\n")                               # and now the file says what is open
    assert seen.count("closed, because") == 6
    assert opened(gate) == [] and yours(gate) == [] and commanddoor.listed(project) == [] and mcpdoor.listed(project) == [] and vms(gate) == []
    assert gate.rules.sites == () and sites.load() == (HOST,)                    # the old list for every project counts no more here


async def test_a_tool_you_took_out_stays_out(start, gate, home, monkeypatch):  # noqa: F811
    from twinloop import tooldoor

    auto = [t.path for t in tooldoor.listed(home, gate.project_root) if not t.yours]
    if not auto:
        pytest.skip("twinloop finds no tools of its own on this computer")
    tooldoor._save({str(gate.project_root): {"add": [], "remove": [auto[0]]}})   # as `:tools remove` left it
    done, _ = await moved(gate)
    assert done == [f"without the program {auto[0]}"]
    text = (gate.project_root / LOCAL_FILE).read_text()
    assert f'without_tools = ["{auto[0]}"]' in text
    await start(None, local=text)
    assert auto[0] not in [t.path for t in tooldoor.listed(home, gate.project_root)]
    await start(None, local="")                                                  # taking the line out brings it back
    assert auto[0] in [t.path for t in tooldoor.listed(home, gate.project_root)]


async def test_what_a_file_opened_is_not_written_twice(start, gate, tool):  # noqa: F811
    await start(doors(tool=True), "y")
    done, _ = await moved(gate)
    assert done == [] and not (gate.project_root / LOCAL_FILE).exists()


async def test_your_comments_stay_and_a_broken_file_is_left_alone(gate, lib, home):  # noqa: F811
    from twinloop import folderdoor

    path = gate.project_root / LOCAL_FILE
    folderdoor.open_(str(lib), home, gate.project_root)
    path.write_text("[doors\n")
    done, said = await moved(gate)
    assert done == [] and "couldn't be written" in said and "It stays open" in said and path.read_text() == "[doors\n"
    assert not projectfile.moved(gate.project_root) and [f.path for f in opened(gate)] == [str(lib)]
    path.write_text('# mine\n[doors]\ntools = ["rg"]  # fast\n')
    done, _ = await moved(gate)
    assert len(done) == 1 and path.read_text().startswith('# mine\n[doors]\ntools = ["rg"]  # fast\n') and str(lib) in path.read_text()


async def test_a_tool_by_its_path_in_your_own_file(edit, gate, tool):  # noqa: F811
    seen = await edit("", f'[doors]\ntools = ["{tool.parent}"]\n')
    assert "✓" in seen and yours(gate) == [str(tool.parent)]
    seen = await edit("shared", f'[doors]\ntools = ["{tool.parent}"]\n', lines=[""])
    assert "only a name can be shared" in seen


async def test_a_command_whose_program_changed_asks_again_at_start(edit, start, gate, tool):  # noqa: F811
    text = doors(command=True)
    await edit("", text)
    tool.write_text("#!/bin/sh\necho other\n")
    ok, asked, _ = await sh(gate, f"{OUT} greet a")
    assert asked                                                                 # your yes was for the program as it was
    seen = await start(None, "", local=text)
    assert "you said yes to this before, but its program changed since" in seen
    seen = await start(None, "y", local=text)
    ok, asked, said = await sh(gate, f"{OUT} greet a")
    assert ok and not asked and "other" in said
    assert "y yes" not in await start(None, local=text)


@pytest.mark.parametrize("old", [":open ~/x", ":close ~/x", ":tools add ~/x", ":allow ls", ":sites add a.org", ":vm kvm on"])
async def test_the_old_commands_say_where_it_is_now(gate, log, old):  # noqa: F811
    out = io.StringIO()
    await Repl(FakeEngine(gate, []), log, PlainInput(scripted([]), out), out, gate=gate).command(old)
    assert "is gone:" in out.getvalue() and ":config opens them in your editor" in out.getvalue()
    assert old.split()[0] not in COMMANDS
