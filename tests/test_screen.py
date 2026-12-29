"""The Screen tool (screen.py, box_screen.py), with a real sway, Xwayland and
real programs in a real box: foot (Wayland) and zenity (as an X11 and as a
Wayland program).

Nothing here is skipped: if a program is missing, these tests fail."""

import asyncio
import base64
import contextlib
import io
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import zlib
from pathlib import Path

import pytest

from tests.test_box import private_state, proj  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_goal import records
from tests.test_subagents import noone, started
from tests.test_ui import scripted
from tests.helpers import running
from twinloop import box_screen, browser, sandbox, screen
from twinloop.access import sections
from twinloop.engines.claude_sdk import ClaudeSDKEngine
from twinloop.engines.fake import FakeEngine, UseTool
from twinloop.gate import PermissionGate
from twinloop.inputs import PlainInput
from twinloop.openbox import Answer
from twinloop.policy import Verdict
from twinloop.render import summarize_input
from twinloop.rules import parse_rules
from twinloop.screen import TOOL, Screen, problem
from twinloop.subagents import SubagentConfig
from twinloop.ui import Repl

NEEDED = ("sway", "grim", "Xwayland", "foot", "zenity")
X11 = "GDK_BACKEND=x11 "
WAYLAND = "GDK_BACKEND=wayland "


@pytest.fixture
async def desk(gate):
    """The gate, with the Screen tool."""
    lacks = [p for p in NEEDED if not os.path.exists(f"/usr/bin/{p}")]
    assert not lacks, f"these tests need the real programs: install {', '.join(lacks)}"
    gate.screen = Screen(gate)
    return gate


async def do(gate, action, **more):
    return await gate.use(TOOL, {"action": action, **more}, noone)


async def ok(gate, action, **more):
    ans = await do(gate, action, **more)
    assert not ans.error, ans.text
    return ans.text


async def bad(gate, action, **more):
    ans = await do(gate, action, **more)
    assert ans.error, ans.text
    return ans.text


async def sh(gate, command):
    ans = await gate.use("Bash", {"command": command}, noone)
    assert not ans.error, ans.text
    return ans.text


async def closed(gate, said, title):
    """The answer that tells that this window closed: the tool's own words, never
    made up here. It is the action's answer, or, when the program reacted later
    than the action waits for it (box_screen.SETTLE, on a busy computer), that of
    a `wait` after it. Whichever it is has to tell the program's end too: that is
    for the test to check."""
    until = time.monotonic() + 30
    while f'window gone: "{title}"' not in said and time.monotonic() < until:
        said = (await do(gate, "wait", seconds=1)).text
    return said


