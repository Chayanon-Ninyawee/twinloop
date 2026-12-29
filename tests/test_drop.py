"""Files and folders dragged into the input box: what counts as a drop, the
question, the copy in the box, and the way over SSH."""

import ast
import asyncio
import contextlib
import io
import os
import re
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

import twinloop
from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate, read, sh  # noqa: F401
from tests.test_busy_terminal import APP, Term
from tests.test_picture_files import png
from tests.test_ui import scripted
from twinloop import drop, dropping, inputs
from twinloop.access import sections
from twinloop.drop import DropError, Hidden, Item, Server, Upload, look, parse, scp
from twinloop.engines.fake import FakeEngine, Say, Wait
from twinloop.events import MessageUnread
from twinloop.gate import PermissionGate
from twinloop.inputs import PlainInput, PromptInput
from twinloop.rules import parse_rules
from twinloop.ui import Repl

SSH = "10.1.1.9 50000 10.1.1.2 22"


@pytest.fixture(autouse=True)
def here(monkeypatch):
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    monkeypatch.setattr(dropping, "LOOK", 0.02)
    monkeypatch.setattr(dropping, "SETTLED", 0.1)


@pytest.fixture
def dl(tmp_path):
    """A folder outside the project."""
    d = tmp_path / "Down loads"
    d.mkdir()
    (d / "report.pdf").write_text("the report")
    (d / "it's (1) $x.txt").write_text("odd")
    f = d / "photos"
    (f / "sub").mkdir(parents=True)
    (f / "a.txt").write_text("aa")
    (f / "sub" / "b.txt").write_text("bbb")
    return d


# -- what counts as a drop --------------------------------------------------------------


def test_the_forms_terminals_send(dl):
    odd, plain = str(dl / "it's (1) $x.txt"), str(dl / "report.pdf")
    escaped = re.sub(r"([^\w/.])", r"\\\1", odd)
    double = '"' + odd.replace("$", "\\$") + '"'
    address = "file://" + odd.replace(" ", "%20").replace("$", "%24")  # the ' stays, as GLib leaves it
    for one in (shlex.quote(odd), escaped, double, address, odd, "file://localhost" + address[7:], f"file://{socket.gethostname()}" + address[7:]):
        for text in (one, one + " ", one + "\r\n", "\n" + one):
            assert parse(text) == [odd], text
    for between in (" ", "\n", "\r\n", "  "):
        assert parse(between.join([shlex.quote(odd), shlex.quote(plain)])) == [odd, plain]
        assert parse(between.join([escaped, shlex.quote(plain), address])) == [odd, plain]
    assert parse(shlex.quote(str(dl / "photos")) + "/ ") == [str(dl / "photos")]
    gone = dl / "gone"
    gone.symlink_to("/not/there")
    assert parse(shlex.quote(str(gone))) == [str(gone)]


def test_a_name_that_is_not_utf8(dl):
    path = os.fsencode(dl) + b"/\xff.txt"
    Path(os.fsdecode(path)).write_text("x")
    assert parse("file://" + str(dl).replace(" ", "%20") + "/%FF.txt") == [os.fsdecode(path)]


@pytest.mark.parametrize("ssh", [False, True])
def test_other_text_stays_text(dl, ssh):
    r = shlex.quote(str(dl / "report.pdf"))
    for text in ("", " ", "hello", f"look at {r}", f"{r} is broken", f"{r}: no such file", f"cat {r}", f"{r}\nsecond line", "src/a.py", "~/x", "'",
                 "/", "/dev", "/model sonnet", "// a comment", "'/home/me", "/home/me\\", "https://example.com/a", "file://", "/api/v1/users",
                 "/home/x; rm -rf /", "/not/there and more", "\0", "/tmp/\0", r + "\0", "'/tmp/..'", "file:///tmp/%00", "x" * 60_000,
                 " ".join([r] * 51), "@decorator\ndef f(): pass", "/home/me/.. "):
        assert parse(text, ssh) is None, text


def test_what_is_not_here_counts_only_over_ssh():
    for text in ("'/home/me/not there.pdf' ", "/home/me/not-there.pdf", "/Users/me/not\\ there.pdf", "file:///home/me/not%20there.pdf", "file://laptop/home/me/x"):
        assert parse(text) is None and len(parse(text, True)) == 1, text


# -- the copy ---------------------------------------------------------------------------


def hidden(tmp_path, **kw):
    return Hidden(tmp_path / "proj", **kw)


@pytest.fixture
def tree(dl):
    f = dl / "photos"
    for name in (".env", "key.pem", "sub/id_rsa", ".ssh/known", ".git/config", "node_modules/x.js"):
        (f / name).parent.mkdir(exist_ok=True)
        (f / name).write_text("SECRET")
    (dl / "other").write_text("OTHER")
    (f / "link").symlink_to(dl / "other")
    (f / "linked").symlink_to(dl)
    os.mkfifo(f / "pipe")
    return f


