"""`:image`: pictures in your messages, from the command to the engine."""

import asyncio
import base64
import io
import json
import os
import re
import struct
import sys
import zlib
from pathlib import Path

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

import twinloop
from tests.test_busy_terminal import APP, Term
from tests.test_claude_sdk_engine import FakeClient
from tests.test_ui import scripted
from twinloop import pictures
from twinloop.engines.base import Engine
from twinloop.engines.claude_sdk import ClaudeSDKEngine
from twinloop.engines.fake import Crash, FakeEngine, Say, UseTool, Wait
from twinloop.events import Done, MessageRead, MessageUnread, ToolRequest
from twinloop.gate import PermissionGate
from twinloop.inputs import PlainInput, PromptInput
from twinloop.pictures import PictureError, check, from_file
from twinloop.transcript import load_turns
from twinloop.ui import Repl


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


@pytest.fixture
def pics(project):
    (project / "a.png").write_bytes(png())
    (project / "b c.jpg").write_bytes(jpeg())
    return project


def ui(project, log, script=None, lines=(), eng=None):
    out = io.StringIO()
    eng = eng or FakeEngine(PermissionGate(project, log), script if script is not None else [Say("ok")])
    return Repl(eng, log, PlainInput(scripted(list(lines))), out, gate=eng.gate), eng, out


def names(eng):
    return [(text, [p.name for p in them]) for text, them in eng.pictures]


def written(log):
    return [json.loads(line) for line in log.path.read_text().splitlines()]


# -- what is a picture --------------------------------------------------------------------


@pytest.mark.parametrize("data,kind,measures", [
    (png(), "image/png", (3, 2)), (jpeg(), "image/jpeg", (5, 4)), (gif(), "image/gif", (7, 6)),
    (webp(b"VP8X"), "image/webp", (9, 8)), (webp(b"VP8L"), "image/webp", (9, 8)), (webp(b"VP8 "), "image/webp", (9, 8))])
def test_the_four_kinds_by_their_bytes(data, kind, measures):
    p = check("misleading.txt", data)
    assert (p.media_type, (p.width, p.height), p.data) == (kind, measures, data)


@pytest.mark.parametrize("data,why", [
    (b"", "empty"), (b"hello", "isn't a PNG, JPEG, GIF or WebP"), (b"<svg/>", "isn't a PNG"), (b"BM" + b"\0" * 60, "isn't a PNG"),
    (png()[:-20], "cut-off PNG"), (png()[:12], "cut-off PNG"), (jpeg()[:-2], "cut-off JPEG"), (b"\xff\xd8\xff\xd9", "cut-off JPEG"),
    (webp()[:-1], "cut-off WebP"), (gif(0, 5), "damaged"), (png(8001, 10), "8001×10 pixels; the limit is 8000"),
    (png() + b"\0" * pictures.MAX_BYTES, "larger than 3.5 MB")])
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


def test_a_message_has_limits():
    small, big = check("a", png()), check("b", png(more=b"x" * 3_400_000))
    pictures.fits([small] * 9, small)
    with pytest.raises(PictureError, match="at most 10"):
        pictures.fits([small] * 10, small)
    with pytest.raises(PictureError, match="14.0 MB together"):
        pictures.fits([big] * 4, big)


def test_the_ways_to_name_a_file(pics, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "h.gif").write_bytes(gif())
    full = pics / "b c.jpg"
    for typed in ("b c.jpg", "'b c.jpg'", "b\\ c.jpg", str(full), full.as_uri()):
        assert from_file(typed, pics)[0].name == "b c.jpg", typed
    assert from_file("~/h.gif", pics)[0].media_type == "image/gif"


def test_files_that_cant_be_read(pics):
    os.mkfifo(pics / "pipe")
    (pics / "dir").mkdir()
    for typed, why in (("nope.png", "no file nope.png"), ("dir", "folder"), ("pipe", "isn't a file"), ("a\0b", "can't read"),
                       ("x\x1b[2J.png", r"no file x\\x1b\[2J")):
        with pytest.raises(PictureError, match=why):
            from_file(typed, pics)


# -- the command ------------------------------------------------------------------------------


