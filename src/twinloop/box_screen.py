"""Runs INSIDE the box, loaded by box_helper.py: a screen without a monitor,
and any GUI program on it, for the agent's Screen tool.

    helper -> run(args) -> sway (headless, drawn by the processor) <- the programs
                        -> Hands: mouse and keys, over sway's own socket
                        -> grim: pictures

The box is the wall: your display, clipboard, keyboard, D-Bus and GPU aren't
in it. Everything here is one of the box's processes and ends with it. What a
program shows or prints is text and a picture for the model, nothing more.

Only the standard library, and nothing from twinloop.
"""

import base64
import codecs
import collections
import contextlib
import ctypes
import errno
import fcntl
import glob
import json
import math
import os
import platform
import re
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

# Fixed places, all in /usr, which is in every box: never a program from PATH.
PLACES = ("/usr/bin", "/usr/local/bin")
PROGRAMS = ("sway", "grim", "Xwayland")

WIDTH, HEIGHT = 1280, 800     # of the screen at first, and the most a picture has
SMALLEST, BIGGEST = (320, 240), (3840, 2160)
MAX_IMAGE = 3_500_000   # bytes, as in box_helper.py
MAX_TEXT = 30_000       # characters of one answer
MAX_NAME = 200          # ... of one title or command
MAX_OUTPUT = 20_000     # characters kept of what a program prints
SHOW_OUTPUT = 1500      # ... and told
MAX_RUNNING = 20        # programs at once
BOOT = 15.0             # seconds for the screen to start
STEP = 15.0             # ... for one picture, or one answer of sway
OPEN = 20.0             # ... for a program's first window
DRAWN = 5.0             # ... until there is something in it
LEFT = 5.0              # ... for that after its command ended well
SETTLE, CALM = 1.5, 0.2      # after an action: at most so long, until so long nothing changes
ENDING = 3.0            # ... for a program to end whose last window closed, and for sway to end after it hung up
WAIT, MAX_WAIT, STILL = 10.0, 30.0, 0.6  # the same for wait
CARET = (4, 64)         # a change no bigger than this is a blinking text cursor
KEY_GAP = 0.004         # between two keys
LOST = 1                # before an X11 window that sway doesn't show is shown again
NEW_KEYS = 0.25         # for X11 programs to learn a new key map

CONFIG = """xwayland force
workspace_layout tabbed
swaybg_command -
swaynag_command -
default_floating_border normal
focus_follows_mouse no
mouse_warping none
focus_on_window_activation focus
output * resolution {w}x{h}
exec printenv DISPLAY > '{dir}/display.new' && mv '{dir}/display.new' '{dir}/display'
"""

BUTTONS = {"left": 0x110, "right": 0x111, "middle": 0x112}
# Keys by their numbers in Linux (input-event-codes.h), on an American keyboard.
MODIFIERS = {"shift": (42, 1), "control": (29, 4), "ctrl": (29, 4), "alt": (56, 8), "super": (125, 64), "meta": (125, 64)}  # and their bit
KEYS = {"enter": 28, "return": 28, "tab": 15, "escape": 1, "esc": 1, "backspace": 14, "delete": 111, "insert": 110, "space": 57,
        "up": 103, "down": 108, "left": 105, "right": 106, "home": 102, "end": 107, "pageup": 104, "pagedown": 109, "arrowup": 103,
        "arrowdown": 108, "arrowleft": 105, "arrowright": 106, "menu": 127, "print": 99,
        **{f"f{n}": 58 + n for n in range(1, 11)}, "f11": 87, "f12": 88}
CHARACTERS = {"\n": (28, 0), "\t": (15, 0), " ": (57, 0)}  # each one's key, and whether with Shift
for _first, _plain, _shifted in ((2, "1234567890-=", "!@#$%^&*()_+"), (16, "qwertyuiop[]", "QWERTYUIOP{}"), (30, "asdfghjkl;'`", 'ASDFGHJKL:"~'),
                                 (43, "\\zxcvbnm,./", "|ZXCVBNM<>?")):
    for _i, _pair in enumerate(zip(_plain, _shifted)):
        CHARACTERS.update({_c: (_first + _i, _n) for _n, _c in enumerate(_pair)})
SPARE = range(183, 195)  # F13 to F24: all other characters take turns on them
KEYMAP = """xkb_keymap {
xkb_keycodes { include "evdev+aliases(qwerty)" };
xkb_types { include "complete" };
xkb_compat { include "complete" };
xkb_symbols { include "pc+us+inet(evdev)" %s };
};"""


class Problem(Exception):
    """Something the agent should be told."""


class Broken(Problem):
    """sway hung up, so it is ending or has ended."""


def find(name):
    """Where this program is, or None."""
    return next((p for d in PLACES if os.access(p := f"{d}/{name}", os.X_OK) and os.path.realpath(p).startswith("/usr/")), None)


def missing():
    return [p for p in PROGRAMS if find(p) is None]


def flat(text, limit=MAX_NAME):
    """On one line, so that nothing a program says can look like a line of ours."""
    text = " ".join(str(text)[:limit * 4].split())
    return text if len(text) <= limit else f"{text[:limit]} [cut]"


def said(text):
    return json.dumps(text, ensure_ascii=False)


# -- SwayFX -------------------------------------------------------------------------
#
# Plain sway draws into ordinary memory (pixman). SwayFX can only draw with
# OpenGL: Mesa does that on the processor too, but it wants its pictures as
# "dma-buf" files, which come from /dev/dri (the GPU) or /dev/udmabuf (memory).
# The box has neither, and shouldn't. So this process stands in for the second:
# it starts sway with a filter that hands two requests to it, "make a dma-buf
# of this memory" and "I'm about to use it", and answers with the memory
# itself. Nothing leaves the box for it, and sway gets no right it hadn't.

