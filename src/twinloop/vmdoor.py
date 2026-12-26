"""The VM door: which disk images the agent may start in a virtual machine
(`[doors] images` in your own settings file), and whether the box gets /dev/kvm
(`kvm = true` there).

An image is in the box read only, so a VM can only write to its own throwaway
layer. The agent can read what is in it, and start it as often as it likes.
/dev/kvm is a door of its own, because it's more than a file: with it, every
program in the box can talk to a part of your computer's kernel (see
docs/box-design.md).

Only projectdoors.py, after your yes, calls add(), remove() and set_kvm(), and
only for lines in your own file: the shared one can't ask for them. The list is kept per project, outside
every project.
"""

from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from twinloop import tooldoor
from twinloop.wall import DEVICES, IMAGES, Mount

INSIDE = "/run/twinloop/images"
KVM = "/dev/kvm"
NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,39}")
MAX_IMAGES = 20
LIBVIRT = Path("/var/lib/libvirt/images")  # where other programs keep theirs; the rest of /var stays out
CONVERT = "qemu-img convert -O qcow2 <file> <new file>"
PACKED = {b"\x1f\x8b": "gzip", b"\xfd7zXZ\0": "xz", b"BZh": "bzip2", b"\x28\xb5\x2f\xfd": "zstd", b"PK\x03\x04": "zip", b"7z\xbc\xaf": "7z"}
OTHERS = {b"KDMV": "VMDK", b"conectix": "VHD", b"vhdxfile": "VHDX", b"QED\0": "QED", b"# Disk DescriptorFile": "VMDK"}


@dataclass(frozen=True)
class Image:
    name: str
    path: str
    format: str = ""  # raw, qcow2 or iso
    why: str = ""     # why it can't be used now


# -- what a file is -----------------------------------------------------------------


def look(path: Path) -> str:
    """raw, qcow2 or iso, by its first bytes. Raises ValueError. QEMU is always
    told which: it never guesses, and never follows a name inside the image."""
    with open(path, "rb") as f:
        head = f.read(512)
        f.seek(32769)
        iso = f.read(5) == b"CD001"
    if head[:4] == b"QFI\xfb":
        if int.from_bytes(head[4:8], "big") not in (2, 3):
            raise ValueError(f"it's an old kind of qcow2. Convert it: {CONVERT}")
        if int.from_bytes(head[8:16], "big"):
            raise ValueError(f"it's only a layer over another image. Make one file of both: {CONVERT}")
        if int.from_bytes(head[4:8], "big") == 3 and int.from_bytes(head[72:80], "big") & 4:
            raise ValueError(f"its data is in another file. Make one file of both: {CONVERT}")
        return "qcow2"
    if iso:
        return "iso"
    for first, kind in PACKED.items():
        if head.startswith(first):
            raise ValueError(f"it's packed ({kind}): unpack it first")
    for first, kind in OTHERS.items():
        if head.startswith(first):
            raise ValueError(f"it's a {kind} image. Convert it: {CONVERT}")
    if head[510:512] == b"\x55\xaa":
        return "raw"
    raise ValueError("it's not a disk image that can start (qcow2, raw or ISO)")


def why_not(p: Path, home: Path, project: Path, writable: Iterable[Path]) -> str | None:
    """Why this file can't be in the box, or None."""
    if Path(os.path.realpath(p)) != p:
        return "it's a link now, or behind one"
    if not p.exists():
        return "it doesn't exist"
    if not stat.S_ISREG(os.stat(p).st_mode):
        return "it's not a regular file"
    if not os.access(p, os.R_OK):
        return "you can't read it"
    for folder in (project, *writable):  # what the agent changes there comes out
        if p.is_relative_to(folder):
            return f"it's in {folder}, where the agent's work comes out, so it could change it. Put it somewhere else"
    return None if p.is_relative_to(LIBVIRT) else tooldoor.why_not(p, home, project)


# -- your list ----------------------------------------------------------------------


def _file() -> Path:
    from twinloop.memory import state_home

    return state_home() / "vms.json"


def _load() -> dict[str, dict[str, Any]]:
    """{a project's path: {"images": {name: file}, "kvm": bool}}. Unreadable: nothing is open."""
    try:
        data = json.loads(_file().read_text())
        return {str(k): {"images": {str(n): str(p) for n, p in v["images"].items() if NAME.fullmatch(str(n))}, "kvm": v["kvm"] is True}
                for k, v in data.items()}
    except (OSError, ValueError, AttributeError, TypeError, KeyError):
        return {}


