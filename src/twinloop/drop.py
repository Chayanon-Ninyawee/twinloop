"""Files and folders you drag into the input box: what the paste says, what is
there, and the copy the agent gets. dropping.py asks you, nothing here does.

A terminal gives a program only text: the path, quoted, escaped or as a
file:// address, as a paste. parse() takes a paste for a drop only if all of
it is paths, so other text stays text.

look() goes by names, kinds and sizes and opens no file. bring_in() reads,
and only dropping.py calls it, after your yes. It goes from folder to folder
by file descriptor and never through a link, so what you were asked about is
what is read (tests/test_drop.py). put_in() makes a file of the picture you
pasted with Ctrl+V.

Over SSH the files are on your computer, where twinloop can't reach. So it
makes an empty private folder on the server, and you copy them there with scp().
"""

from __future__ import annotations

import fcntl
import ipaddress
import os
import pwd
import re
import shlex
import shutil
import socket
import stat
import tempfile
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote_to_bytes

from twinloop import sandbox, secretfiles, tooldoor
from twinloop.box import ENV_DIRS, FICLONE
from twinloop.limits import Number, gib, numbers
from twinloop.policy_paths import shown

INSIDE = "/run/twinloop/dropped"  # where the copies are in the box
MOST = 50              # paths in one drop; more is a list you pasted
MAX_TEXT = 50_000
# These two are the values in use: yours from [drop] in your own config
# (DropConfig, set by use() at start), or these.
MAX_FILES = 20_000
MAX_SIZE = 2 << 30     # of one drop
KEEP_FREE = 2 << 30    # on the disk; the box stops below that
MAX_DEPTH = 60
LISTED = 200           # files an Item names

# Why something isn't in the copy.
SECRET = "may hold passwords or keys"
RULE = "your rules don't let the agent read it"
LINK = "links, never followed"
REST = "git data and installed packages"
OTHER = "not a normal file, or not readable"
SECRET_DIRS = {".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".pki", ".password-store", ".mozilla", ".thunderbird"}
# Folders people drag files from. Over SSH a path without quotes that isn't
# there must start with one: /api/v1/users is text.
PLACES = ("home", "Users", "Volumes", "root", "tmp", "private", "media", "mnt", "run", "var")
_BARE = set(";|&<>*?$`(){}!#")  # a terminal escapes these


class DropError(ValueError):
    """Why something can't be taken, for you to read."""


@dataclass(frozen=True)
class Drop:
    """What the input box hands over: a drop, or an upload that arrived."""

    paths: tuple[str, ...] = ()
    text: str = ""  # as it was pasted
    upload: Any = None
    clipboard: bool = False  # Ctrl+V: the picture in the clipboard (dropping.py)


# -- what a paste says -----------------------------------------------------------------


@dataclass(frozen=True)
class _Word:
    text: str
    marked: bool  # quoted, escaped or an address: hardly typed by a person
    bare: bool    # has a character a terminal would have escaped


def _words(text: str) -> list[_Word] | None:
    """The words of a paste as a shell reads them, or None if it couldn't."""
    out: list[_Word] = []
    i, n = 0, len(text)
    while i < n:
        if text[i] in " \t\n":
            i += 1
            continue
        if text.startswith("file:/", i):  # an address isn't quoted, and may have a ' in it
            end = next((k for k in range(i, n) if text[k] in " \t\n"), n)
            out.append(_Word(text[i:end], True, False))
            i = end
            continue
        word, marked, bare = "", False, False
        while i < n and (c := text[i]) not in " \t\n":
            i += 1
            if c == "'":
                end = text.find("'", i)
                if end < 0:
                    return None
                word, marked, i = word + text[i:end], True, end + 1
            elif c == '"':
                marked = True
                while i < n and text[i] != '"':
                    i += text[i] == "\\" and text[i + 1:i + 2] in ("\\", '"', "$", "`")
                    word += text[i:i + 1]
                    i += 1
                if i >= n:
                    return None
                i += 1
            elif c == "\\":
                if i >= n or text[i] == "\n":
                    return None
                word, marked, i = word + text[i], True, i + 1
            else:
                word, bare = word + c, bare or c in _BARE
        out.append(_Word(word, marked, bare))
    return out


def _path(word: _Word, ssh: bool) -> str | None:
    """The full path a word is, or None."""
    text = word.text
    if text.startswith("file:/"):
        host, slash, rest = text[7:].partition("/") if text.startswith("file://") else ("", "/", text[6:])
        if not slash or not (ssh or host.lower() in ("", "localhost", socket.gethostname().lower())):
            return None
        text = "/" + os.fsdecode(unquote_to_bytes(rest))
    if not text.startswith("/") or "\0" in text:
        return None
    parts = [p for p in text.split("/") if p]
    if not parts or parts[-1] in (".", "..") or len(parts) == 1 and not word.marked:  # "/dev" is a word people paste
        return None
    return "/" + "/".join(parts)


def parse(pasted: str, ssh: bool = False) -> list[str] | None:
    """The paths, if the whole paste is a drop. They must exist here. ssh:
    or look like some of your own computer."""
    if len(pasted) > MAX_TEXT or "\0" in pasted:
        return None
    text = pasted.replace("\r\n", "\n").replace("\r", "\n")
    for raw in (text, text.removesuffix(" "), text.strip()):  # some terminals escape nothing
        if raw.startswith("/") and "\n" not in raw and (one := _path(_Word(raw, False, False), ssh)) and os.path.lexists(one):
            return [one]
    words = _words(text)
    if not words or len(words) > MOST:
        return None
    paths = [_path(w, ssh) for w in words]
    for word, path in zip(words, paths, strict=True):
        if path is None:
            return None
        if not os.path.lexists(path) and not (
                ssh and not word.bare and (word.marked or path.split("/")[1] in PLACES and path.count("/") > 2)):
            return None
    return list(dict.fromkeys(p for p in paths if p))


def real(path: str) -> str:
    """Where it really is. Only the way there: if it's a link itself, it stays one."""
    return os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))


