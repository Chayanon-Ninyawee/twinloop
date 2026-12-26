"""Runs INSIDE the box, loaded by box_helper.py: one virtual machine at a time,
for the agent's VM tool.

    helper -> run(args) -> QEMU: the user's image (read only) under a throwaway layer
                        -> QMP: keys, mouse, pictures, snapshots
                        -> a serial line, and a USB stick to carry files

The box is the wall: QEMU has the box's rights and no more, its network ends at
the box's own localhost, and it ends with the box. What a VM shows or prints is
text and a picture for the model, nothing more.

Which images there are and the limits come with each call from outside
(vm.VM.run), never from the agent. Only the standard library, and nothing from
twinloop.
"""

import base64
import collections
import contextlib
import json
import operator
import os
import re
import resource
import shutil
import signal
import socket
import struct
import subprocess
import tempfile
import threading
import time
import zlib

# Fixed places, all in /usr, which is in every box: never a program from PATH.
PLACES = ("/usr/bin", "/usr/local/bin")
PROGRAMS = ("qemu-system-x86_64", "qemu-img")
FIRMWARE = (("/usr/share/OVMF/OVMF_CODE.fd", "/usr/share/OVMF/OVMF_VARS.fd"),
            ("/usr/share/OVMF/OVMF_CODE_4M.fd", "/usr/share/OVMF/OVMF_VARS_4M.fd"),
            ("/usr/share/edk2/x64/OVMF_CODE.4m.fd", "/usr/share/edk2/x64/OVMF_VARS.4m.fd"),
            ("/usr/share/qemu/ovmf-x86_64-code.bin", "/usr/share/qemu/ovmf-x86_64-vars.bin"))  # UEFI: code, and its settings
KVM = "/dev/kvm"

WIDTH, HEIGHT = 1280, 800   # the most a picture has; the VM is told its monitor has as much
MAX_IMAGE = 3_500_000       # bytes, as in box_helper.py
MAX_SERIAL = 500_000        # characters kept of the serial console
SHOW_SERIAL = 12_000        # ... and told at once
MAX_WAIT = 120.0            # seconds a call can wait for the VM
WAIT = 30.0                 # ... if it doesn't say how long
STEP = 20.0                 # for one answer of QEMU
JOB = 130.0                 # for a snapshot
STILL = 1.0                 # a picture rests when nothing changed for so long
CARET = (10, 20)            # a change no bigger than this is a blinking text cursor
KEY = 0.02                  # a key is held so long, and so long is it to the next one
MAX_SNAPSHOTS = 10

HARDWARE = {  # what the disk and the network card are
    "virtio": {"disk": "virtio-blk-pci", "extra": "virtio-blk-pci", "card": "virtio-net-pci"},
    "common": {"disk": "ide-hd", "extra": "ide-hd", "card": "e1000e"},
}

KEYS = {"enter": "ret", "return": "ret", "tab": "tab", "escape": "esc", "esc": "esc", "backspace": "backspace", "delete": "delete",
        "insert": "insert", "space": "spc", "up": "up", "down": "down", "left": "left", "right": "right", "home": "home", "end": "end",
        "pageup": "pgup", "pagedown": "pgdn", "arrowup": "up", "arrowdown": "down", "arrowleft": "left", "arrowright": "right",
        "menu": "menu", "print": "print", "super": "meta_l", "meta": "meta_l", **{f"f{n}": f"f{n}" for n in range(1, 13)}}
MODIFIERS = {"shift": "shift", "control": "ctrl", "ctrl": "ctrl", "alt": "alt", "super": "meta_l", "meta": "meta_l"}
CHARACTERS = {c: (c, False) for c in "abcdefghijklmnopqrstuvwxyz0123456789"}  # each one's key, and whether with Shift
CHARACTERS |= {c.upper(): (c, True) for c in "abcdefghijklmnopqrstuvwxyz"}
CHARACTERS |= {c: (str(n), True) for n, c in enumerate(")!@#$%^&*(")}
CHARACTERS |= {"\n": ("ret", False), "\t": ("tab", False), " ": ("spc", False)}
for _key, _pair in {"minus": "-_", "equal": "=+", "bracket_left": "[{", "bracket_right": "]}", "semicolon": ";:", "apostrophe": "'\"",
                    "grave_accent": "`~", "backslash": "\\|", "comma": ",<", "dot": ".>", "slash": "/?"}.items():
    CHARACTERS |= {_pair[0]: (_key, False), _pair[1]: (_key, True)}


class Problem(Exception):
    """Something the agent should be told."""


class Ended(Problem):
    """QEMU isn't there any more."""

    def __init__(self):
        super().__init__("the VM ended")


def find(name):
    """Where this program is, or None."""
    return next((p for d in PLACES if os.access(p := f"{d}/{name}", os.X_OK) and os.path.realpath(p).startswith("/usr/")), None)


