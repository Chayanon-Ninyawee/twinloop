"""The agent's memory in the box: a copy, checked on the way out.

In the box any command can change the copy. What comes out goes through the
same checks as always (memory.write_problem): .md files only, sizes, nothing
that looks like a key. A page you changed meanwhile stays yours, and a page
is deleted or emptied only by your yes.

A page that didn't come out is never just gone (`left`): the agent's version
stays in the box's copy, also over a restart (left.json), until it comes out,
the agent changes it, or you say no. Only what the agent can't have meant
(a link, log.md, a folder that is empty all at once) gets yours back.

While a goal from the queue is worked on they are held: they come out with its
work, or stay with it when it's set aside. notes.json, next to the copies, says
what they began with, so that a restart changes nothing.
"""

from __future__ import annotations

import base64
import difflib
import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

from twinloop.memory import LOG, anchor_for, diff, no_symlinks, safe_write, snapshot, write_problem

FIX = "fix"      # the checks refused it: the agent can make it fit
YOURS = "yours"  # you changed it too: yours is in your folder, you choose (as box.Over)
GONE = "gone"    # the agent deleted or emptied it: only by your yes
NO = "no"        # never comes out: the box gets your version back
WAITS = (FIX, YOURS, GONE)
EMPTY = "the memory folder in the box is empty: nothing was deleted, and the box gets your pages back"
NOT_GIVEN = "this memory isn't trusted now, so nothing of it left the box"


@dataclass(frozen=True)
class Left:
    """A page whose version in the box isn't the one in your folder."""

    root: Path
    rel: str
    kind: str
    why: str  # one line, for you
    base: bytes | None = None  # the page when the box got it; None: it wasn't there

    @property
    def line(self) -> str:
        return f"{self.rel}: {self.why}"


def _b64(data: bytes | None) -> str | None:
    return None if data is None else base64.b64encode(data).decode()


def _links(copy: Path) -> set[str]:
    """Links the agent made there. snapshot() never reads one."""
    found = set()
    for folder, dirs, files in os.walk(copy):
        for name in [*dirs, *files]:
            if os.path.islink(os.path.join(folder, name)):
                found.add(os.path.relpath(os.path.join(folder, name), copy))
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(folder, d))]
    return found