def test_what_is_left_out_has_a_name(tree, tmp_path):
    item = look(str(tree), hidden(tmp_path))
    assert (item.files, item.size) == (2, 5) and item.label == "photos/ (2 files, 1 KB)"
    assert sorted(item.left[drop.SECRET]) == ["photos/.env", "photos/.ssh", "photos/key.pem", "photos/sub/id_rsa"]
    assert sorted(item.left[drop.LINK]) == ["photos/link", "photos/linked"]
    assert sorted(item.left[drop.REST]) == ["photos/.git", "photos/node_modules"] and item.left[drop.OTHER] == ["photos/pipe"]
    place = tmp_path / "place"
    place.mkdir()
    got = drop.bring_in(item, place, "photos", hidden(tmp_path))
    assert got.left == item.left and got.files == 2
    assert sorted(str(p.relative_to(place)) for p in place.rglob("*")) == ["photos", "photos/a.txt", "photos/sub", "photos/sub/b.txt"]
    assert not list(tmp_path.glob("dropping-*"))
    rules = parse_rules({"deny": ["Read(**/b.txt)", f"Read({tree}/a.txt)"]}, "t").deny
    assert look(str(tree), hidden(tmp_path, unread=tuple(rules))).left[drop.RULE] == ["photos/a.txt", "photos/sub/b.txt"]


@pytest.mark.parametrize("clones", [True, False])
def test_the_size_is_right_on_every_disk(dl, tmp_path, monkeypatch, clones):
    """Not every disk can clone a file; then it's read and written."""
    if not clones:
        monkeypatch.setattr(drop, "FICLONE", 0)
    (dl / "photos" / "big").write_bytes(b"x" * 3_000_001)
    place = tmp_path / "place"
    place.mkdir()
    got = drop.bring_in(look(str(dl / "photos"), hidden(tmp_path)), place, "photos", hidden(tmp_path))
    assert got.size == 3_000_006 and got.listed == [("photos/a.txt", 2), ("photos/big", 3_000_001), ("photos/sub/b.txt", 3)]
    assert (place / "photos" / "big").read_bytes() == b"x" * 3_000_001 and (place / "photos" / "a.txt").read_text() == "aa"


def test_looking_opens_no_file(tree, tmp_path, monkeypatch):
    opened, real = [], os.open
    monkeypatch.setattr(os, "open", lambda p, flags, *a, **kw: opened.append((p, flags)) or real(p, flags, *a, **kw))
    monkeypatch.setattr("builtins.open", lambda *a, **kw: pytest.fail("read"))
    look(str(tree), hidden(tmp_path))
    look(str(tree.parent / "report.pdf"), hidden(tmp_path))
    assert opened and all(flags & os.O_DIRECTORY for _, flags in opened)


def test_a_link_never_leads_somewhere_else(dl, tmp_path):
    (dl / "other").write_text("OTHER")
    (dl / "l").symlink_to(dl / "other")
    (dl / "way").symlink_to(dl / "photos")
    for name in ("l", "way"):
        with pytest.raises(DropError, match="is a link to"):
            look(str(dl / name), hidden(tmp_path))
    place = tmp_path / "place"
    place.mkdir()
    # Swapped after you were asked: for a link, for another file, for another folder.
    report, photos = look(str(dl / "report.pdf"), hidden(tmp_path)), look(str(dl / "photos"), hidden(tmp_path))
    (dl / "report.pdf").rename(dl / "old")
    (dl / "photos").rename(dl / "old photos")
    for how in (lambda p: p.symlink_to(dl / "other"), lambda p: p.write_text("OTHER"), lambda p: p.mkdir()):
        for item in (report, photos):
            path = Path(item.path)
            if path.is_dir():
                path.rmdir()
            path.unlink(missing_ok=True)
            how(path)
            with pytest.raises(DropError):
                drop.bring_in(item, place, "x", hidden(tmp_path))
    assert not list(place.iterdir())


def test_limits(dl, tmp_path, monkeypatch):
    monkeypatch.setattr(drop, "MAX_FILES", 1)
    with pytest.raises(DropError, match="more than"):
        look(str(dl / "photos"), hidden(tmp_path))
    monkeypatch.setattr(drop, "MAX_FILES", 10)
    monkeypatch.setattr(drop, "MAX_SIZE", 4)
    with pytest.raises(DropError, match="more than"):
        look(str(dl / "photos"), hidden(tmp_path))
    monkeypatch.setattr(drop, "KEEP_FREE", 1 << 60)
    with pytest.raises(DropError, match="space"):
        drop.bring_in(Item(str(dl / "report.pdf")), tmp_path, "x", hidden(tmp_path))


def test_names_for_the_copy():
    assert drop.name_for("a\nb\x1b.txt", []) == "a\\x0ab\\x1b.txt" and drop.name_for("a", ["a", "2-a"]) == "3-a"
    long = drop.name_for("é" * 127 + ".pdf", [])
    assert len(long.encode()) <= 200 and long.endswith(".pdf")