async def test_it_goes_with_the_next_message_only(pics, log):
    r, eng, out = ui(pics, log, lines=[":image a.png", ":image b c.jpg", "what is this", "and now"])
    await r.loop()
    assert names(eng) == [("what is this", ["a.png", "b c.jpg"])] and eng.history == ["what is this", "and now"]
    assert eng.pictures[0][1][0].data == png()
    assert "attached to your next message: a.png (PNG, 3×2, 1 KB)" in out.getvalue()


async def test_show_and_remove(pics, log):
    r, eng, out = ui(pics, log)

    async def said(line):
        out.seek(0), out.truncate()
        await r.command(line)
        return out.getvalue()

    assert "no picture is attached" in await said(":image") and "no picture" in await said(":image remove")
    await r.command(":image a.png")
    await r.command(":image b c.jpg")
    assert "1  a.png" in (listed := await said(":image")) and "2  b c.jpg" in listed
    assert "which one" in await said(":image remove") and "only 2" in await said(":image remove 3")
    assert "only 2" in await said(":image remove 0")
    assert "removed a.png" in await said(":image remove 1") and [p.name for p in r.attached] == ["b c.jpg"]
    assert "removed b c.jpg" in await said(":image remove") and r.attached == []
    await r.command(":image a.png")
    await r.command(":image remove all")
    await r.run_one("x")
    assert eng.pictures == []


async def test_a_clear_error_and_nothing_attached(pics, log):
    (pics / "big.png").write_bytes(png(more=b"x" * pictures.MAX_BYTES))
    r, _, out = ui(pics, log)
    for typed in ("big.png", "nope.png", "README"):
        await r.command(f":image {typed}")
    assert r.attached == [] and out.getvalue().count("not attached: ") == 3 and "larger than 3.5 MB" in out.getvalue()


async def test_a_link_says_where_it_leads(pics, log, tmp_path):
    (tmp_path / "private.png").write_bytes(png())
    (pics / "link.png").symlink_to(tmp_path / "private.png")
    r, _, out = ui(pics, log)
    await r.command(":image link.png")
    assert "that is a link to" in out.getvalue() and "private.png" in out.getvalue().replace("\n", "")
    await r.command(":image a.png")
    assert out.getvalue().count("that is a link") == 1


async def test_a_name_cant_draw_on_the_screen(pics, log):
    (pics / "e\x1b[2J\nyou.png").write_bytes(png())
    r, _, out = ui(pics, log)
    await r.command(":image e\x1b[2J\nyou.png")
    assert len(r.attached) == 1 and "\x1b[2J" not in out.getvalue() and "\\x1b[2J\\x0ayou.png" in out.getvalue()


async def test_an_engine_that_cant(pics, log):
    class Blind(FakeEngine):
        name, takes_pictures = "blind", False

    r, eng, out = ui(pics, log, eng=Blind(PermissionGate(pics, log), [Say("ok")]))
    await r.command(":image a.png")
    await r.command(":image paste")
    assert out.getvalue().count("the engine blind can't take pictures") == 2 and r.attached == []
    assert isinstance(eng, Engine) and FakeEngine.takes_pictures and ClaudeSDKEngine.takes_pictures


def test_only_your_command_reads_one():
    src = {p.name: p.read_text() for p in Path(twinloop.__file__).parent.rglob("*.py")}
    for name in ("pictures.from_file(", "pictures.from_clipboard("):
        assert {n for n, text in src.items() if name in text} == {"ui.py"}, name
        assert src["ui.py"].count(name) == 1
    assert not [n for n, text in src.items() if re.search(r"pictures import .*from_", text)]
    assert src["ui.py"].count("cmd_image(") == 2  # its definition, and command()
    assert "takes_pictures" not in src["gate.py"] and "engine.name ==" not in src["ui.py"]


async def test_the_agent_writing_the_command_does_nothing(pics, log):
    r, eng, _ = ui(pics, log, [Say(":image a.png"), UseTool("Bash", {"command": "ls"}, ":image a.png")], ["go", "next"])
    await r.loop()
    assert eng.pictures == [] and r.attached == []


