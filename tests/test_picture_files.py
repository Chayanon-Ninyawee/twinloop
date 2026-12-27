"""A picture is a file like any other: your message names it by its path, and
the agent looks at it with Read. From the project, from elsewhere (a copy,
after your yes) and from the clipboard (Ctrl+V makes a file of it)."""

import asyncio
import base64
import io
import json
import os
import struct
import sys
import zlib
from pathlib import Path

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

import twinloop
from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate, read, sh  # noqa: F401
from tests.test_claude_sdk_engine import FakeClient
from tests.test_ui import scripted
from twinloop import box_helper, drop, pictures
from twinloop import ui as ui_module
from twinloop.drop import Drop
from twinloop.engines.claude_sdk import ClaudeSDKEngine
from twinloop.engines.fake import FakeEngine, Say, UseTool, Wait
from twinloop.events import MessageRead, MessageUnread
from twinloop.gate import PermissionGate
from twinloop.inputs import COMMANDS, PlainInput, PromptInput, SlashCompleter
from twinloop.pictures import PictureError, check, named
from twinloop.ui import Repl

INSIDE = drop.INSIDE
NOTE = "[twinloop: this message names pictures by their paths: "
READ = "Look at each with the Read tool before you answer"


def png(width=3, height=2, more=b""):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = b"".join(b"\0" + b"\xff\0\0" * width for _ in range(height)) if width * height < 10**6 else b""
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + (chunk(b"tEXt", more) if more else b"") + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def jpeg(width=5, height=4):
    return (b"\xff\xd8\xff\xe0\x00\x10JFIF\0\x01\x01\0\0\x01\0\x01\0\0" + b"\xff\xdb\x00\x04\0\0"
            + b"\xff\xc0\x00\x0b\x08" + struct.pack(">HH", height, width) + b"\x01\x01\x11\0" + b"\xff\xda\x00\x02data\xff\xd9")


def gif(width=7, height=6):
    return b"GIF89a" + struct.pack("<HH", width, height) + b"\0\0\0" + b",\0\0\0\0;"