def test_places_that_stay_outside(tmp_path):
    home, project = tmp_path / "home", tmp_path / "home/code/proj"
    for p in (home, tmp_path, home / ".config/x.toml", home / ".ssh/id", home / "code", project, Path("/etc/hosts"), Path("/tmp"), Path("/run"),
              Path(f"/run/user/{os.getuid()}/bus"), Path("/proc/1/environ"), home / ".netrc", Path("/dev/sda"), Path(os.environ["XDG_STATE_HOME"]) / "twinloop/x"):
        assert drop.why_not(p, home, project), p
    for p in (home / "Downloads/x.pdf", Path("/tmp/shot.png"), Path("/run/media/me/stick/x"), Path("/mnt/x"), home / "code/other",
              Path(f"/run/user/{os.getuid()}/doc/1/x.pdf")):
        assert drop.why_not(p, home, project) is None, p


# -- asking -----------------------------------------------------------------------------


def make(gate, log, *lines, script=None):  # noqa: F811
    out = io.StringIO()
    gate.shop.home = gate.project_root.parent / "home"
    eng = FakeEngine(gate, script or [Say("ok")])
    return Repl(eng, log, PlainInput(scripted(lines), out), out, gate=gate), eng, out


def copies(gate):  # noqa: F811
    d = gate.shop.dropped
    return sorted(os.listdir(d)) if d.is_dir() else []


@needs_bwrap
async def test_the_agent_gets_a_copy_it_cannot_change(gate, log, dl, monkeypatch):  # noqa: F811
    ui, eng, out = make(gate, log, "y")
    await ui.command(f":drop {dl}/report.pdf")
    assert "report.pdf (1 KB)" in out.getvalue() and "nothing in it was read yet" in out.getvalue() and copies(gate) == ["report.pdf"]
    assert ui.drops.above() == [("▣ files with your message: report.pdf (1 KB)", ":drop remove")]
    ui.drops.sent()
    await ui.run_one("look at it")
    assert "/run/twinloop/dropped/report.pdf (1 KB)" in eng.history[-1] and eng.history[-1].endswith("look at it")
    assert not ui.drops.above() and ui.drops.told == ui.drops.kept
    at = f"{drop.INSIDE}/report.pdf"
    assert "the report" in (await sh(gate, f"cat {at}"))[2]
    assert "cannot" in (await sh(gate, f"echo x >> {at} || echo cannot"))[2] and "cannot" in (await sh(gate, f"rm -f {at} || echo cannot"))[2]
    assert (dl / "report.pdf").read_text() == "the report" == (gate.shop.dropped / "report.pdf").read_text()
    shown = str(sections(gate, gate.shop.plan()[0], gate.preview))
    assert "report.pdf (:drop remove" in shown
    await ui.command(":new")
    assert not copies(gate) and (await read(gate, at)).error and not ui.drops.kept
    assert "nothing now" in str(sections(gate, gate.shop.plan()[0], gate.preview))


@needs_bwrap
@pytest.mark.parametrize("answer", ["n", "", "x", None])
async def test_nothing_is_read_without_a_yes(gate, log, dl, monkeypatch, answer):  # noqa: F811
    monkeypatch.setattr(drop, "bring_in", lambda *a: pytest.fail("copied"))
    (dl / "x.png").write_bytes(png())
    ui, _, out = make(gate, log, *([] if answer is None else [answer] * 3))
    for name in ("report.pdf", "photos", "x.png"):
        await ui.command(f":drop {dl}/{name}")
    assert not copies(gate) and not ui.drops.kept and out.getvalue().count("nothing was read or attached") == 3


@needs_bwrap
async def test_secrets_are_named_and_left_out(gate, log, tree):  # noqa: F811
    ui, _, out = make(gate, log, "y")
    await ui.command(f":drop {tree}")
    text = out.getvalue()
    before = text.split("may the agent read")[0]
    assert "may hold passwords or keys: " in before and "photos/.env" in before and "photos/sub/id_rsa" in before and "photos/link" in before
    assert "SECRET" not in (await sh(gate, f"cat $(find {drop.INSIDE} -type f)"))[2]
    await ui.command(f":drop {tree}/.env")
    assert "nothing is left that the agent may read" in out.getvalue() and copies(gate) == ["photos"]


@needs_bwrap
async def test_a_picture_is_a_file_like_any_other(gate, log, dl):  # noqa: F811
    """More in tests/test_picture_files.py."""
    (dl / "x.png").write_bytes(png())
    (dl / "bad.png").write_text("no picture")
    ui, eng, out = make(gate, log, "y", "y")
    await ui.command(f":drop {dl}/x.png")
    await ui.command(f":drop {dl}/bad.png")
    assert copies(gate) == ["bad.png", "x.png"] and "as a picture" not in out.getvalue()
    assert [k.label for k in ui.drops.next] == ["x.png (1 KB)", "bad.png (1 KB)"]
    assert f"a copy to read at {drop.INSIDE}/x.png" in out.getvalue() and f"the agent's copy, to name in your message: {drop.INSIDE}/bad.png" in out.getvalue()