# -- the clipboard ----------------------------------------------------------------------------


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


@pytest.mark.parametrize("program", ["wl-paste", "xclip"])
async def test_paste(pics, log, clipboard, program):
    calls = clipboard(program, "text/html\nimage/jpeg\nimage/png", png())
    r, eng, _ = ui(pics, log, lines=[":image paste", "look"])
    await r.loop()
    assert names(eng) == [("look", ["clipboard"])] and "image/png" in calls.read_text().splitlines()[1]


async def test_paste_without_a_picture(pics, log, clipboard, monkeypatch):
    r, _, out = ui(pics, log)
    await r.command(":image paste")
    assert "there is no clipboard here" in out.getvalue()
    monkeypatch.setenv("WAYLAND_DISPLAY", "x")
    await r.command(":image paste")
    assert "wl-clipboard" in out.getvalue()
    calls = clipboard("wl-paste", "text/plain")
    await r.command(":image paste")
    assert "picture in the clipboard" in out.getvalue() and len(calls.read_text().splitlines()) == 1
    clipboard("wl-paste", "")
    await r.command(":image paste")
    assert "the clipboard is empty" in out.getvalue()
    clipboard("wl-paste", "image/png", b"not one")
    await r.command(":image paste")
    assert "clipboard isn't a PNG" in out.getvalue()
    clipboard("wl-paste", "image/png", png(), "sys.exit(1)")
    await r.command(":image paste")
    assert "clipboard program failed" in out.getvalue() and r.attached == []


async def test_a_clipboard_that_hangs_or_never_ends(pics, log, clipboard, monkeypatch):
    r, _, out = ui(pics, log)
    clipboard("wl-paste", "image/png", b"", "while True: sys.stdout.buffer.write(b'x' * 65536)")
    await asyncio.wait_for(r.command(":image paste"), 10)
    assert "larger than" in out.getvalue()
    monkeypatch.setattr(pictures, "CLIPBOARD_SECONDS", 1.0)
    clipboard("wl-paste", "image/png", b"", "time.sleep(60)")
    await asyncio.wait_for(r.command(":image paste"), 10)
    assert "didn't answer" in out.getvalue() and r.attached == []


# -- queued messages ------------------------------------------------------------------------------


async def during(r, act, when=0.05):
    task = asyncio.create_task(r.run_one("work"))
    await asyncio.sleep(when)
    await act()
    return await asyncio.wait_for(task, 10)


async def test_a_queued_message_keeps_its_picture(pics, log):
    r, eng, out = ui(pics, log, [Wait(0.3), UseTool("Read", {"file_path": "a.txt"}), Say("ok")])

    async def act():
        await r._busy_command(":image a.png")
        r.send_while_running("see this")
        assert r.attached == [] and "▣ picture: a.png" in r.r.queued[0]
        r.send_while_running("no picture")

    await during(r, act)
    assert names(eng) == [("see this", ["a.png"])] and r.take_queued() is None
    shown = out.getvalue()
    assert shown.index("see this") < shown.index("▣ picture: a.png") < shown.index("no picture")


async def test_unread_it_becomes_the_next_task_with_it(pics, log):
    r, eng, _ = ui(pics, log, [Wait(0.2), Say("ok")])

    async def act():
        await r.command(":image a.png")
        r.send_while_running("one")
        await r.command(":image b c.jpg")
        r.send_while_running("two")
        await r.command(":image a.png")  # for a message still being written

    await during(r, act)
    assert (text := r.take_queued()) == "one\n\ntwo"
    await r.run_one(text)
    assert names(eng) == [("one\n\ntwo", ["a.png", "b c.jpg"])] and [p.name for p in r.attached] == ["a.png"]
    await r.run_one("later")
    assert len(eng.pictures) == 1


async def test_after_a_cancel_it_is_attached_again(pics, log):
    r, eng, out = ui(pics, log, [Wait(5), Say("never")])

    async def act():
        await r.command(":image a.png")
        r.send_while_running("one")
        r.on_sigint()

    await during(r, act)
    assert r.take_queued() is None and [p.name for p in r.attached] == ["a.png"] and eng.pictures == []
    assert "attached again" in out.getvalue()


