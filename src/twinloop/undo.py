"""Undo for the work from the box and the agent's file edits.

Before the copy out of the box or an edit tool changes a project path, what was
there is saved (Backup; EditBackup for edits, made by the gate). Each
command or edit is one run; runs carry the id of the task they belong to.
`undo_task(project)` puts back everything the last task changed, newest run
first; `task_diff(project)` shows it. The backups live in
$XDG_STATE_HOME/twinloop/undo/<project id>/<run id>/, outside the project
and hidden from the box.

Commits the box brought out are a run too: undoing it moves your branches
back, and only if they are still where the box put them.

Undo never overwrites a path that changed after the run (yours win), never
writes through a symlink, and reports what it couldn't restore. To tell, each
entry has the stamp of the path from before the run (`was`) and after it
(`after`): what you changed between two runs shows as well.

`:rewind` (rewind.py) takes back several tasks at once. It keeps what was
there as a run too, marked `rewind`: only `:rewind undo` uses those.
"""

from __future__ import annotations

import contextlib
import difflib
import fcntl
import hashlib
import json
import os
import shutil
import stat
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from twinloop.policy_paths import shown

# The four limits here are the values in use: yours from [undo] in your own
# config (UndoConfig, set by use() at start), or these.
KEEP_DAYS = 7          # older runs are pruned (never the current session's)
MAX_RUNS = 200
# Build output and caches at the TOP of the project are rebuilt, not backed
# up. Folders with these names deeper down are yours (src/target/...).
NOT_KEPT = {"build", "dist", "target", "out", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
            "htmlcov", ".next", ".parcel-cache", ".turbo", ".eggs", "_build", "coverage", ".coverage"}
MAX_BACKUP_BYTES = 2 << 30      # per run (real disk use)
PROJECT_CAP = 8 << 30           # all runs of a project


@dataclass(frozen=True)
class UndoConfig:
    """[undo] in the user config. A project file can't set any of it."""

    keep_days: int = 7        # backups older than this are dropped, never those of the session you're in
    keep_runs: int = 200      # how many of the older ones are kept
    run_gib: float = 2        # the old versions one task or command may take; what goes over is not kept, and said
    project_gib: float = 8    # the same for all of a project together

    @classmethod
    def parse(cls, data: Any, source: str) -> UndoConfig:
        from twinloop.limits import Number, numbers

        cfg = cls(**numbers("undo", data, source, (Number("keep_days", 7, 1, 3650), Number("keep_runs", 200, 1, 100_000),
                                                   Number("run_gib", 2, 0.01, 1024, False), Number("project_gib", 8, 0.01, 8192, False))))
        if cfg.project_gib < cfg.run_gib:
            raise ValueError(f"{source}: [undo] project_gib = {cfg.project_gib:g}: it must be at least run_gib ({cfg.run_gib:g}), "
                             "which is the part of it one task may take")
        return cfg


def limits_text() -> str:
    """The two sizes in use, for a message about a file that went over one."""
    from twinloop.limits import gib

    return f"more than {gib(MAX_BACKUP_BYTES)} for one task or {gib(PROJECT_CAP)} for the project: run_gib and project_gib under [undo]"


def use(cfg: UndoConfig) -> None:
    """Your limits count from now on (limits.py)."""
    global KEEP_DAYS, MAX_RUNS, MAX_BACKUP_BYTES, PROJECT_CAP
    KEEP_DAYS, MAX_RUNS = cfg.keep_days, cfg.keep_runs
    MAX_BACKUP_BYTES, PROJECT_CAP = int(cfg.run_gib * (1 << 30)), int(cfg.project_gib * (1 << 30))


def rebuildable(rel: str) -> bool:
    parts = Path(rel).parts
    return bool(parts) and (parts[0] in NOT_KEPT or parts[0].endswith(".egg-info") or "__pycache__" in parts)


def committed_tops(project: Path) -> list[str]:
    """Folders named like build output that hold files you committed: those
    are yours, so they are backed up like anything else."""
    from twinloop.secretfiles import _git_lists

    root = project.resolve()
    tops = [n for n in sorted(os.listdir(root)) if rebuildable(n)]
    files = _git_lists(root, "--literal-pathspecs", "ls-files", "-z", "--", *tops) if tops else set()
    return sorted({f.split("/")[0] for f in files})