# -- what is there ---------------------------------------------------------------------


def size(n: int) -> str:
    for unit, step in (("GB", 10**9), ("MB", 10**6)):
        if n >= step:
            return f"{n / step:.1f} {unit}"
    return f"{max(1, round(n / 1000))} KB" if n else "0 KB"


@dataclass
class Item:
    """One thing you dropped: what is in it, without what is left out."""

    path: str
    folder: bool = False
    key: tuple[int, int] = (0, 0)  # which file or folder this is, whatever its name leads to later
    files: int = 0
    size: int = 0
    listed: list[tuple[str, int]] = field(default_factory=list)  # (name, size) of the first files
    left: dict[str, list[str]] = field(default_factory=dict)     # {why: names}
    seen: int = 0

    @property
    def name(self) -> str:
        return os.path.basename(self.path)

    @property
    def label(self) -> str:
        return f"{shown(self.name)}{'/' * self.folder} ({self.about})"

    @property
    def about(self) -> str:
        return f"{self.files} file{'s' * (self.files != 1)}, {size(self.size)}" if self.folder else size(self.size)

    def leave(self, why: str, rel: str) -> None:
        self.left.setdefault(why, []).append(rel)


@dataclass(frozen=True)
class Hidden:
    """What the agent never gets: secret files by name, and your deny rules for reading."""

    project: Path
    unread: tuple[Any, ...] = ()
    show_secrets: bool = False

    def why(self, name: str, folder: bool, path: Path, top: Path) -> str | None:
        if not self.show_secrets and (name.casefold() in SECRET_DIRS if folder else secretfiles.is_secret_name(name)):
            return SECRET
        if any(r.matches_path(path, root) for r in self.unread for root in (top, self.project)):
            return RULE
        return None


# Special places people do drag from: they're below one that is never in the box.
_FINE = ("/tmp", "/run/media")


def why_not(path: Path, home: Path, project: Path) -> str | None:
    """Why the agent can't have a copy of this (see real()), or None."""
    if path == home or home.is_relative_to(path):
        return "it's or contains your home folder"
    if project.is_relative_to(path):
        return "it contains the project"
    if path.is_relative_to(home) and (first := path.relative_to(home).parts[0]) in sandbox.SENSITIVE_HOME:
        return f"~/{first} holds settings and private data of your programs"
    user = f"/run/user/{os.getuid()}"
    fine = [Path(p) for p in (*_FINE, f"{user}/doc", f"{user}/gvfs")]  # the last two: how file managers in a sandbox show files
    for never in [*(tooldoor._full(n, home) for n in tooldoor.NEVER), *tooldoor._private_state()]:
        if home.is_relative_to(never):
            continue
        if never.is_relative_to(path) or path.is_relative_to(never) and not (
                never in (Path("/tmp"), Path("/run")) and any(path != p and path.is_relative_to(p) for p in fine)):
            return f"{never} must stay outside the box"
    return None