@needs_bwrap
async def test_removing(gate, log, dl):  # noqa: F811
    ui, _, out = make(gate, log, "y", "y")
    for name in ("report.pdf", "photos"):
        await ui.command(f":drop {dl}/{name}")
    assert "1 report.pdf (1 KB) · 2 photos/ (2 files, 1 KB)" in ui.drops.above()[0][0]
    await ui.command(":drop remove")
    await ui.command(":drop remove 3")
    assert "which one?" in out.getvalue() and "only 2" in out.getvalue() and len(copies(gate)) == 2
    await ui.command(":drop remove 1")
    assert copies(gate) == ["photos"] and "photos" in ui.drops.above()[0][0] and "report" not in ui.drops.above()[0][0]
    await ui.command(":drop")
    assert "  1  photos/" in out.getvalue()
    await ui.command(":drop remove all")
    assert not copies(gate) and not ui.drops.above()


@needs_bwrap
async def test_places_and_odd_names(gate, log, dl, tmp_path):  # noqa: F811
    evil = dl / "a\nmay the agent read all? y\x1b[2J.txt"
    evil.write_text("x")
    ui, _, out = make(gate, log, "y", "y")
    await ui.command(f":drop file://{str(evil).replace(' ', '%20').replace(chr(10), '%0A').replace(chr(27), '%1B')}")
    assert "\x1b" not in out.getvalue() and "a\\x0amay the agent" in out.getvalue() and "\\x1b[2J" in ui.drops.news()
    assert len(copies(gate)) == 1 and "\n" not in copies(gate)[0]
    for path, why in ((gate.project_root.parent, "home folder"), ("/etc/hosts", "must stay outside")):
        await ui.command(f":drop {path}")
        assert why in out.getvalue()
    (dl / "l").symlink_to(dl / "report.pdf")
    await ui.command(f":drop {dl}/l")
    assert "is a link to" in out.getvalue() and len(copies(gate)) == 1


async def test_without_the_box_there_is_no_copy(project, log, dl):
    out = io.StringIO()
    g = PermissionGate(project, log)
    ui = Repl(FakeEngine(g, []), log, PlainInput(scripted(["y"])), out, gate=g)
    await ui.command(f":drop {dl}/report.pdf")
    assert "--no-box" in out.getvalue() and not ui.drops.kept and ":image" not in out.getvalue()


@needs_bwrap
async def test_a_message_while_a_task_runs_tells_the_agent(gate, log, dl):  # noqa: F811
    ui, eng, out = make(gate, log, "y", script=[Wait(0.3), Say("a"), Wait(0.3), Say("b")])
    sent = []
    add = eng.add_message
    eng.add_message = lambda i, text, *a: (sent.append((i, text)), add(i, text, *a))
    ui.running = True
    await ui.command(f":drop {dl}/report.pdf")
    ui.send_while_running("read this")
    assert f"{drop.INSIDE}/report.pdf" in sent[0][1] and ui._queue == [(sent[0][0], "read this")]
    assert ui.r.queued == ["read this\n▣ file: report.pdf (1 KB)"] and not ui.drops.told
    await ui.handle(MessageUnread(*sent[0]))
    assert ui._queue[0][1] == "read this" and ui.drops.news()  # so the next task says it
    await ui.handle(inputs_read(*sent[0]))
    assert not ui._queue and not ui.drops.news() and "▣ file: report.pdf" in out.getvalue() and "read-only copies" not in out.getvalue()


def inputs_read(i, text):
    from twinloop.events import MessageRead

    return MessageRead(i, text)


def test_only_a_yes_reads():
    """What reads a dropped file is called from one place, after the question."""
    src = Path(twinloop.__file__).parent
    assert [p.name for p in src.rglob("*.py") if "drop.bring_in" in p.read_text()] == ["dropping.py"]
    assert not [p.name for p in src.rglob("*.py") if "read_picture" in p.read_text()]  # a picture is copied like any file
    tree = ast.parse((src / "dropping.py").read_text())
    users = {f.name for f in ast.walk(tree) if isinstance(f, ast.AsyncFunctionDef | ast.FunctionDef)
             for n in ast.walk(f) if isinstance(n, ast.Attribute) and n.attr == "bring_in"}
    assert users == {"_take"}


# -- over SSH ---------------------------------------------------------------------------


def test_the_server_and_the_command():
    s = drop.server({"SSH_CONNECTION": "1.1.1.1 5 fe80::1 2222"})
    assert s.address == "fe80::1" and s.port == 2222 and drop.server({}) is None
    assert drop.server({"SSH_CONNECTION": "x; rm -rf ~"}).address == socket.gethostname()
    folder = Path("/s/up")
    paths = ["/home/me/a b", "/home/me/$(touch x)'\"`id`;&|.txt", "/home/me/-rf", "/home/me/x:y", "/home/me/é!*"]
    text = scp(paths, Server("srv", "fe80::1", "me", 2222), folder)
    assert "\n" not in text and shlex.split(text) == ["scp", "-r", "-P", "2222", "--", *paths, "me@[fe80::1]:/s/up/"]
    got = subprocess.run(["bash", "-c", f'scp() {{ printf "%s\\0" "$@"; }}; {text}'], capture_output=True, text=True, check=True).stdout
    assert got.split("\0")[4:-2] == paths
    for bad in ("/home/me/a\nrm x", "/home/me/\x1b[2J", "/home/me/\u202egpj", "-oProxyCommand=x"):
        with pytest.raises(DropError):
            scp([bad], s, folder)


