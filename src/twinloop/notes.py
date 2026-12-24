"""The agent's memory in the box: a copy, checked on the way out.

In the box any command can change the copy. What comes out goes through the
same checks as always (memory.write_problem): .md files only, sizes, nothing
that looks like a key. A page you changed meanwhile stays yours.

While a goal from the queue is worked on they are held: they come out with its
work, or stay with it when it's set aside. notes.json, next to the copies, says
what they began with, so that a restart changes nothing.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path

from twinloop.memory import LOG, anchor_for, diff, no_symlinks, safe_write, snapshot, write_problem


class Notes:
    def __init__(self, folder: Path, project: Path):
        self.folder, self.project = folder, project
        self.base: dict[Path, dict[str, bytes]] = {}  # what each copy began with
        self.asked: set[Path] = set()  # pages you said yes to, when memory.auto is off
        self.given: list[Path] = []  # the folders that are in the box now
        self._file = folder.with_name("notes.json")
        self.held = False
        try:
            self.base = {Path(root): {rel: base64.b64decode(x) for rel, x in pages.items()} for root, pages in json.loads(self._file.read_text()).items()}
            self.held = True
        except (OSError, ValueError, AttributeError, TypeError):
            self.base = {}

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
        self.base = {}

    def copy_of(self, root: Path) -> Path:
        return self.folder / hashlib.sha256(str(root).encode()).hexdigest()[:16]

    def refresh(self, roots: list[Path]) -> None:
        """New copies of these folders. Only trusted ones are ever given."""
        from twinloop.sandbox import remove_tree

        kept = self.base if self.held else {}
        self.given, self.base = list(roots), dict(kept)
        self.asked = set()
        for root in roots:
            copy = self.copy_of(root)
            if root in kept and copy.is_dir() and not copy.is_symlink():
                continue
            if os.path.lexists(copy):
                os.unlink(copy) if copy.is_symlink() or not copy.is_dir() else remove_tree(copy)
            copy.mkdir(parents=True, mode=0o700)
            pages = snapshot(root) if no_symlinks(root, anchor_for(root, self.project)) else {}
            for rel, data in pages.items():
                (copy / rel).parent.mkdir(parents=True, exist_ok=True)
                (copy / rel).write_bytes(data)
            self.base[root] = pages
        if self.held and self.base.keys() != kept.keys():
            self.hold()

    def bring_out(self, auto: bool = True) -> tuple[list[str], list[str]]:
        """(pages written or deleted, what was refused and why). The box must
        be closed. auto: memory changes don't need a yes."""
        done: list[str] = []
        refused: list[str] = []
        if self.held:
            return done, refused
        for root, base in self.base.items():
            if root not in self.given or not self.copy_of(root).is_dir():  # not trusted any more, or gone
                continue
            new, yours = snapshot(self.copy_of(root)), snapshot(root)
            anchor = anchor_for(root, self.project)
            for mark, rel in diff(base, new):
                path = root / rel
                if not auto and path not in self.asked:
                    refused.append(f"{rel}: memory updates are turned off")
                elif rel == LOG:
                    refused.append(f"{rel}: written by twinloop only")
                elif yours.get(rel) != base.get(rel):
                    if yours.get(rel) != new.get(rel):
                        refused.append(f"{rel}: it changed outside the box too")
                elif not no_symlinks(path, anchor):
                    refused.append(f"{rel}: its place is a link")
                elif mark == "-":
                    path.unlink()
                    done.append(str(path))
                else:
                    text = new[rel].decode("utf-8", "replace")
                    if why := write_problem("Write", {"content": text}, path, root, anchor):
                        refused.append(f"{rel}: {why}")
                        continue
                    try:
                        safe_write(path, text.encode(), anchor)
                        done.append(str(path))
                    except (OSError, ValueError) as exc:
                        refused.append(f"{rel}: {exc}")
            self.base[root] = {**base, **{r: d for r, d in new.items() if str(root / r) in done}}
            for rel in [r for r in self.base[root] if r not in new and str(root / r) in done]:
                del self.base[root][rel]
        return done, refused