def webp(kind=b"VP8X", width=9, height=8):
    body = {b"VP8X": b"\0\0\0\0" + (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little"),
            b"VP8L": b"\x2f" + (width - 1 | (height - 1) << 14).to_bytes(4, "little") + b"\0" * 8,
            b"VP8 ": b"\0\0\0\x9d\x01\x2a" + struct.pack("<HH", width, height)}[kind]
    rest = b"WEBP" + kind + struct.pack("<I", len(body)) + body
    return b"RIFF" + struct.pack("<I", len(rest)) + rest


@pytest.fixture(autouse=True)
def here(monkeypatch):
    monkeypatch.delenv("SSH_CONNECTION", raising=False)


@pytest.fixture
def pics(project):
    (project / "a.png").write_bytes(png())
    (project / "b c.jpg").write_bytes(jpeg())
    return project


@pytest.fixture
def dl(tmp_path):
    """A folder outside the project."""
    d = tmp_path / "Downloads"
    d.mkdir()
    (d / "shot.png").write_bytes(png())
    return d


def ui(project, log, script=None, lines=(), eng=None):
    """Without the box."""
    out = io.StringIO()
    eng = eng or FakeEngine(PermissionGate(project, log), script if script is not None else [Say("ok")])
    return Repl(eng, log, PlainInput(scripted(list(lines)), out), out, gate=eng.gate), eng, out


def boxed(gate, log, *lines, script=None):  # noqa: F811
    """With the box, and a box to type in that keeps what is put into it."""
    out = io.StringIO()
    gate.shop.home = gate.project_root.parent / "home"
    (gate.project_root / "a.png").write_bytes(png())
    eng = FakeEngine(gate, script or [Say("ok")])
    r = Repl(eng, log, PlainInput(scripted(lines), out), out, gate=gate)
    r.put = []
    r.input.insert = lambda text, spaced=True: r.put.append(text)
    return r, eng, out


def copies(gate):  # noqa: F811
    d = gate.shop.dropped
    return sorted(os.listdir(d)) if d.is_dir() else []


def written(log):
    return [json.loads(line) for line in log.path.read_text().splitlines()]


@pytest.fixture
def clipboard(tmp_path, monkeypatch):
    """Fake clipboard programs, and nothing else on PATH."""
    folder = tmp_path / "bin"
    folder.mkdir()
    monkeypatch.setenv("PATH", str(folder))
    for name in ("WAYLAND_DISPLAY", "DISPLAY"):
        monkeypatch.delenv(name, raising=False)

    def make(program, types, data=b"", then=""):
        (tmp_path / "data").write_bytes(data)
        listing = {"wl-paste": "'--list-types' in a", "xclip": "'TARGETS' in a"}[program]
        exe = folder / program
        exe.write_text(f"#!{sys.executable}\nimport sys, time\na = sys.argv[1:]\n"
                       f"open({str(tmp_path / 'calls')!r}, 'a').write(' '.join(a) + '\\n')\n"
                       f"if {listing}:\n    print({types!r})\n    sys.exit()\n{then}\n"
                       f"sys.stdout.buffer.write(open({str(tmp_path / 'data')!r}, 'rb').read())\n")
        exe.chmod(0o755)
        monkeypatch.setenv("WAYLAND_DISPLAY" if program == "wl-paste" else "DISPLAY", "x")
        return tmp_path / "calls"
    return make


async def ctrl_v(r):
    """What the key does: the box hands a Drop over (test_the_key_in_the_box)."""
    await asyncio.wait_for(r.drops.handle(Drop(clipboard=True)), 20)


# -- what is a picture --------------------------------------------------------------------


@pytest.mark.parametrize("data,kind,measures", [
    (png(), "image/png", (3, 2)), (jpeg(), "image/jpeg", (5, 4)), (gif(), "image/gif", (7, 6)),
    (webp(b"VP8X"), "image/webp", (9, 8)), (webp(b"VP8L"), "image/webp", (9, 8)), (webp(b"VP8 "), "image/webp", (9, 8))])
def test_the_four_kinds_by_their_bytes(data, kind, measures):
    assert check("misleading.txt", data) == (kind, *measures)


REFUSED = [
    (b"", "empty"), (b"hello", "isn't a PNG, JPEG, GIF or WebP"), (b"<svg/>", "isn't a PNG"), (b"BM" + b"\0" * 60, "isn't a PNG"),
    (png()[:-20], "cut-off PNG"), (png()[:12], "cut-off PNG"), (jpeg()[:-2], "cut-off JPEG"), (b"\xff\xd8\xff\xd9", "cut-off JPEG"),
    (webp()[:-1], "cut-off WebP"), (gif(0, 5), "damaged"), (png(8001, 10), "8001×10 pixels; the limit is 8000"),
    (png() + b"\0" * pictures.MAX_BYTES, "larger than 3.5 MB")]


@pytest.mark.parametrize("data,why", REFUSED)
def test_what_is_refused_and_why(data, why):
    with pytest.raises(PictureError, match=why):
        check("x.png", data)


def test_every_cut_off_picture_is_an_error_and_nothing_else():
    for whole in (png(), jpeg(), gif(), webp(b"VP8X"), webp(b"VP8L"), webp(b"VP8 ")):
        for n in range(len(whole)):
            try:
                check("x", whole[:n])
            except PictureError:
                pass


def test_a_name_cant_draw_on_the_screen():
    with pytest.raises(PictureError) as exc:
        check("e\x1b[2J\nyou.png", b"no")
    assert "\x1b" not in str(exc.value) and "\\x1b[2J\\x0ayou.png" in str(exc.value)


# -- which words of a message are pictures -----------------------------------------------------


def test_the_paths_a_message_names(pics):
    there = pictures.is_file(pics)
    assert named("make the UI in a.png like \"b c.jpg\".", there) == ["a.png", "b c.jpg"]
    assert named("see (a.png), a.png and 'b c.jpg'; then ./a.png!", there) == ["a.png", "b c.jpg", "./a.png"]
    assert named(f"look at {pics}/a.png", there) == [f"{pics}/a.png"]
    (pics / "Shot.PNG").write_bytes(b"")
    assert named("Shot.PNG", there) == ["Shot.PNG"]  # by its name: nothing is opened
    for text in ("", "a png", "nope.png", "a.png.txt", "src/a.py", "png", ".png", "a\0.png", "b c.jpg", "src"):
        assert named(text, there) == [], text
    (pics / "dir.png").mkdir()
    assert named("dir.png", there) == []


def test_the_dropped_files_a_message_names(pics, tmp_path):
    place = tmp_path / "copies"
    place.mkdir()
    (place / "paste-1.png").write_bytes(png())
    (tmp_path / "secret.png").write_bytes(png())
    there = pictures.is_file(pics, INSIDE, place)
    assert named(f"like {INSIDE}/paste-1.png, and a.png", there) == [f"{INSIDE}/paste-1.png", "a.png"]
    assert named(f"{INSIDE}/paste-2.png {INSIDE}/../secret.png", there) == []
    assert named(f"{INSIDE}/paste-1.png", pictures.is_file(pics, INSIDE, None)) == []  # no box: there are none


def test_naming_looks_at_no_content(pics, monkeypatch):
    monkeypatch.setattr(Path, "read_bytes", lambda *a: pytest.fail("read"))
    monkeypatch.setattr(Path, "open", lambda *a, **k: pytest.fail("opened"))
    assert named("a.png", pictures.is_file(pics)) == ["a.png"]


# -- a picture from the project ----------------------------------------------------------------


@needs_bwrap
async def test_from_the_project_it_is_only_its_path(gate, log, monkeypatch):  # noqa: F811
    monkeypatch.setattr(drop, "bring_in", lambda *a: pytest.fail("copied"))
    r, eng, out = boxed(gate, log)
    assert r.drops.at_once([str(gate.project_root / "a.png")]) == "a.png"  # dragged in: the box puts that at the cursor
    await r.command(f":drop {gate.project_root}/a.png")
    assert r.put == ["a.png"] and not copies(gate) and not r.drops.kept and "may the agent" not in out.getvalue()
    await r.run_one("what is wrong in a.png?")
    assert eng.history == [f"{NOTE}a.png. {READ}. The same goes for pictures the user names later in this conversation]\n\nwhat is wrong in a.png?"]
    got = await read(gate, "a.png")
    assert not got.error and base64.b64decode(got.image) == png() and got.type == "image/png"


async def test_the_message_is_shown_as_you_wrote_it(pics, log):
    r, eng, out = ui(pics, log, lines=["what is a.png", "and \"b c.jpg\"?"])
    await r.loop()
    assert eng.history[0].endswith("\n\nwhat is a.png") and "names pictures" not in out.getvalue()
    task = next(rec for rec in written(log) if rec["type"] == "task")
    assert task["task"] == "what is a.png" and "pictures" not in task


# -- a picture from elsewhere --------------------------------------------------------------------


@needs_bwrap
async def test_from_elsewhere_you_are_asked_and_the_copys_path_goes_into_the_message(gate, log, dl):  # noqa: F811
    r, eng, out = boxed(gate, log, "y")
    await r.command(f":drop {dl}/shot.png")
    said = out.getvalue()
    assert said.index("nothing in it was read yet") < said.index("may the agent read a copy of shot.png (1 KB)?") < said.index("attached to your next message")
    at = f"{INSIDE}/shot.png"
    assert copies(gate) == ["shot.png"] and r.put == [at] and at in said
    assert r.drops.above() == [("▣ files with your message: shot.png (1 KB)", ":drop remove")]
    r.drops.sent()
    await r.run_one(f"what is in {at}")
    sent = eng.history[0]  # first that there are copies, then that the message names a picture, then the message
    assert sent.index("read-only copies") < sent.index(f"{NOTE}{at}. {READ}") and sent.endswith(f"]\n\nwhat is in {at}")
    got = await read(gate, at)
    assert base64.b64decode(got.image) == png() and (dl / "shot.png").read_bytes() == png()
    assert "cannot" in (await sh(gate, f"echo x >> {at} || echo cannot"))[2]
    await r.command(":drop")
    assert "  1  shot.png (1 KB)" in out.getvalue()
    await r.command(":drop remove")
    assert not copies(gate) and (await read(gate, at)).error


@needs_bwrap
@pytest.mark.parametrize("answer", ["n", "", "x", None])
async def test_without_a_yes_nothing_is_read_or_copied(gate, log, dl, monkeypatch, answer):  # noqa: F811
    monkeypatch.setattr(drop, "bring_in", lambda *a: pytest.fail("copied"))
    r, _, out = boxed(gate, log, *([] if answer is None else [answer]))
    await r.command(f":drop {dl}/shot.png")
    assert not copies(gate) and not r.drops.kept and r.put == [] and "nothing was read or attached" in out.getvalue()


@needs_bwrap
async def test_a_file_that_is_no_picture_is_copied_like_any_other(gate, log, dl):  # noqa: F811
    """What it is, Read says when the agent looks: nothing is decided by the name before."""
    (dl / "bad.png").write_text("no picture")
    r, _, out = boxed(gate, log, "y")
    await r.command(f":drop {dl}/bad.png")
    assert copies(gate) == ["bad.png"] and r.put == [f"{INSIDE}/bad.png"]
    got = await read(gate, f"{INSIDE}/bad.png")
    assert got.error and "isn't a PNG, JPEG, GIF or WebP picture" in got.text and not got.image


# -- a picture from the clipboard ----------------------------------------------------------------


@needs_bwrap
@pytest.mark.parametrize("program", ["wl-paste", "xclip"])
async def test_ctrl_v_makes_a_file_of_it(gate, log, clipboard, program):  # noqa: F811
    calls = clipboard(program, "text/html\nimage/jpeg\nimage/png", png())
    r, eng, out = boxed(gate, log)
    await ctrl_v(r)
    at = f"{INSIDE}/paste-1.png"
    assert copies(gate) == ["paste-1.png"] and (gate.shop.dropped / "paste-1.png").read_bytes() == png() and r.put == [at]
    assert "image/png" in calls.read_text().splitlines()[1]
    assert "may the agent" not in out.getvalue() and "Tab, then" not in out.getvalue()  # no question: you pressed the key
    assert f"{at} (PNG, 3×2, 1 KB)" in out.getvalue()
    assert r.drops.above() == [("▣ files with your message: paste-1.png (PNG, 3×2, 1 KB)", ":drop remove")]
    got = await read(gate, at)
    assert base64.b64decode(got.image) == png() and "cannot" in (await sh(gate, f"rm -f {at} || echo cannot"))[2]
    assert oct((gate.shop.dropped / "paste-1.png").stat().st_mode & 0o777) == "0o600"
    r.drops.sent()
    await r.run_one(f"what is this {at}")
    assert f"{NOTE}{at}. " in eng.history[0] and f"{at} (PNG, 3×2, 1 KB)" in eng.history[0] and eng.history[0].endswith(f"]\n\nwhat is this {at}")


@needs_bwrap
async def test_drop_lists_it_and_drop_remove_takes_it_away(gate, log, clipboard):  # noqa: F811
    r, _, out = boxed(gate, log)

    async def said(line):
        out.seek(0), out.truncate()
        await r.command(line)
        return out.getvalue()

    assert "Ctrl+V saves a picture from the clipboard as a file" in await said(":drop")
    clipboard("wl-paste", "image/png", png())
    await ctrl_v(r)
    clipboard("wl-paste", "image/jpeg", jpeg())
    await ctrl_v(r)
    assert copies(gate) == ["paste-1.png", "paste-2.jpg"] and r.put == [f"{INSIDE}/paste-1.png", f"{INSIDE}/paste-2.jpg"]
    listed = await said(":drop")
    assert "  1  paste-1.png (PNG, 3×2, 1 KB)  with your next message" in listed and "  2  paste-2.jpg (JPEG, 5×4, 1 KB)" in listed
    assert "which one" in await said(":drop remove")
    assert "removed paste-1.png" in await said(":drop remove 1") and copies(gate) == ["paste-2.jpg"]
    assert (await read(gate, f"{INSIDE}/paste-1.png")).error
    await ctrl_v(r)
    assert copies(gate) == ["paste-2.jpg", "paste-3.jpg"]  # a number names one picture, also after a removal
    await r.command(":drop remove all")
    assert not copies(gate) and not r.drops.above()
    await ctrl_v(r)
    await r.command(":new")
    assert not copies(gate) and not r.drops.kept
    await ctrl_v(r)
    assert copies(gate) == ["paste-1.jpg"]


@needs_bwrap
async def test_a_clipboard_without_a_picture_makes_no_file(gate, log, clipboard, monkeypatch):  # noqa: F811
    r, _, out = boxed(gate, log)
    await ctrl_v(r)
    assert "nothing was pasted: there is no clipboard here" in out.getvalue()
    monkeypatch.setenv("WAYLAND_DISPLAY", "x")
    await ctrl_v(r)
    assert "wl-clipboard" in out.getvalue()
    calls = clipboard("wl-paste", "text/plain")
    await ctrl_v(r)
    assert "picture in the clipboard" in out.getvalue() and ":drop <file>" in out.getvalue() and len(calls.read_text().splitlines()) == 1
    clipboard("wl-paste", "")
    await ctrl_v(r)
    assert "the clipboard is empty" in out.getvalue()
    clipboard("wl-paste", "image/png", b"not one")
    await ctrl_v(r)
    assert "clipboard isn't a PNG" in out.getvalue()
    clipboard("wl-paste", "image/png", png()[:-20])
    await ctrl_v(r)
    assert "cut-off PNG" in out.getvalue()
    clipboard("wl-paste", "image/png", png(), "sys.exit(1)")
    await ctrl_v(r)
    assert "clipboard program failed" in out.getvalue()
    assert not copies(gate) and not r.drops.kept and r.put == [] and out.getvalue().count("nothing was pasted: ") == 7
    assert not list(gate.shop.dropped.parent.glob("dropping-*"))


@needs_bwrap
async def test_a_clipboard_that_hangs_or_never_ends(gate, log, clipboard, monkeypatch):  # noqa: F811
    r, _, out = boxed(gate, log)
    clipboard("wl-paste", "image/png", b"", "while True: sys.stdout.buffer.write(b'x' * 65536)")
    await ctrl_v(r)
    assert "larger than 3.5 MB" in out.getvalue()
    monkeypatch.setattr(pictures, "CLIPBOARD_SECONDS", 1.0)
    clipboard("wl-paste", "image/png", b"", "time.sleep(60)")
    await ctrl_v(r)
    assert "didn't answer" in out.getvalue() and not copies(gate) and not r.drops.kept


@needs_bwrap
async def test_there_is_a_limit_to_the_files(gate, log, clipboard, monkeypatch):  # noqa: F811
    from twinloop import dropping

    monkeypatch.setattr(dropping, "MOST_KEPT", 1)
    calls = clipboard("wl-paste", "image/png", png())
    r, _, out = boxed(gate, log)
    await ctrl_v(r)
    seen = calls.read_text()
    await ctrl_v(r)
    assert "1 dropped files and folders already" in out.getvalue() and copies(gate) == ["paste-1.png"] and calls.read_text() == seen


def test_only_your_key_reads_the_clipboard():
    src = {p.name: p.read_text() for p in Path(twinloop.__file__).parent.rglob("*.py")}
    assert {n for n, text in src.items() if "from_clipboard(" in text} == {"pictures.py", "dropping.py"}
    assert src["dropping.py"].count("from_clipboard(") == 1 and src["pictures.py"].count("from_clipboard(") == 1  # its definition
    assert {n for n, text in src.items() if "clipboard=True" in text} == {"inputs.py"} and src["inputs.py"].count("clipboard=True") == 1
    assert {n for n, text in src.items() if ".paste()" in text} == {"dropping.py"} and src["dropping.py"].count(".paste()") == 1
    assert not [n for n, text in src.items() if "pictures import" in text and "from_clipboard" in text.split("pictures import")[1].split("\n")[0]]
    assert "takes_pictures" not in "".join(src.values()) and "engine.name ==" not in src["ui.py"]


@needs_bwrap
async def test_nothing_the_agent_writes_reads_it(gate, log, clipboard):  # noqa: F811
    calls = clipboard("wl-paste", "image/png", png())
    words = ":image paste\n:drop paste\n\x16"
    r, eng, _ = boxed(gate, log, "go", "next", script=[Say(words), UseTool("Bash", {"command": "ls"}, words)])
    await r.loop()
    assert not calls.exists() and not copies(gate) and not r.drops.kept


async def test_the_key_in_the_box(tmp_path):
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        box = PromptInput(model_names=lambda: [], toolbar=lambda: "", history_file=tmp_path / "history")
        task = asyncio.ensure_future(box.read("❯ ", "task"))
        async with asyncio.timeout(10):
            while not box.tasks.app.is_running:
                await asyncio.sleep(0.005)
        pipe.send_text("make it like  please")
        await asyncio.sleep(0.2)
        pipe.send_text("\x1b[D" * 7 + "\x16")
        got = await asyncio.wait_for(task, 10)
        assert got == Drop(clipboard=True) and box._draft.text == "make it like  please"  # what you were writing stays
        box.insert(f"{INSIDE}/paste-1.png")
        assert box._draft.text == f"make it like {INSIDE}/paste-1.png please"  # at the cursor


# -- two pictures in one message, and the note to the agent ------------------------------------


@needs_bwrap
async def test_two_pictures_named_in_one_message(gate, log, clipboard):  # noqa: F811
    clipboard("wl-paste", "image/png", png(5, 5))
    r, eng, out = boxed(gate, log)
    await ctrl_v(r)
    text = f"make the UI in a.png like {r.put[0]}."
    r.drops.sent()
    await r.run_one(text)
    sent = eng.history[0]
    assert f"{NOTE}a.png, {INSIDE}/paste-1.png. {READ}" in sent and sent.endswith("]\n\n" + text) and sent.count("names pictures") == 1
    first, second = await read(gate, "a.png"), await read(gate, r.put[0])
    assert base64.b64decode(first.image) == png() and base64.b64decode(second.image) == png(5, 5)


async def test_the_agent_is_told_once_in_a_conversation(pics, log):
    r, eng, out = ui(pics, log, lines=["no picture here", "see a.png", "and \"b c.jpg\"", ":new", "now b c.jpg, or 'b c.jpg'"])
    await r.loop()
    assert [NOTE in t for t in eng.history] == [True]  # after :new, a conversation of one message
    assert "b c.jpg. " in eng.history[0] and eng.history[0].endswith("now b c.jpg, or 'b c.jpg'")
    r, eng, out = ui(pics, log)
    for text in ("no picture here", "see a.png", "and \"b c.jpg\""):
        await r.run_one(text)
    assert eng.history == ["no picture here", f"{NOTE}a.png. {READ}. The same goes for pictures the user names later in this conversation]\n\nsee a.png",
                           "and \"b c.jpg\""]
    assert "twinloop: this message" not in out.getvalue()


async def test_after_a_compaction_it_is_told_again(pics, log):
    r, eng, _ = ui(pics, log)
    await r.run_one("see a.png")
    await r.compact(manual=True)
    await r.run_one("and again a.png")
    assert NOTE in eng.history[-1] and eng.history[-1].endswith("and again a.png")


async def during(r, act, when=0.05):
    task = asyncio.create_task(r.run_one("work"))
    await asyncio.sleep(when)
    await act()
    return await asyncio.wait_for(task, 10)


async def test_a_message_sent_meanwhile_has_the_note_in_front(pics, log):
    r, eng, out = ui(pics, log, [Wait(0.3), UseTool("Read", {"file_path": "a.txt"}), Say("ok")])

    async def act():
        r.send_while_running("see a.png")
        assert r.r.queued == ["see a.png"]
        r.send_while_running("and \"b c.jpg\"")

    await during(r, act)
    assert eng.history == ["work", f"{NOTE}a.png. {READ}. The same goes for pictures the user names later in this conversation]\n\nsee a.png",
                           "and \"b c.jpg\""]
    assert r.take_queued() is None and "names pictures" not in out.getvalue() and "see a.png" in out.getvalue()


async def test_unread_it_becomes_the_next_task_with_the_note(pics, log):
    r, eng, _ = ui(pics, log, [Wait(0.2), Say("ok")])

    async def act():
        r.send_while_running("see a.png")
        r.send_while_running("two")

    await during(r, act)
    assert (text := r.take_queued()) == "see a.png\n\ntwo"
    await r.run_one(text)
    assert eng.history == ["work", f"{NOTE}a.png. {READ}. The same goes for pictures the user names later in this conversation]\n\nsee a.png\n\ntwo"]


async def test_a_message_reported_read_by_mistake_is_told_again(pics, log):
    r, eng, _ = ui(pics, log)
    r.running = True
    r.send_while_running("see a.png")
    [(msg_id, _)] = r._queue
    await r.handle(MessageRead(msg_id, "x"))
    assert r._pictures_told
    await r.handle(MessageUnread(msg_id, "x"))
    assert r._queue == [(msg_id, "see a.png")] and not r._pictures_told


async def test_between_the_rounds_of_a_goal(pics, log):
    r, eng, _ = ui(pics, log)
    await r.run_one("goal")
    r._kind = "busy"  # during the check
    r.send_while_running("like a.png")
    assert r.take_for_round() == "like a.png"
    await r.run_one("round 2", "goal_round", send="go on: like a.png")
    assert eng.history[-1].startswith(NOTE + "a.png. ") and eng.history[-1].endswith("go on: like a.png")


async def test_a_goals_text_names_paths_like_any_message(pics, log, monkeypatch):
    from twinloop import goal

    r, eng, out = ui(pics, log)
    r.gate.box = type("Box", (), {"dir": pics.parent / "box"})()
    r.gate.box.dir.mkdir()

    async def run(self, again=False):
        r.gate.box = None
        await r.run_one(self.goal, "task", send="the goal: " + self.goal)
        return True

    monkeypatch.setattr(goal.GoalLoop, "run", run)
    await r._new_goal("make it like a.png", "true", [])
    assert eng.history[0].startswith(NOTE + "a.png. ") and eng.history[0].endswith("the goal: make it like a.png")
    assert "with your pictures" not in out.getvalue()


# -- Read -------------------------------------------------------------------------------------------


@needs_bwrap
async def test_read_shows_a_good_picture(gate):  # noqa: F811
    for name, data, kind in (("p.png", png(), "image/png"), ("p.jpg", jpeg(), "image/jpeg"), ("p.gif", gif(), "image/gif"), ("p.webp", webp(), "image/webp"),
                             ("really-a-jpeg.png", jpeg(), "image/jpeg"), ("edge.png", png(8000, 1), "image/png")):
        (gate.box.tree / name).write_bytes(data)
        got = await read(gate, name)
        assert not got.error and base64.b64decode(got.image) == data and got.type == kind and got.text == f"[picture {name}]", name


@needs_bwrap
async def test_read_refuses_a_picture_the_model_cant_take_and_says_why(gate):  # noqa: F811
    for n, (data, why) in enumerate([(png(more=b"x" * box_helper.MAX_IMAGE), "larger than 3.5 MB"), *REFUSED[:-1]]):
        (gate.box.tree / f"{n}.png").write_bytes(data)
        got = await read(gate, f"{n}.png")
        assert got.error and not got.image and not got.type, why
        assert f"{n}.png" in got.text and why.split("PNG")[0].split("×")[0] in got.text and "Nothing of it was sent to you" in got.text, why
    f = gate.box.tree / "huge.png"
    with f.open("wb") as fh:
        fh.truncate(box_helper.MAX_READ + 1)  # not even loaded
    got = await read(gate, "huge.png")
    assert got.error and "larger than 3.5 MB" in got.text and not got.image


def test_the_reasons_read_gives():
    with pytest.raises(box_helper.ToolError, match="x.png is larger than 3.5 MB, the limit for one picture: make it smaller, or save it as JPEG"):
        box_helper.picture("x.png", b"x" * (box_helper.MAX_IMAGE + 1))
    with pytest.raises(box_helper.ToolError, match="x.png is 9000×9000 pixels; the limit is 8000 on each side"):
        box_helper.picture("x.png", png(9000, 9000))
    with pytest.raises(box_helper.ToolError, match="x.png is a damaged or cut-off JPEG picture"):
        box_helper.picture("x.png", jpeg()[:-2])
    with pytest.raises(box_helper.ToolError, match="x.png isn't a PNG, JPEG, GIF or WebP picture"):
        box_helper.picture("x.png", b"%PDF-1.4")
    assert box_helper.picture("x", png(8000, 8000)) == ("image/png", 8000, 8000)


# -- :image is gone -----------------------------------------------------------------------------


async def test_image_typed_says_what_to_use_now(pics, log, clipboard):
    calls = clipboard("wl-paste", "image/png", png())
    r, eng, out = ui(pics, log, lines=[":image a.png", ":image paste", ":image", ":image remove all", "go on"])
    await r.loop()
    said = " ".join(out.getvalue().split())
    assert said.count(":image is gone: a picture is a file like any other. Name its path in your message, drag it into the box or use :drop <file>; "
                      "Ctrl+V saves a picture from the clipboard as a file") == 4
    assert eng.history == ["go on"] and not calls.exists() and not r.drops.kept and "unknown command" not in said
    assert ":image" in ui_module.GONE and not hasattr(r, "cmd_image") and not hasattr(r, "attached")


async def test_image_typed_while_a_task_runs_says_the_same(pics, log):
    r, _, out = ui(pics, log, [Wait(0.3), Say("ok")])
    await during(r, lambda: r._busy_command(":image a.png"))
    assert ":image is gone: a picture is a file like any other" in " ".join(out.getvalue().split())


def test_image_is_not_in_the_help_or_the_completion():
    assert ":image" not in COMMANDS and not [c for c in COMMANDS if "image" in c.split()[0]]
    c = SlashCompleter(lambda: [])
    assert ":image" not in [x.text for x in c.get_completions(Document(":"), CompleteEvent())]
    assert [x.text for x in c.get_completions(Document(":im"), CompleteEvent())] == []
    assert [x.text for x in c.get_completions(Document(":image "), CompleteEvent())] == []
    assert "Ctrl+V" in COMMANDS[":drop"]


def test_no_line_above_the_box_for_pictures(tmp_path):
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        box = PromptInput(model_names=lambda: [], toolbar=lambda: "", history_file=tmp_path / "h")
        assert not hasattr(box, "attached") and not hasattr(box, "_attached_text")


# -- without the box ----------------------------------------------------------------------------


async def test_no_box_ctrl_v_says_it_needs_the_box(pics, log, clipboard):
    calls = clipboard("wl-paste", "image/png", png())
    r, eng, out = ui(pics, log)
    r.put = []
    r.input.insert = lambda text, spaced=True: r.put.append(text)
    await ctrl_v(r)
    said = " ".join(out.getvalue().split())
    assert "Ctrl+V for a picture needs the box, and you started with --no-box: save the picture as a file in the project and name it in your message" in said
    assert not calls.exists() and r.put == [] and not r.drops.kept and not r.drops.above()  # the clipboard wasn't read


async def test_no_box_a_picture_in_the_project_is_named_as_with_it(pics, log):
    r, eng, out = ui(pics, log)
    r.put = []
    r.input.insert = lambda text, spaced=True: r.put.append(text)
    await r.command(f":drop {pics}/a.png")
    assert r.put == ["a.png"]
    await r.run_one("see a.png")
    assert eng.history == [f"{NOTE}a.png. {READ}. The same goes for pictures the user names later in this conversation]\n\nsee a.png"]


async def test_no_box_a_picture_from_elsewhere_stays_text(pics, log, dl, monkeypatch):
    monkeypatch.setattr(drop, "bring_in", lambda *a: pytest.fail("copied"))
    r, eng, out = ui(pics, log, lines=["y"])
    await r.command(f":drop {dl}/shot.png")
    assert "there is no box (you started with --no-box), so there is no copy: it stays text" in " ".join(out.getvalue().split())
    assert not r.drops.kept and ":image" not in out.getvalue()
    await r.run_one(f"see {INSIDE}/shot.png")  # there are no dropped files, so it names none
    assert eng.history == [f"see {INSIDE}/shot.png"]


# -- the log, and the engine ----------------------------------------------------------------------


@needs_bwrap
async def test_the_log_never_holds_the_picture(gate, log, clipboard):  # noqa: F811
    clipboard("wl-paste", "image/png", png())
    r, _, _ = boxed(gate, log)
    await ctrl_v(r)
    r.drops.sent()
    await r.run_one(f"see {r.put[0]} and a.png")
    text = log.path.read_text()
    assert base64.b64encode(png()).decode()[:40] not in text and "IHDR" not in text
    [rec] = [rec for rec in written(log) if rec["type"] == "drop"]
    assert (rec["name"], rec["files"], rec["size"], rec["from"]) == ("paste-1.png", 1, len(png()), "clipboard")


class Raw(FakeClient):
    """Keeps the messages as they'd go to the CLI."""
    messages: list = []

    async def query(self, prompt):
        kept = [m async for m in prompt]
        Raw.messages += kept

        async def again():
            for m in kept:
                yield {**m, "message": {"role": "user", "content": "x"}}
        await super().query(again())


def sdk(project, log, client):
    eng = ClaudeSDKEngine(PermissionGate(project, log, approval_timeout=5), project, cli_path=Path("/x"), client_factory=client)
    eng.order_wait = 0
    return eng


async def test_the_engine_gets_only_text(pics, log):
    """No picture goes with a message: the path is in its text, and the model reads the file."""
    Raw.messages = []
    r, eng, _ = ui(pics, log, eng=sdk(pics, log, Raw))
    await asyncio.wait_for(r.run_one("look at a.png"), 20)
    await asyncio.wait_for(r.run_one("plain"), 20)
    await eng.close()
    first, second = (m["message"]["content"] for m in Raw.messages)
    assert isinstance(first, str) and first.startswith(NOTE + "a.png. ") and first.endswith("look at a.png") and second == "plain"


async def test_the_sdk_gets_the_note_with_a_message_sent_meanwhile(pics, log):
    from tests.test_busy_input import LoopClient
    from twinloop.events import ToolRequest

    seen = []

    class Client(LoopClient):
        all = []

        async def query(self, prompt):
            for m in [m async for m in prompt]:
                seen.append(m["message"]["content"])
                self.inbox.append((m["message"]["content"], m["uuid"]))

    r, eng, out = ui(pics, log, eng=sdk(pics, log, Client))
    handle, sent = r.handle, []

    async def handle_and_send(ev):
        await handle(ev)
        if isinstance(ev, ToolRequest) and not sent:
            sent.append(1)
            r.send_while_running("follow a.png")

    r.handle = handle_and_send
    done = await asyncio.wait_for(r.run_one("work"), 20)
    await eng.close()
    assert done.reason == "completed" and seen[0] == "work" and r.take_queued() is None
    assert all(isinstance(s, str) for s in seen) and seen[1].startswith(NOTE + "a.png. ") and seen[1].endswith("follow a.png")
    assert "follow a.png" in out.getvalue() and "names pictures" not in out.getvalue()