def _walk(parent: int, name: str, rel: str, item: Item, hidden: Hidden, take: Callable[..., int] | None, to: Path | None, depth: int = 0) -> None:
    """Count one entry, and copy it with `take`. Nothing is opened but
    folders and what is taken."""
    path = Path(item.path)
    full = path.parent / rel
    try:
        st = os.stat(name, dir_fd=parent, follow_symlinks=False)
        folder = stat.S_ISDIR(st.st_mode)
        item.seen += 1
        if not depth and item.key != (st.st_dev, st.st_ino):
            raise DropError(f"{shown(item.name)} changed since twinloop looked at it: drop it again")
        if stat.S_ISLNK(st.st_mode):
            item.leave(LINK, rel)
        elif why := hidden.why(name, folder, full, path if item.folder else path.parent):
            item.leave(why, rel)
        elif name == ".git" or folder and depth and name in ENV_DIRS:
            item.leave(REST, rel)
        elif folder and depth < MAX_DEPTH:
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
            try:
                if not depth and (at := os.fstat(fd)) and (at.st_dev, at.st_ino) != item.key:
                    raise DropError(f"{shown(item.name)} changed since twinloop looked at it: drop it again")
                if to is not None:
                    to.mkdir(mode=0o700)
                for n in sorted(os.listdir(fd)):
                    _walk(fd, n, f"{rel}/{n}", item, hidden, take, to and to / n, depth + 1)
            finally:
                os.close(fd)
        elif stat.S_ISREG(st.st_mode):
            n = take(parent, name, to, item, depth) if take is not None else st.st_size
            item.files += 1
            item.size += n
            if len(item.listed) < LISTED:
                item.listed.append((rel, n))
        else:
            item.leave(OTHER, rel)
    except DropError:
        raise
    except (OSError, ValueError):
        if not depth:
            raise
        item.leave(OTHER, rel)
    if item.files > MAX_FILES or item.seen > MAX_FILES * 5 or item.size > MAX_SIZE:
        raise DropError(f"{shown(item.name)} holds more than {MAX_FILES:,} files or {gib(MAX_SIZE)} (max_files and max_gib under [drop] in your "
                        f"own settings). {'Drop a part of it, or name it under [doors] folders in your settings (:config)' if item.folder else 'It is too large'}")


def _go(item: Item, hidden: Hidden, take: Callable[..., int] | None = None, to: Path | None = None) -> Item:
    try:
        parent = os.open(os.path.dirname(item.path), os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            _walk(parent, item.name, item.name, item, hidden, take, to)
        finally:
            os.close(parent)
    except OSError as exc:
        raise DropError(f"can't read {shown(item.name)}: {exc.strerror or exc}") from None
    return item


def look(path: str, hidden: Hidden) -> Item:
    """What is there, by names and sizes. path: see real()."""
    try:
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode):
            raise DropError(f"{shown(os.path.basename(path))} is a link to {shown(os.readlink(path))}: drop that itself if you mean it")
    except OSError as exc:
        raise DropError(f"can't read {shown(os.path.basename(path))}: {exc.strerror or exc}") from None
    if not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
        raise DropError(f"{shown(os.path.basename(path))} is neither a file nor a folder")
    return _go(Item(path, stat.S_ISDIR(st.st_mode), (st.st_dev, st.st_ino)), hidden)


# -- the copy, after your yes ----------------------------------------------------------


def _open(parent: int, name: str, item: Item, depth: int) -> int:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=parent)
    st = os.fstat(fd)
    if stat.S_ISREG(st.st_mode) and (depth or (st.st_dev, st.st_ino) == item.key):
        return fd
    os.close(fd)
    if depth:
        raise OSError("it's no file any more")
    raise DropError(f"{shown(item.name)} changed since twinloop looked at it: drop it again")


