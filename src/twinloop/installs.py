"""Package installs without asking, for the sandbox only.

An install downloads and runs strangers' code. So it's split in two:

1. Download. A sandbox that holds nothing of yours but the package lists
   (pyproject.toml, package.json, lock files): no source, no .env, no /tmp.
   Its only way out is Proxy below, which connects to the package registry
   and nothing else. Package code isn't run here (--no-build,
   --ignore-scripts), and if some did, there would be nothing to steal.
2. Install. The agent's own command, in the normal sandbox with no network,
   using what was downloaded. Install scripts run here.

Packages land in a copy of .venv / node_modules that only the sandbox ever
uses, kept per project outside it. Your own folders don't change.

Only plain commands with registry names qualify (plan()). Anything else, such
as URLs, git, paths, other indexes, -g or --user, asks as before.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import stat
import sys
import threading
import time
import tomllib
from pathlib import Path
from typing import Any

REASON = "installs packages for the sandbox only"  # the gate looks for this
REGISTRIES = {"uv": ("pypi.org", "files.pythonhosted.org"), "npm": ("registry.npmjs.org",)}
FOLDER = {"uv": ".venv", "npm": "node_modules"}
INSIDE = "/run/twinloop"  # where the cache, the socket and the relay appear
MAX_NAMES = 30
MAX_MANIFEST = 20 << 20
MAX_UP = 20 << 20  # requests are small; downloads aren't
MAX_DOWN = 8 << 30
MAX_CONNECTIONS = 128
KEPT_SECONDS = 30 * 24 * 3600

_PY_VERSION = r"(?:===?|>=|<=|~=|!=|<|>)[A-Za-z0-9.*+!_-]+"
PY_NAME = re.compile(rf"[A-Za-z0-9][A-Za-z0-9._-]{{0,99}}(?:\[[A-Za-z0-9._,-]+\])?(?:{_PY_VERSION}(?:,{_PY_VERSION})*)?")
JS_NAME = re.compile(r"(?:@[a-z0-9][a-z0-9._-]{0,99}/)?[A-Za-z0-9][A-Za-z0-9._-]{0,99}(?:@[A-Za-z0-9.^~<>=*+-]+)?")
GROUP = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

# command -> (flags on their own, flags with a group name after them)
UV_FLAGS: dict[tuple[str, ...], tuple[set[str], set[str]]] = {
    ("uv", "add"): ({"--dev", "-q", "--quiet"}, {"--group", "--optional"}),
    ("uv", "sync"): ({"--all-groups", "--all-extras", "--dev", "--no-dev", "--frozen", "--locked", "-U", "--upgrade", "-q",
                      "--quiet"}, {"--group", "--extra"}),
    ("uv", "lock"): ({"-U", "--upgrade", "-q", "--quiet"}, set()),
    ("uv", "pip", "install"): ({"-U", "--upgrade", "-q", "--quiet"}, set()),
}
NPM_FLAGS = {"-D", "--save-dev", "-E", "--save-exact", "-S", "--save", "-O", "--save-optional", "--legacy-peer-deps",
             "--no-audit", "--no-fund"}


def plan(command: str, root: Path) -> dict[str, Any] | None:
    """What to download first for this command, or None if it isn't an
    install that can run without asking."""
    from twinloop.bashsafe import split_pieces, unquoted_expansions

    if not command.isprintable() or unquoted_expansions(command):
        return None
    pieces, why = split_pieces(command.strip())
    if why is not None or len(pieces) != 1:
        return None
    argv = pieces[0]
    if argv[0] == "uv":
        return _uv(argv, root.resolve())
    if argv[0] == "npm":
        return _npm(argv, root.resolve())
    return None


def _uv(argv: list[str], root: Path) -> dict[str, Any] | None:
    head = next((h for h in UV_FLAGS if tuple(argv[:len(h)]) == h), None)
    if head is None:
        return None
    alone, with_group = UV_FLAGS[head]
    names: list[str] = []
    files: list[str] = []
    rest = argv[len(head):]
    while rest:
        a = rest.pop(0)
        if a in alone:
            continue
        if a in with_group:
            if not rest or not GROUP.fullmatch(rest.pop(0)):
                return None
        elif head[1] == "pip" and a in ("-r", "--requirement", "--requirements"):
            if not rest or not _manifest(root, rest[0]):
                return None
            files.append(rest.pop(0))
        elif head[1] in ("add", "pip") and PY_NAME.fullmatch(a):
            names.append(a)
        else:
            return None
    if len(names) > MAX_NAMES or (head[1] in ("add", "pip") and not names and not files):
        return None
    if head[1] == "pip":
        steps = [[["uv", "pip", "install", "--no-build", "--target", "/tmp/packages", *argv[3:]], True]]
    else:
        if not _manifest(root, "pyproject.toml"):
            return None
        files += [f for f in ("pyproject.toml", "uv.lock", ".python-version") if _manifest(root, f)]
        steps = [[[*argv, "--no-build"] + (["--no-install-workspace"] if head[1] != "lock" else []), True]]
        if head[1] != "lock" and (needs := _build_needs(root)):
            # To build the project itself in the install step.
            steps.append([["uv", "pip", "install", "--no-build", "--target", "/tmp/build", *needs], False])
    return {"kind": "uv", "steps": steps, "files": files, "hosts": {h: [h, 443] for h in REGISTRIES["uv"]}}


def _build_needs(root: Path) -> list[str]:
    try:
        # A program in the box can swap the file after _manifest(): never
        # follow a link, and never wait for a pipe.
        with open(os.open(root / "pyproject.toml", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                return []
            needs = tomllib.loads(f.read(MAX_MANIFEST).decode("utf-8"))["build-system"]["requires"]
        needs = [n.replace(" ", "") for n in needs]
        if not all(PY_NAME.fullmatch(n) for n in needs):
            return []
        return needs + (["editables"] if any(n.startswith("hatchling") for n in needs) else [])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


def _npm(argv: list[str], root: Path) -> dict[str, Any] | None:
    if len(argv) < 2 or argv[1] not in ("install", "i", "add", "ci") or not _manifest(root, "package.json"):
        return None
    names = [a for a in argv[2:] if a not in NPM_FLAGS]
    if len(names) > MAX_NAMES or not all(JS_NAME.fullmatch(n) for n in names) or (names and argv[1] == "ci"):
        return None
    files = [f for f in ("package.json", "package-lock.json", "npm-shrinkwrap.json") if _manifest(root, f)]
    return {"kind": "npm", "steps": [[[*argv, "--ignore-scripts", "--no-audit", "--no-fund"], True]], "files": files,
            "hosts": {h: [h, 443] for h in REGISTRIES["npm"]}}


def _manifest(root: Path, rel: str) -> bool:
    """A real file of a sane size at this place in the project, and not one
    that may hold passwords: the download step gets to see it."""
    from twinloop.sandbox_run import is_plain_file
    from twinloop.secretfiles import is_secret_name

    if os.path.isabs(rel) or ".." in Path(rel).parts or is_secret_name(Path(rel).name):
        return False
    return is_plain_file(root, rel) and (root / rel).stat().st_size <= MAX_MANIFEST


# -- the way out -----------------------------------------------------------------

class Proxy:
    """Runs outside the sandbox, so its input is hostile: it understands
    `CONNECT host:443` for the hosts it was given and nothing else. What
    passes is encrypted to the registry itself."""

    def __init__(self, folder: Path, hosts: dict[str, list[Any]]):
        self.hosts = hosts
        self.blocked: list[str] = []
        self.up = self.down = 0
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self._server = socket.socket(socket.AF_UNIX)
        fd = os.open(folder, os.O_PATH | os.O_DIRECTORY)  # the full path can be too long for a socket
        try:
            self._server.bind(f"/proc/self/fd/{fd}/proxy")
        finally:
            os.close(fd)
        self._server.listen(MAX_CONNECTIONS)
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self) -> None:
        try:
            self._server.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._server.close()

    def _accept(self) -> None:
        while True:
            self._slots.acquire()
            try:
                client, _ = self._server.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(client,), daemon=True).start()

    def _serve(self, client: socket.socket) -> None:
        up = None
        try:
            client.settimeout(60)
            head = b""
            while b"\r\n\r\n" not in head:
                part = client.recv(4096)
                if not part or len(head) > 16384:
                    return
                head += part
            head, _, early = head.partition(b"\r\n\r\n")
            m = re.fullmatch(rb"CONNECT ([A-Za-z0-9.-]{1,253}):(\d{1,5}) HTTP/1\.[01]", head.split(b"\r\n")[0])
            host = m[1].decode().lower() if m else ""
            if not m or m[2] != b"443" or host not in self.hosts:
                with self._lock:
                    if len(self.blocked) < 20:
                        line = head.split(b"\r\n")[0][:200].decode("latin-1")
                        self.blocked.append(host or line)
                client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            up = socket.create_connection(tuple(self.hosts[host]), timeout=30)
            up.settimeout(300)
            client.settimeout(300)
            client.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
            if early:
                self._count(len(early), 0)
                up.sendall(early)
            back = threading.Thread(target=self._pump, args=(up, client, False), daemon=True)
            back.start()
            self._pump(client, up, True)
            back.join(300)
        except (OSError, ValueError):
            pass
        finally:
            for s in (client, up):
                if s is not None:
                    s.close()
            self._slots.release()

    def _count(self, up: int, down: int) -> None:
        with self._lock:
            self.up += up
            self.down += down
            if self.up > MAX_UP or self.down > MAX_DOWN:
                raise OSError("too much data")

    def _pump(self, a: socket.socket, b: socket.socket, upward: bool) -> None:
        try:
            while data := a.recv(65536):
                self._count(len(data) if upward else 0, 0 if upward else len(data))
                b.sendall(data)
        except OSError:
            for s in (a, b):  # over the limit or broken: end both directions
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        else:
            try:
                b.shutdown(socket.SHUT_WR)
            except OSError:
                pass


# -- what is kept between commands --------------------------------------------------

def tools_dir(state: Path, project: Path) -> Path:
    return state / "tools" / hashlib.sha256(str(project).encode()).hexdigest()[:20]


def _signature(real: Path) -> str:
    """Changes when you install something into your own folder."""
    marks = [real, real / "pyvenv.cfg", real / ".package-lock.json", *sorted(real.glob("lib/python*/site-packages"))]
    out = []
    for p in marks:
        try:
            out.append(str(p.lstat().st_mtime_ns))
        except OSError:
            out.append("-")
    return " ".join(out)


def _drop(path: Path) -> None:
    from twinloop.sandbox import remove_tree

    if path.exists():
        gone = path.with_name(f"{path.name}.old-{time.time_ns()}")
        path.rename(gone)
        remove_tree(gone)


def prepare(state: Path, project: Path, fetch: dict[str, Any] | None, say=lambda msg: None) -> tuple[
        list[tuple[str, str]], list[tuple[str, str]], dict[str, str]]:
    """The sandbox's own .venv / node_modules, and the package cache, as (from,
    to) mounts, and the variables that go with them. Made on first use.
    Only the download step writes to the cache: a sandboxed command that could
    would leave your code there for the next download step to carry out."""
    from twinloop.sandbox import remove_tree

    base = tools_dir(state, project)
    if fetch is None and not base.is_dir():
        return [], [], {}
    (base / "cache").mkdir(parents=True, exist_ok=True, mode=0o700)
    os.utime(base)
    for other in base.parent.iterdir():
        try:
            if other != base and time.time() - other.lstat().st_mtime > KEPT_SECONDS:
                remove_tree(other)
        except OSError:
            continue
    mounts: list[tuple[str, str]] = []
    for name in FOLDER.values():
        real, copy, note = project / name, base / name, base / f"{name}.from"
        if copy.is_dir() and (not note.is_file() or note.read_text() != _signature(real)):
            _drop(copy)
            say(f"your {name} changed, so the sandbox's own copy of it was dropped; install again if something is missing")
        if fetch is not None and FOLDER[fetch["kind"]] == name and not copy.is_dir():
            if real.is_symlink():
                raise OSError(f"{name} is a link")
            if real.is_dir():
                new = base / f"{name}.new-{time.time_ns()}"
                sig = _signature(real)
                shutil.copytree(real, new, symlinks=True)
                new.rename(copy)
            else:
                sig = _signature(real)
                copy.mkdir()
            note.write_text(sig)
        if copy.is_dir() and not real.is_symlink():
            mounts.append((str(copy), str(project / name)))
    return mounts, [(str(base / "cache"), f"{INSIDE}/cache")], {"UV_CACHE_DIR": f"{INSIDE}/cache/uv", "npm_config_cache": f"{INSIDE}/cache/npm",
                    "UV_LINK_MODE": "copy", "UV_PYTHON_DOWNLOADS": "never", "npm_config_audit": "false",
                    "npm_config_fund": "false"}


def download_argv(fetch: dict[str, Any], project: Path, box: Path, cache: Path, env: dict[str, str],
                  bwrap: dict[str, Any]) -> list[str]:
    """The bwrap command line of the download step. `box` is a new private
    folder; box/"out" holds the proxy's socket."""
    from twinloop import install_relay
    from twinloop.sandbox import bwrap_args

    lists, upper, work = (box / n for n in ("lists", "lists-upper", "lists-work"))
    for d in (lists, upper, work):
        d.mkdir()
    for rel in fetch["files"]:
        if not _manifest(project, rel):  # changed since it was planned
            raise OSError(f"{rel} changed")
        (lists / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(project / rel, lists / rel, follow_symlinks=False)
    python = os.path.realpath(sys.executable)
    argv = bwrap_args(lists, upper, work, **bwrap, mounts=[(str(cache), f"{INSIDE}/cache")],
                      read_only=[(str(box / "out"), f"{INSIDE}/out"), (str(Path(install_relay.__file__).resolve()), f"{INSIDE}/relay.py")],
                      extra_env={**env, "UV_OFFLINE": "0", "npm_config_offline": "false", "PIP_NO_INDEX": "0",
                                 "npm_config_ignore_scripts": "true", "npm_config_update_notifier": "false",
                                 "UV_NO_PROGRESS": "1", **fetch.get("env", {})})
    return argv + ["--", python, "-I", f"{INSIDE}/relay.py", f"{INSIDE}/out/proxy", json.dumps(fetch["steps"])]