async def test_a_message_reported_read_by_mistake_keeps_it(pics, log):
    r, _, _ = ui(pics, log)
    r.running = True
    await r.command(":image a.png")
    r.send_while_running("one")
    [(msg_id, _)] = r._queue
    await r.handle(MessageRead(msg_id, "one"))
    await r.handle(MessageUnread(msg_id, "one"))
    r._last_done = Done("completed")
    assert r.take_queued() == "one" and [p.name for p in r._carried] == ["a.png"]


async def test_a_goals_next_round_gets_it(pics, log):
    r, eng, _ = ui(pics, log)
    await r.run_one("goal")
    r._kind = "busy"  # during the check
    await r.command(":image a.png")
    r.send_while_running("look")
    assert r.take_for_round() == "look"
    await r.run_one("round 2", "goal_round", send="go on: look")
    assert names(eng) == [("go on: look", ["a.png"])]
    r.send_while_running("late")
    await r.command(":image a.png")
    r.send_while_running("later")
    r.take_for_round()  # and then there is no round
    r.take_queued()
    assert [p.name for p in r.attached] == ["a.png"] and r._carried == []


async def test_the_first_round_of_a_goal_gets_what_is_attached(pics, log, monkeypatch):
    from twinloop import goal

    r, eng, _ = ui(pics, log)
    r.gate.box = type("Box", (), {"dir": pics.parent / "box"})()
    r.gate.box.dir.mkdir()

    async def run(self, again=False):
        r.gate.box = None
        await r.run_one(self.goal, "task", send="the goal: " + self.goal)
        return True

    monkeypatch.setattr(goal.GoalLoop, "run", run)
    await r.command(":image a.png")
    await r._work_on_goal(goal.Saved(), "like the picture")
    assert names(eng) == [("the goal: like the picture", ["a.png"])] and r.attached == []


async def test_a_failed_task_leaves_no_picture_behind(pics, log):
    r, eng, _ = ui(pics, log, [Crash()], [":image a.png", "one", "two"])
    await r.loop()
    assert names(eng) == [("one", ["a.png"])] and r.attached == []


# -- the log and continued conversations ----------------------------------------------------------


async def test_a_continued_conversation_shows_them(pics, log):
    r, eng, _ = ui(pics, log, [Wait(0.2), UseTool("Read", {"file_path": "a.txt"}), Say("ok")])
    await r.command(":image a.png")
    r._carried = r._take_attached()

    async def act():
        await r.command(":image b c.jpg")
        r.send_while_running("and this")

    await during(r, act)
    r._kind = "busy"
    await r.command(":image a.png")
    r.send_while_running("between rounds")
    r.take_for_round()
    turns = load_turns(log.path.parent, eng.conversation_id)
    again, _, out = ui(pics, log)
    again.show_transcript(turns, eng.conversation_id)
    again.flush_transcript()
    text = out.getvalue()
    places = [text.index(s) for s in ("work", "▣ picture: a.png (PNG, 3×2, 1 KB)", "and this", "▣ picture: b c.jpg", "between rounds")]
    assert places == sorted(places) and text.count("▣ picture") == 3


async def test_the_log_never_holds_the_picture(pics, log):
    r, _, _ = ui(pics, log, lines=[":image a.png", "one"])
    await r.loop()
    task = next(rec for rec in written(log) if rec["type"] == "task")
    assert task["pictures"] == [{"name": "a.png", "media_type": "image/png", "width": 3, "height": 2, "bytes": len(png())}]
    assert base64.b64encode(png()).decode()[:40] not in log.path.read_text() and "IHDR" not in log.path.read_text()


def test_damaged_logs():
    assert pictures.labels(None) == pictures.labels("x") == pictures.labels([1, {}, {"name": "x"}]) == []


async def test_new_keeps_what_is_attached(pics, log):
    r, eng, _ = ui(pics, log, lines=["old", ":image a.png", ":new", "one"])
    await r.loop()
    assert names(eng) == [("one", ["a.png"])]


# -- the SDK engine ------------------------------------------------------------------------------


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