@contextlib.contextmanager
def locked(project: Path, state: Path | None = None):
    """One at a time: changing the project with work from the box, or
    undoing it. Two at once could swap a folder for a link between the
    other's check and its write."""
    path = project_dir(project, state).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(path, "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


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
    return _dir_for(str(project.resolve()), state)


def _dir_for(resolved: str, state: Path | None) -> Path:
    return undo_root(state) / hashlib.sha256(resolved.encode()).hexdigest()[:16]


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

    def __init__(self, project: Path, state: Path | None, command: str, session: int | None = None, *,
                 task: int | None = None, reviewed: bool = False, yours: list[str] | tuple[str, ...] = (), by: Path | None = None):
        self.project = project.resolve()
        self.session = session or 0
        self.yours = frozenset(yours)  # committed_tops(): kept although they look like build output
        pdir = project_dir(self.project, state)
        self.dir = pdir / f"{time.time_ns():020d}"
        self.others = _disk_use(pdir) if pdir.is_dir() else 0
        self.files = self.dir / "files"
        self.entries: list[dict] = []
        self.seen: set[str] = set()
        self.bytes = 0
        self.meta = {"project": str(self.project), "command": command, "started": time.time_ns(),
                     "session": self.session, "task": task,
                     "reviewed": reviewed}  # you approved this very change
        self.by, self.state = by, state  # the project whose agent changed this folder (a folder open to change)
        if by is not None:
            self.meta["by"] = str(by)

    def rebuilt(self, rel: str) -> bool:
        return rebuildable(rel) and (Path(rel).parts[0] not in self.yours or "__pycache__" in Path(rel).parts)

    def save(self, rel: str, keep_all: bool = False) -> bool:
        """Record `rel` before its first change. False: it's a file of yours
        that couldn't be backed up (too big), so it must not be changed.
        keep_all: back up build output too."""
        if rel in self.seen:
            return True
        self.seen.add(rel)
        path = self.project / rel
        entry: dict = {"path": rel, "was": _stamp(path)}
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
            if self.rebuilt(rel) and not keep_all:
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
            self.discard()
            return
        self.write()
        _prune(self.dir.parent, self.session)

    def write(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.by is not None:
            _remember_folder(self.by, self.project, self.state)
        for e in self.entries:
            e["after"] = _stamp(self.project / e["path"])
        self.meta.update(finished=time.time_ns(), entries=self.entries)
        _write_manifest(self.dir, self.meta)

    def discard(self) -> None:
        if self.dir.exists():
            shutil.rmtree(self.dir, ignore_errors=True)


def _write_manifest(d: Path, meta: dict) -> None:
    tmp = d / "manifest.json.tmp"
    tmp.write_text(json.dumps(meta))
    os.replace(tmp, d / "manifest.json")


def _stamp(path: Path) -> list[int] | None:
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return [st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size]


class EditBackup:
    """Backup for one call of an edit tool. The engine runs the tool, so this
    has two halves: create it before the tool runs, finish() right after.

    The manifest is written up front. If twinloop dies in between, the edit
    looks "changed since", so :undo leaves the file alone and says so."""

    def __init__(self, project: Path, tool: str, raws: list[str], *, session: int | None = None,
                 task: int | None = None, reviewed: bool = False, state: Path | None = None):
        """Raises OSError or ValueError if the files can't be backed up."""
        root = project.resolve()
        rels = _edit_rels(root, raws)
        if not rels:
            raise ValueError("no path inside the project")
        self.backup = Backup(root, state, f"{tool} {', '.join(rels)}", session, task=task, reviewed=reviewed)
        try:
            for rel in rels:
                parents = [str(p) for p in reversed(Path(rel).parents) if str(p) != "."]
                for parent in parents:  # folders the tool will create
                    if not os.path.lexists(root / parent):
                        self.backup.save(parent)
                if os.path.isdir(root / rel):
                    raise ValueError(f"{rel} is a folder")
                if not self.backup.save(rel, keep_all=True):
                    raise ValueError(f"{rel} is too big to back up ({limits_text()})")
                if self.backup.entries[-1].get("before") == "other":
                    raise ValueError(f"{rel} isn't a regular file")
            self.before = {e["path"]: _stamp(root / e["path"]) for e in self.backup.entries}
            self.backup.write()
        except BaseException:
            self.backup.discard()
            raise

    def finish(self) -> bool:
        """The tool is done. False: it changed nothing, so nothing is kept."""
        root = self.backup.project
        if all(_stamp(root / rel) == st for rel, st in self.before.items()):
            self.backup.discard()
            return False
        self.backup.finish()
        return True


def _edit_rels(root: Path, raws: list[str]) -> list[str]:
    """Project paths an edit of `raws` can change: the real file, and the
    symlink itself when the path is one (tools may replace it). Memory has
    its own undo (:memory undo) and is left out."""
    out: list[str] = []
    for raw in raws:
        p = Path(raw).expanduser()
        p = p if p.is_absolute() else root / p
        found = [p.resolve()]
        link = p.parent.resolve() / p.name
        if link.is_symlink():
            found.append(link)
        for f in found:
            if f != root and f.is_relative_to(root):
                rel = str(f.relative_to(root))
                if Path(rel).parts[0] != ".twinloop" and rel not in out:
                    out.append(rel)
    return out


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
    """Recorded runs for this project, last finished first."""
    return _runs_in(project_dir(project, state))


def _runs_in(pdir: Path, rewinds: bool = False) -> list[dict]:
    """rewinds: those of `:rewind` instead of the agent's."""
    out: list[dict] = []
    if not pdir.is_dir():
        return out
    for d in pdir.iterdir():
        m = d / "manifest.json"
        try:
            meta = json.loads(m.read_text())
        except (OSError, ValueError):
            continue
        if bool(meta.get("rewind")) != rewinds:
            continue
        meta["dir"] = str(d)
        out.append(meta)
    out.sort(key=lambda m: (m.get("finished", 0), m["dir"]), reverse=True)
    return out


# Folders opened next to the project (`access = "write"`) keep their own
# records, so that a twinloop started there knows them too. Here they count
# with the project's: one task, one :undo. Their paths are given in full.

def _folders_file(project: Path, state: Path | None) -> Path:
    return project_dir(project, state) / "folders.json"


def _other_folders(project: Path, state: Path | None) -> list[str]:
    """Folders this project's agent ever changed, also ones you closed since."""
    try:
        return [str(x) for x in json.loads(_folders_file(project, state).read_text())]
    except (OSError, ValueError, TypeError):
        return []


def _remember_folder(project: Path, folder: Path, state: Path | None) -> None:
    with locked(project, state):
        known = _other_folders(project, state)
        if str(folder) in known:
            return
        file = _folders_file(project, state)
        file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = file.with_suffix(".tmp")
        tmp.write_text(json.dumps([*known, str(folder)]))
        os.replace(tmp, file)


def _runs_everywhere(project: Path, state: Path | None = None, rewinds: bool = False) -> list[dict]:
    """runs(), with what this project's agent changed in other folders."""
    root = str(project.resolve())
    out = _runs_in(project_dir(project, state), rewinds)
    for folder in _other_folders(project, state):
        # By the name it had: it can be a link by now, and that must be said.
        out += [m for m in _runs_in(_dir_for(folder, state), rewinds) if m.get("by") == root and m.get("project") == folder]
    out.sort(key=lambda m: (m.get("finished", 0), m["dir"]), reverse=True)
    return out


def _name(project: Path, meta: dict, rel: str) -> str:
    """How a path of this run is called: in full when it's in another folder."""
    folder = Path(meta["project"])
    return rel if folder == project.resolve() else str(folder / rel)


def _tasks(all_runs: list[dict]) -> list[list[dict]]:
    """Runs grouped by task, newest task first. A run without a task id is
    its own group."""
    groups: dict[object, list[dict]] = {}
    for m in all_runs:
        groups.setdefault(m.get("task") or m["dir"], []).append(m)
    return list(groups.values())


def changed_by_task(project: Path, task: int, state: Path | None = None) -> list[str]:
    """Files this task changed (no folders, build output or caches)."""
    first: dict[str, tuple[str, str, Path]] = {}  # name -> what was there before the task, path, where it is
    for m in reversed(_runs_everywhere(project, state)):
        if m.get("task") == task:
            for e in m.get("entries", []):
                first.setdefault(_name(project, m, e["path"]), (e.get("before", ""), e["path"], Path(m["project"]) / e["path"]))
    return sorted(name for name, (before, rel, p) in first.items()
                  if before != "dir" and not rebuildable(rel) and not _is_folder(p)
                  and (before != "absent" or os.path.lexists(p)))  # not made and deleted again


def _seen_file(project: Path, state: Path | None) -> Path:
    return project_dir(project, state) / "seen.json"


def load_seen(project: Path, state: Path | None = None) -> dict[str, int]:
    """path -> when you were last shown its changes and let code run after
    that. Kept across restarts; unreadable means you've seen nothing."""
    try:
        data = json.loads(_seen_file(project, state).read_text())
        now = time.time_ns()
        return {k: v for k, v in data.items() if isinstance(v, int) and v <= now}
    except (OSError, ValueError, AttributeError):
        return {}


def mark_seen(project: Path, paths: list[str], when_ns: int, state: Path | None = None) -> None:
    """You were shown the changes to `paths` as they were at `when_ns`."""
    if not paths:
        return
    with locked(project, state):
        seen = load_seen(project, state)
        seen.update({p: max(when_ns, seen.get(p, 0)) for p in paths})
        file = _seen_file(project, state)
        file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = file.with_suffix(".tmp")
        tmp.write_text(json.dumps(seen))
        os.replace(tmp, file)


def changed_since(project: Path, since_ns: int, state: Path | None = None,
                  seen: dict[str, int] | None = None) -> list[tuple[str, int]]:
    """(path, when) for paths changed since `since_ns` without you approving
    that change: with work from the box and by edits that didn't ask. Leaves
    out what you've `seen` (load_seen)."""
    out = []
    seen = seen or {}
    for meta in _runs_everywhere(project, state):
        when = meta.get("finished", 0)
        if when < since_ns or meta.get("reviewed"):
            continue
        out += [(name, when) for e in meta.get("entries", [])
                if when > seen.get(name := _name(project, meta, e["path"]), 0)
                and not _is_folder(Path(meta["project"]) / e["path"])]  # the files in it are listed themselves
    return out


def _is_folder(path: Path) -> bool:
    return os.path.isdir(path) and not os.path.islink(path)


def session_diff(project: Path, since_ns: int, only: set[str],
                 state: Path | None = None, seen: dict[str, int] | None = None) -> list[tuple[str, list[str]]]:
    """Like task_diff, for the files in `only`: from before the first change
    since `since_ns` that you didn't approve or see, to now."""
    found = [m for m in _runs_everywhere(project, state) if m.get("finished", 0) >= since_ns and not m.get("reviewed")]
    return _diff(found, project, only, seen)


def summarize_diff(lines: list[str]) -> str:
    """'+12 -3', 'new, 40 lines', 'deleted' ... for one file of a diff."""
    if not lines or lines[0].startswith("("):
        return lines[0].strip("()") if lines else "changed"
    added = sum(x.startswith("+") for x in lines[2:])
    removed = sum(x.startswith("-") for x in lines[2:])
    if lines[0] == "--- /dev/null":
        return f"new, {added} line{'s' * (added != 1)}"
    if lines[1] == "+++ /dev/null":
        return f"deleted, {removed} line{'s' * (removed != 1)}"
    return f"+{added} -{removed}"


@dataclass
class UndoResult:
    command: str = ""
    restored: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # "path (why)"
    nothing: bool = False
    kept: bool = False  # partly undone; the backup is kept for another try


def undo_last(project: Path, state: Path | None = None) -> UndoResult:
    """Put back the paths the last run (one command or edit) changed."""
    all_runs = runs(project, state)
    if not all_runs:
        return UndoResult(nothing=True)
    with locked(project, state):
        return _undo_run(all_runs[0], project, state)


def undo_task(project: Path, state: Path | None = None) -> UndoResult:
    """Put back everything the last task changed, newest run first. A task
    that was already tried and has nothing left to restore (the rest is
    yours now) is passed over, so :undo can always go further back."""
    here = project.resolve()
    for group in _tasks(_runs_everywhere(project, state)):
        total = UndoResult(command=", ".join(dict.fromkeys(
            (m.get("command") or "?").splitlines()[0][:60] for m in reversed(group))))
        for meta in group:
            folder = Path(meta["project"])
            where = "" if folder == here else f"{folder}: "
            if where and (os.path.realpath(folder) != str(folder) or not folder.is_dir()):
                res = UndoResult(skipped=["all of it (the folder isn't there any more, or is a link now)"], kept=True)
                _write_manifest(Path(meta["dir"]), {**{k: v for k, v in meta.items() if k != "dir"}, "tried": True})
            else:
                with locked(folder, state):
                    res = _undo_run(meta, folder, state)
            total.restored += [p for x in res.restored if (p := where + x) not in total.restored]
            total.skipped += [s for x in res.skipped if (s := where + x) not in total.skipped]
            total.kept = total.kept or res.kept
        if total.restored or not all(m.get("tried") for m in group):
            return total
    return UndoResult(nothing=True)


MAX_DIFF_BYTES = 512 << 10  # per file


def task_diff(project: Path, state: Path | None = None) -> list[tuple[str, list[str]]]:
    """(path, diff lines) from before the last task to now. A file changed
    several times is one diff. Lines are raw: clean them before printing."""
    groups = _tasks(_runs_everywhere(project, state))
    return _diff(groups[0], project) if groups else []


def _diff(found: list[dict], project: Path, only: set[str] | None = None,
          seen: dict[str, int] | None = None) -> list[tuple[str, list[str]]]:
    """Diffs over these runs (newest first)."""
    seen = seen or {}
    first: dict[str, tuple[dict, Path, Path]] = {}
    for meta in reversed(found):  # oldest first: its backup is the "before"
        for e in meta.get("entries", []):
            name = _name(project, meta, e["path"])
            if (only is None or name in only) and meta.get("finished", 0) > seen.get(name, -1):
                first.setdefault(name, (e, Path(meta["dir"]) / "files", Path(meta["project"])))
    return diffs(first)


def diffs(first: dict[str, tuple[dict, Path, Path]], back: bool = False) -> list[tuple[str, list[str]]]:
    """name -> (entry, its kept files, the folder it's in): from that version
    to now. back: from now to that version."""
    out: list[tuple[str, list[str]]] = []
    for name, (e, files, root) in sorted(first.items()):
        before, rel = e.get("before"), e["path"]
        if Path(rel).is_absolute() or ".." in Path(rel).parts:
            continue
        path = root / rel
        if _is_folder(path):
            continue
        if before == "dir":
            before = "absent"  # a file where a folder was is a new file
        if before == "file" and not e.get("kept"):
            if not rebuildable(rel):
                out.append((name, ["(changed; the old version wasn't kept)"]))
            continue
        there = os.path.lexists(path) and _real_dir_chain_ok(root, str(Path(rel).parent))
        if before == "absent" and not there:
            continue  # created and deleted again
        old = _side(files / rel, e.get("target")) if before in ("file", "symlink") else b""
        new = _side(path, os.readlink(path) if os.path.islink(path) else None) if there else b""
        if old is None or new is None:
            out.append((name, ["(changed; too big to show)"]))
            continue
        if old == new and there and before != "absent":
            continue  # back to what it was
        try:
            if b"\0" in old + new:
                raise ValueError("binary")
            a, b = (x.decode("utf-8").splitlines() for x in (old, new))
        except ValueError:
            out.append((name, ["(binary file changed)"]))
            continue
        was_there = before != "absent"
        if back:
            a, b, was_there, there = b, a, there, was_there
        lines = list(difflib.unified_diff(a, b, f"a/{shown(name)}" if was_there else "/dev/null",
                                          f"b/{shown(name)}" if there else "/dev/null", lineterm=""))
        out.append((name, lines or ["(new empty file)" if not was_there
                                   else "(deleted)" if not there else "(only line endings changed)"]))
    return out


def _side(path: Path, target: str | None) -> bytes | None:
    """One side of a diff; None: too big or unreadable. A symlink is shown
    as its target, never followed."""
    if target is not None:
        return f"symlink to {target}\n".encode("utf-8", "surrogateescape")
    try:
        return None if os.path.getsize(path) > MAX_DIFF_BYTES else path.read_bytes()
    except OSError:
        return None


def _changed(e: dict, stamp: list[int] | None, finished: int, mark: list[int] | None) -> bool:
    """Did this path change after the run? mark: how an older `:undo` left it."""
    if stamp is None:
        return False
    if "after" in e:
        return stamp != e["after"]
    return (stamp[1] > finished or stamp[2] > finished) and mark != stamp  # a record of an older twinloop


def _marks(pdir: Path) -> dict[str, list[int]]:
    try:
        marks = json.loads((pdir / "restored.json").read_text())
        return marks if isinstance(marks, dict) else {}
    except (OSError, ValueError):
        return {}


def _same(pdir: Path, now: dict[str, tuple[list[int], list[int]]]) -> None:
    """path -> (stamp it had, stamp of the same content put back). Records that
    know the old stamp get the new one, or they'd take the file for yours."""
    if not now:
        return
    for file in [*pdir.glob("*/manifest.json"), *pdir.glob("*/runs/*/manifest.json")]:
        try:
            meta, hit = json.loads(file.read_text()), False
            for e in meta.get("entries", []):
                old, new = now.get(e["path"], (None, None))
                for key in ("was", "after"):
                    if old is not None and e.get(key) == old:
                        e[key], hit = new, True
            if hit:
                _write_manifest(file.parent, meta)
        except (OSError, ValueError):
            continue


def _undo_run(meta: dict, project: Path, state: Path | None = None, strict: bool = False) -> UndoResult:
    """strict: a file you deleted since stays deleted too."""
    try:  # as it is now: undoing the run after it can have changed it (_same)
        meta = {**json.loads((Path(meta["dir"]) / "manifest.json").read_text()), "dir": meta["dir"]}
    except (OSError, ValueError):
        return UndoResult(nothing=True)
    root = Path(meta["project"]).resolve()
    if root != project.resolve():
        return UndoResult(nothing=True)
    res = UndoResult(command=meta.get("command", ""))
    finished = meta.get("finished", 0)
    # Paths an earlier :undo restored look "changed since" by their times;
    # they aren't, as long as they're still exactly what undo wrote.
    pdir = project_dir(project, state)
    marks_file, marks = pdir / "restored.json", _marks(pdir)
    new_marks: dict[str, list[int]] = {}
    same: dict[str, tuple[list[int], list[int]]] = {}
    if record := meta.get("git"):  # commits that came out of the box
        from twinloop.box_git import GitError, undo_commits

        sub = str(record.get("repo", ""))  # a repository inside the project
        try:
            if Path(sub).is_absolute() or ".." in Path(sub).parts or not _real_dir_chain_ok(root, sub):
                raise GitError("its folder isn't there any more")
            done, left = undo_commits(root / sub, record)
        except GitError as exc:
            done, left = [], [f"commits ({exc})"]
        if done and record.get("catch_up") and isinstance(record.get("notes"), dict):  # the goals point to their old commits again
            from twinloop import catchup

            with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
                catchup.unnote(record["notes"])
        res.restored += [f"{sub}: {x}" if sub else x for x in done]
        res.skipped += [f"{sub}: {x}" if sub else x for x in left]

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
        if not _changed(e, _stamp(path), finished, None) and _real_dir_chain_ok(root, str(Path(rel).parent)):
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
        if cur is not None and not stat.S_ISDIR(cur.st_mode) and _changed(e, _stamp(path), finished, marks.get(rel)):
            res.skipped.append(f"{rel} (changed since)")
            continue
        if strict and cur is None and e.get("after") and e.get("before") in ("file", "symlink"):
            res.skipped.append(f"{rel} (deleted since)")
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
            if (now := _stamp(path)) is not None:
                new_marks[rel] = now
                if e.get("was") and before in ("file", "symlink"):
                    same[rel] = e["was"], now
        except OSError as exc:
            res.skipped.append(f"{rel} ({exc.strerror})")
    # Fully undone: drop it, so the next :undo goes one further back. If
    # anything was skipped, keep the backup: nothing is lost, and :undo can
    # be tried again.
    if not [x for x in res.skipped if "not backed up" not in x]:
        shutil.rmtree(meta["dir"], ignore_errors=True)
    else:
        res.kept = True
        # Only what's left: another try must not put back paths that an
        # older run of the same task has restored further since.
        done = set(res.restored)
        left = {k: v for k, v in meta.items() if k != "dir"}
        left.update(entries=[e for e in meta.get("entries", []) if e["path"] not in done], tried=True)
        try:
            _write_manifest(Path(meta["dir"]), left)
        except OSError:
            pass
    _same(pdir, same)
    try:
        marks_file.write_text(json.dumps({**marks, **new_marks}))
    except OSError:
        pass
    return res
