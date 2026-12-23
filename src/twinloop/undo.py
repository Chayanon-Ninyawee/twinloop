"""Undo for sandboxed commands.

Before the sandbox runner changes a project path, it saves what was there
(Backup). `undo_last(project)` puts the last run's paths back. The backups
live in $XDG_STATE_HOME/twinloop/undo/<project id>/<run id>/, outside the
project and hidden inside the sandbox.

Undo never overwrites a path that changed after the run (yours win), never
writes through a symlink, and reports what it couldn't restore.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

KEEP_RUNS = 20
# Build output and caches are rebuilt, not backed up (node_modules can be huge).
NOT_KEPT = {"build", "dist", "target", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache",
            ".ruff_cache", ".tox", ".nox", "htmlcov", ".next", ".parcel-cache", ".turbo", ".eggs", "_build",
            ".venv", "venv"}
MAX_BACKUP_BYTES = 2 << 30


def undo_root(state: Path | None = None) -> Path:
    if state is None:
        base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
        return Path(base) / "twinloop" / "undo"
    return Path(state).parent / "undo"  # state = .../twinloop/sandbox


def project_dir(project: Path, state: Path | None = None) -> Path:
    key = hashlib.sha256(str(project.resolve()).encode()).hexdigest()[:16]
    return undo_root(state) / key


def _real_dir_chain_ok(project: Path, rel_dir: str) -> bool:
    cur = project
    for part in Path(rel_dir).parts:
        cur = cur / part
        try:
            st = os.lstat(cur)
        except FileNotFoundError:
            return True
        if not stat.S_ISDIR(st.st_mode):
            return False
    return True


def _copy(src: str | Path, dst: str | Path) -> None:
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        shutil.copyfileobj(fin, fout, 1 << 20)


class Backup:
    """Records the state of each project path before its first change."""

    def __init__(self, project: Path, state: Path, command: str):
        self.project = project.resolve()
        self.dir = project_dir(self.project, state) / f"{time.time_ns():020d}"
        self.files = self.dir / "files"
        self.entries: list[dict] = []
        self.seen: set[str] = set()
        self.bytes = 0
        self.meta = {"project": str(self.project), "command": command, "started": time.time_ns()}

    def save(self, rel: str) -> None:
        if rel in self.seen:
            return
        self.seen.add(rel)
        path = self.project / rel
        entry: dict = {"path": rel}
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            entry["before"] = "absent"
            self.entries.append(entry)
            return
        if stat.S_ISLNK(st.st_mode):
            entry.update(before="symlink", target=os.readlink(path))
        elif stat.S_ISDIR(st.st_mode):
            entry.update(before="dir", mode=stat.S_IMODE(st.st_mode))
        elif stat.S_ISREG(st.st_mode):
            entry.update(before="file", mode=stat.S_IMODE(st.st_mode))
            kept = not any(part in NOT_KEPT for part in Path(rel).parts) \
                and self.bytes + st.st_size <= MAX_BACKUP_BYTES
            if kept:
                dst = self.files / rel
                dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                _copy(path, dst)
                self.bytes += st.st_size
            entry["kept"] = kept
        else:
            entry.update(before="other", kept=False)
        self.entries.append(entry)

    def finish(self) -> None:
        if not self.entries:
            if self.dir.exists():
                shutil.rmtree(self.dir, ignore_errors=True)
            return
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.meta.update(finished=time.time_ns(), entries=self.entries)
        tmp = self.dir / "manifest.json.tmp"
        tmp.write_text(json.dumps(self.meta))
        os.replace(tmp, self.dir / "manifest.json")
        _prune(self.dir.parent)


def _prune(pdir: Path) -> None:
    runs = sorted(d for d in pdir.iterdir() if d.is_dir())
    for d in runs[:-KEEP_RUNS]:
        shutil.rmtree(d, ignore_errors=True)


def runs(project: Path, state: Path | None = None) -> list[dict]:
    """Recorded runs for this project, newest first."""
    pdir = project_dir(project, state)
    out = []
    if not pdir.is_dir():
        return out
    for d in sorted(pdir.iterdir(), reverse=True):
        m = d / "manifest.json"
        try:
            meta = json.loads(m.read_text())
        except (OSError, ValueError):
            continue
        meta["dir"] = str(d)
        out.append(meta)
    return out


def changed_since(project: Path, since_ns: int, state: Path | None = None) -> list[tuple[str, int]]:
    """(path, when) for paths sandboxed runs changed since `since_ns`."""
    out = []
    for meta in runs(project, state):
        if meta.get("finished", 0) < since_ns:
            continue
        out += [(e["path"], meta["finished"]) for e in meta.get("entries", [])]
    return out


@dataclass
class UndoResult:
    command: str = ""
    restored: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # "path (why)"
    nothing: bool = False


def undo_last(project: Path, state: Path | None = None) -> UndoResult:
    """Put back the paths the last sandboxed run changed."""
    all_runs = runs(project, state)
    if not all_runs:
        return UndoResult(nothing=True)
    meta = all_runs[0]
    root = Path(meta["project"]).resolve()
    if root != project.resolve():
        return UndoResult(nothing=True)
    res = UndoResult(command=meta.get("command", ""))
    finished = meta.get("finished", 0)
    # Paths an earlier :undo restored look "changed since" by their times;
    # they aren't, as long as they're still exactly what undo wrote.
    marks_file = project_dir(project, state) / "restored.json"
    try:
        marks = json.loads(marks_file.read_text())
    except (OSError, ValueError):
        marks = {}
    new_marks: dict[str, list[int]] = {}

    def stamp(st: os.stat_result) -> list[int]:
        return [st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size]

    files = Path(meta["dir"]) / "files"
    for e in reversed(meta.get("entries", [])):
        rel = e["path"]
        if Path(rel).is_absolute() or ".." in Path(rel).parts:
            res.skipped.append(f"{rel} (bad path in backup)")
            continue
        path = root / rel
        try:
            cur = os.lstat(path)
        except FileNotFoundError:
            cur = None
        if cur is not None and not stat.S_ISDIR(cur.st_mode) and (
                cur.st_mtime_ns > finished or cur.st_ctime_ns > finished) and marks.get(rel) != stamp(cur):
            res.skipped.append(f"{rel} (changed since)")
            continue
        if not _real_dir_chain_ok(root, str(Path(rel).parent)):
            res.skipped.append(f"{rel} (a symlink is in the way)")
            continue
        try:
            before = e.get("before")
            if before == "absent":
                if cur is None:
                    continue
                if stat.S_ISDIR(cur.st_mode):
                    try:
                        os.rmdir(path)
                    except OSError:
                        res.skipped.append(f"{rel}/ (not empty now)")
                        continue
                else:
                    os.unlink(path)
            elif before == "dir":
                if cur is None:
                    os.makedirs(path, exist_ok=True)
                    os.chmod(path, e.get("mode", 0o755) | 0o700)
                elif not stat.S_ISDIR(cur.st_mode):
                    res.skipped.append(f"{rel} (something else is there now)")
                    continue
                else:
                    continue
            elif before == "symlink":
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.parent / f".twinloop-undo-{os.getpid()}"
                if os.path.lexists(tmp):
                    os.unlink(tmp)
                os.symlink(e["target"], tmp)
                if cur is not None and stat.S_ISDIR(cur.st_mode):
                    res.skipped.append(f"{rel} (a folder is there now)")
                    os.unlink(tmp)
                    continue
                os.replace(tmp, path)
            elif before == "file":
                if not e.get("kept"):
                    res.skipped.append(f"{rel} (not backed up: build output, or too big)")
                    continue
                if cur is not None and stat.S_ISDIR(cur.st_mode):
                    res.skipped.append(f"{rel} (a folder is there now)")
                    continue
                path.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".twinloop-undo-")
                os.close(fd)
                try:
                    _copy(files / rel, tmp)
                    os.chmod(tmp, e.get("mode", 0o644) & 0o777)
                    os.replace(tmp, path)
                except BaseException:
                    if os.path.lexists(tmp):
                        os.unlink(tmp)
                    raise
            else:
                res.skipped.append(f"{rel} (can't restore this kind of file)")
                continue
            res.restored.append(rel)
            try:
                new_marks[rel] = stamp(os.lstat(path))
            except FileNotFoundError:
                pass
        except OSError as exc:
            res.skipped.append(f"{rel} ({exc.strerror})")
    shutil.rmtree(meta["dir"], ignore_errors=True)  # undone: the next :undo goes one further back
    try:
        marks_file.write_text(json.dumps({**marks, **new_marks}))
    except OSError:
        pass
    return res