def missing():
    return [p for p in PROGRAMS if find(p) is None]


def flat(text, limit=300):
    """On one line, so that nothing a VM says can look like a line of ours."""
    text = " ".join(str(text)[:limit * 4].split())
    return text if len(text) <= limit else f"{text[:limit]} [cut]"


# -- the USB stick ---------------------------------------------------------------------
#
# How files get in and out: every system can read a FAT disk, without a program
# of ours in the VM. A stick is a file with FAT16 and no partitions.

SECTOR, CLUSTER = 512, 16384
STICK = 1000 << 20
FAT_SECTORS = 251                                # for one of the two tables
ROOT = 1 + 2 * FAT_SECTORS                       # the first sector of the list of files
ROOT_ENTRIES = 512
DATA = ROOT + ROOT_ENTRIES * 32 // SECTOR        # ... and of cluster 2
CLUSTERS = (STICK // SECTOR - DATA) * SECTOR // CLUSTER
MAX_COPY = CLUSTERS * CLUSTER


def _short_sum(short):
    n = 0
    for b in short:
        n = ((n & 1) << 7 | n >> 1) + b & 255
    return n


def _entries(name, number, first, size):
    """A file in the list: its long name, then the old kind of entry."""
    stem, _, end = name.rpartition(".") if "." in name[1:] else (name, "", "")
    plain = re.sub(r"[^A-Z0-9]", "", stem.upper())[:4] or "FILE"
    short = f"{plain}~{number}".ljust(8).encode() + re.sub(r"[^A-Z0-9]", "", end.upper())[:3].ljust(3).encode()
    wide = name.encode("utf-16-le")
    if len(wide) % 26:
        wide = (wide + b"\0\0").ljust(-(-(len(wide) + 2) // 26) * 26, b"\xff")
    parts = [wide[i:i + 26] for i in range(0, len(wide), 26)]
    out = b""
    for i, p in reversed(list(enumerate(parts, 1))):
        out += struct.pack("<B10sBBB12sH4s", i | (0x40 if i == len(parts) else 0), p[:10], 0x0F, 0, _short_sum(short), p[10:22], 0, p[22:])
    t = time.gmtime()
    day, clock = (t.tm_year - 1980) << 9 | t.tm_mon << 5 | t.tm_mday, t.tm_hour << 11 | t.tm_min << 5 | t.tm_sec // 2
    return out + struct.pack("<11sBBBHHHHHHHI", short, 0x20, 0, 0, clock, day, day, 0, clock, day, first, size)


def make_stick(path, label, files):
    """files: (name, the file it's from, or bytes)"""
    head = struct.pack("<3s8sHBHBHHBHHHIIBBBI11s8s", b"\xeb\x3c\x90", b"TWINLOOP", SECTOR, CLUSTER // SECTOR, 1, 2, ROOT_ENTRIES, 0, 0xF8,
                       FAT_SECTORS, 63, 255, 0, STICK // SECTOR, 0x80, 0, 0x29, int(time.time()) & 0xFFFFFFFF, label.ljust(11).encode(),
                       b"FAT16   ").ljust(510, b"\0") + b"\x55\xaa"
    table, listing = [0xFFF8, 0xFFFF], struct.pack("<11sB20x", label.ljust(11).encode(), 8)
    with open(path, "xb") as out:
        out.truncate(STICK)
        out.write(head)
        for number, (name, source) in enumerate(files, 1):
            first, size = len(table), 0
            out.seek((DATA * SECTOR) + (first - 2) * CLUSTER)
            with open(source, "rb") if isinstance(source, str) else contextlib.nullcontext() as f:
                rest = source if f is None else None
                while data := f.read(1 << 20) if f is not None else rest:
                    rest = b""
                    size += len(data)
                    if size > (CLUSTERS - (first - 2)) * CLUSTER:
                        raise Problem(f"{name} is too big: the stick holds {MAX_COPY >> 20} MB")
                    if stopped():
                        raise Problem("stopped")
                    out.write(data)
            need = -(-size // CLUSTER)
            table += [*range(first + 1, first + need), 0xFFFF] if need else []
            listing += _entries(name, number, first if need else 0, size)
        packed = struct.pack(f"<{len(table)}H", *table)
        for n in range(2):
            out.seek((1 + n * FAT_SECTORS) * SECTOR)
            out.write(packed)
        out.seek(ROOT * SECTOR)
        out.write(listing)


def read_stick(f):
    """The files on it: {name: (first cluster, size, whether it's a folder)}. The VM may have written anything."""
    f.seek(0)
    head = f.read(SECTOR)
    if head[510:] != b"\x55\xaa" or struct.unpack_from("<HBHBHHBH", head, 11) != (SECTOR, CLUSTER // SECTOR, 1, 2, ROOT_ENTRIES, 0, 0xF8, FAT_SECTORS):
        raise Problem("the stick was formatted in the VM, and can't be read any more. copy_in makes a new one")
    f.seek(ROOT * SECTOR)
    listing, found, long = f.read(ROOT_ENTRIES * 32), {}, {}
    for at in range(0, len(listing), 32):
        e = listing[at:at + 32]
        if e[0] == 0:
            break
        if e[0] == 0xE5:  # deleted
            long = {}
        elif e[11] == 0x0F:
            long[e[0] & 0x3F] = e[1:11] + e[14:26] + e[28:32]
        elif e[11] & 0x08:  # the label
            long = {}
        else:
            stem, end = e[:8].decode("cp437").rstrip(), e[8:11].decode("cp437").rstrip()
            name = (stem.lower() if e[12] & 8 else stem) + ("." + (end.lower() if e[12] & 16 else end) if end else "")
            if long:
                wide = b"".join(long[k] for k in sorted(long)).decode("utf-16-le", "replace")
                name = wide.split("\0")[0] or name
            first, size = struct.unpack_from("<HI", e, 26)
            found[name] = first, size, bool(e[11] & 0x10)
            long = {}
    return found


def copy_from_stick(f, first, size, out):
    f.seek(SECTOR)
    table = struct.unpack(f"<{FAT_SECTORS * SECTOR // 2}H", f.read(FAT_SECTORS * SECTOR))
    seen = 0
    while size:
        if not 2 <= first < CLUSTERS + 2 or seen > CLUSTERS:
            raise Problem("the file isn't complete on the stick. In the VM, unmount the stick or run sync, then try again")
        f.seek(DATA * SECTOR + (first - 2) * CLUSTER)
        data = f.read(min(size, CLUSTER))
        out.write(data)
        size -= len(data)
        first, seen = table[first], seen + 1


# -- pictures ----------------------------------------------------------------------------


def difference(a, b):
    """The size of the part of two pictures that differs: (width, height), or None."""
    if a == b:
        return None
    if a[:2] != b[:2]:
        return b[:2]
    row = a[0] * 3
    rows = [y for y in range(a[1]) if a[2][y * row:(y + 1) * row] != b[2][y * row:(y + 1) * row]]
    bits = 0
    for y in rows:
        bits |= int.from_bytes(a[2][y * row:(y + 1) * row], "big") ^ int.from_bytes(b[2][y * row:(y + 1) * row], "big")
    left = (row - (bits.bit_length() + 7) // 8) // 3
    right = (row - 1 - ((bits & -bits).bit_length() - 1) // 8) // 3
    return right - left + 1, rows[-1] - rows[0] + 1


def smaller(wide, high):
    """The size of the picture the agent gets of a screen this big."""
    scale = min(1, WIDTH / wide, HEIGHT / high)
    return max(1, int(wide * scale)), max(1, int(high * scale))


def png(frame):
    wide, high, data = frame
    w, h = smaller(wide, high)
    row = wide * 3
    rows = [data[y * row:(y + 1) * row] for y in (range(high) if h == high else [y * high // h for y in range(h)])]
    if w != wide:
        pick = operator.itemgetter(*(x * wide // w * 3 + c for x in range(w) for c in range(3)))
        rows = [bytes(pick(r)) for r in rows]

    def part(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    return (b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + part(b"IDAT", zlib.compress(b"".join(b"\0" + r for r in rows), 6)) + part(b"IEND", b""))


# -- the machine ---------------------------------------------------------------------------


class Serial:
    """The VM's serial line: what it printed, and a way to type into it."""

    def __init__(self, sock):
        self.sock = sock
        self.text, self.gone = "", 0  # gone: characters dropped from the start
        self.told = 0                 # counted from the very start
        self.turn = threading.Condition()
        self.done = threading.Event()  # the line is closed, and all of it was read
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        with contextlib.suppress(OSError):
            while data := self.sock.recv(1 << 16):
                with self.turn:
                    self.text += data.decode("utf-8", "replace")
                    if len(self.text) > MAX_SERIAL:
                        self.gone += len(self.text) - MAX_SERIAL
                        self.text = self.text[-MAX_SERIAL:]
                    self.turn.notify_all()
        self.done.set()

    def new(self):
        return self.text[max(0, self.told - self.gone):]

    def read(self):
        """What wasn't told yet."""
        with self.turn:
            text, self.told = self.new(), self.gone + len(self.text)
        return text


ESCAPES = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[PX^_][^\x1b]*(?:\x1b\\)?|[ -/]*[0-~])")


def tidy(text):
    """A console's output without colors and cursor moves."""
    text = ESCAPES.sub("", text).replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"\n{3,}", "\n\n", "".join(c for c in text if c in "\n\t" or c.isprintable()))


def quoted(text):
    """Every line marked, so that none can look like one of ours."""
    cut = len(text) > SHOW_SERIAL
    return ("[only the end]\n" if cut else "") + "\n".join(f"| {line}" for line in text[-SHOW_SERIAL:].strip("\n").split("\n"))


class Machine:
    def __init__(self, image, info, limits, uefi=False, hardware="virtio", ports="", cloud_init=None):
        if lacks := missing():
            raise Problem(f"these programs aren't in the box: {', '.join(lacks)}")
        self.image = image
        self.snapshots = []
        self.events = collections.deque(maxlen=200)
        self.proc = self.serial = self.stick = self.qmp = None
        self.plugged = 0
        self.n = 0
        for old in _glob_dirs():  # of a VM that ended with an earlier box
            shutil.rmtree(old, ignore_errors=True)
        self.dir = tempfile.mkdtemp(prefix=PREFIX, dir="/tmp")  # on the disk: /run is in memory
        self.log = open(f"{self.dir}/log", "w+b")
        try:
            self._start(info, limits, uefi, HARDWARE[hardware], ports, cloud_init)
        except Problem as exc:
            words = self.words()
            self.close()
            raise Problem(f"the VM couldn't start: {exc}\n{words}".strip()) from None
        except BaseException:
            self.close()
            raise

    def _img(self, *args):
        r = subprocess.run([find("qemu-img"), *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=60, env={"LC_ALL": "C.UTF-8"})
        if r.returncode:
            raise Problem(flat(r.stderr.decode("utf-8", "replace")))

    def _start(self, info, limits, uefi, hardware, ports, cloud_init):
        size = self.most = int(limits["disk"])
        layer, drives, devices = f"{self.dir}/layer.qcow2", [], []
        if info["format"] == "iso":  # to install from: an empty disk comes first, and is used once something is on it
            self._img("create", "-q", "-f", "qcow2", layer, str(size))
            drives.append({"driver": "raw", "node-name": "cd", "read-only": True, "file": {"driver": "file", "filename": info["path"]}})
            devices += ["-device", "ide-cd,drive=cd,bootindex=2"]
        else:
            self._img("create", "-q", "-f", "qcow2", "-b", info["path"], "-F", info["format"], layer)
        drives.append({"driver": "qcow2", "node-name": "disk", "file": {"driver": "file", "filename": layer}})
        devices += ["-device", f"{hardware['disk']},drive=disk,bootindex=1"]
        self.saved = ["disk"]  # what is part of a snapshot
        if uefi:
            code, settings = next((pair for pair in FIRMWARE if all(map(os.path.exists, pair))), (None, None))
            if code is None:
                raise Problem("there is no UEFI firmware here (the package is called edk2-ovmf or ovmf). Without uefi it starts with a BIOS")
            self._img("convert", "-f", "raw", "-O", "qcow2", settings, f"{self.dir}/uefi.qcow2")
            drives.append({"driver": "raw", "node-name": "uefi", "read-only": True, "file": {"driver": "file", "filename": code}})
            drives.append({"driver": "qcow2", "node-name": "settings", "file": {"driver": "file", "filename": f"{self.dir}/uefi.qcow2"}})
            self.saved.append("settings")
        if cloud_init is not None:
            make_stick(f"{self.dir}/seed", "CIDATA", [("meta-data", b"instance-id: twinloop\n"), ("user-data", cloud_init)])
            drives.append({"driver": "raw", "node-name": "seed", "read-only": True, "file": {"driver": "file", "filename": f"{self.dir}/seed"}})
            devices += ["-device", f"{hardware['extra']},drive=seed"]
        self.kvm = os.access(KVM, os.R_OK | os.W_OK)
        forward = "".join(f",hostfwd=tcp:127.0.0.1:{a}-:{b}" for a, b in (p.split(":") for p in ports.split()))
        ours, theirs = zip(socket.socketpair(), socket.socketpair())
        argv = [find("qemu-system-x86_64"), "-nodefaults", "-no-user-config", "-name", "twinloop", "-S", "-display", "none",
                "-machine", f"q35,accel={'kvm' if self.kvm else 'tcg'}" + (",pflash0=uefi,pflash1=settings" if uefi else ""),
                "-cpu", "host" if self.kvm else "max", "-smp", str(int(limits["processors"])), "-m", f"{int(limits['memory']) >> 20}M",
                "-chardev", f"socket,id=qmp,fd={theirs[0].fileno()}", "-qmp", "chardev:qmp",
                "-chardev", f"socket,id=line,fd={theirs[1].fileno()}", "-serial", "chardev:line",
                "-device", f"VGA,vgamem_mb=8,xres={WIDTH},yres={HEIGHT}",
                "-device", "piix3-usb-uhci,id=slow", "-device", "usb-tablet,bus=slow.0", "-device", "usb-ehci,id=fast",
                "-device", "virtio-rng-pci",
                "-netdev", f"user,id=net,ipv6=off{forward}", "-device", f"{hardware['card']},netdev=net,romfile=",
                *(x for d in drives for x in ("-blockdev", json.dumps(d))), *devices]
        try:
            # The signal for "this file may not grow more" stays ignored: writing fails, and the VM sees a broken disk.
            self.proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=self.log, stderr=subprocess.STDOUT, cwd=self.dir,
                                         env={"PATH": ":".join(PLACES), "HOME": self.dir, "LC_ALL": "C.UTF-8"},
                                         pass_fds=[s.fileno() for s in theirs], restore_signals=False, start_new_session=True)
        finally:
            for s in theirs:
                s.close()
            self.qmp, line = ours
        self.serial = Serial(line)
        self.buf = b""
        self.qmp.settimeout(0.2)
        self.tell("qmp_capabilities")
        # It doesn't run yet (-S), so nothing was written before this holds.
        resource.prlimit(self.proc.pid, resource.RLIMIT_FSIZE, (size, size))
        # QEMU has them open: without a name they are gone the moment it ends, however it ends.
        for name in ("layer.qcow2", "uefi.qcow2", "seed"):
            with contextlib.suppress(FileNotFoundError):
                os.unlink(f"{self.dir}/{name}")
        self.tell("cont")

    def words(self):
        self.log.seek(0, 2)
        self.log.seek(max(0, self.log.tell() - 20_000))
        lines = [x for x in self.log.read().decode("utf-8", "replace").splitlines() if x.strip()]
        return "\n".join(f"| {flat(x)}" for x in lines[-6:])

    @property
    def dead(self):
        return self.proc.poll() is not None

    def close(self):
        if self.proc is not None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.wait()
        for s in (self.qmp, self.serial and self.serial.sock, self.stick):
            if s is not None:
                s.close()
        self.log.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    # -- QMP ---------------------------------------------------------------------------

    def _next(self, until):
        """The next message, or None: too late."""
        while b"\n" not in self.buf:
            try:
                data = self.qmp.recv(1 << 16)
            except TimeoutError:
                if stopped():
                    raise Problem("stopped") from None
                if time.monotonic() > until:
                    return None
                continue
            except OSError:
                data = b""
            if not data:
                raise Ended
            self.buf += data
        line, _, self.buf = self.buf.partition(b"\n")
        msg = json.loads(line)
        if "event" in msg:
            self.events.append(msg)
        return msg

    def tell(self, what, seconds=STEP, **args):
        self.n += 1
        try:
            self.qmp.sendall(json.dumps({"execute": what, "arguments": args, "id": self.n}).encode() + b"\n")
        except OSError:
            raise Ended from None
        until = time.monotonic() + seconds
        while (msg := self._next(until)) is not None:
            if msg.get("id") == self.n:
                if "error" in msg:
                    raise Problem(flat(msg["error"].get("desc", "")))
                return msg["return"]
        raise Problem(f"QEMU didn't answer within {seconds:g} seconds")

    def job(self, what, **args):
        """A longer piece of work. It isn't broken off: half a snapshot helps nobody."""
        self.n += 1
        name, until = f"job{self.n}", time.monotonic() + JOB
        self.tell(what, **{"job-id": name}, **args)
        while time.monotonic() < until:
            state = next((j for j in self.tell("query-jobs") if j["id"] == name), None)
            if state is None or state["status"] == "concluded":
                if state is not None:
                    self.tell("job-dismiss", id=name)
                    if state.get("error"):
                        raise Problem(flat(state["error"]))
                return
            time.sleep(0.05)
        raise Problem(f"it took longer than {JOB:g} seconds")

    def news(self):
        """What happened to the VM by itself since the last call."""
        with contextlib.suppress(Problem):  # reads the events that wait
            if not self.dead:
                self.tell("query-status")
            while self.dead and self._next(0) is not None:
                pass
        out = []
        for ev in self.events:
            kind, data = ev["event"], ev.get("data", {})
            if kind == "RESET" and data.get("guest"):
                out.append("the VM restarted itself")
            elif kind == "GUEST_PANICKED":
                out.append("the system in the VM crashed")
            elif kind == "SHUTDOWN" and data.get("guest"):
                out.append("the VM switched itself off")
            elif kind == "BLOCK_IO_ERROR":
                out.append("the VM couldn't write to its disk: with what it changed, the disk is as big as the user's limit allows")
        self.events.clear()
        return list(dict.fromkeys(out))

    # -- the screen --------------------------------------------------------------------

    def frame(self):
        path = f"{self.dir}/picture"
        self.tell("screendump", filename=path)
        try:
            with open(path, "rb") as f:
                data = f.read()
        finally:
            os.unlink(path)
        head = re.match(rb"P6\s+(\d+)\s+(\d+)\s+255\s", data)
        if not head:
            raise Problem("QEMU sent no picture")
        return int(head[1]), int(head[2]), data[head.end():]

    def resting(self, seconds):
        """A picture, once nothing changes any more: (it, whether it rests)"""
        until = time.monotonic() + seconds
        last, since = self.frame(), time.monotonic()
        while True:
            time.sleep(0.1)
            if stopped():
                raise Problem("stopped")
            now, at = self.frame(), time.monotonic()
            if (d := difference(last, now)) and not (d[0] <= CARET[0] and d[1] <= CARET[1]):
                since = at
            last = now
            if at - since >= STILL:
                return now, True
            if at >= until:
                return now, False

    # -- keys and the mouse --------------------------------------------------------------

    def _keys(self, keys, down):
        self.tell("input-send-event", events=[{"type": "key", "data": {"down": down, "key": {"type": "qcode", "data": k}}} for k in keys])

    def tap(self, keys):
        """These together, the last one in the middle of the others."""
        try:
            for k in keys:
                self._keys([k], True)
            time.sleep(KEY)
        finally:
            self._keys(keys[::-1], False)
        time.sleep(KEY)

    def point(self, x, y):
        wide, high = self.frame()[:2]
        w, h = smaller(wide, high)
        if not (0 <= x < w and 0 <= y < h):
            raise Problem(f"{x},{y} isn't on the screen: it goes from 0,0 to {w - 1},{h - 1}")
        if not any(m["current"] and m["absolute"] for m in self.tell("query-mice")):
            raise Problem("the system in the VM doesn't use the mouse (a USB tablet), or not yet. Use keys")
        self.tell("input-send-event", events=[{"type": "abs", "data": {"axis": a, "value": (2 * n + 1) * 0x7FFF // (2 * most)}}
                                              for a, n, most in (("x", x, w), ("y", y, h))])
        time.sleep(0.05)

    def button(self, button, down):
        self.tell("input-send-event", events=[{"type": "btn", "data": {"down": down, "button": button}}])
        time.sleep(0.05)

    # -- the stick -----------------------------------------------------------------------

    def unplug(self):
        if self.plugged:
            self.tell("device_del", id="stick")
            until = time.monotonic() + STEP
            while any(d["qdev-id"] == "stick" for d in self._usb()):
                if time.monotonic() > until:
                    raise Problem("the stick can't be pulled out")
                time.sleep(0.02)
            self.plugged = 0

    def _let_go(self, node):
        """QEMU needs a moment after the device is gone."""
        until = time.monotonic() + STEP
        while True:
            try:
                return self.tell("blockdev-del", **{"node-name": node})
            except Ended:
                raise
            except Problem:
                if stopped() or time.monotonic() > until:
                    raise
                time.sleep(0.02)

    def _usb(self):
        return [{"qdev-id": x["name"]} for x in self.tell("qom-list", path="/machine/peripheral")]

    def plug(self):
        self.tell("device_add", driver="usb-storage", id="stick", bus="fast.0", drive="files", removable=True)
        self.plugged = 1

    def new_stick(self, files):
        path = f"{self.dir}/stick"
        try:
            make_stick(path, "TWINLOOP", files)
            self.unplug()
            if self.stick is not None:
                self._let_go("files")
                self.stick.close()
                self.stick = None
            self.tell("blockdev-add", **{"node-name": "files", "driver": "raw", "file": {"driver": "file", "filename": path}})
            self.stick = open(path, "rb", 0)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(path)
        self.plug()


PREFIX = "twinloop-vm-"


def _glob_dirs():
    return [e.path for e in os.scandir("/tmp") if e.name.startswith(PREFIX) and e.is_dir(follow_symlinks=False)]


# -- the actions ------------------------------------------------------------------------------


def do_screenshot(m, seconds=0):
    frame, rests = m.resting(min(float(seconds), MAX_WAIT)) if seconds else (m.frame(), True)
    data = png(frame)
    if len(data) > MAX_IMAGE:
        raise Problem("the picture is too big")
    w, h = smaller(*frame[:2])
    note = "" if (w, h) == frame[:2] else f", scaled down from {frame[0]}x{frame[1]}; coordinates are those of the picture"
    return {"text": f"Screenshot ({w}x{h}{note})" + ("" if rests else f"\nafter {seconds:g} seconds the picture still changes"),
            "image": base64.b64encode(data).decode(), "type": "image/png"}


def do_type(m, text, to="keyboard"):
    text = text.replace("\r\n", "\n")
    if to == "serial":
        try:
            m.serial.sock.sendall(text.replace("\n", "\r").encode())
        except OSError:
            raise Ended from None
        return f"Typed {len(text)} characters into the serial console"
    if odd := next((c for c in text if c not in CHARACTERS), None):
        raise Problem(f"nothing typed: there is no key for {odd!r} on the VM's American keyboard. Use the serial console (to: serial) or copy_in")
    for i, c in enumerate(text):
        if stopped():
            raise Problem(f"stopped after {i} characters")
        key, shifted = CHARACTERS[c]
        m.tap(["shift", key] if shifted else [key])
    return f"Typed {len(text)} characters"


def do_press(m, key):
    *mods, last = [key] if len(key) == 1 else [*key[:-2].split("+"), "+"] if key.endswith("++") else key.split("+")
    held = [MODIFIERS.get(x.strip().lower()) for x in mods]
    code, shifted = (KEYS[last.strip().lower()], False) if last.strip().lower() in KEYS else CHARACTERS.get(last, (None, False))
    if None in held or code is None:
        raise Problem(f"unknown key {key!r}: use a name such as Enter, Tab, Escape, Down, F5, one character, or Control+Alt+Delete")
    if held and last.isalpha() and len(last) == 1:
        shifted = False  # Control+C means the key C, without Shift
    m.tap([*held, *(["shift"] if shifted and "shift" not in held else []), code])
    return f"Pressed {key}"


def do_click(m, x, y, button="left", times=1):
    m.point(x, y)
    for _ in range(times):
        m.button(button, True)
        m.button(button, False)
    return f"Clicked at {x},{y}" + (f" with the {button} button" if button != "left" else "") + (f", {times} times" if times > 1 else "")


def do_serial(m, text=None, seconds=None):
    """What it printed since the last time; with text, once that is there."""
    s, late = m.serial, False
    if text is not None or seconds:
        until = time.monotonic() + min(float(seconds or WAIT), MAX_WAIT)
        with s.turn:
            while text is None or text not in tidy(s.new()):
                if stopped():
                    raise Problem("stopped")
                if m.dead or time.monotonic() > until:
                    late = text is not None
                    break
                s.turn.wait(0.2)
    said = tidy(s.read())
    out = quoted(said) if said.strip() else "[nothing new on the serial console]"
    if late:
        raise Problem(f"{out}\n{json.dumps(text, ensure_ascii=False)} wasn't there within {float(seconds or WAIT):g} seconds")
    return out


def do_copy_in(m, path=None):
    if path is None:
        m.new_stick([])
        return "An empty USB stick is plugged into the VM (FAT, label TWINLOOP)"
    if not os.path.isfile(path):
        raise Problem(f"{path} is not a file in the box")
    if (size := os.path.getsize(path)) > MAX_COPY:
        raise Problem(f"{path} is too big: the stick holds {MAX_COPY >> 20} MB")
    name = re.sub(r'[\x00-\x1f"*/:<>?\\|]', "_", os.path.basename(os.path.abspath(path))).rstrip(". ") or "file"
    if len(name.encode("utf-16-le")) > 400:
        raise Problem("its name is too long")
    m.new_stick([(name, os.path.abspath(path))])
    return (f"A USB stick with {json.dumps(name, ensure_ascii=False)} ({size:,} bytes) is plugged into the VM (FAT, label TWINLOOP). "
            "The system there may have to mount it")


def do_copy_out(m, name=None, path=None):
    if m.stick is None:
        raise Problem("there is no USB stick in the VM. copy_in without a path plugs in an empty one: copy the file onto it in the VM")
    found = read_stick(m.stick)
    if name is None:
        return "On the stick:\n" + "\n".join(
            f"| {flat(n)} ({'a folder' if folder else f'{size:,} bytes'})" for n, (_, size, folder) in found.items()) if found else "The stick is empty"
    real = next((n for n in found if n == name), next((n for n in found if n.lower() == name.lower()), None))
    if real is None:
        raise Problem(f"there is no {json.dumps(name, ensure_ascii=False)} on the stick. If the VM wrote it just now, unmount the stick there or run sync")
    first, size, folder = found[real]
    if folder:
        raise Problem("that's a folder: pack it into one file first")
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    if os.path.lexists(path) and not os.path.isfile(path):
        raise Problem(f"{path} is not a regular file")
    with tempfile.NamedTemporaryFile(dir=os.path.dirname(os.path.abspath(path)), prefix=".vm-", delete=False) as out:
        try:
            copy_from_stick(m.stick, first, size, out)
            out.close()
            os.chmod(out.name, 0o644)
            os.replace(out.name, path)
        except BaseException:
            os.unlink(out.name)
            raise
    return f"Copied {size:,} bytes to {path}"


@contextlib.contextmanager
def without_stick(m):
    """The stick is no part of a snapshot: it's pulled out meanwhile."""
    was = m.plugged
    m.unplug()
    try:
        yield
    finally:
        if was and not m.dead:
            m.plug()


def do_snapshot(m, name):
    if name not in m.snapshots and len(m.snapshots) >= MAX_SNAPSHOTS:
        raise Problem(f"there are {MAX_SNAPSHOTS} snapshots already: use one of these names again: {', '.join(m.snapshots)}")
    with without_stick(m):
        if name in m.snapshots:
            m.job("snapshot-delete", tag=name, devices=m.saved)
            m.snapshots.remove(name)
        try:
            m.job("snapshot-save", tag=name, vmstate="disk", devices=m.saved)
        except Ended:
            raise
        except Problem as exc:
            raise Problem(f"no snapshot saved: {exc}. What the VM changes, snapshots included, may take at most {m.most >> 20:,} MB") from None
    m.snapshots.append(name)
    return f"Saved snapshot {name}: the VM's memory and disk. It lasts until the VM stops"


def do_restore(m, name):
    if name not in m.snapshots:
        raise Problem(f"there is no snapshot {name}" + (f". There are: {', '.join(m.snapshots)}" if m.snapshots else ""))
    with without_stick(m):
        m.job("snapshot-load", tag=name, vmstate="disk", devices=m.saved)
    if m.tell("query-status")["status"] != "running":
        m.tell("cont")
    m.serial.read()  # printed before, by what is undone now
    return f"The VM is as it was at snapshot {name}, and runs on from there"


ACTIONS = {"screenshot": do_screenshot, "type": do_type, "press": do_press, "click": do_click, "serial": do_serial, "copy_in": do_copy_in,
           "copy_out": do_copy_out, "snapshot": do_snapshot, "restore": do_restore}

_one = threading.Lock()  # one action at a time: it's one VM
_machine = None
_now = threading.local()
_stop = set()  # calls that were given up


def stopped():
    return getattr(_now, "id", None) in _stop


def cancel(call):
    """The agent's call was given up: whatever it waits for ends soon."""
    _stop.add(call)


def _gone():
    """The VM ended by itself: clean up, and what to say."""
    m = _machine
    with contextlib.suppress(subprocess.TimeoutExpired):
        m.proc.wait(5)
    why = m.news() or [f"the VM ended\n{m.words()}".strip()]
    m.serial.done.wait(2)
    left = tidy(m.serial.read())
    _end()
    return Problem("\n".join([*why, "What it changed is gone. start begins again with the user's image",
                              *(["Its last words on the serial console:", quoted(left)] if left.strip() else [])]))


def _end():
    global _machine
    m, _machine = _machine, None
    if m is not None:
        m.close()


def do_start(images, limits, image=None, cloud_init=None, **how):
    global _machine
    if _machine is not None:
        raise Problem(f"a VM runs already ({_machine.image}). There is one at a time: use stop first")
    if not images:
        raise Problem("the user's settings name no image. Only they can add one, under [doors] images in their own file (:config)")
    if image not in images:
        raise Problem(f"image must be one of {', '.join(images)}" if image is not None else f"start needs image: {', '.join(images)}")
    if cloud_init is not None:
        if not os.path.isfile(cloud_init) or os.path.getsize(cloud_init) > 1 << 20:
            raise Problem(f"{cloud_init} is not a file in the box, or too big for cloud-init")
        with open(cloud_init, "rb") as f:
            cloud_init = f.read()
    m = _machine = Machine(image, images[image], limits, cloud_init=cloud_init, **how)
    out = (f"Started {image}: {int(limits['memory']) >> 20} MB of memory, {limits['processors']} processor{'s' * (limits['processors'] != 1)}, "
           f"{'UEFI' if how.get('uefi') else 'BIOS'}. What it writes to its disk is gone when it stops")
    if not m.kvm:
        out += "\nIt runs without KVM, so slowly: give it time. Only the user can change that, with kvm = true in their own settings (:config)"
    return out


def run(args, call=None):
    """One action: its text, or a dict with a picture. Raises Problem."""
    args = dict(args)
    action, settings = args.pop("action", None), args.pop("settings")
    if action not in ("start", "stop", *ACTIONS):
        raise Problem(f"unknown action {action!r}: use {', '.join(['start', *ACTIONS, 'stop'])}")
    with _one:
        _now.id = call
        try:
            if stopped():
                raise Problem("stopped")
            if action != "start" and _machine is None:
                if action == "stop":
                    return "No VM runs"
                raise Problem("no VM runs. Use start first (it ends when the box restarts)")
            if action == "stop":
                _end()
                return "The VM is stopped, and what it changed is gone"
            if _machine is not None and _machine.dead:
                gone = _gone()
                if action != "start":
                    raise gone
            if action == "start":
                return do_start(settings["images"], settings["limits"], **args)
            m = _machine
            try:
                out = ACTIONS[action](m, **args)
            except Ended:
                raise _gone() from None
            except Problem as exc:
                if stopped():
                    raise
                raise Problem("\n".join([str(exc), *m.news()])) from None
            news = m.news()
            if isinstance(out, dict):
                return {**out, "text": "\n".join([out["text"], *news])}
            return "\n".join([out, *news])
        finally:
            _now.id = None
            _stop.discard(call)
