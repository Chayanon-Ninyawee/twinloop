"""Setting the box's work aside, for the goal queue (goalqueue.py).

The next goal must get nothing of a goal that failed, or of files that wait for
your yes. So everything the agent can write to and that lasts moves out: the
files, the commits, the memory notes, copies of folders you opened, the box's
own packages and its /tmp. The box starts again as a copy of your project.

    box/<project>/tree, git ...  --out()-->  box/<project>/aside/<id>/tree, git ...
                                 <--back()--

Only what's in the list of workshop.plan() is mounted in the box, and this never
is. The layout is the same as the box's, so box.Box works on it where it is.

The moves are renames. What is to be done is written down first (MARK), and
finish() does the rest if twinloop ended in the middle. It runs before
anything else touches the box. Call these only while the box is shut.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
from pathlib import Path
from typing import Any

from twinloop import installs
from twinloop.sandbox import remove_tree

PARTS = ("tree", "git", "gits", "box.json", "memory", "notes.json", "left.json", "open")
MARK = "moving.json"
INFO = "item.json"


def place(box_dir: Path, key: str) -> Path:
    if not key.isalnum():
        raise ValueError("not a name of twinloop's")
    return box_dir / "aside" / key


def kept(box_dir: Path, key: str) -> bool:
    return bool(key) and (place(box_dir, key) / "tree").is_dir()


def info(box_dir: Path, key: str) -> dict[str, Any]:
    """What was written down about it."""
    try:
        got = json.loads((place(box_dir, key) / INFO).read_text())
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def every(box_dir: Path) -> list[str]:
    try:
        return sorted(n for n in os.listdir(box_dir / "aside") if n.isalnum() and kept(box_dir, n))
    except OSError:
        return []


@contextlib.contextmanager
def _alone(box_dir: Path):
    """Another twinloop can work on the same project."""
    box_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(box_dir / "moving.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def _parts(box: Any, session: int, there: Path) -> list[tuple[Path, Path]]:
    """(in use, set aside), for everything that moves."""
    tools = installs.tools_dir(box.state, box.project)
    packages = [f"{name}{x}" for name in installs.FOLDER.values() for x in ("", ".from", ".how")]
    return [*((box.dir / n, there / n) for n in PARTS), *((tools / n, there / "packages" / n) for n in packages),
            (box.state / f"tmp-{int(session)}", there / "tmp")]


def _write(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    os.replace(tmp, path)


def out(box: Any, session: int, key: str, about: dict[str, Any]) -> None:
    there = place(box.dir, key)
    with _alone(box.dir):
        _finish(box.dir)
        if kept(box.dir, key):
            raise ValueError("something is kept there already")
        remove_tree(there)
        (there / "packages").mkdir(parents=True, mode=0o700)
        _write(there / INFO, about)
        moves = [[str(a), str(b)] for a, b in _parts(box, session, there) if os.path.lexists(a)]
        _write(box.dir / MARK, {"key": key, "back": False, "clear": [], "moves": moves})
        _finish(box.dir)


def back(box: Any, session: int, key: str) -> None:
    """The caller made sure that the box holds no other work."""
    there = place(box.dir, key)
    with _alone(box.dir):
        _finish(box.dir)
        if not kept(box.dir, key):
            raise ValueError("nothing is kept there")
        parts = _parts(box, session, there)
        _write(box.dir / MARK, {"key": key, "back": True, "about": info(box.dir, key),
                                "clear": [str(a) for a, _ in parts if os.path.lexists(a)],
                                "moves": [[str(b), str(a)] for a, b in parts if os.path.lexists(b)]})
        _finish(box.dir)


def finish(box_dir: Path) -> bool:
    """Do what the mark says. True: there was one."""
    if not (box_dir / MARK).exists():
        return False
    with _alone(box_dir):
        return _finish(box_dir)


def _finish(box_dir: Path) -> bool:
    from twinloop.goal import Saved

    mark = box_dir / MARK
    try:
        todo = json.loads(mark.read_text())
    except FileNotFoundError:
        return False
    key, saved = todo["key"], Saved.load(box_dir)
    if todo["back"]:  # first: its work must never be in the box without a word
        about = todo["about"]
        saved.over()
        saved.goal, saved.why, saved.queued = str(about.get("goal", "?")), str(about.get("why", "")), key
        saved.check, saved.freeze = str(about.get("check", "")), [str(x) for x in about.get("freeze", [])]
        saved.show = [str(x) for x in about.get("show", [])]
        saved.also, saved.told = [str(x) for x in about.get("also", [])], int(about.get("told", 0))
        saved.save(box_dir)
    if todo["clear"]:
        for name in todo["clear"]:
            _remove(Path(name))
        _write(mark, {**todo, "clear": []})  # never again: from now on these places hold the work
    for src, dst in todo["moves"]:
        if not os.path.lexists(src) or os.path.lexists(dst):
            continue
        if os.path.isdir(src) and not os.path.islink(src):
            os.chmod(src, 0o700)  # the agent may have changed it, and then it can't be moved
        Path(dst).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.rename(src, dst)
    if todo["back"]:
        remove_tree(place(box_dir, key))
    elif saved.queued == key:
        saved.over()
        saved.save(box_dir)
    mark.unlink()
    return True


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        os.chmod(path, 0o700)
        remove_tree(path)
    else:
        path.unlink(missing_ok=True)
    if os.path.lexists(path):
        raise OSError(f"{path} couldn't be removed")


def drop(box_dir: Path, key: str) -> None:
    _remove(place(box_dir, key))
