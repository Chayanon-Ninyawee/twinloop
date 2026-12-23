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

KEEP_DAYS = 7          # older runs are pruned (never the current session's)
MAX_RUNS = 200
# Build output and caches at the TOP of the project are rebuilt, not backed
# up. Folders with these names deeper down are yours (src/target/...).
NOT_KEPT = {"build", "dist", "target", "out", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
            "htmlcov", ".next", ".parcel-cache", ".turbo", ".eggs", "_build", "coverage", ".coverage"}
MAX_BACKUP_BYTES = 2 << 30      # per run (real disk use)
PROJECT_CAP = 8 << 30           # all runs of a project


def rebuildable(rel: str) -> bool:
    parts = Path(rel).parts
    return bool(parts) and (parts[0] in NOT_KEPT or parts[0].endswith(".egg-info") or "__pycache__" in parts)


def _disk_use(d: Path) -> int:
    total = 0
    for dirpath, _, files in os.walk(d):
        for f in files:
            try:
                total += os.lstat(os.path.join(dirpath, f)).st_blocks * 512
            except OSError:
                pass
    return total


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
    """Copy data, keeping holes as holes (a sparse 200M file stays small)."""
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        size = os.fstat(fin.fileno()).st_size
        pos = 0
        while pos < size:
            try:
                data = os.lseek(fin.fileno(), pos, os.SEEK_DATA)
            except OSError:  # no more data: the rest is a hole
                break
            try:
                hole = os.lseek(fin.fileno(), data, os.SEEK_HOLE)
            except OSError:
                hole = size
            fin.seek(data)
            fout.seek(data)
            left = hole - data
            while left > 0:
                chunk = fin.read(min(left, 1 << 20))
                if not chunk:
                    break
                fout.write(chunk)
                left -= len(chunk)
            pos = hole
        fout.truncate(size)


class Backup:
    """Records the state of each project path before its first change."""

    def __init__(self, project: Path, state: Path, command: str, session: int | None = None):
        self.project = project.resolve()
        self.session = session or 0
        pdir = project_dir(self.project, state)
        self.dir = pdir / f"{time.time_ns():020d}"
        self.others = _disk_use(pdir) if pdir.is_dir() else 0
        self.files = self.dir / "files"
        self.entries: list[dict] = []
        self.seen: set[str] = set()
        self.bytes = 0
        self.meta = {"project": str(self.project), "command": command, "started": time.time_ns(),
                     "session": self.session}

    def save(self, rel: str) -> bool:
        """Record `rel` before its first change. False: it's a file of yours
        that couldn't be backed up (too big), so it must not be changed."""
        if rel in self.seen:
            return True
        self.seen.add(rel)
        path = self.project / rel
        entry: dict = {"path": rel}
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            entry["before"] = "absent"
            self.entries.append(entry)
            return True
        ok = True
        if stat.S_ISLNK(st.st_mode):
            entry.update(before="symlink", target=os.readlink(path))
        elif stat.S_ISDIR(st.st_mode):
            entry.update(before="dir", mode=stat.S_IMODE(st.st_mode))
        elif stat.S_ISREG(st.st_mode):
            entry.update(before="file", mode=stat.S_IMODE(st.st_mode))
            if rebuildable(rel):
                entry["kept"] = False
            else:
                need = st.st_blocks * 512
                if self.bytes + need > MAX_BACKUP_BYTES or self.others + self.bytes + need > PROJECT_CAP:
                    self.seen.discard(rel)
                    return False
                dst = self.files / rel
                dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                _copy(path, dst)
                self.bytes += os.lstat(dst).st_blocks * 512
                entry["kept"] = True
        else:
            entry.update(before="other", kept=False)
        self.entries.append(entry)
        return ok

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
        _prune(self.dir.parent, self.session)


def _prune(pdir: Path, session: int = 0) -> None:
    """Drop old runs, but never one from the current session: a command
    must not be able to push your undo history out by running many times."""
    old = []
    for d in sorted(x for x in pdir.iterdir() if x.is_dir()):
        try:
            meta = json.loads((d / "manifest.json").read_text())
        except (OSError, ValueError):
            meta = {}
        started = meta.get("started", int(d.name) if d.name.isdigit() else 0)
        if session and started >= session:
            continue
        old.append((started, d))
    week_ago = time.time_ns() - KEEP_DAYS * 86400 * 10**9
    keep_from = max(0, len(old) - MAX_RUNS)
    for i, (started, d) in enumerate(old):
        if started < week_ago or i < keep_from:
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
    kept: bool = False  # partly undone; the backup is kept for another try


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
    # Folders the run replaced by a file or symlink: put the folder back
    # first, so the files inside can be restored.
    for e in meta.get("entries", []):
        rel = e["path"]
        if e.get("before") != "dir" or Path(rel).is_absolute() or ".." in Path(rel).parts:
            continue
        path = root / rel
        try:
            cur = os.lstat(path)
        except OSError:
            continue
        if stat.S_ISDIR(cur.st_mode):
            continue
        if (cur.st_mtime_ns <= finished and cur.st_ctime_ns <= finished) and _real_dir_chain_ok(root, str(Path(rel).parent)):
            try:
                os.unlink(path)
                os.mkdir(path, (e.get("mode", 0o755) & 0o777) | 0o700)
            except OSError as exc:
                res.skipped.append(f"{rel} ({exc.strerror})")
    for e in reversed(meta.get("entries", [])):
        rel = e["path"]
        if Path(rel).is_absolute() or ".." in Path(rel).parts:
            res.skipped.append(f"{rel} (bad path in backup)")
            continue
        path = root / rel
        if not _real_dir_chain_ok(root, str(Path(rel).parent)):
            res.skipped.append(f"{rel} (a symlink or file is in the way)")
            continue
        try:
            cur = os.lstat(path)
        except FileNotFoundError:
            cur = None
        except OSError as exc:
            res.skipped.append(f"{rel} ({exc.strerror})")
            continue
        if cur is not None and not stat.S_ISDIR(cur.st_mode) and (
                cur.st_mtime_ns > finished or cur.st_ctime_ns > finished) and marks.get(rel) != stamp(cur):
            res.skipped.append(f"{rel} (changed since)")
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
    # Fully undone: drop it, so the next :undo goes one further back. If
    # anything was skipped, keep the backup: nothing is lost, and :undo can
    # be tried again.
    if not [x for x in res.skipped if "not backed up" not in x]:
        shutil.rmtree(meta["dir"], ignore_errors=True)
    else:
        res.kept = True
    try:
        marks_file.write_text(json.dumps({**marks, **new_marks}))
    except OSError:
        pass
    return res