UDMABUF = "/dev/udmabuf"  # in the box, /dev is a folder in its own memory
UDMABUF_CREATE, DMA_BUF_SYNC = 0x40187542, 0x40086200
NOTIF_RECV, NOTIF_SEND, NOTIF_ADDFD = 0xC0502100, 0xC0182101, 0x40182103
MACHINES = {"x86_64": (0xC000003E, 16, 317), "aarch64": (0xC00000B7, 29, 277)}  # its number, those of ioctl and seccomp


class _Program(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_char_p)]


def _filter(arch, ioctl):
    def op(code, k, yes=0, no=0):
        return struct.pack("=HBBI", code, yes, no, k)
    load, equal, give = 0x20, 0x15, 0x06
    return b"".join([op(load, 4), op(equal, arch, 0, 5), op(load, 0), op(equal, ioctl, 0, 3), op(load, 24),
                     op(equal, UDMABUF_CREATE, 2), op(equal, DMA_BUF_SYNC, 1), op(give, 0x7FFF0000), op(give, 0x7FC00000)])


def _answer(listener):
    """One request of sway's (or of a program it started)."""
    asked = bytearray(80)
    fcntl.ioctl(listener, NOTIF_RECV, asked)
    n, task = struct.unpack_from("=QI", asked)
    _, what, where = struct.unpack_from("=3Q", asked, 32)
    code = 0
    if what & 0xFFFFFFFF == UDMABUF_CREATE:
        try:
            with open(f"/proc/{task}/mem", "rb", 0) as mem:
                mem.seek(where)
                fd, _, offset, _ = struct.unpack("=IIQQ", mem.read(24))
            if offset:
                raise OSError(errno.EINVAL, "only whole files")
            got = os.open(f"/proc/{task}/fd/{fd}", os.O_RDWR | os.O_CLOEXEC)
            try:
                fcntl.ioctl(listener, NOTIF_ADDFD, struct.pack("=QIIII", n, 2, got, 0, os.O_CLOEXEC))  # 2: this is the answer
                return
            finally:
                os.close(got)
        except OSError as exc:
            code = -(exc.errno or errno.EINVAL)
    fcntl.ioctl(listener, NOTIF_SEND, struct.pack("=QqiI", n, 0, code, 0))