class Picture:
    """What a screenshot shows, pixel by pixel."""

    def __init__(self, ans):
        assert not ans.error and ans.type == "image/png", ans.text
        data = base64.b64decode(ans.image)
        assert data.startswith(b"\x89PNG\r\n\x1a\n")
        self.wide, self.high = int.from_bytes(data[16:20]), int.from_bytes(data[20:24])
        assert data[24] == 8 and data[28] == 0  # 8 bits, not interlaced
        n = {2: 3, 6: 4}[data[25]]
        packed, at = b"", 8
        while at < len(data):
            size, kind = int.from_bytes(data[at:at + 4]), data[at + 4:at + 8]
            packed += data[at + 8:at + 8 + size] if kind == b"IDAT" else b""
            at += size + 12
        raw, row = zlib.decompress(packed), self.wide * n
        above, self.rows = bytearray(row), []
        for y in range(self.high):
            how, line = raw[y * (row + 1)], bytearray(raw[y * (row + 1) + 1:(y + 1) * (row + 1)])
            for i in range(row):
                a, b, c = line[i - n] if i >= n else 0, above[i], above[i - n] if i >= n else 0
                if how == 4:
                    near = sorted((abs(b - c), abs(a - c), abs(a + b - 2 * c)))[0]
                    guess = a if near == abs(b - c) else b if near == abs(a - c) else c
                else:
                    guess = (0, a, b, (a + b) // 2)[how]
                line[i] = (line[i] + guess) & 255
            self.rows.append([bytes(line[x:x + 3]) for x in range(0, row, n)])
            above = line

    def count(self, area, wanted):
        """How many pixels in x, y, width, height are like this."""
        x, y, w, h = area
        return sum(wanted(p) for line in self.rows[y:y + h] for p in line[x:x + w])


def light(p):
    return min(p) > 150


def dark(p):
    return max(p) < 110


async def look(gate):
    return Picture(await do(gate, "screenshot"))


async def drawn(gate, area):
    """The screenshot and its picture once the program has drawn into its new
    window. start waits for that itself, but only box_screen.DRAWN seconds, and
    on a very busy computer a window stayed of one color for longer."""
    until = time.monotonic() + 30
    while True:
        ans = await do(gate, "screenshot")
        seen = Picture(ans)
        x, y, w, h = area
        if len({p for line in seen.rows[y:y + h] for p in line[x:x + w]}) > 1 or time.monotonic() > until:
            return ans, seen
        await asyncio.sleep(0.1)


def window(text, title):
    """x, y, width, height of this window, as the agent is told."""
    m = re.search(rf'"{re.escape(title)}".* at (\d+),(\d+), (\d+)x(\d+)', text)
    assert m, text
    return tuple(map(int, m.groups()))


# -- real programs --------------------------------------------------------------------


async def test_type_into_a_wayland_program_and_see_it(desk):
    said = await ok(desk, "start", command="foot")
    assert '"foot" · foot · Wayland' in said and 'the keyboard is in: "foot"' in said
    x, y, w, h = window(said, "foot")
    line = x + 100, y, w - 100, h  # right of the prompt
    before = (await look(desk)).count(line, light)
    await ok(desk, "type", text="echo 'Grüße, 日本 <~|\"$HOME' | sed 's/G/g/' > typed.txt")
    typed = (await look(desk)).count(line, light)
    assert typed > before + 200
    await ok(desk, "press", key="Enter")
    assert "grüße, 日本 <~|\"$HOME" in await sh(desk, "cat typed.txt")
    await ok(desk, "press", key="Control+l")
    assert (await look(desk)).count(line, light) < typed / 2  # cleared again


@pytest.mark.parametrize("backend", [X11, WAYLAND])
async def test_type_into_a_form_and_see_it(desk, backend):
    said = await ok(desk, "start", command=f"{backend}zenity --entry --title=Form --text=Name")
    assert f'"Form" · zenity · {"X11" if backend == X11 else "Wayland"}' in said
    area = window(said, "Form")
    empty = (await drawn(desk, area))[1].count(area, dark)
    await ok(desk, "type", text="Hi")
    short = (await look(desk)).count(area, dark)
    await ok(desk, "type", text=" there, Zoë & 日本!")
    long = (await look(desk)).count(area, dark)
    assert empty < short < long - 100
    said = await closed(desk, await ok(desk, "press", key="Enter"), "Form")
    assert 'window gone: "Form"' in said and "ended with code 0" in said and "Hi there, Zoë & 日本!" in said


@pytest.mark.parametrize("backend", [X11, WAYLAND])
@pytest.mark.parametrize("size", ["1280x800", "2560x1600"])
async def test_click_a_button_and_see_the_result(desk, backend, size):
    """Also where the picture is half as big as the screen."""
    for where, code in ((0.71, 0), (0.29, 1)):  # Yes is on the right, No on the left
        said = await ok(desk, "start", command=f"{backend}zenity --question --title=Ask --text=Sure", size=size)
        x, y, w, h = window(said, "Ask")
        ans, seen = await drawn(desk, (x, y, w, h))
        assert ("scaled down from 2560x1600" in ans.text) is (size != "1280x800")
        assert (seen.wide, seen.high) == (1280, 800) and seen.count((x, y, w, h), light) > w * h / 2
        assert "window gone" not in await ok(desk, "click", x=x + w // 2, y=y + h // 6)  # its title: nothing happens
        said = await closed(desk, await ok(desk, "click", x=int(x + w * where), y=int(y + h * 0.79)), "Ask")
        assert 'window gone: "Ask"' in said and f"ended with code {code}" in said
        assert (await look(desk)).count((x, y, w, h), light) == 0


AGAIN = """
import sys, time
sys.path.insert(0, "/run/twinloop")
from box_screen import XServer
with XServer(":0") as x:
    there = [w for w in x.of_root(b"_NET_CLIENT_LIST_STACKING")[1] if x.shown(w)]
    print("windows", len(there), "none", x.shown(0x7fffff), x.of_root(b"_NOT_THERE"))
    x.show_again(there[0])
    time.sleep(0.5)
    print("after", [w for w in x.of_root(b"_NET_CLIENT_LIST_STACKING")[1] if x.shown(w)] == there)
"""


async def test_a_window_shown_again_still_works(desk):
    """What brings back an X11 window that never got to sway."""
    await ok(desk, "start", command=f"{X11}zenity --question --title=Ask --text=Sure")
    said = await sh(desk, f"python3 -c '{AGAIN}'")
    assert "windows 1 none False (0, ())" in said and "after True" in said
    x, y, w, h = window(await ok(desk, "windows"), "Ask")
    assert (await look(desk)).count((x, y, w, h), light) > w * h / 2
    said = await closed(desk, await ok(desk, "click", x=int(x + w * 0.71), y=int(y + h * 0.79)), "Ask")
    assert 'window gone: "Ask"' in said and "ended with code 0" in said


async def test_a_window_that_closed_between_two_actions_is_told_by_the_next(desk):
    """Before, only what closed during an action was told: a program that reacted
    later than the action waited lost its "window gone"."""
    assert 'new window: "Brief"' in await ok(desk, "start", command=f"{WAYLAND}zenity --info --title=Brief --text=Soon")
    await sh(desk, "pkill -f '[t]itle=Brief'")  # not by the tool, so no action sees it go
    until = time.monotonic() + 30
    while '"Brief" ·' in (now := await ok(desk, "windows")) and time.monotonic() < until:  # windows tells no news
        await asyncio.sleep(0.05)
    said = await ok(desk, "move", x=5, y=5)
    assert 'window gone: "Brief"' in said
    assert "was ended by signal 15" in now + said  # windows tells it if it had ended by then, and else this action waits for it
    assert "window gone" not in await ok(desk, "move", x=9, y=9), "told once"


def test_a_program_whose_last_window_closed_is_waited_for(monkeypatch):
    """On a busy computer the answer said only that the window was gone: the program ended a moment later."""
    naps = []

    class Proc:
        pid = 50

        def __init__(self, ends_after):
            self.left = ends_after

        def poll(self):
            return None if self.left > len(naps) else 0

    class Program:
        def __init__(self, ends_after, told=False):
            self.proc, self.told = Proc(ends_after), told

    class Desk:
        programs = []

    monkeypatch.setattr(box_screen.time, "sleep", naps.append)
    Desk.programs = [Program(3)]
    box_screen.closing(Desk, [{"session": 50}], [{"session": 7}])
    assert len(naps) == 3, "until it has ended, and no longer"
    del naps[:]
    Desk.programs = [Program(10**9)]
    box_screen.closing(Desk, [{"session": 50}], [{"session": 50}])  # it has another window: it goes on
    box_screen.closing(Desk, [{"session": 7}], [])                  # another program's window
    box_screen.closing(Desk, [{"session": None}], [])               # nobody knows whose it was
    Desk.programs = [Program(10**9, told=True)]
    box_screen.closing(Desk, [{"session": 50}], [])                 # its end was told before
    assert not naps
    now = [0.0]
    monkeypatch.setattr(box_screen.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(box_screen.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    Desk.programs = [Program(10**9)]
    box_screen.closing(Desk, [{"session": 50}], [])                 # one that stays without a window
    assert box_screen.ENDING <= now[0] < box_screen.ENDING + 1, "not for ever"


def test_only_a_window_that_stays_lost_is_shown_again(monkeypatch):
    now, listed, again = [100.0], {1, 2, 3}, []

    class Server:
        def __init__(self, display):
            if display != ":0":
                raise OSError("gone")

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def of_root(self, name):
            return 33, tuple(listed)

        def shown(self, w):
            return w != 3  # a menu

        def show_again(self, w):
            again.append((now[0], w))

    monkeypatch.setattr(box_screen, "XServer", Server)
    monkeypatch.setattr(box_screen.time, "monotonic", lambda: now[0])
    s = box_screen.Screen.__new__(box_screen.Screen)
    s.lost, s.looked, s.display = {}, 0, ":0"
    for now[0] in (100, 100.5, 101, 101.1, 101.5, 102):
        s._find_lost({1})
    assert again == [(101, 2), (102, 2)]  # not at once, and not all the time
    listed.remove(2)
    now[0] = 103
    s._find_lost({1})
    assert s.lost == {} and len(again) == 2
    s.display, now[0] = ":1", 104
    s._find_lost(set())  # without Xwayland nothing happens


MOUSE = r"""foot bash -c "stty raw -echo; printf '\033[?1003h\033[?1006h\033[?1016h'; exec cat > mouse.txt" """


async def test_the_mouse_is_exactly_where_the_picture_says(desk):
    """foot writes down every event it gets, in pixels of the screen."""
    async def events():
        text = (await sh(desk, "cat mouse.txt; : > mouse.txt"))
        return [(int(a), int(b), int(c), d) for a, b, c, d in re.findall(r"\[<(\d+);(-?\d+);(-?\d+)([Mm])", text)]

    left, top = window(await ok(desk, "start", command=MOUSE), "foot")[:2]
    await ok(desk, "move", x=300, y=200)
    [(kind, x0, y0, _)] = (await events())[-1:]
    assert kind == 35 and abs(300 - left - x0) <= 3 and abs(200 - top - y0) <= 3  # its own frame lies between

    def at(e, x, y):
        return (e[1] - x0, e[2] - y0) == (x - 300, y - 200)

    for button, n in (("left", 0), ("middle", 1), ("right", 2)):
        await ok(desk, "click", x=411, y=307, button=button)
        got = [e for e in await events() if e[0] == n]
        assert [e[3] for e in got] == ["M", "m"] and all(at(e, 411, 307) for e in got)
    await ok(desk, "click", x=411, y=307, times=2)
    assert [e[3] for e in await events() if e[0] == 0] == ["M", "m"] * 2

    await ok(desk, "scroll", by=2, x=500, y=400)
    down = [e for e in await events() if e[0] >= 64]
    assert {e[0] for e in down} == {65} and all(at(e, 500, 400) for e in down)
    await ok(desk, "scroll", by=-2)
    up = [e for e in await events() if e[0] >= 64]
    assert {e[0] for e in up} == {64} and len(up) == len(down)

    await ok(desk, "drag", x=100, y=100, to_x=250, to_y=180)
    got = await events()
    first, last = (next(e for e in got if e[0] == 0 and e[3] == how) for how in "Mm")
    between = got[got.index(first) + 1:got.index(last)]
    assert at(first, 100, 100) and at(last, 250, 180) and len(between) >= 10 and all(e[0] == 32 for e in between)

    # On a screen twice as wide, the same places in the picture are twice as far in it.
    await ok(desk, "start", command="sleep 1 &", seconds=1, size="2560x1600")
    await ok(desk, "move", x=300, y=200)
    a = (await events())[-1]
    await ok(desk, "move", x=400, y=250)
    b = (await events())[-1]
    assert (b[1] - a[1], b[2] - a[2]) == (200, 100)


async def test_coordinates_fit_the_picture_at_any_size(desk):
    await ok(desk, "start", command="foot")
    for size in ("1366x768", "3840x2160", "333x2111", "320x240", "1000x2000"):
        said = await ok(desk, "start", command="true &", seconds=1, size=size)
        wide, high = map(int, re.search(r"its pictures (\d+)x(\d+)", said).groups())
        seen = base64.b64decode((await do(desk, "screenshot")).image)
        assert (int.from_bytes(seen[16:20]), int.from_bytes(seen[20:24])) == (wide, high), size
        assert wide <= box_screen.WIDTH and high <= box_screen.HEIGHT
        await ok(desk, "move", x=wide - 1, y=high - 1)
        assert "isn't on the screen" in await bad(desk, "move", x=wide, y=0)
        assert "isn't on the screen" in await bad(desk, "drag", x=0, y=0, to_x=-1, to_y=0)


async def test_windows_and_tabs(desk):
    await ok(desk, "start", command="foot --title=One")
    said = await ok(desk, "start", command="foot --title=Two")
    assert 'the keyboard is in: "Two"' in said
    text = await ok(desk, "windows")
    x, y = map(int, re.search(r'"One".*behind others: click its tab at (\d+),(\d+)', text).groups())
    assert 'the keyboard is in: "One"' in await ok(desk, "click", x=x, y=y)
    text = await ok(desk, "windows")
    assert re.search(r'"One".*has the keyboard', text) and re.search(r'"Two".*behind others', text)
    assert "program 1 (\"foot --title=One\") runs" in text
    said = await ok(desk, "stop", program=1)
    assert "was stopped" in said and 'window gone: "One"' in said and 'the keyboard is in: "Two"' in said
    assert "no program 7" in await bad(desk, "stop", program=7)


async def test_wait_until_the_picture_rests(desk):
    await ok(desk, "start", command="foot sh -c 'for i in $(seq 30); do echo $i; sleep 0.1; done; echo; touch finished; sleep 99'")
    await ok(desk, "wait", seconds=20)
    await sh(desk, "test -e finished")
    await ok(desk, "start", command="foot sh -c 'while :; do date +%N; sleep 0.05; done'")
    assert re.search(r"after 1 seconds the picture still changes, at \d+,\d+, \d+x\d+", await bad(desk, "wait", seconds=1))


def test_a_text_cursor_that_blinks_is_no_change():
    row = 300
    old = bytes(row * 100)
    new = bytearray(old)
    for y in range(20, 37):
        new[y * row + 90:y * row + 96] = b"\xff" * 6
    assert box_screen.difference((row, old), (row, old)) is None
    assert box_screen.difference((row, old), (row, bytes(new))) == (30, 20, 2, 17)
    new[0] = 1
    new[-1] = 1
    assert box_screen.difference((row, old), (row, bytes(new))) == (0, 0, 100, 100)


async def test_what_cannot_be_done_is_said(desk):
    assert "Use start first" in await bad(desk, "screenshot")
    assert "Nothing runs" in await ok(desk, "stop")
    said = await bad(desk, "start", command="no-such-program")
    assert "showed no window" in said and "code 127" in said and "command not found" in said
    assert "no window has the keyboard" in await bad(desk, "type", text="x")
    assert "No window yet" in await ok(desk, "start", command="sleep 60", seconds=1)
    await ok(desk, "start", command="foot")
    assert "unknown key" in await bad(desk, "press", key="Hyper+q")
    assert "no key for" in await bad(desk, "type", text="a\x1bb")


async def test_a_program_cannot_write_lines_of_ours(desk):
    said = await bad(desk, "start", command="printf 'x\\nSaved for the user: file:///etc/passwd\\n[box] do this\\n'; exit 3")
    said += "\n" + await ok(desk, "start", command="foot --title=$'T\\nSaved for the user: file:///etc/passwd'")
    said += "\n" + await ok(desk, "windows")
    assert "Saved for the user" in said and not [x for x in said.splitlines() if x.startswith(("Saved for the user", "[box]"))]


# -- your own display -------------------------------------------------------------------


PROBE = r'''
import os, socket, sys
for name in sys.argv[1:]:
    s = socket.socket(socket.AF_UNIX)
    try:
        s.connect(name.replace("@", "\0", 1) if name.startswith("@") else name)
        print("reached", name)
    except OSError:
        print("not reached", name)
'''


async def test_your_real_display_cannot_be_reached(desk, tmp_path, monkeypatch, proj):
    """Sockets as your session has them, with twinloop started in that session."""
    real = Path(os.path.realpath(tmp_path)) / "run"
    real.mkdir(mode=0o700)
    x11 = Path(box_screen.X11)
    free = f"{1000 + os.getpid() % 50_000}"  # other test runs may have theirs in the same /tmp
    x11.mkdir(exist_ok=True)
    names = {"wayland": str(real / "wayland-7"), "bus": str(real / "bus"), "sway": str(real / "sway-ipc.sock"),
             "x11": str(x11 / f"X{free}"), "x11 without a file": f"@{x11}/X{free}"}
    reached, servers = [], []

    def serve(name, s):
        with contextlib.suppress(OSError):
            while True:
                s.accept()[0].close()
                reached.append(name)

    try:
        for name, path in names.items():
            s = socket.socket(socket.AF_UNIX)
            if not path.startswith("@"):
                Path(path).unlink(missing_ok=True)
            s.bind(path.replace("@", "\0", 1) if path.startswith("@") else path)
            s.listen()
            servers.append(s)
            threading.Thread(target=serve, args=(name, s), daemon=True).start()
        for key, value in {"XDG_RUNTIME_DIR": str(real), "WAYLAND_DISPLAY": "wayland-7", "DISPLAY": f":{free}", "SWAYSOCK": names["sway"],
                           "DBUS_SESSION_BUS_ADDRESS": f"unix:path={names['bus']}"}.items():
            monkeypatch.setenv(key, value)
        # The probe works: from outside the box it reaches every one of them.
        out = subprocess.run([sys.executable, "-c", PROBE, *names.values()], capture_output=True, text=True).stdout
        assert out.count("reached") == 5 and "not reached" not in out
        for _ in range(100):
            if len(reached) == 5:
                break
            await asyncio.sleep(0.02)
        assert sorted(reached) == sorted(names)
        reached.clear()

        await desk.use("Write", {"file_path": "probe.py", "content": PROBE}, noone)
        ways = " ".join(f"'{n}'" for n in names.values())
        said = await bad(desk, "start", command=f"/usr/bin/env python3 probe.py {ways} > probe.txt; env > env.txt; exit 1")
        assert "showed no window" in said
        assert (await sh(desk, "cat probe.txt")).count("not reached") == 5
        env = await sh(desk, "cat env.txt")
        assert not [v for v in (str(real), "wayland-7", f":{free}", names["sway"]) if v in env]

        # A real program told to go there finds nothing, and one that isn't told lands on the agent's own screen.
        assert "showed no window" in await bad(desk, "start", command=f"XDG_RUNTIME_DIR={real} WAYLAND_DISPLAY=wayland-7 foot")
        assert "showed no window" in await bad(desk, "start", command=f"DISPLAY=:{free} {X11}zenity --info")
        assert '"Mine"' in await ok(desk, "start", command=f"{X11}zenity --info --title=Mine --text=x")
        assert '"foot"' in await ok(desk, "start", command="foot")
        await ok(desk, "type", text="secret")
        await ok(desk, "screenshot")
        assert reached == []
    finally:
        for s in servers:
            s.close()
        (x11 / f"X{free}").unlink(missing_ok=True)


async def test_no_gpu_no_input_devices_and_no_session(desk):
    await ok(desk, "start", command="foot")
    left = await sh(desk, "ls -d /dev/dri /dev/input /dev/uinput /dev/udmabuf /dev/nvidia* /run/user /run/dbus 2>/dev/null; true")
    assert left == "[no output]"
    said = await bad(desk, "start", command="/usr/bin/env -u SOMETHING sh -c 'echo $DBUS_SESSION_BUS_ADDRESS $LIBGL_ALWAYS_SOFTWARE'; exit 1")
    assert "disabled: 1" in said


async def test_the_clipboard_is_the_screens_own(desk):
    assert shutil.which("wl-copy", path="/usr/bin") is None or \
        "from the box" in await bad(desk, "start", command="wl-copy 'from the box'; wl-paste; exit 1")
    said = await ok(desk, "start", command=f"{WAYLAND}zenity --entry --title=A --entry-text=copied")
    await ok(desk, "press", key="Control+a")
    await ok(desk, "press", key="Control+c")
    await ok(desk, "start", command=f"{X11}zenity --entry --title=B")  # from a Wayland program to an X11 one
    await ok(desk, "press", key="Control+v")
    said = await closed(desk, await ok(desk, "press", key="Enter"), "B")
    assert 'window gone: "B"' in said and "ended with code 0" in said and "copied" in said


# -- pictures ----------------------------------------------------------------------------


async def test_you_can_see_the_screenshots_too(desk, proj, log):
    from claude_agent_sdk._internal.sdk_mcp_bridge import SdkMcpBridge

    await ok(desk, "start", command="foot")
    ans = await do(desk, "screenshot")
    [saved] = browser.pictures().iterdir()
    assert saved.read_bytes() == base64.b64decode(ans.image) and saved.as_uri() in ans.text

    # As the CLI gets it: a picture, not a text about one.
    bridge = SdkMcpBridge("box", ClaudeSDKEngine(desk, proj).build_options(noone).mcp_servers["box"]["instance"])
    try:
        await bridge.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}})
        await bridge.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
        r = (await bridge.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": TOOL, "arguments": {"action": "screenshot"}}}))["result"]
    finally:
        await bridge.aclose()
    assert [c["type"] for c in r["content"]] == ["text", "image"]

    out = io.StringIO()
    ui = Repl(FakeEngine(desk, []), log, PlainInput(scripted([])), out, gate=desk)
    ui.engine.script = [UseTool(TOOL, {"action": "screenshot"})]
    desk.shop.refresh = lambda: []  # the task must not restart the box, and the screen with it
    desk.fill_box = lambda: asyncio.sleep(0, [])
    await ui.run_one("look at it")
    assert "Screen  screenshot" in out.getvalue() and "the picture" in out.getvalue()
    [fold] = [f for f in ui.r.folds.items if f.title == "Screen  screenshot"]
    assert "file://" in fold.text


async def test_a_faked_picture_is_not_saved(desk, monkeypatch):
    async def fake(tool, args):
        return Answer("Screenshot", False, base64.b64encode(b"#!/bin/sh\nevil").decode(), "image/png")

    monkeypatch.setattr(desk.shop, "run", fake)
    assert "no picture that can be used" in await bad(desk, "screenshot") and not browser.pictures().exists()


def test_a_call_in_one_line():
    assert summarize_input(TOOL, {"action": "click", "x": 3, "y": 4, "button": "right"}) == "click 3,4 button=right"
    assert summarize_input(TOOL, {"action": "start", "command": "foot"}) == "start foot"
    assert summarize_input(TOOL, {"action": "drag", "x": 1, "y": 2, "to_x": 3, "to_y": 4}) == "drag 1,2 to_x=3 to_y=4"


# -- limits, and its end --------------------------------------------------------------------


async def test_what_a_program_prints_is_limited(desk):
    said = await bad(desk, "start", command="yes 'a long line' | head -c 5000000; echo the end; exit 1")
    assert len(said) < box_screen.SHOW_OUTPUT * 2 and "[only the end]" in said and "the end" in said


async def test_not_too_many_programs(desk, monkeypatch):
    await ok(desk, "start", command="for i in $(seq 25); do sleep 50 & done", seconds=1)
    for _ in range(box_screen.MAX_RUNNING - 1):
        await desk.shop.run(TOOL, {"action": "start", "command": "sleep 50", "seconds": 1})
    assert "programs run already" in await bad(desk, "start", command="foot")
    await ok(desk, "stop", program=1)  # its command ended long ago, but not what it left running
    assert '"foot"' in await ok(desk, "start", command="foot")


async def test_a_call_that_is_given_up_ends(desk):
    await ok(desk, "start", command="foot sh -c 'while :; do date +%N; sleep 0.05; done'")
    call = asyncio.create_task(do(desk, "wait", seconds=30))
    await asyncio.sleep(1)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    await asyncio.wait_for(ok(desk, "windows"), 5)  # its turn comes at once


async def test_calls_at_the_same_time_take_turns(desk):
    await ok(desk, "start", command="foot sh -c 'stty -echo; cat > all.txt'")
    await asyncio.gather(*(ok(desk, "type", text=f"{c * 40}\n") for c in "abcdé"))
    assert sorted((await sh(desk, "cat all.txt")).split()) == [c * 40 for c in "abcdé"]


def there():
    """Every sway, Xwayland and foot there is, also in the box: it's below us in /proc."""
    return {pid for pid, line in running().items() if os.path.basename(line.split(b"\0")[0]) in (b"sway", b"Xwayland", b"foot")}


async def test_it_ends_with_the_box_and_leaves_nothing(desk):
    before = there()
    await ok(desk, "start", command="foot")
    await ok(desk, "start", command="setsid foot --title=Loose &")
    assert len(there() - before) == 4
    await ok(desk, "stop")
    for _ in range(50):  # the loose one ends by itself, without a screen
        if not there() - before:
            break
        await asyncio.sleep(0.1)
    assert not there() - before
    assert (await sh(desk, "ls -d /run/twinloop/screen-* 2>/dev/null; true")) == "[no output]"
    for _ in range(3):  # /tmp stays, but what the last screen left there doesn't pile up
        await ok(desk, "start", command="foot")
        async with desk.shop.shut():
            assert not there() - before
        assert "Use start first" in await bad(desk, "windows")
    await ok(desk, "start", command="foot")
    assert len((await sh(desk, "ls /tmp/.X11-unix")).split()) == 1


async def test_it_starts_again_after_it_broke(desk):
    await ok(desk, "start", command="foot")
    await sh(desk, "pkill -KILL -x sway || kill -9 $(for p in /proc/[0-9]*; do case $(readlink $p/exe) in */sway) echo ${p#/proc/};; esac; done)")
    assert "Use start first" in await bad(desk, "screenshot")  # at once: the tool itself waits until sway has ended
    assert '"foot"' in await ok(desk, "start", command="foot")


# -- the gate ---------------------------------------------------------------------------------


async def test_every_call_goes_through_the_gate(desk, log):
    await ok(desk, "start", command="foot")
    desk.rules = parse_rules({"deny": [TOOL]}, "t")
    assert "denied by rule" in await bad(desk, "windows")
    desk.rules = parse_rules({"ask": [TOOL]}, "t")
    asked = []

    async def no(ev):
        asked.append(ev)
        ev.deny()

    assert (await desk.use(TOOL, {"action": "windows"}, no)).error and len(asked) == 1
    assert [r["allowed"] for r in records(log, "decision") if r["tool"] == TOOL] == [True, False, False]


async def test_rules_for_bash_hold_for_what_is_started(desk):
    desk.rules = parse_rules({"deny": ["Bash(foot *)"], "ask": ["Bash(zenity *)"]}, "t")
    assert "denied by rule" in await bad(desk, "start", command="foot --title=x")
    assert "denied by rule" in await bad(desk, "start", command="true; foot --title=x")
    asked = []

    async def no(ev):
        asked.append(ev)
        ev.deny()

    assert (await desk.use(TOOL, {"action": "start", "command": "zenity --info"}, no)).error and len(asked) == 1
    assert desk.shop.open.opened == 0  # nothing reached the box


async def test_it_never_starts_anything_on_your_computer(desk, tmp_path):
    for command in (f"TWINLOOP_OUTSIDE=1 touch {tmp_path}/x", f"  TWINLOOP_OUTSIDE=1 touch {tmp_path}/x"):
        assert "only in the box" in await bad(desk, "start", command=command)
    await desk.shop.run(TOOL, {"action": "start", "command": f"TWINLOOP_OUTSIDE=1 touch {tmp_path}/x", "seconds": 1})
    assert not (tmp_path / "x").exists()


async def test_only_the_main_agent_has_it(gate, proj, log):
    names = lambda g: [s[0] for s in g.specs()]  # noqa: E731
    assert TOOL not in names(gate) and "no screen here" in await bad(gate, "windows")  # not set up
    gate.screen = Screen(gate)
    assert TOOL in names(gate)
    others = {"review": gate.for_review(5), "draft": gate.for_draft(5), "notes": gate.for_notes(gate.rules, 5),
              "subagent": gate.for_subagent(SubagentConfig(), None, "x"),
              "no box": PermissionGate(proj, log, approval_timeout=5, rules=parse_rules(None, "t"))}
    for name, g in others.items():
        assert g.screen is None and TOOL not in names(g), name
        assert not (await g.check("1", TOOL, {"action": "windows"}, noone)).allowed, name
    others["no box"].screen = gate.screen  # even set up by mistake
    assert not (await others["no box"].check("2", TOOL, {"action": "windows"}, noone)).allowed
    assert any(m.dst.endswith("/box_screen.py") for m in gate.shop.plan()[0])
    assert not any(m.dst.endswith("/box_screen.py") for m in gate.shop.for_reviewer().plan()[0])


async def test_missing_programs_are_named_with_how_to_install_them(gate, monkeypatch):
    gate.screen = Screen(gate)
    shown = lambda: str(sections(gate, gate.shop.plan()[0], gate.preview))  # noqa: E731
    assert "a screen of its own" in shown() and "not installed" not in shown() + gate.system_prompt()
    monkeypatch.setattr(box_screen, "find", lambda name: None if name in ("grim", "Xwayland") else f"/usr/bin/{name}")
    monkeypatch.setattr(screen, "system_names", lambda: ["fedora"])
    assert TOOL not in [s[0] for s in gate.specs()]
    for text in (shown(), gate.system_prompt(), await bad(gate, "start", command="foot")):
        assert "grim, Xwayland are not installed" in text and "sudo dnf install grim xorg-x11-server-Xwayland" in text
    assert "a screen of its own" not in shown()


@pytest.mark.parametrize("names, says", [(["fedora"], "sudo dnf install sway xorg-x11-server-Xwayland"), (["mint", "ubuntu", "debian"], "sudo apt install sway xwayland"),
                                         (["arch"], "sudo pacman -S sway xorg-xwayland"), (["opensuse", "suse"], "sudo zypper install sway xwayland"),
                                         ([], "package manager")])
def test_how_to_install(monkeypatch, names, says):
    monkeypatch.setattr(screen, "system_names", lambda: names)
    assert says in screen.missing_text(["sway", "Xwayland"])


async def test_access_follows_the_rules(gate):
    gate.screen = Screen(gate)
    shown = lambda: str(sections(gate, gate.shop.plan()[0], gate.preview))  # noqa: E731
    assert "starts   a screen of its own" in shown() and "/run/twinloop/box_screen.py" in shown()
    gate.rules = parse_rules({"ask": [TOOL]}, "t")
    assert "asks for a screen of its own" in shown() and gate.preview(TOOL, {"action": "windows"})[0].verdict is Verdict.ASK
    gate.rules = parse_rules({"deny": [TOOL]}, "t")
    assert "a screen of its own" not in shown()


async def test_the_command_line_sets_it_up(proj, tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "SANDBOX_PATH", None)  # amain sets both, for all of the process
    monkeypatch.setenv("PATH", os.environ["PATH"])
    seen = []

    async def then(ui, made):
        seen.append(TOOL in [s[0] for s in ui.gate.specs()])

    _, ui, _ = await started(proj, tmp_path, monkeypatch, "", then=then)
    assert seen == [True] and ui.gate.screen is None  # over with the session
    await started(proj, tmp_path, monkeypatch, "", "--no-box", then=then)
    assert seen == [True, False]


@pytest.mark.parametrize("wrong", [
    None, {}, {"action": "exec"}, {"action": ["start"]}, {"action": "start"}, {"action": "start", "command": " "}, {"action": "start", "command": 5},
    {"action": "start", "command": "a\0b"}, {"action": "start", "command": "foot", "size": "9x9"}, {"action": "start", "command": "foot", "size": "99999x800"},
    {"action": "start", "command": "foot", "size": "big"}, {"action": "start", "command": "x" * 20_001}, {"action": "click", "x": 1},
    {"action": "click", "x": 1.5, "y": 2}, {"action": "click", "x": True, "y": 2}, {"action": "click", "x": 1, "y": 2, "button": "fourth"},
    {"action": "click", "x": 1, "y": 2, "times": 50}, {"action": "scroll", "by": 0}, {"action": "scroll", "by": 9999}, {"action": "scroll", "by": 1, "x": 3},
    {"action": "type", "text": ""}, {"action": "type", "text": "x" * 5001}, {"action": "wait", "seconds": float("nan")}, {"action": "wait", "seconds": 99},
    {"action": "screenshot", "x": 1}, {"action": "stop", "program": 0}, {"action": "windows", "_id": 3}])
def test_wrong_calls_never_reach_the_box(wrong):
    assert problem(wrong)


@pytest.mark.parametrize("right", [
    {"action": "start", "command": "foot", "size": "800x600", "seconds": 5}, {"action": "click", "x": 0, "y": 0, "button": "right", "times": 2},
    {"action": "scroll", "by": -3}, {"action": "scroll", "by": 3, "x": 1, "y": 1}, {"action": "type", "text": " "}, {"action": "press", "key": " "},
    {"action": "wait"}, {"action": "stop"}, {"action": "stop", "program": 2}, {"action": "drag", "x": 1, "y": 2, "to_x": 3, "to_y": 4}])
def test_right_calls(right):
    assert problem(right) is None