class Notes:
    def __init__(self, folder: Path, project: Path):
        self.folder, self.project = folder, project
        self.base: dict[Path, dict[str, bytes]] = {}  # what each copy began with
        self.asked: set[Path] = set()  # pages you said yes to, when memory.auto is off
        self.given: list[Path] = []  # the folders that are in the box now
        self.left: dict[Path, dict[str, Left]] = {}  # what didn't come out, as of the last bring_out()
        self.settled: set[str] = set()  # pages the last bring_out() wrote, deleted or found equal
        self.yes: dict[tuple[Path, str], tuple[bytes | None, bytes | None]] = {}  # your yes: (the agent's, yours) as shown
        self._file = folder.with_name("notes.json")
        self._left_file = folder.with_name("left.json")
        self.held = False
        try:
            self.base = {Path(root): {rel: base64.b64decode(x) for rel, x in pages.items()} for root, pages in json.loads(self._file.read_text()).items()}
            self.held = True
        except (OSError, ValueError, AttributeError, TypeError):
            self.base = {}
        try:
            self.left = {Path(root): {rel: Left(Path(root), rel, x["kind"], str(x["why"]), None if x["base"] is None else base64.b64decode(x["base"]))
                                      for rel, x in pages.items() if x["kind"] in WAITS}
                         for root, pages in json.loads(self._left_file.read_text()).items()}
        except (OSError, ValueError, AttributeError, TypeError, KeyError):
            self.left = {}

    def _save_left(self) -> None:
        keep = {str(root): {rel: {"kind": x.kind, "why": x.why, "base": _b64(x.base)} for rel, x in pages.items() if x.kind in WAITS}
                for root, pages in self.left.items()}
        keep = {root: pages for root, pages in keep.items() if pages}
        if not keep:
            self._left_file.unlink(missing_ok=True)
            return
        self.folder.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self._left_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(keep))
        os.replace(tmp, self._left_file)

    def hold(self) -> None:
        """Nothing leaves until release()."""
        self.held = True
        self.folder.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self._file.with_suffix(".tmp")
        tmp.write_text(json.dumps({str(root): {rel: base64.b64encode(x).decode() for rel, x in pages.items()} for root, pages in self.base.items()}))
        os.replace(tmp, self._file)

    def release(self) -> None:
        self.held = False
        self._file.unlink(missing_ok=True)

    def forget(self) -> None:
        """What was changed in the copies doesn't come out."""
        self.release()
        self.base, self.left, self.yes = {}, {}, {}
        self._left_file.unlink(missing_ok=True)

    def copy_of(self, root: Path) -> Path:
        return self.folder / hashlib.sha256(str(root).encode()).hexdigest()[:16]

    def _real(self, copy: Path) -> bool:
        return copy.is_dir() and not copy.is_symlink()

    def refresh(self, roots: list[Path]) -> None:
        """New copies of these folders. Only trusted ones are ever given.
        A page that waits (WAITS) keeps the agent's version there."""
        from twinloop.sandbox import remove_tree

        kept = self.base if self.held else {}
        self.given, self.base = list(roots), dict(kept)
        self.asked = set()
        for root in roots:
            copy = self.copy_of(root)
            if root in kept and self._real(copy):
                continue
            stay = {rel: x for rel, x in self.left.get(root, {}).items() if x.kind in WAITS} if self._real(copy) else {}
            theirs = snapshot(copy) if stay else {}
            if os.path.lexists(copy):
                os.unlink(copy) if copy.is_symlink() or not copy.is_dir() else remove_tree(copy)
            copy.mkdir(parents=True, mode=0o700)
            pages = snapshot(root) if no_symlinks(root, anchor_for(root, self.project)) else {}
            for rel, data in pages.items():
                (copy / rel).parent.mkdir(parents=True, exist_ok=True)
                (copy / rel).write_bytes(data)
            base = dict(pages)
            if not pages and any(x.base is not None for x in stay.values()):
                stay = {}  # your folder is gone (another branch, say): nothing to wait next to
            for rel, x in list(stay.items()):
                new = theirs.get(rel)
                if new == pages.get(rel):  # the same by now
                    del stay[rel]
                    continue
                if new is None:
                    (copy / rel).unlink(missing_ok=True)
                else:
                    (copy / rel).parent.mkdir(parents=True, exist_ok=True)
                    (copy / rel).write_bytes(new)
                if x.base is None:
                    base.pop(rel, None)
                else:
                    base[rel] = x.base
            self.base[root] = base
            self.left[root] = stay
        self.left = {root: pages for root, pages in self.left.items() if root in roots and pages}
        self.yes = {}
        self._save_left()
        if self.held and self.base.keys() != kept.keys():
            self.hold()

    # -- what waits (`:waiting`) -------------------------------------------------------

    def waiting(self) -> list[Left]:
        """Pages whose version in the box waits: for the agent to make it fit,
        or for your answer."""
        return [x for root in self.given for _, x in sorted(self.left.get(root, {}).items()) if x.kind in WAITS]

    def shown(self, x: Left) -> tuple[bytes | None, bytes | None]:
        """(the agent's version, yours) right now. The box must be closed."""
        return snapshot(self.copy_of(x.root)).get(x.rel), snapshot(x.root).get(x.rel)

    def diff(self, x: Left) -> tuple[list[str], tuple[bytes | None, bytes | None]]:
        """What a yes would change in your folder, and what that yes is for."""
        theirs, yours = pair = self.shown(x)
        a, b = ((v or b"").decode("utf-8", "replace").splitlines() for v in (yours, theirs))
        lines = list(difflib.unified_diff(a, b, "/dev/null" if yours is None else f"a/{x.rel}", "/dev/null" if theirs is None else f"b/{x.rel}", lineterm=""))
        return lines or ["(the same text as yours)"], pair

    def say_yes(self, x: Left, pair: tuple[bytes | None, bytes | None]) -> None:
        """Your yes to exactly what diff() showed. The next bring_out() carries
        it out if both versions are still those, and the checks pass."""
        self.yes[(x.root, x.rel)] = pair

    def drop(self, root: Path, rel: str) -> bool:
        """Your no: the box gets your version of the page. The box must be closed."""
        copy = self.copy_of(root)
        if root not in self.given or not self._real(copy) or not no_symlinks(copy / rel, copy):
            return False
        yours = snapshot(root).get(rel) if no_symlinks(root, anchor_for(root, self.project)) else None
        try:
            if yours is None:
                (copy / rel).unlink(missing_ok=True)
            else:
                (copy / rel).parent.mkdir(parents=True, exist_ok=True)
                safe_write(copy / rel, yours, copy)
        except (OSError, ValueError):
            return False
        base = self.base.setdefault(root, {})
        if yours is None:
            base.pop(rel, None)
        else:
            base[rel] = yours
        self.left.get(root, {}).pop(rel, None)
        self.yes.pop((root, rel), None)
        self._save_left()
        return True

    # -- box -> your folder ------------------------------------------------------------

    def bring_out(self, auto: bool = True) -> tuple[list[str], list[str]]:
        """(pages written or deleted, what didn't come out and why: one line
        each). The box must be closed. auto: memory changes don't need a yes."""
        done: list[str] = []
        refused: list[str] = []
        self.settled = set()
        if self.held:
            return done, refused
        yes, self.yes = self.yes, {}
        for root, base in self.base.items():
            copy = self.copy_of(root)
            if not self._real(copy):  # gone
                continue
            new = snapshot(copy)
            left: dict[str, Left] = {}

            def keep(rel: str, kind: str, why: str, say: bool = True) -> None:
                left[rel] = Left(root, rel, kind, why, base.get(rel))
                if say:
                    refused.append(left[rel].line)

            changes = diff(base, new)
            if root not in self.given:  # not trusted any more
                for _, rel in changes:
                    keep(rel, NO, NOT_GIVEN)
                self.left[root] = left
                continue
            yours = snapshot(root)
            anchor = anchor_for(root, self.project)
            links = _links(copy)
            for rel in sorted(links - {r for _, r in changes}):
                keep(rel, NO, "the agent made a link there, and a link never comes out")
            empty = not new and len(base) > 1 and any(yours.get(r) is not None for r in base)
            if empty:
                refused.append(EMPTY)
            same: list[str] = []
            for mark, rel in changes:
                path = root / rel
                mine, theirs, was = yours.get(rel), new.get(rel), base.get(rel)
                ok = (root, rel) in yes and yes[(root, rel)] == (theirs, mine)
                if not auto and path not in self.asked:
                    keep(rel, NO, "memory updates are turned off")
                elif rel == LOG:
                    keep(rel, NO, "written by twinloop only")
                elif rel in links:
                    keep(rel, NO, "the agent made it a link, and a link never comes out")
                elif mine == theirs:
                    same.append(rel)
                elif empty:
                    keep(rel, NO, EMPTY, say=False)
                elif mine != was and not ok:
                    keep(rel, YOURS, "you changed it too: yours is kept" if mine is not None else
                         "it is gone on your side (deleted, or another branch): nothing was written")
                elif not no_symlinks(path, anchor):
                    keep(rel, NO, "its place is a link")
                elif (theirs is None or not theirs.strip()) and (mine or b"").strip() and not ok:
                    keep(rel, GONE, f"the agent {'deleted' if theirs is None else 'emptied'} it: that waits for your yes")
                elif theirs is None:
                    path.unlink(missing_ok=True)
                    done.append(str(path))
                else:
                    text = theirs.decode("utf-8", "replace")
                    if why := write_problem("Write", {"content": text}, path, root, anchor):
                        keep(rel, FIX, why)
                        continue
                    try:
                        safe_write(path, text.encode(), anchor)
                        done.append(str(path))
                    except (OSError, ValueError) as exc:
                        keep(rel, FIX, str(exc))
            moved = {r for _, r in changes if str(root / r) in done} | set(same)
            self.settled |= moved
            self.base[root] = {**{r: d for r, d in base.items() if r not in moved or r in new}, **{r: new[r] for r in moved if r in new}}
            self.left[root] = left
        self._save_left()
        return done, refused