def stand_in(argv):
    """Run sway and answer those requests until it ends."""
    arch, ioctl, seccomp = MACHINES[platform.machine()]
    os.close(os.open(UDMABUF, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600))
    ours, theirs = socket.socketpair()
    child = os.fork()
    if child == 0:
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            code = _filter(arch, ioctl)
            if libc.prctl(38, 1, 0, 0, 0):  # no new rights from here on: what the kernel wants for a filter
                raise OSError(ctypes.get_errno(), "prctl")
            fd = libc.syscall(seccomp, 1, 8, ctypes.byref(_Program(len(code) // 8, code)))
            if fd < 0:
                raise OSError(ctypes.get_errno(), "seccomp")
            socket.send_fds(theirs, [b"x"], [fd])
            os.close(fd)
            os.execv(argv[0], argv)
        except BaseException as exc:
            print(f"sway couldn't be started: {exc!r}", file=sys.stderr, flush=True)
        os._exit(1)
    theirs.close()
    fds = socket.recv_fds(ours, 1, 1)[1]
    if fds:
        over, poll = os.pidfd_open(child), select.poll()
        poll.register(over, select.POLLIN)
        poll.register(fds[0], select.POLLIN)
        while over not in (ready := dict(poll.poll())):
            if ready[fds[0]] & select.POLLIN:
                with contextlib.suppress(OSError):  # who asked is gone already
                    _answer(fds[0])
            else:
                poll.unregister(fds[0])
    return os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])


# -- the mouse ------------------------------------------------------------------------


class Hands:
    """A mouse and a keyboard, as a small Wayland client: sway has requests
    for that (virtual pointer and keyboard). They are always the same two:
    with a new keyboard for each text (as wtype does it), X11 programs read
    the first keys by the map of the one before."""

    REGISTRY, FIRST = 2, 3

    def __init__(self, path):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(STEP)
        self.buf, self.there, self.last = b"", {}, 2
        try:
            self.sock.connect(path)
            self._send(1, 1, struct.pack("=I", self.REGISTRY))
            self.sync()
            seat, mice, keys = (self._bind(x) for x in ("wl_seat", "zwlr_virtual_pointer_manager_v1", "zwp_virtual_keyboard_manager_v1"))
            self.mouse, self.board = self._new(), self._new()
            self._send(mice, 0, struct.pack("=II", seat, self.mouse))
            self._send(keys, 0, struct.pack("=II", seat, self.board))
            self.extra = {}
            self._keymap()
        except BaseException:
            self.sock.close()
            raise

    def _new(self):
        self.last += 1
        return self.last

    def _send(self, obj, what, body=b"", fds=()):
        data = struct.pack("=II", obj, (8 + len(body)) << 16 | what) + body
        try:
            if fds:
                socket.send_fds(self.sock, [data], fds)
            else:
                self.sock.sendall(data)
        except OSError as exc:
            raise (Problem if isinstance(exc, TimeoutError) else Broken)(f"the screen doesn't answer: {exc}") from None

    def _bind(self, name):
        if name not in self.there:
            raise Problem(f"this sway has no {name}: a newer one is needed")
        text = name.encode() + b"\0"
        text = struct.pack("=I", len(text)) + text + b"\0" * (-len(text) % 4)
        new = self._new()
        self._send(self.REGISTRY, 0, struct.pack("=I", self.there[name]) + text + struct.pack("=II", 1, new))
        return new

    def sync(self):
        """Until sway has done all of it."""
        done = self._new()
        self._send(1, 0, struct.pack("=I", done))
        while True:
            while len(self.buf) >= 8:
                obj, head = struct.unpack_from("=II", self.buf)
                if len(self.buf) < head >> 16:
                    break
                body, self.buf = self.buf[8:head >> 16], self.buf[max(head >> 16, 8):]
                if obj == done:
                    return
                if (obj, head & 0xFFFF) == (1, 0):
                    raise Problem(f"the screen refused that: {flat(body[12:].rstrip(bytes(1)).decode('utf-8', 'replace'))}")
                if (obj, head & 0xFFFF) == (self.REGISTRY, 0):
                    name, size = struct.unpack_from("=II", body)
                    self.there[body[8:7 + size].decode("utf-8", "replace")] = name
            try:
                data = self.sock.recv(1 << 16)
            except OSError as exc:
                raise (Problem if isinstance(exc, TimeoutError) else Broken)(f"the screen doesn't answer: {exc}") from None
            if not data:
                raise Broken("the screen ended")
            self.buf += data

    def _do(self, what, *numbers):
        self._send(self.mouse, what, struct.pack(f"={len(numbers) + 1}I", int(time.monotonic() * 1000) & 0xFFFFFFFF, *numbers))
        self._send(self.mouse, 4)  # that was all of one movement
        self.sync()

    def move(self, x, y, size):
        """To the middle of this pixel of a picture this big, whatever the screen has."""
        self._do(1, 2 * x + 1, 2 * y + 1, 2 * size[0], 2 * size[1])

    def button(self, button, down):
        self._do(2, BUTTONS[button], int(down))

    def notch(self, step):
        """The wheel, by one: 1 is down, -1 is up."""
        self._send(self.mouse, 5, struct.pack("=I", 0))
        self._do(7, 0, 15 * 256 * step & 0xFFFFFFFF, step & 0xFFFFFFFF)

    def _keymap(self):
        more = "".join(f"key <FK{13 + k - SPARE[0]}> {{ type[Group1] = \"ONE_LEVEL\", [ U{ord(c):04X} ] }}; " for c, k in self.extra.items())
        data = (KEYMAP % more).encode() + b"\0"
        fd = os.memfd_create("keymap", os.MFD_CLOEXEC)
        try:
            os.write(fd, data)
            self._send(self.board, 0, struct.pack("=II", 1, len(data)), [fd])
        finally:
            os.close(fd)
        self.sync()

    def _key(self, key, down):
        self._send(self.board, 1, struct.pack("=III", int(time.monotonic() * 1000) & 0xFFFFFFFF, key, int(down)))

    def tap(self, key, mods=()):
        """One key, with these of MODIFIERS held."""
        held = 0
        try:
            for code, bit in mods:
                held |= bit
                self._key(code, True)
                self._send(self.board, 2, struct.pack("=4I", held, 0, 0, 0))
            self._key(key, True)
            self._key(key, False)
        finally:
            for code, _ in mods[::-1]:
                self._key(code, False)
            if mods:
                self._send(self.board, 2, bytes(16))
        self.sync()
        time.sleep(KEY_GAP)

    def learn(self, characters, x11):
        """Put these, at most as many as there are spare keys, on the keyboard."""
        if set(characters) <= set(self.extra):
            return
        self.extra = dict(zip(characters, SPARE))
        self._keymap()
        self.tap(*MODIFIERS["shift"][:1])  # programs get the new map with the next key
        if x11:
            time.sleep(NEW_KEYS)

    def character(self, c, mods=()):
        key, shifted = CHARACTERS.get(c) or (self.extra[c], 0)
        self.tap(key, (*mods, MODIFIERS["shift"]) if shifted and MODIFIERS["shift"] not in mods else mods)

    def write(self, text, x11):
        while text:
            new, end = {}, 0
            for end, c in enumerate(text, 1):
                if c not in CHARACTERS and c not in new:
                    if len(new) == len(SPARE):
                        end -= 1
                        break
                    new[c] = True
            self.learn(list(new), x11)
            for c in text[:end]:
                if stopped():
                    raise Problem("stopped")
                self.character(c)
            text = text[end:]


# -- the screen -------------------------------------------------------------------------


class Running:
    """One program the agent started, with the end of what it prints."""

    def __init__(self, n, command, env):
        self.n, self.command, self.told, self.ending = n, command, False, False
        self.text = collections.deque()
        self.size = 0
        self.proc = subprocess.Popen(["/bin/bash", "-c", command], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     env=env, start_new_session=True)
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        decode = codecs.getincrementaldecoder("utf-8")("replace").decode
        with self.proc.stdout as out:
            while data := out.read1(1 << 14):
                self.text.append(decode(data))
                self.size += len(self.text[-1])
                while self.size - len(self.text[0]) >= MAX_OUTPUT:
                    self.size -= len(self.text.popleft())

    def alive(self):
        """It, or something it left running in the background."""
        if self.proc.poll() is None:
            return True
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(self.proc.pid, 0)
            return True
        return False

    def printed(self):
        text = "".join(self.text.copy()).strip()
        return "" if not text else ("[only the end] " if len(text) > SHOW_OUTPUT else "") + said(text[-SHOW_OUTPUT:])

    def state(self):
        code = self.proc.poll()
        if code is not None:
            self.reader.join(0.5)  # its last words; a program it left behind can hold the pipe
        how = "runs" if code is None else "was stopped" if self.ending else f"ended with code {code}" if code >= 0 else f"was ended by signal {-code}"
        return f"program {self.n} ({said(flat(self.command))}) {how}" + (f". It printed: {text}" if (text := self.printed()) else "")

    def end(self):
        self.ending = True
        for how, seconds in ((signal.SIGTERM, 1.0), (signal.SIGKILL, 5.0)):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self.proc.pid, how)
            until = time.monotonic() + seconds
            with contextlib.suppress(ProcessLookupError, PermissionError):
                while time.monotonic() < until:
                    self.proc.poll()
                    os.killpg(self.proc.pid, 0)
                    time.sleep(0.02)
                continue
            break
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.proc.wait(1)