def _take(parent: int, name: str, to: Path, item: Item, depth: int) -> int:
    fd = _open(parent, name, item, depth)
    with open(fd, "rb") as src:
        runs = os.fstat(fd).st_mode & 0o100
        with open(to, "xb") as out:
            os.fchmod(out.fileno(), 0o700 if runs else 0o600)
            try:
                fcntl.ioctl(out.fileno(), FICLONE, fd)
            except OSError:
                done = 0
                while more := src.read(1 << 20):
                    done += len(more)
                    if item.size + done > MAX_SIZE:  # it grows while it's read
                        raise DropError(f"{shown(item.name)} holds more than {gib(MAX_SIZE)} (max_gib under [drop] in your own settings)") from None
                    out.write(more)
                out.flush()  # or the size below misses what is still in the buffer
            return os.fstat(out.fileno()).st_size


def name_for(name: str, there: Iterable[str]) -> str:
    """What the copy is called: it goes into a message to the agent."""
    plain = shown(name)
    while len(os.fsencode(plain)) > 200:
        plain = plain[1:]  # the end of a name says what kind of file it is
    taken, n, out = set(there), 1, plain
    while out in taken:
        n += 1
        out = f"{n}-{plain}"
    return out


def bring_in(item: Item, place: Path, name: str, hidden: Hidden) -> Item:
    """Copy it to place/name. Returns what really went in. The box sees it
    only when it's whole."""
    if shutil.disk_usage(place).free - item.size < KEEP_FREE:
        raise DropError(f"not enough space on the disk for a copy of {shown(item.name)}")
    work = Path(tempfile.mkdtemp(dir=place.parent, prefix=f"dropping-{os.getpid()}-"))
    try:
        got = _go(Item(item.path, item.folder, item.key), hidden, _take, work / "it")
        if got.files:
            os.rename(work / "it", place / name)
        return got
    except OSError as exc:
        raise DropError(f"couldn't copy {shown(item.name)}: {exc.strerror or exc}") from None
    finally:
        sandbox.remove_tree(work)


