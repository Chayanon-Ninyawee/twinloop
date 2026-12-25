"""What exists inside the box, as one list.

The box starts empty. Every entry here adds one thing, and `:access` shows
this same list, so the screen can't leave out something that is there.

bwrap is the wall for now; only args() and openbox.py know that.
"""

from __future__ import annotations

import os
import re
import stat
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

SYSTEM, TOOLS, PROJECT, MEMORY, PACKAGES, OWN = "system", "tools", "project", "memory", "packages", "twinloop"
FOLDERS = "folders"  # copies of other folders you opened (folderdoor.py)
DROPPED = "dropped"  # copies of what you dragged into the input box (drop.py)
IMAGES, DEVICES = "images", "devices"  # for virtual machines (vmdoor.py)


@dataclass(frozen=True)
class Mount:
    """One thing in the box. how: "read" (read only), "write", "layer"
    (writable, but changes are gone when the box closes), "link" (src is the
    link's target), "empty" (a new empty folder in memory) or "device" (one of
    the computer's own devices: only /dev/kvm, if you opened it)."""

    how: str
    src: str
    dst: str
    group: str
    note: str = ""
    must: bool = True  # False: fine if it doesn't exist on this computer


# Public files that programs need: libraries, certificates, time. No
# accounts, no host names, no service settings.
ETC = ("ld.so.cache", "ld.so.conf", "ld.so.conf.d", "alternatives", "localtime", "mime.types", "crypto-policies",
       "ssl/certs", "ssl/openssl.cnf", "ssl/cert.pem", "ca-certificates", "pki/tls/certs", "pki/tls/cert.pem", "pki/tls/openssl.cnf",
       "pki/ca-trust/extracted", "fonts", "java")
TOP_LINKS = ("/bin", "/sbin", "/lib", "/lib64", "/lib32", "/libx32")
FLAGS = {"read": "--ro-bind", "write": "--bind", "device": "--dev-bind"}


def system() -> list[Mount]:
    out = [Mount("read", "/usr", "/usr", SYSTEM)]
    for top in TOP_LINKS:
        if os.path.islink(top):
            out.append(Mount("link", os.readlink(top), top, SYSTEM))
        elif os.path.isdir(top):
            out.append(Mount("read", top, top, SYSTEM))
    return out + [Mount("read", f"/etc/{n}", f"/etc/{n}", SYSTEM, must=False) for n in ETC]


def own_python() -> tuple[str, list[Mount]]:
    """The Python that runs our helper, and what must be visible for it: the
    system's, which is in the box anyway, or else the one twinloop runs on
    (without twinloop's packages)."""
    theirs = Path("/usr/bin/python3").resolve()
    m = re.fullmatch(r"python3\.(\d+)", theirs.name)
    if m and int(m[1]) >= 9 and theirs.is_relative_to("/usr") and theirs.is_file():
        return str(theirs), []
    base = Path(sys.base_prefix).resolve()
    exe = Path(getattr(sys, "_base_executable", None) or sys.executable).resolve()
    if exe.is_relative_to("/usr"):
        return str(exe), []
    if "Cellar" in base.parts:  # Homebrew: its loader and libraries are elsewhere in its folder
        base = Path(*base.parts[:base.parts.index("Cellar")])
    return str(exe), [Mount("read", str(base), str(base), OWN, "the Python that runs twinloop's helper")]


def accounts(folder: Path, home: Path) -> list[Mount]:
    """Made-up /etc files, so programs that look up your name still work.
    They hold nothing about the real accounts."""
    name = "".join(c for c in os.environ.get("USER", "") if c.isalnum() or c in "-_") or "user"
    files = {"passwd": f"{name}:x:{os.getuid()}:{os.getgid()}::{home}:/bin/bash\n", "group": f"{name}:x:{os.getgid()}:\n",
             "hosts": "127.0.0.1 localhost\n::1 localhost\n", "nsswitch.conf": "passwd: files\ngroup: files\nhosts: files\n"}
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    for n, text in files.items():
        (folder / n).write_text(text)
    return [Mount("read", str(folder / n), f"/etc/{n}", OWN) for n in files]


def make_points(mounts: Iterable[Mount]) -> None:
    """Make the places things are mounted on, where those are inside a folder
    the box can write to. bwrap would make them itself, but on the way it
    follows links, and a program in the box can have left one there. Only
    call this while the box is closed."""
    placed: list[Mount] = []
    for m in mounts:
        if m.how == "link" or (m.src and not m.must and not os.path.lexists(m.src)):
            continue
        above = [p for p in placed if p.dst != m.dst and Path(m.dst).is_relative_to(p.dst)]
        if above:
            host = max(above, key=lambda p: len(p.dst))
            if host.how == "write" or host.group == FOLDERS:  # twinloop's own copies: never your files
                _real_place(Path(host.src), Path(m.dst).relative_to(host.dst), m.how == "empty" or os.path.isdir(m.src))
        placed.append(m)


def _real_place(root: Path, rel: Path, folder: bool) -> None:
    from twinloop.sandbox import remove_tree

    cur = root
    for i, part in enumerate(rel.parts, 1):
        os.chmod(cur, stat.S_IMODE(os.lstat(cur).st_mode) | 0o700)  # a real folder: root, or checked below
        cur /= part
        want_dir = folder or i < len(rel.parts)
        try:
            mode = os.lstat(cur).st_mode
        except FileNotFoundError:
            mode = 0
        if mode and not (stat.S_ISDIR(mode) if want_dir else stat.S_ISREG(mode)):
            if stat.S_ISDIR(mode):
                remove_tree(cur)
            else:
                os.unlink(cur)
            mode = 0
        if not mode:
            os.mkdir(cur, 0o700) if want_dir else os.close(os.open(cur, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))


def args(mounts: Iterable[Mount], env: Mapping[str, str], cwd: Path, bwrap: str) -> list[str]:
    """The bwrap command line, without the command. Later entries cover
    earlier ones. No network, and nothing shared with your session."""
    a = [bwrap, "--unshare-all", "--die-with-parent", "--new-session", "--clearenv", "--proc", "/proc", "--dev", "/dev"]
    for m in mounts:
        if m.how == "link":
            a += ["--symlink", m.src, m.dst]
        elif m.how == "empty":
            a += ["--tmpfs", m.dst]
        elif m.how == "layer":
            if m.must or os.path.isdir(m.src):
                a += ["--overlay-src", m.src, "--tmp-overlay", m.dst]
        elif m.how in FLAGS:
            a += [FLAGS[m.how] + ("" if m.must else "-try"), m.src, m.dst]
        else:
            raise ValueError(f"unknown kind of mount: {m.how}")
    for k, v in env.items():
        a += ["--setenv", k, v]
    return [*a, "--chdir", str(cwd)]