def _save(data: dict[str, dict[str, Any]]) -> None:
    p = _file()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
    os.replace(tmp, p)


def _entry(data: dict[str, dict[str, Any]], project: Path) -> dict[str, Any]:
    return data.setdefault(str(project), {"images": {}, "kvm": False})


def add(name: str, raw: str, home: Path, project: Path, writable: Iterable[Path] = ()) -> Image:
    """You register an image. Raises ValueError with the reason if it can't be."""
    if not NAME.fullmatch(name):
        raise ValueError("the name may have small letters, digits, dots, - and _, at most 40, and starts with a letter or digit")
    typed = Path(os.path.normpath(str(home) + raw[1:] if raw == "~" or raw.startswith("~/") else raw))
    if not typed.is_absolute():
        raise ValueError("give the full path, such as ~/vms/debian.qcow2")
    p = Path(os.path.realpath(typed))  # a link is followed once, now, and never again
    if why := why_not(p, home, project, writable):
        raise ValueError(why)
    kind = look(p)
    data = _load()
    images = _entry(data, project)["images"]
    if name in images:
        raise ValueError(f"there is an image {name} already ({images[name]}). Remove it first")
    if len(images) >= MAX_IMAGES:
        raise ValueError(f"there are {MAX_IMAGES} images already: remove one first")
    images[name] = str(p)
    _save(data)
    return Image(name, str(p), kind)


def remove(name: str, project: Path) -> bool:
    """Off the list; the file stays. False: it wasn't there."""
    data = _load()
    if _entry(data, project)["images"].pop(name, None) is None:
        return False
    _save(data)
    return True


def listed(home: Path, project: Path, writable: Iterable[Path] = ()) -> list[Image]:
    """All of them, looked at again: a file can have changed since."""
    out = []
    writable = list(writable)
    for name, path in sorted(_load().get(str(project), {}).get("images", {}).items()):
        try:
            why = why_not(Path(path), home, project, writable) or ""
            kind = "" if why else look(Path(path))
        except (OSError, ValueError) as exc:
            why, kind = str(exc), ""
        out.append(Image(name, path, kind, why))
    return out


# -- /dev/kvm -------------------------------------------------------------------------


def no_kvm() -> str | None:
    """Why this computer has no KVM for you, or None."""
    if not os.path.exists(KVM):
        return f"there is no {KVM} on this computer (virtualization may be off in its firmware settings)"
    if not stat.S_ISCHR(os.stat(KVM).st_mode) or not os.access(KVM, os.R_OK | os.W_OK):
        return f"you may not use {KVM} (on many systems the group kvm may)"
    return None


def set_kvm(on: bool, project: Path) -> None:
    """Raises ValueError if it can't be opened."""
    if on and (why := no_kvm()):
        raise ValueError(why)
    data = _load()
    _entry(data, project)["kvm"] = on
    _save(data)


def kvm(project: Path) -> bool:
    """Whether you opened it for this project."""
    return _load().get(str(project), {}).get("kvm", False)


# -- into the box -----------------------------------------------------------------------


def mounts(home: Path, project: Path, writable: Iterable[Path] = ()) -> tuple[list[Mount], dict[str, str], list[str]]:
    """The entries for wall.args(), {name: format} of the images in them, and what was left out."""
    out, formats, notes = [], {}, []
    for i in listed(home, project, writable):
        if i.why:
            notes.append(f"image {i.name} ({i.path}): {i.why}")
            continue
        out.append(Mount("read", i.path, f"{INSIDE}/{i.name}", IMAGES, f"image {i.name}"))
        formats[i.name] = i.format
    if kvm(project):
        if why := no_kvm():
            notes.append(f"KVM: {why}")
        else:
            out.append(Mount("device", KVM, KVM, DEVICES, "you opened it"))
    return out, formats, notes


def for_the_agent(images: list[Image], fast: bool) -> str:
    """Told to the agent when the list changes."""
    names = ", ".join(i.name for i in images if not i.why)
    if not names:
        return "[twinloop: no image for the VM tool is registered any more]"
    return f"[twinloop: images the user registered for the VM tool: {names}. VMs run {'with KVM' if fast else 'without KVM, so slowly'}]"