def put_in(place: Path, name: str, data: bytes) -> None:
    """A new file place/name with this in it. The box sees it only when it's whole."""
    try:
        if shutil.disk_usage(place).free - len(data) < KEEP_FREE:
            raise DropError("not enough space on the disk for it")
        work = Path(tempfile.mkdtemp(dir=place.parent, prefix=f"dropping-{os.getpid()}-"))
        try:
            fd = os.open(work / "it", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
            with open(fd, "wb") as out:
                out.write(data)
            os.link(work / "it", place / name)  # never over another file
        finally:
            sandbox.remove_tree(work)
    except OSError as exc:
        raise DropError(f"couldn't save it: {exc.strerror or exc}") from None


def remove(place: Path, name: str) -> None:
    """One copy, or what is left of it. The box can't write there."""
    path = place / name
    if path.is_dir() and not path.is_symlink():
        sandbox.remove_tree(path)
    else:
        path.unlink(missing_ok=True)


def _left_over(folder: Path, prefix: str) -> None:
    """Delete what a twinloop that crashed left there."""
    for p in folder.glob(f"{prefix}*"):
        pid = p.name.removeprefix(prefix).split("-")[0]
        try:
            if not pid.isdecimal() or p.is_symlink() or p.lstat().st_uid != os.getuid():
                continue
            os.kill(int(pid), 0)
        except ProcessLookupError:
            sandbox.remove_tree(p)
        except (OSError, OverflowError):
            continue


def place_for(own: Path, session: int) -> Path:
    """The folder with this twinloop's copies."""
    return own / f"dropped-{os.getpid()}-{int(session)}"


# -- over SSH --------------------------------------------------------------------------


@dataclass(frozen=True)
class Server:
    """This computer, as you reach it."""

    name: str
    address: str
    user: str
    port: int = 22

    @property
    def label(self) -> str:
        return f"{shown(self.name)} ({shown(self.user)}@{shown(self.address)})"


def server(env: Mapping[str, str] | None = None) -> Server | None:
    """None: you aren't connected over SSH."""
    said = (os.environ if env is None else env).get("SSH_CONNECTION", "")
    if not said:
        return None
    name, user = socket.gethostname(), str(os.getuid())
    try:
        user = pwd.getpwuid(os.getuid()).pw_name
    except KeyError:  # an account without a name
        pass
    try:
        _, _, address, port = said.split()
        ipaddress.ip_address(address)
        return Server(name, address, user, int(port))
    except ValueError:
        return Server(name, name, user)


_SAFE = re.compile(r"[A-Za-z0-9/._-]+")


def _upload_places() -> list[tuple[Path, str]]:
    """Where an upload folder can be, and how its name starts there."""
    return [(sandbox.state_dir(), "upload-"), (Path("/var/tmp"), "twinloop-upload-"), (Path("/tmp"), "twinloop-upload-")]


@dataclass(frozen=True)
class DropConfig:
    """[drop] in the user config. A project file can't set any of it. The
    limits for pictures aren't here: those are the model's."""

    max_files: int = 20_000   # in one drop
    max_gib: float = 2        # the size of one drop

    @classmethod
    def parse(cls, data: Any, source: str) -> DropConfig:
        return cls(**numbers("drop", data, source, (Number("max_files", 20_000, 1, 1_000_000), Number("max_gib", 2, 0.01, 1024, False))))


def use(cfg: DropConfig) -> None:
    """Your limits count from now on (limits.py)."""
    global MAX_FILES, MAX_SIZE
    MAX_FILES, MAX_SIZE = cfg.max_files, int(cfg.max_gib * (1 << 30))


def remove_old_uploads() -> None:
    """Those of a twinloop that was killed. Called at every start too, because
    you may never upload again."""
    for where, prefix in _upload_places():
        _left_over(where, prefix)


def upload_folder() -> Path:
    """A new, empty folder only you can use. An older scp has a shell on the
    server read the target, a new one doesn't: so no character in it may need
    quotes there."""
    sandbox.state_dir(create=True)
    remove_old_uploads()
    for where, prefix in _upload_places():
        if _SAFE.fullmatch(str(where)) and os.access(where, os.W_OK):
            return Path(tempfile.mkdtemp(dir=where, prefix=f"{prefix}{os.getpid()}-"))
    raise DropError("there is no place on this server for a private folder")


def scp(paths: Iterable[str], to: Server, folder: Path) -> str:
    """The command for your computer. Every path is absolute, so none can be
    an option or another computer's."""
    paths = list(paths)
    if bad := next((p for p in paths if not p.startswith("/") or not p.isprintable()), None):
        raise DropError(f"the name {shown(bad)} has characters that can't be put into a command safely: rename it first")
    host = f"[{to.address}]" if ":" in to.address else to.address
    port = f"-P {to.port} " if to.port != 22 else ""
    return f"scp -r {port}-- {' '.join(shlex.quote(p) for p in paths)} {shlex.quote(f'{to.user}@{host}:{folder}/')}"


class Upload:
    """A folder on the server that waits for your files."""

    def __init__(self, paths: Iterable[str], to: Server):
        self.paths = list(paths)
        self.names = {os.path.basename(p) for p in self.paths}
        scp(self.paths, to, Path("/x"))  # it can refuse, and then no folder is made
        self.folder = upload_folder()
        self.command = scp(self.paths, to, self.folder)
        self.not_yet: Any = None  # the state you said "more is coming" to
        self.over = False

    def state(self) -> tuple[bool, tuple[Any, ...]]:
        """(is all of it there by name, what is there now), to see if more comes."""
        out: list[Any] = []
        for root, dirs, files in os.walk(self.folder):
            for n in (*dirs, *files):
                try:
                    st = os.lstat(os.path.join(root, n))
                    out.append((os.path.relpath(os.path.join(root, n), self.folder), st.st_size, st.st_mtime_ns))
                except OSError:
                    continue
                if len(out) > MAX_FILES * 5:
                    return True, tuple(out)
        top = {x[0] for x in out if "/" not in x[0]}
        return self.names <= top, tuple(sorted(out))

    def items(self, hidden: Hidden) -> tuple[list[Item], list[str]]:
        """What is there, and why some of it can't be taken."""
        found, problems = [], []
        for n in sorted(os.listdir(self.folder)):
            try:
                found.append(look(str(self.folder / n), hidden))
            except DropError as exc:
                problems.append(str(exc))
        return found, problems

    def end(self) -> None:
        self.over = True
        gone = self.folder.with_name(f"{self.folder.name}-gone")
        try:
            os.rename(self.folder, gone)  # an scp that still runs finds no folder, so it can't add to it meanwhile
        except OSError:
            gone = self.folder
        sandbox.remove_tree(gone)