class Screen:
    def __init__(self, size):
        if lacks := missing():
            raise Problem(f"these programs aren't in the box: {', '.join(lacks)}")
        place = "/run/twinloop" if os.access("/run/twinloop", os.W_OK) else None  # in memory, and goes with the box
        self.dir = tempfile.mkdtemp(prefix="screen-", dir=place)
        self.size = size
        self.blocks = 1  # its sides are multiples of this
        self.programs, self.count = [], 0
        self.lost, self.looked = {}, 0  # X11 windows that sway doesn't show, and since when; when that was looked at
        self.ipc = self.hands = None
        self.last = None  # the windows of the last news: what closed between two actions is told by the next
        self.log = open(f"{self.dir}/log", "w+b")
        self.proc = None
        try:
            self._start()
        except (Problem, OSError, ValueError, struct.error) as exc:
            words = self._said()
            self.close()
            raise Problem(f"the screen couldn't start ({flat(exc)})\n{words}".strip()) from None
        except BaseException:
            self.close()
            raise

    def _start(self):
        _clear_x11()
        sway = find("sway")
        env = {"PATH": ":".join(PLACES), "HOME": self.dir, "XDG_RUNTIME_DIR": self.dir, "LC_ALL": "C.UTF-8", **SOFTWARE,
               "WLR_BACKENDS": "headless", "WLR_LIBINPUT_NO_DEVICES": "1", "WLR_RENDERER": "pixman", "SWAY_UNSUPPORTED_GPU": "true"}
        argv = [sway, "-c", f"{self.dir}/config"]
        version = subprocess.run([sway, "--version"], env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=STEP).stdout
        if special := b"swayfx" in version.lower():
            if platform.machine() not in MACHINES:
                raise Problem("SwayFX can't draw without a GPU on this kind of processor. Plain sway can")
            del env["WLR_RENDERER"]
            env["WLR_RENDERER_FORCE_SOFTWARE"] = "1"
            argv = [sys.executable, "-I", "-S", os.path.abspath(__file__), *argv]
            self.blocks = 4  # Mesa draws in blocks of 4x4, and SwayFX ends if one doesn't fit into the memory
        self.size = self.fitting(self.size)
        with open(f"{self.dir}/config", "w") as f:
            f.write(CONFIG.format(w=self.size[0], h=self.size[1], dir=self.dir))
        self.proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=self.log, stderr=subprocess.STDOUT, env=env, cwd=self.dir,
                                     start_new_session=True)
        found = {}

        def up():
            for what, pattern in (("ipc", "sway-ipc.*.sock"), ("wayland", "wayland-[0-9]"), ("display", "display")):
                found[what] = next(iter(glob.glob(f"{self.dir}/{pattern}")), None)
            return all(found.values())

        self._until(up, BOOT, "it took too long")
        if special:
            os.unlink(UDMABUF)  # sway has it open; programs must not think there is one
        self.ipc = found["ipc"]
        with open(found["display"]) as f:
            self.display = f.read().strip()
        self.hands = Hands(found["wayland"])
        self._until(lambda: _managed(self.display), BOOT, "Xwayland, for X11 programs, doesn't answer")
        # What programs get. No D-Bus: there is none in the box, and looking for one takes some of them long.
        self.env = {**{k: v for k, v in os.environ.items() if k not in ("SWAYSOCK", "I3SOCK")}, **SOFTWARE,
                    "XDG_RUNTIME_DIR": self.dir, "WAYLAND_DISPLAY": os.path.basename(found["wayland"]), "DISPLAY": self.display,
                    "XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "sway", "DBUS_SESSION_BUS_ADDRESS": "disabled:",
                    "GTK_IM_MODULE": "simple", "XMODIFIERS": "@im=none", "GTK_A11Y": "none", "NO_AT_BRIDGE": "1", "GTK_USE_PORTAL": "0",
                    "GDK_DISABLE": "vulkan", "QT_QPA_PLATFORM": "wayland;xcb", "ELECTRON_OZONE_PLATFORM_HINT": "auto"}
        self.env.setdefault("LANG", "C.UTF-8")

    def fitting(self, size):
        return tuple(-(-n // self.blocks) * self.blocks for n in size)

    def _until(self, ready, seconds, why):
        until = time.monotonic() + seconds
        while not ready():
            if self.proc.poll() is not None:
                raise Problem("sway ended")
            if stopped():
                raise Problem("stopped")
            if time.monotonic() > until:
                raise Problem(why)
            time.sleep(0.03)

    def _said(self):
        self.log.seek(0, 2)
        self.log.seek(max(0, self.log.tell() - 20_000))
        lines = [x for x in self.log.read().decode("utf-8", "replace").splitlines() if x.strip()]
        return "\n".join(flat(x, 300) for x in lines[-8:])

    @property
    def dead(self):
        return self.proc.poll() is not None

    def ended(self):
        """After sway hung up: wait until it has ended too, so that what is said next is true.
        Without this, a call right after it broke was told that the screen doesn't answer."""
        until = time.monotonic() + ENDING
        while not self.dead and time.monotonic() < until and not stopped():
            time.sleep(0.02)
        return self.dead

    def close(self):
        for p in self.programs:
            p.end()
        if self.hands is not None:
            self.hands.sock.close()
        if self.proc is not None:
            for how in (signal.SIGTERM, signal.SIGKILL):  # the first lets Xwayland tidy up
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(self.proc.pid, how)
                until = time.monotonic() + 3
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    while time.monotonic() < until:
                        self.proc.poll()
                        os.killpg(self.proc.pid, 0)
                        time.sleep(0.02)
            self.proc.wait()
        self.log.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    # -- asking sway --------------------------------------------------------------------

    def ask(self, kind, text=""):
        """sway's own requests: 0 is a command, 4 the tree of windows."""
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(STEP)
            try:
                s.connect(self.ipc)
                s.sendall(b"i3-ipc" + struct.pack("=II", len(text.encode()), kind) + text.encode())
                with s.makefile("rb") as f:
                    head = f.read(14)
                    return json.loads(f.read(struct.unpack_from("=I", head, 6)[0]))
            except (OSError, ValueError, struct.error) as exc:  # all but a timeout: it closed the connection, or isn't there
                raise (Problem if isinstance(exc, TimeoutError) else Broken)(f"the screen doesn't answer: {exc}") from None

    def windows(self):
        """Every window: id, title, program, whether it is X11, where, focused, and where its tab is if it's behind others."""
        found = []

        def look(node, above):
            if node.get("pid") and node.get("shell"):
                r, tab = node["rect"], None
                if not node.get("visible"):
                    d = node.get("deco_rect") or {}
                    if above and d.get("width"):
                        tab = above["rect"]["x"] + d["x"] + d["width"] // 2, above["rect"]["y"] + d["y"] + d["height"] // 2
                props = node.get("window_properties") or {}
                found.append({"id": node["id"], "session": _session(node["pid"]),
                              "title": node.get("name") or "", "app": node.get("app_id") or props.get("class") or "?",
                              "x11": node["shell"] == "xwayland", "x11_id": node.get("window"), "at": (r["x"], r["y"], r["width"], r["height"]),
                              "focused": bool(node.get("focused")), "visible": bool(node.get("visible")), "tab": tab})
            for kid in [*node.get("nodes", []), *node.get("floating_nodes", [])]:
                look(kid, node)

        look(self.ask(4), None)
        self._find_lost({w["x11_id"] for w in found})
        return found

    def _find_lost(self, there):
        """Now and then an X11 window never gets to sway, although X11 shows
        it (seen with wlroots 0.20 on a busy computer: 1 in 20). Its program
        waits for ever. Hidden and shown again, it comes."""
        now = time.monotonic()
        if now < self.looked + LOST / 4:
            return
        self.looked = now
        try:
            with XServer(self.display) as x:
                lost = {w for w in x.of_root(b"_NET_CLIENT_LIST_STACKING")[1] if w not in there and x.shown(w)}
                self.lost = {w: self.lost.get(w, now) for w in lost}
                for w, since in self.lost.items():
                    if now - since >= LOST:
                        x.show_again(w)
                        self.lost[w] = time.monotonic()
        except (OSError, ValueError, struct.error):
            pass  # X11 programs are all it's about

    def about(self, w):
        fx, fy = (p / s for p, s in zip(self.picture, self.size))
        x, y, wide, high = w["at"]
        line = f"{said(flat(w['title']))} · {flat(w['app'])} · {'X11' if w['x11'] else 'Wayland'} · at {x * fx:.0f},{y * fy:.0f}, {wide * fx:.0f}x{high * fy:.0f}"
        if w["focused"]:
            line += " · has the keyboard"
        if not w["visible"]:
            line += " · behind others" + (f": click its tab at {w['tab'][0] * fx:.0f},{w['tab'][1] * fy:.0f}" if w["tab"] else "")
        return line

    # -- pictures -------------------------------------------------------------------------

    @property
    def scale(self):
        """Of the pictures. Rounded up, because grim cuts off what is less than a pixel."""
        return min(1, math.ceil(min(WIDTH / self.size[0], HEIGHT / self.size[1]) * 10**7) / 10**7)

    @property
    def picture(self):
        """The size of the pictures the agent gets, which its coordinates are in."""
        return int(self.size[0] * self.scale), int(self.size[1] * self.scale)

    def tool(self, name, *args, seconds=STEP):
        env = {"PATH": ":".join(PLACES), "HOME": self.dir, "XDG_RUNTIME_DIR": self.dir, "WAYLAND_DISPLAY": self.env["WAYLAND_DISPLAY"],
               "LC_ALL": "C.UTF-8"}
        p = subprocess.Popen([find(name) or name, *args], env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        until = time.monotonic() + seconds
        try:
            while True:
                try:
                    out, err = p.communicate(timeout=0.1)
                    break
                except subprocess.TimeoutExpired:
                    if stopped():
                        raise Problem("stopped") from None
                    if time.monotonic() > until:
                        raise Problem(f"{name} took longer than {seconds:g} seconds") from None
        finally:
            if p.poll() is None:
                p.kill()
                p.communicate()
        if p.returncode:
            raise Problem(f"{name} failed: {flat(err.decode('utf-8', 'replace'), 500)}")
        return out

    def frame(self):
        """What is on the screen: (bytes of a row, the rows)."""
        data = self.tool("grim", "-s", "1", "-t", "ppm", "-")
        head = re.match(rb"P6\s+(\d+)\s+(\d+)\s+255\s", data)
        if not head:
            raise Problem("grim sent no picture")
        return int(head[1]) * 3, data[head.end():]

    def steady(self, still, most):
        """Wait until nothing changes for `still` seconds: None, or where it still changes after `most`."""
        until = time.monotonic() + most
        last, since, where = self.frame(), time.monotonic(), None
        while True:
            if stopped():
                raise Problem("stopped")
            time.sleep(0.04)
            now = self.frame()
            at = time.monotonic()
            if (changed := difference(last, now)) and not (changed[2] <= CARET[0] and changed[3] <= CARET[1]):
                since, where = at, changed
            last = now
            if at - since >= still:
                return None
            if at >= until:
                return where or (0, 0, *self.size)


def difference(a, b):
    """The part of two pictures that differs: (x, y, width, height), or None."""
    if a == b:
        return None
    (row, old), (row2, new) = a, b
    if row != row2 or len(old) != len(new):
        return 0, 0, row2 // 3, len(new) // row2
    rows = [y for y in range(len(new) // row) if old[y * row:(y + 1) * row] != new[y * row:(y + 1) * row]]
    if not rows:
        return None
    bits = 0
    for y in rows:
        bits |= int.from_bytes(old[y * row:(y + 1) * row]) ^ int.from_bytes(new[y * row:(y + 1) * row])
    left = (row - (bits.bit_length() + 7) // 8) // 3
    right = (row - 1 - ((bits & -bits).bit_length() - 1) // 8) // 3
    return left, rows[0], right - left + 1, rows[-1] - rows[0] + 1


def blank(frame, area):
    """Whether this part of the screen has one color only."""
    (row, data), (x, y, wide, high) = frame, area
    x, wide = max(x, 0), min(x + wide, row // 3) - max(x, 0)
    rows = range(max(y, 0), min(y + high, len(data) // row))
    if wide <= 0 or not rows:
        return False
    at = rows[0] * row + x * 3
    first = data[at:at + 3] * wide
    return all(data[r * row + x * 3:r * row + (x + wide) * 3] == first for r in rows)


# No program may look for a GPU, and Mesa draws on the processor.
SOFTWARE = {"LIBGL_ALWAYS_SOFTWARE": "1", "GALLIUM_DRIVER": "llvmpipe", "__GLX_VENDOR_LIBRARY_NAME": "mesa", "VK_LOADER_DRIVERS_SELECT": "*lvp*",
            **({"__EGL_VENDOR_LIBRARY_FILENAMES": _egl} if os.path.exists(_egl := "/usr/share/glvnd/egl_vendor.d/50_mesa.json") else {})}
X11 = "/tmp/.X11-unix"


def _clear_x11():
    """Sockets of screens that ended with an earlier box: /tmp stays, and there are only so many numbers."""
    for path in glob.glob(f"{X11}/X*"):
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(1)
            try:
                s.connect(path)
            except ConnectionRefusedError:
                for old in (path, f"/tmp/.X{path.rpartition('X')[2]}-lock"):
                    with contextlib.suppress(OSError):
                        os.unlink(old)
            except OSError:
                pass


class XServer:
    """A few requests to Xwayland, without a library for it. Whatever goes wrong is an OSError, a ValueError or a struct.error."""

    def __init__(self, display):
        self.sock = socket.socket(socket.AF_UNIX)
        try:
            self.sock.settimeout(1)
            self.sock.connect(f"{X11}/X{int(display.lstrip(':').partition('.')[0])}")
            self.answers = self.sock.makefile("rb")
            self.sock.sendall(struct.pack("<BxHHHHxx", 0x6C, 11, 0, 0, 0))
            ok, size = struct.unpack("<Bx4xH", self.answers.read(8))
            setup = self.answers.read(size * 4)
            if ok != 1:
                raise ValueError("refused")
            vendor, _, _, formats = struct.unpack_from("<HHBB", setup, 16)
            self.root = struct.unpack_from("<I", setup, 32 + (vendor + 3) // 4 * 4 + 8 * formats)[0]
        except BaseException:
            self.sock.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.answers.close()
        self.sock.close()

    def ask(self, request):
        """The answer to a request. Events aren't asked for, so what comes is that or an error."""
        self.sock.sendall(request)
        head = self.answers.read(32)
        if head[:1] != b"\1":
            raise ValueError("an X11 error")
        return head + self.answers.read(struct.unpack_from("<I", head, 4)[0] * 4)

    def of_root(self, name):
        """A property of the root window: (its type, 0 when it isn't set, and up to 1000 numbers)."""
        padded = name + bytes(-len(name) % 4)
        atom = struct.unpack_from("<I", self.ask(struct.pack("<BBHHxx", 16, 1, 2 + len(padded) // 4, len(name)) + padded), 8)[0]
        if not atom:
            return 0, ()
        got = self.ask(struct.pack("<BBHIIIII", 20, 0, 6, self.root, atom, 0, 0, 1000))
        kind, _, count = struct.unpack_from("<III", got, 8)
        return kind, struct.unpack_from(f"<{count}I", got, 32) if kind and got[1] == 32 else ()

    def shown(self, window):
        """Whether X11 shows it as a window of its own (not a menu, which sway doesn't list)."""
        try:
            return self.ask(struct.pack("<BxHI", 3, 2, window))[26:28] == b"\2\0"
        except ValueError:  # it's gone
            return False

    def show_again(self, window):
        self.sock.sendall(struct.pack("<BxHI", 10, 2, window))
        time.sleep(0.05)
        self.sock.sendall(struct.pack("<BxHI", 8, 2, window))
        self.of_root(b"_NET_SUPPORTED")  # its answer comes after both were done


def _managed(display):
    """Whether Xwayland is up and sway manages its windows: one that opens sooner is never shown."""
    try:
        with XServer(display) as x:
            return x.of_root(b"_NET_SUPPORTING_WM_CHECK")[0] != 0
    except (OSError, ValueError, struct.error):
        return False


# -- the actions ----------------------------------------------------------------------------


def do_start(s, command, seconds=OPEN):
    running = [p for p in s.programs if p.alive()]
    if len(running) >= MAX_RUNNING:
        raise Problem(f"{MAX_RUNNING} programs run already. Use stop with the number of one")
    before = {w["id"] for w in s.windows()}
    s.count += 1
    p = Running(s.count, command, s.env)
    s.programs = [*running, p]
    began = time.monotonic()
    seconds = min(max(float(seconds), 1), MAX_WAIT)
    over = None
    while not {w["id"] for w in s.windows()} - before:
        now = time.monotonic()
        if p.proc.poll() is not None:
            if p.proc.returncode:
                p.told = True
                raise Problem(f"it showed no window: {p.state()}")
            over = over or now  # its command can have started it in the background
        if stopped():
            p.end()
            raise Problem("stopped")
        if s.dead:
            raise Problem("the screen ended")
        if now - began > seconds or over and now - over > LEFT:
            p.told = p.proc.poll() is not None
            return f"No window yet after {now - began:.0f} seconds: {p.state()}"
        time.sleep(0.05)
    # The window is there before the program has drawn anything in it.
    until = time.monotonic() + DRAWN
    while time.monotonic() < until and not stopped() and p.alive():
        if not any(blank(s.frame(), w["at"]) for w in s.windows() if w["id"] not in before and w["visible"]):
            break
        time.sleep(0.05)
    s.steady(CALM, 2 * SETTLE)
    return f"Started program {p.n}"


def point(s, x, y):
    wide, high = s.picture
    if not (0 <= x < wide and 0 <= y < high):
        raise Problem(f"{x},{y} isn't on the screen: it goes from 0,0 to {wide - 1},{high - 1}")
    s.hands.move(x, y, (wide, high))


def do_move(s, x, y):
    point(s, x, y)
    return f"Moved to {x},{y}"


def do_click(s, x, y, button="left", times=1):
    point(s, x, y)
    time.sleep(0.05)  # some programs look where the pointer is only with the next frame
    for _ in range(times):
        s.hands.button(button, True)
        time.sleep(0.04)
        s.hands.button(button, False)
        time.sleep(0.04)
    return f"Clicked at {x},{y}" + (f" with the {button} button" if button != "left" else "") + (f", {times} times" if times > 1 else "")


def do_drag(s, x, y, to_x, to_y, button="left"):
    point(s, to_x, to_y)  # both must be there before anything is held
    point(s, x, y)
    time.sleep(0.05)
    s.hands.button(button, True)
    try:
        for i in range(1, 21):
            time.sleep(0.02)
            point(s, x + (to_x - x) * i // 20, y + (to_y - y) * i // 20)
        time.sleep(0.05)
    finally:
        s.hands.button(button, False)
    return f"Dragged from {x},{y} to {to_x},{to_y}"


def do_scroll(s, by, x=None, y=None):
    if (x is None) != (y is None):
        raise Problem("give both x and y, or neither")
    if x is not None:
        point(s, x, y)
        time.sleep(0.05)
    for _ in range(abs(by)):
        s.hands.notch(1 if by > 0 else -1)
        time.sleep(0.01)
    return f"Scrolled {'down' if by > 0 else 'up'} by {abs(by)}"


def listener(s):
    """Keys go to the window that has the keyboard: there must be one."""
    w = next((w for w in s.windows() if w["focused"]), None)
    if w is None:
        raise Problem("no window has the keyboard. Click one first")
    return w


def do_type(s, text):
    w = listener(s)
    text = text.replace("\r\n", "\n")
    if odd := next((c for c in text if c not in CHARACTERS and not c.isprintable()), None):
        raise Problem(f"nothing typed: there is no key for {odd!r}. Use press for keys such as Escape")
    s.hands.write(text, w["x11"])
    return f"Typed {len(text)} characters into {said(flat(w['title']))}"


def do_press(s, key):
    *mods, last = [key] if len(key) == 1 else [*key[:-2].split("+"), "+"] if key.endswith("++") else key.split("+")
    held = [MODIFIERS.get(m.strip().lower()) for m in mods]
    if None in held or not (last.strip().lower() in KEYS or len(last) == 1 and (last in CHARACTERS or last.isprintable())):
        raise Problem(f"unknown key {key!r}: use a name such as Enter, Tab, Escape, Down, F5, one character, or Control+Shift+a")
    w = listener(s)
    if (code := KEYS.get(last.strip().lower())) is not None:
        s.hands.tap(code, held)
    else:
        if held and last.isascii():
            last = last.lower()  # Control+C means the key C, without Shift
        if last not in CHARACTERS:
            s.hands.learn([last], w["x11"])
        s.hands.character(last, held)
    return f"Pressed {key} in {said(flat(w['title']))}"


def do_wait(s, seconds=WAIT):
    seconds = min(max(float(seconds), 1), MAX_WAIT)
    if where := s.steady(STILL, seconds):
        fx, fy = (p / z for p, z in zip(s.picture, s.size))
        raise Problem(f"after {seconds:g} seconds the picture still changes, at {where[0] * fx:.0f},{where[1] * fy:.0f}, "
                      f"{where[2] * fx:.0f}x{where[3] * fy:.0f}")
    return "The picture has stopped changing"


def do_windows(s):
    lines = [s.about(w) for w in s.windows()] or ["No windows"]
    for p in s.programs:
        lines.append(p.state())
        p.told = p.proc.poll() is not None
    text = "\n".join(lines)
    return text if len(text) <= MAX_TEXT else f"{text[:MAX_TEXT]}\n[cut here: {len(text) - MAX_TEXT:,} more characters]"


def do_screenshot(s):
    wide, high = s.picture
    for how in (("-t", "png"), ("-t", "jpeg", "-q", "80"), ("-t", "jpeg", "-q", "40")):
        data = s.tool("grim", "-s", f"{s.scale:.7f}", *how, "-")
        if len(data) <= MAX_IMAGE:
            note = "" if s.size == (wide, high) else f", scaled down from {s.size[0]}x{s.size[1]}; coordinates are those of the picture"
            return {"text": f"Screenshot ({wide}x{high}{note})", "image": base64.b64encode(data).decode(), "type": f"image/{how[1]}"}
    raise Problem("the picture is too big. Use start with a smaller size")


def resize(s, size):
    size = s.fitting(size)
    if size == s.size:
        return
    done = s.ask(0, f"output * resolution {size[0]}x{size[1]}")
    if not done or not done[0].get("success"):
        raise Problem(f"the screen can't be {size[0]}x{size[1]}: {flat(done[0].get('error', '')) if done else ''}")
    s.size = size


def _session(pid):
    """Which of the started programs a window belongs to: each one runs in a session of its own."""
    try:
        return os.getsid(pid)
    except (OSError, TypeError, ValueError, OverflowError):
        return None


def closing(s, gone, now):
    """A program whose last window closed is about to end: wait for that, so
    that it is told together with the window. Before, on a busy computer, the
    answer said only that the window was gone, and what the program returned
    and printed came with the next action."""
    last = {w["session"] for w in gone} - {w["session"] for w in now}
    those = [p for p in s.programs if not p.told and p.proc.pid in last]
    until = time.monotonic() + ENDING
    while any(p.proc.poll() is None for p in those) and time.monotonic() < until and not stopped():
        time.sleep(0.02)


def news(s, before):
    """What came, went and ended meanwhile, and who has the keyboard."""
    now, before = s.windows(), before if s.last is None else s.last
    s.last = now
    ids, old = {w["id"] for w in now}, {w["id"] for w in before}
    out = [f"new window: {s.about(w)}" for w in now if w["id"] not in old][:10]
    out += [f"window gone: {said(flat(w['title']))}" for w in before if w["id"] not in ids][:10]
    closing(s, [w for w in before if w["id"] not in ids], now)
    for p in s.programs:
        if not p.told and p.proc.poll() is not None:
            p.told = True
            out.append(p.state())
    front = next((w for w in now if w["focused"]), None)
    return [*out, f"the keyboard is in: {said(flat(front['title']))}" if front else "no window has the keyboard"]


ACTIONS = {"start": do_start, "windows": do_windows, "screenshot": do_screenshot, "move": do_move, "click": do_click, "drag": do_drag,
           "scroll": do_scroll, "type": do_type, "press": do_press, "wait": do_wait}
QUIET_ONES = ("windows", "screenshot")  # they change nothing, so there's no news to tell

_one = threading.Lock()  # one action at a time: it's one screen
_screen = None
_now = threading.local()
_stop = set()  # calls that were given up


def stopped():
    return getattr(_now, "id", None) in _stop


def cancel(call):
    """The agent's call was given up: whatever it waits for ends soon."""
    _stop.add(call)


def _end():
    global _screen
    s, _screen = _screen, None
    if s is not None:
        s.close()


def parse_size(text):
    m = re.fullmatch(r"(\d{1,5})x(\d{1,5})", str(text))
    size = (int(m[1]), int(m[2])) if m else (0, 0)
    if not all(a <= n <= b for a, n, b in zip(SMALLEST, size, BIGGEST)):
        raise Problem(f"size looks like 1280x800, from {SMALLEST[0]}x{SMALLEST[1]} to {BIGGEST[0]}x{BIGGEST[1]}")
    return size


def do_stop(s, program=None):
    if program is None:
        _end()
        return "Everything on the screen is stopped, and the screen too. start opens a new one"
    p = next((p for p in s.programs if p.n == program), None)
    if p is None:
        raise Problem(f"there is no program {program}. windows shows them")
    p.end()
    p.told = True
    return p.state()[0].upper() + p.state()[1:]


def run(args, call=None):
    """One action: its text, or a dict with a picture. Raises Problem."""
    global _screen
    args = dict(args)
    action = args.pop("action", None)
    if action != "stop" and action not in ACTIONS:
        raise Problem(f"unknown action {action!r}: use {', '.join([*ACTIONS, 'stop'])}")
    with _one:
        _now.id = call
        try:
            if stopped():
                raise Problem("stopped")
            size = parse_size(args.pop("size")) if "size" in args else None
            for again in (True, False):
                if _screen is not None and _screen.dead:
                    _end()
                if _screen is None:
                    if action == "stop":
                        return "Nothing runs on the screen"
                    if action != "start":
                        raise Problem("nothing runs on the screen. Use start first (it ends when the box restarts, with all programs on it)")
                    _screen = Screen(size or (WIDTH, HEIGHT))
                s = _screen
                try:
                    if size:
                        resize(s, size)
                    if action == "stop" and "program" not in args:
                        return do_stop(s)
                    before = s.windows()
                    break
                except Broken:  # it broke since the last call: once it has ended, this call is one after its end
                    if not (again and s.ended()):
                        raise
            if action in QUIET_ONES:
                return ACTIONS[action](s, **args)
            try:
                out = do_stop(s, **args) if action == "stop" else ACTIONS[action](s, **args)
                if action not in ("start", "wait"):
                    s.steady(CALM, SETTLE)
            except Problem as exc:
                if isinstance(exc, Broken):
                    s.ended()
                if s.dead:
                    raise Problem(f"{exc}\nThe screen ended, with all programs on it. start opens a new one") from None
                if stopped():
                    raise
                raise Problem("\n".join([str(exc), *news(s, before)])) from None
            if size:
                out += f"\nthe screen has {s.size[0]}x{s.size[1]} pixels, its pictures {s.picture[0]}x{s.picture[1]}"
            return "\n".join([out, *news(s, before)])
        finally:
            _now.id = None
            _stop.discard(call)


if __name__ == "__main__":
    sys.exit(stand_in(sys.argv[1:]))