async def test_what_the_sdk_gets(pics, log):
    Raw.messages = []
    eng = sdk(pics, log, Raw)
    p = check("a.png", png())
    for args in (("look", [p]), ("plain",)):
        async for ev in eng.run(*args):
            if hasattr(ev, "deny"):
                ev.deny()
    await eng.close()
    first, second = (m["message"]["content"] for m in Raw.messages)
    assert first == [{"type": "text", "text": "Picture 1: a.png"},
                     {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": base64.b64encode(png()).decode()}},
                     {"type": "text", "text": "look"}]
    assert second == "plain"


async def test_the_sdk_gets_it_with_a_message_sent_meanwhile(pics, log):
    from tests.test_busy_input import LoopClient

    seen = {}

    class Client(LoopClient):
        all = []

        async def query(self, prompt):
            kept = [m async for m in prompt]
            for m in kept:
                content = m["message"]["content"]
                text = content if isinstance(content, str) else content[-1]["text"]
                seen[text] = content
                self.inbox.append((text, m["uuid"]))

    r, eng, _ = ui(pics, log, eng=sdk(pics, log, Client))
    handle = r.handle

    async def handle_and_send(ev):
        await handle(ev)
        if isinstance(ev, ToolRequest):
            await r.command(":image a.png")
            r.send_while_running("follow")

    r.handle = handle_and_send
    done = await asyncio.wait_for(r.run_one("work"), 20)
    await eng.close()
    assert done.reason == "completed" and seen["work"] == "work"
    assert [b["type"] for b in seen["follow"]] == ["text", "image", "text"] and r.take_queued() is None


# -- the box -------------------------------------------------------------------------------------


def shown_above(labels, tmp_path, columns=80):
    class Output(DummyOutput):
        def get_size(self):
            return super().get_size()._replace(columns=columns)

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=Output()):
        box = PromptInput(model_names=lambda: [], toolbar=lambda: "", history_file=tmp_path / "h")
        box.attached = lambda: labels
        return "".join(text for _, text in box._attached_text())


def test_the_line_above_the_box_fits(tmp_path):
    p = check("shot.png", png()).label
    assert shown_above([p], tmp_path) == " ▣ with your message: shot.png (PNG, 3×2, 1 KB)  :image remove"
    assert shown_above([p] * 5, tmp_path).startswith(" ▣ 5 pictures with your message: shot.png, shot.png")
    for labels in ([p] * 10, ["写" * 90]):
        from prompt_toolkit.utils import get_cwidth
        assert get_cwidth(line := shown_above(labels, tmp_path)) < 80 and "…" in line and line.endswith(":image remove")


def test_in_a_real_terminal(tmp_path):
    (tmp_path / "app.py").write_text(APP.replace('    log = EventLog', '    (project / "a.png").write_bytes(bytes.fromhex(sys.argv[3]))\n    log = EventLog'))
    t = Term([sys.executable, str(tmp_path / "app.py"), str(tmp_path), "work", png().hex()])
    try:
        t.until("INSERT")
        t.send("what is this\x1b")
        t.pump(0.7)
        t.send(":image a.png\r")
        t.until("▣ with your message: a.png (PNG, 3×2, 1 KB)")
        assert "what is this" in t.screen
        t.send("\x1b")
        t.pump(0.7)
        t.send(":image remove\r")
        t.until("removed a.png")
        assert "▣ with your message" not in t.screen
        t.send("\x1b")
        t.pump(0.7)
        t.send(":image a.png\r")
        t.until("▣ with your message")
        t.send("\x13")
        t.until("▣ picture: a.png")
        t.pump(0.5)
        assert "▣ with your message" not in t.screen
        t.send("\x1b")
        t.pump(0.7)
        t.send(":image a.png\r")  # while the task runs
        t.until("▣ with your message")
        t.send("this too\x13")
        t.until("queued: this too")
        t.until("All finished.")
        assert "▣ picture: a.png" in t.everything
    finally:
        try:
            os.kill(t.pid, 9)
        except ProcessLookupError:
            pass
        os.waitpid(t.pid, 0)
        os.close(t.fd)