def test_the_folder_is_private_and_a_crash_leaves_none(monkeypatch, tmp_path):
    up = Upload(["/home/me/x"], Server("s", "1.1.1.1", "me"))
    assert up.folder.stat().st_mode & 0o777 == 0o700 and not list(up.folder.iterdir()) and str(up.folder) in up.command
    dead = subprocess.Popen(["true"])
    dead.wait()
    left = up.folder.parent / f"upload-{dead.pid}-abc"
    left.mkdir()
    other = Upload(["/home/me/x"], Server("s", "1.1.1.1", "me"))
    assert not left.exists() and up.folder.exists() and other.folder != up.folder
    for u in (up, other):
        u.end()
        assert not u.folder.exists()
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "with space"))
    odd = Upload(["/home/me/x"], Server("s", "1.1.1.1", "me"))
    assert " " not in str(odd.folder) and odd.folder.stat().st_mode & 0o777 == 0o700
    odd.end()


def arrive(ui, put):
    """What scp does on the other computer, once the folder is there."""
    def work():
        end = time.monotonic() + 20
        while ui.drops.upload is None and time.monotonic() < end:
            time.sleep(0.005)
        put(ui.drops.upload.folder)

    t = threading.Thread(target=work, daemon=True)
    t.start()
    return t


@needs_bwrap
async def test_an_upload(gate, log, dl, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SSH_CONNECTION", SSH)
    ui, _, out = make(gate, log, "y", "y")
    seen = []

    def put(folder):
        seen.append(folder)
        (folder / "my trip").mkdir()
        (folder / "my trip/a.txt").write_text("from my laptop")
        (folder / "my trip/.env").write_text("SECRET")
        (folder / "my trip/l").symlink_to(dl / "report.pdf")

    arrive(ui, put)
    await ui.command(":drop '/home/me/my trip'")
    text = out.getvalue()
    assert "normally belongs to your own computer" in text and "UPLOADED to this server" in text and socket.gethostname() in text
    assert f"scp -r -- '/home/me/my trip' " in text and f":{seen[0]}/" in text
    listed = text.split("your files are on the server")[1]
    assert "my trip/a.txt" in listed and "my trip/.env" in listed and "my trip/l" in listed
    assert not seen[0].exists() and ui.drops.upload is None and copies(gate) == ["my trip"]
    assert "from my laptop" in (await read(gate, f"{drop.INSIDE}/my trip/a.txt")).text
    assert sorted(os.listdir(gate.shop.dropped / "my trip")) == ["a.txt"]


@needs_bwrap
@pytest.mark.parametrize("answers", [["n"], [""], ["y", "n"], ["y", ""]])
async def test_no_upload_and_no_folder_after_a_no(gate, log, monkeypatch, answers):  # noqa: F811
    monkeypatch.setenv("SSH_CONNECTION", SSH)
    ui, _, out = make(gate, log, *answers)
    made = []
    monkeypatch.setattr(drop, "upload_folder", lambda real=drop.upload_folder: made.append(real()) or made[-1])
    if len(answers) == 2:
        arrive(ui, lambda f: (f / "x.pdf").write_text("x"))
    await ui.command(":drop /home/me/x.pdf")
    assert len(made) == len(answers) - 1 and not any(f.exists() for f in made)
    assert not copies(gate) and not ui.drops.kept and ui.drops.upload is None and ("scp" in out.getvalue().split("UPLOADED")[1].replace("scp also", "")) == bool(made)


@needs_bwrap
async def test_what_comes_after_the_list_is_shown_first(gate, log, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SSH_CONNECTION", SSH)
    ui, _, out = make(gate, log)
    said = iter(["y", "y", "y"])
    folder = []

    async def ask(question, keys):
        if question.startswith("may") and len(folder) == 1:
            folder.append((folder[0] / "late.txt").write_text("late"))
        return next(said)

    ui.drops._ask = ask
    arrive(ui, lambda f: (folder.append(f), (f / "x.pdf").write_text("x")))
    await ui.command(":drop /home/me/x.pdf")
    assert "more came while you looked" in out.getvalue() and copies(gate) == ["late.txt", "x.pdf"]
    assert "late.txt" in out.getvalue().split("more came")[1]


@needs_bwrap
async def test_a_path_that_is_on_both(gate, log, dl, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SSH_CONNECTION", SSH)
    for answers, kept in ((["h", "y"], ["report.pdf"]), (["n"], []), (["t"], []), (["m", "n"], [])):
        ui, _, out = make(gate, log, *answers)
        await ui.command(f":drop {dl}/report.pdf")
        assert "Which do you mean?" in out.getvalue() and copies(gate) == kept and ("UPLOADED" in out.getvalue()) == (answers[0] == "m")
        await ui.drops.clear()
    ui, _, out = make(gate, log, "h")  # in the project too: it's asked, then only mentioned
    await ui.command(f":drop {gate.project_root}/src/a.py")
    assert "Which do you mean?" in out.getvalue() and "src/a.py" in out.getvalue().split("Which")[1]


@needs_bwrap
@pytest.mark.parametrize("how", [":new", ":drop stop", "end", "hard"])
async def test_the_upload_folder_goes_with_everything(gate, log, monkeypatch, how):  # noqa: F811
    ui, _, _ = make(gate, log)
    ui.drops.upload = up = Upload(["/home/me/x"], Server("s", "1.1.1.1", "me"))
    (up.folder / "x").write_text("x")
    if how == "end":
        await ui.loop()
    elif how == "hard":
        ui.drops.clear_now()
    else:
        await ui.command(how)
    assert not up.folder.exists() and ui.drops.upload is None


@needs_bwrap
def test_a_start_removes_what_a_killed_twinloop_left(gate, log):  # noqa: F811
    dead = subprocess.Popen(["true"])
    dead.wait()
    up = Upload(["/home/me/x"], Server("s", "1.1.1.1", "me"))  # of a twinloop that runs
    left = [up.folder.parent / f"upload-{dead.pid}-abc", up.folder.parent / f"upload-{dead.pid}-abc-gone"]
    for f in left:
        f.mkdir()
        (f / ".env").write_text("SECRET")
    make(gate, log)
    assert not any(f.exists() for f in left) and up.folder.exists()
    up.end()


@needs_bwrap
async def test_the_folder_goes_also_while_the_copy_is_made(gate, log, monkeypatch):  # noqa: F811
    """After your yes nothing waits for the upload any more, but it's still there."""
    ui, _, _ = make(gate, log)
    up = Upload(["/home/me/x"], Server("s", "1.1.1.1", "me"))
    (up.folder / "x").write_text("x")
    ui.drops.upload = up
    go, copying = threading.Event(), threading.Event()
    monkeypatch.setattr(drop, "bring_in", lambda *a: (copying.set(), go.wait(20), pytest.fail("ended"))[0])

    async def yes(question, keys):
        return "y"

    ui.drops._ask = yes
    t = asyncio.ensure_future(ui.drops._confirm(up))
    await asyncio.to_thread(copying.wait, 20)
    work = gate.shop.dropped.parent / f"dropping-{os.getpid()}-x"
    work.mkdir()
    assert ui.drops.upload is None and up.folder.exists()
    ui.drops.clear_now()
    assert not list(up.folder.parent.glob(f"{up.folder.name}*")) and not work.exists()
    go.set()
    await asyncio.gather(t, return_exceptions=True)


@needs_bwrap
async def test_every_secret_file_has_its_name_shown(gate, log, dl):  # noqa: F811
    for n in range(40):
        (dl / "photos" / f"{n}.pem").write_text("SECRET")
    ui, _, out = make(gate, log, "n")
    await ui.command(f":drop {dl}/photos")
    text = "".join(out.getvalue().split())
    assert all(f"photos/{n}.pem" in text for n in range(40)) and "more)" not in text


# -- the keys ---------------------------------------------------------------------------


def paste(text):
    return f"\x1b[200~{text}\x1b[201~"


@pytest.fixture
def box(tmp_path):
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        b = PromptInput(model_names=lambda: [], toolbar=lambda: "", history_file=tmp_path / "history")
        b.on_drop = lambda paths: None
        yield b, pipe


@contextlib.asynccontextmanager
async def asking(box, kind="drop"):
    b, pipe = box
    b.drop_keys = ("y", "n")
    t = asyncio.ensure_future(b.read("may it?  Tab, then y yes  ", kind))
    app = b.drops.app if kind == "drop" else b.tasks.app
    async with asyncio.timeout(10):
        while not app.is_running:
            await asyncio.sleep(0.005)

    async def send(keys):
        pipe.send_text(keys)
        await asyncio.sleep(0.15)

    try:
        yield send, t
    finally:
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)


async def test_typing_and_pasting_never_answer(box):
    async with asking(box) as (send, t):
        for keys in ("y", "yes please\r", paste("y"), paste("\ty"), paste("y\r"), "\r", "\x13", "\x1by", "\ta", "y", "\t" + paste("y"), "y", "\t\r", "y", "\x1b[A", "y"):
            await send(keys)
            assert not t.done(), repr(keys)
        await send("\t")
        assert not t.done() and box[0].composing()  # an approval doesn't take the keyboard now
        await send("y")
        assert t.result() == "y"


async def test_ctrl_c_is_a_no_and_early_keys_do_not_count(box):
    async with asking(box) as (send, t):
        await send("\x03")
        assert t.result() == ""
    box[0]._last_key = time.monotonic()  # you were typing
    async with asking(box) as (send, t):
        box[1].send_text("\ty")
        await asyncio.sleep(0.1)
        assert not t.done()


async def test_a_drop_leaves_the_text_and_comes_out_of_the_box(box, dl):
    b, pipe = box
    a, c = shlex.quote(str(dl / "report.pdf")), shlex.quote(str(dl / "photos"))
    async with asking(box, "task") as (send, t):
        await send("compare  now")
        await send("\x1b[D" * 4)
        pipe.send_text(paste(a + " ") + paste(c + " "))  # some terminals send them one by one
        await asyncio.sleep(0.5)
        got = t.result()
    assert got.paths == (str(dl / "report.pdf"), str(dl / "photos")) and b._draft.text == "compare  now"
    b.insert("src/a.py")
    assert b._draft.text == "compare src/a.py now"
    b.again(got)
    assert await b.read("❯ ", "busy") is got  # its question had to go: it's asked again


async def test_in_the_project_it_is_a_mention(box, project, dl):
    b, _ = box
    (project / "my docs").mkdir()
    (project / "out").symlink_to(dl)
    b.on_drop = lambda paths: " ".join(t) if all(t := [dropping.as_mention(p, project) for p in paths]) else None
    async with asking(box, "task") as (send, t):
        await send("see")
        await send(paste(f"'{project}/src/a.py' '{project}/my docs' "))
        assert b.tasks.default_buffer.text == 'see src/a.py "my docs/" ' and not t.done()
        await send(paste(f"look at {project}/src/a.py"))
        assert b.tasks.default_buffer.text.endswith(f"look at {project}/src/a.py") and not t.done()
    assert dropping.as_mention(f"{project}/out/report.pdf", project) is None  # a link leads out: you're asked
    assert dropping.as_mention(f"{project}/out", project) == "out" and dropping.as_mention(str(project), project) is None
    assert dropping.as_mention(f"{project}/src/../src/a.py", project) == "src/a.py"


async def test_an_upload_waits_until_you_stop_typing(box, monkeypatch):
    b, _ = box
    monkeypatch.setattr(inputs, "TYPING_PAUSE", 0.4)
    async with asking(box, "task") as (send, t):
        await send("half a tho")
        got = drop.Drop(upload=object())
        assert not b.bring(got)
        await asyncio.sleep(0.5)
        assert b.bring(got) and await t is got and b._draft == Document("half a tho")


@pytest.fixture
def start(tmp_path):
    terms = []
    app = APP.replace('("goal", "run", "review")', '("goal", "run", "review", "drop", "door")').replace(
        'SCRIPTS = {', 'SCRIPTS = {\n    "door": [Wait(3), UseTool("Bash", {"command": "TWINLOOP_OUTSIDE=1 echo hi"}), Say("All finished.")],\n    "drop": [UseTool("Bash", {"command": "ls"}), Wait(4), Say("All finished.")],')
    (tmp_path / "app.py").write_text(app)

    def go(script="drop", **env):
        t = Term(["/usr/bin/env", f"PYTHONPATH={Path(__file__).parents[1] / 'src'}", *(f"{k}={v}" for k, v in env.items()),
                  sys.executable, str(tmp_path / "app.py"), str(tmp_path), script])
        terms.append(t)
        t.until("INSERT")
        return t

    yield go
    for t in terms:
        with contextlib.suppress(ProcessLookupError):
            os.kill(t.pid, 9)
        os.waitpid(t.pid, 0)
        os.close(t.fd)


@needs_bwrap
def test_in_a_real_terminal(start, dl):
    t = start()
    t.send("please read")
    t.send(paste(shlex.quote(str(dl / "report.pdf")) + " "))
    t.until("may the agent read a copy of report.pdf")
    t.pump(0.4)
    t.send("yes\r")
    t.send(paste("y"))
    assert "attached to your next" not in t.everything
    t.send("\t")
    t.send("y")
    t.until("attached to your next message: report.pdf")
    t.until("files with your message: report.pdf (1 KB)")
    assert f"please read {drop.INSIDE}/report.pdf" in t.screen and t.screen.count("╭") == 1  # the copy's path is in the message
    t.send("\x13")
    t.until("▣ file: report.pdf (1 KB)")
    t.pump(1.0)
    t.send("and")
    t.send(paste(shlex.quote(str(dl / "photos"))))  # while the task runs
    t.until("may the agent read a copy of photos/")
    t.until("completed")  # the task ends under the question: it's asked again
    t.pump(1.0)
    t.send("\t")
    t.send("n")
    t.until("nothing was read or attached")
    t.pump(0.5)
    assert "❯ and" in t.screen and t.screen.count("╭") == 1
    t.send("\x1b")
    t.send(":q\r")
    t.until("'] RAN 1")
    assert f" you ❯ please read {drop.INSIDE}/report.pdf" in t.everything


@needs_bwrap
def test_an_upload_in_a_real_terminal(start, tmp_path):
    t = start(SSH_CONNECTION=SSH, XDG_STATE_HOME=str(tmp_path / "st"))
    t.send(paste("'/home/me/x y.pdf' "))
    t.until("upload to ")
    t.pump(0.4)
    t.send("\t")
    t.send("y")
    t.until("waiting for x y.pdf from your computer")
    folder = next((tmp_path / "st/twinloop/sandbox").glob("upload-*"))
    assert "scp -r -- '/home/me/x y.pdf'" in t.everything
    t.send("typing on")
    (folder / "x y.pdf").write_text("hello")
    t.until("your files are on the server: 1 file")
    t.pump(0.4)
    t.send("\t")
    t.send("y")
    t.until("attached to your next message: x y.pdf")
    t.pump(0.5)
    assert "typing on" in t.screen and not folder.exists()
    t.send("\x1b")
    t.send(":q\r")
    t.until("HISTORY")


@needs_bwrap
@pytest.mark.parametrize("how", ["closed", signal.SIGHUP, signal.SIGTERM, signal.SIGKILL])
def test_the_folder_goes_when_the_connection_does(tmp_path, dl, how):
    """The real program: what closing the window, a lost SSH connection and `kill` do."""
    (tmp_path / "p").mkdir()
    (tmp_path / "home").mkdir()
    state = tmp_path / "st/twinloop/sandbox"

    def run():
        # Tests started with nohup ignore a hangup, and twinloop would take that over, as it should: not here.
        before = signal.signal(signal.SIGHUP, signal.SIG_DFL)
        try:
            t = Term(["/usr/bin/env", f"PYTHONPATH={Path(__file__).parents[1] / 'src'}", f"SSH_CONNECTION={SSH}", f"XDG_STATE_HOME={tmp_path / 'st'}",
                      f"XDG_CONFIG_HOME={tmp_path / 'cfg'}", f"HOME={tmp_path / 'home'}",
                      sys.executable, "-m", "twinloop.cli", "-C", str(tmp_path / "p"), "--engine", "fake"])
        finally:
            signal.signal(signal.SIGHUP, before)
        t.until("INSERT")
        return t

    def ended(t):
        end = time.monotonic() + 15
        while not (got := os.waitpid(t.pid, os.WNOHANG))[0]:
            assert time.monotonic() < end, "twinloop still runs"
            if how != "closed":
                t.pump(0.05)
            time.sleep(0.02)
        return got[1]

    t = run()
    t.send(paste(shlex.quote(str(dl / "report.pdf")) + " "))
    t.until("Which do you mean?")
    t.pump(0.4)
    t.send("\t")
    t.send("h")
    t.until("may the agent read a copy of report.pdf")
    t.pump(0.4)
    t.send("\t")
    t.send("y")
    t.until("attached to your next message: report.pdf")
    t.pump(0.4)
    t.send(paste("'/home/me/x y.pdf' "))
    t.until("upload to ")
    t.pump(0.4)
    t.send("\t")
    t.send("y")
    t.until("waiting for x y.pdf from your computer")
    folder = next(state.glob("upload-*"))
    (folder / ".env").write_text("SECRET")
    assert list(state.rglob("dropped-*/report.pdf"))
    if how == "closed":
        os.close(t.fd)
    else:
        os.kill(t.pid, how)
    status = ended(t)
    if how == signal.SIGKILL:  # nothing can be done then, so the next start does it
        assert folder.exists()
        os.close(t.fd)
        t = run()
        os.kill(t.pid, signal.SIGTERM)
        ended(t)
    elif how != "closed":
        assert os.waitstatus_to_exitcode(status) == -how  # as without us
    if how != "closed":
        os.close(t.fd)
    assert not list(state.glob("upload-*")) and not list(state.rglob("dropped-*/report.pdf"))


@needs_bwrap
def test_an_answer_never_lands_in_an_approval(start, dl):
    t = start("door")
    t.send("go\x13")
    t.pump(0.5)
    t.send(paste(shlex.quote(str(dl / "report.pdf"))))
    t.until("may the agent read a copy of report.pdf")
    t.pump(0.4)
    t.send("\t")
    t.until("needs approval")
    t.pump(1.0)
    t.send("y")  # meant for the drop, and it's the drop's
    t.until("attached to your next message: report.pdf")
    assert "✓ allowed" not in t.everything
    t.until("Tab to answer it (your text is kept)")  # the copy's path is in the box now, so the approval waits for Tab
    t.pump(0.4)
    t.send("\t")
    t.until("n no · e no + why")
    t.pump(0.4)
    t.send("n")
    t.until("✗ denied")


@needs_bwrap
def test_an_approval_comes_first_and_the_question_comes_back(start, dl):
    t = start("door")
    t.send("go\x13")
    t.pump(0.3)
    t.send(paste(shlex.quote(str(dl / "report.pdf"))))
    t.until("may the agent read a copy of report.pdf")
    t.until("n no · e no + why")
    t.pump(0.4)
    t.send("n")
    t.until("✗ denied")
    t.pump(1.0)
    assert t.everything.count("nothing in it was read yet") >= 2 and "attached to your" not in t.everything
    t.send("\t")
    t.send("y")
    t.until("attached to your next message: report.pdf")
