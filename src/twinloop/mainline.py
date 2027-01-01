"""The project's main branch, and which of a goal's commits are in it.

    base = "upstream/main"      # under [git], in .twinloop.toml or your .twinloop.local.toml

`base()` finds the branch that counts as main: the one that line names, else
the main branch of origin as of your last fetch, else your own main branch.
It reads your repository's files as text and starts no program.

`where()` says for commits that came out of the box whether their changes
are in that branch. It replays them on it, one after the other, as a
cherry-pick would, and a commit that changes nothing there is in it. So new
hashes after "Rebase and merge" don't matter, and a "Squash and merge" is
found by replaying a goal's commits as one.

The replay runs in a box of its own that is thrown away: bwrap with /usr,
your repository's .git folder read only, and an empty folder that takes what
git writes. Nothing of the agent's box is in it, no project file, no home
folder and no network. Your repository can't be written to there, your
hooks don't run (`box_git.QUIET`), and no model is asked.

What comes of it is shown in the list of goals (goalqueue.py). Nothing
decides by it.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from twinloop import box_git, sandbox, wall
from twinloop.policy_paths import shown
from twinloop.protected import NAME, _plain

IN, NOT, PART, UNSURE, GONE = "in main", "not merged", "part", "can't tell", "gone"
SECONDS = 60
MOST = 2000  # commits replayed in one go
SCRATCH = "/twinloop-replay"  # in the replay's box: an empty folder in memory, gone with it


@dataclass(frozen=True)
class Base:
    """The branch that counts as main, as your repository has it now."""

    name: str = ""                # as you would write it: origin/main, or main
    sha: str = ""
    remote: bool = False          # a branch of a remote: as of your last fetch
    said: str = ""                # the file whose `base` line names it
    fetched: float | None = None  # when you last fetched, if that is known
    why: str = ""                 # why there is none

    def about(self, now: float) -> str:
        """One line for the list: what "in main" is measured against."""
        if not self.sha:
            return f"twinloop can't tell what is in main: {self.why}"
        line = f"in main or not: measured against {shown(self.name)}" + (f" ({self.said})" if self.said else "")
        if not self.remote:
            return line + ", a branch of your own: nothing is fetched for it"
        if self.fetched is None:
            return line + " · no fetch of yours is recorded"
        return line + f" as of your last fetch, {ago(now - self.fetched)} ago"


def ago(seconds: float) -> str:
    for size, word in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            n = int(seconds // size)
            return f"{n} {word}{'s' * (n != 1)}"
    return "less than a minute"


def _ref(common: Path, ref: str) -> str:
    """The commit a ref of yours names, read as text. "": there is none."""
    path, top = common / ref, common / "refs"
    if not any(p.is_symlink() for p in (top, *[q for q in path.parents if q.is_relative_to(top)])):
        try:
            sha = box_git._text(path, 100).strip()
            if box_git.SHA.fullmatch(sha):
                return sha
        except OSError:
            pass
    try:
        for line in box_git._text(common / "packed-refs", 16 << 20).splitlines():
            sha, _, name = line.partition(" ")
            if name == ref and box_git.SHA.fullmatch(sha):
                return sha
    except OSError:
        pass
    return ""


def _remotes_main(common: Path) -> str:
    """refs/remotes/<remote>/<its main branch>, origin first. "": no remote has one you fetched."""
    remotes = common / "refs" / "remotes"
    names: set[str] = set()
    try:
        if not remotes.is_symlink() and not (common / "refs").is_symlink():
            names |= set(os.listdir(remotes))
    except OSError:
        pass
    try:
        for line in box_git._text(common / "packed-refs", 16 << 20).splitlines():
            if (name := line.partition(" ")[2]).startswith("refs/remotes/"):
                names.add(name.split("/")[2])
    except OSError:
        pass
    for remote in sorted(names, key=lambda r: (r != "origin", r))[:10]:
        if not NAME.fullmatch(remote) or "/" in remote:
            continue
        try:
            text = box_git._text(remotes / remote / "HEAD", 1000).strip()
        except OSError:
            text = ""
        said = text.removeprefix(f"ref: refs/remotes/{remote}/")
        for branch in ([said] if said != text and NAME.fullmatch(said) and _plain(said) else []) + ["main", "master"]:
            if _ref(common, f"refs/remotes/{remote}/{branch}"):
                return f"refs/remotes/{remote}/{branch}"
    return ""


def base(project: Path, reader: Any = None) -> Base:
    """The project's main branch now. reader: protected.Reader, for the `base` line of your files."""
    repo = box_git.find(project)
    if not isinstance(repo, box_git.Repo):
        return Base(why="the project is no git repository" if repo is None else f"its git repository isn't used ({repo})")
    try:
        name, said = reader.base() if reader is not None else ("", "")
    except (OSError, ValueError):
        name, said = "", ""
    if name:
        for ref in (f"refs/remotes/{name}", f"refs/heads/{name}"):
            if sha := _ref(repo.common, ref):
                return Base(name, sha, ref.startswith("refs/remotes/"), said, _fetched(repo.common) if ref.startswith("refs/remotes/") else None)
        return Base(name, said=said, why=f"{shown(name)}, which {said} names as base under [git], isn't in your repository. Fetch it, or correct the line")
    if ref := _remotes_main(repo.common):
        return Base(ref.removeprefix("refs/remotes/"), _ref(repo.common, ref), True, fetched=_fetched(repo.common))
    for branch in ("main", "master"):
        if sha := _ref(repo.common, f"refs/heads/{branch}"):
            return Base(branch, sha)
    return Base(why='it has no main branch that twinloop could find. Name it with base under [git], such as base = "upstream/main"')


def _fetched(common: Path) -> float | None:
    try:
        return os.lstat(common / "FETCH_HEAD").st_mtime
    except OSError:
        return None


def tip(project: Path, branch: str) -> str:
    """Where this branch of yours is now. "": you have none of that name."""
    repo = box_git.find(project)
    return _ref(repo.common, f"refs/heads/{branch}") if isinstance(repo, box_git.Repo) and NAME.fullmatch(branch) and _plain(branch) else ""


# One line of output for each commit: E it changes nothing there (it is in main), L it is left, C it doesn't replay,
# U not tried after one that didn't, G it is gone from the repository. The words are ours: nothing git prints is passed on.
REPLAY = r"""
tip=$1; shift
mkdir -p "$GIT_OBJECT_DIRECTORY"
none=$(git hash-object -w -t tree /dev/null) || exit 3
state=ok; whole=no
tree() { git rev-parse -q --verify "$1^{tree}" 2>/dev/null; }
before() { git rev-parse -q --verify "$1^1" 2>/dev/null || echo "$none"; }
git cat-file -e "$tip^{commit}" 2>/dev/null || exit 4
while [ $# -gt 0 ]; do
  case "$1" in
    =*) echo "S ${1#=}"; whole=no; shift; continue ;;
    +*) both=${1#+}; first=${both%%:*}; last=${both##*:}; shift
        if [ "$state" = ok ] && git cat-file -e "$first^{commit}" 2>/dev/null && git cat-file -e "$last^{commit}" 2>/dev/null; then
          t=$(git merge-tree --write-tree --merge-base="$(before "$first")" "$tip" "$last" 2>/dev/null | head -n 1)
          [ -n "$t" ] && [ "$t" = "$(tree "$tip")" ] && whole=yes
        fi
        continue ;;
  esac
  c=$1; shift
  if ! git cat-file -e "$c^{commit}" 2>/dev/null; then echo "G $c"; state=gone; continue; fi
  if [ "$whole" = yes ]; then echo "E $c"; continue; fi
  if [ "$state" != ok ]; then echo "U $c"; continue; fi
  out=$(git merge-tree --write-tree --merge-base="$(before "$c")" "$tip" "$c" 2>/dev/null); rc=$?
  t=$(printf '%s\n' "$out" | head -n 1)
  if [ $rc -ne 0 ] || [ -z "$t" ]; then echo "C $c"; state=stuck; continue; fi
  if [ "$t" = "$(tree "$tip")" ]; then echo "E $c"; continue; fi
  tip=$(git commit-tree "$t" -p "$tip" -m replay) || exit 5
  echo "L $c"
done
"""


def _argv(common: Path, base_sha: str, words: list[str], script: str = "", scratch: Path | None = None,
          more: Path | None = None) -> list[str] | None:
    """The box for one replay (or for `script`). None: there is no bwrap here.
    scratch: a folder of twinloop's that takes what git writes, instead of one
    in memory (catchup.py keeps a rebuilt branch there until its check
    passed). more: another folder of objects, to read: the box's."""
    bwrap = sandbox.bwrap_path()
    if bwrap is None:
        return None
    at = str(common)
    mounts = [*wall.system(), wall.Mount("read", at, at, wall.PROJECT, "your repository's git folder, to read"),
              wall.Mount("empty", "", SCRATCH, wall.OWN, "what the replay writes, thrown away") if scratch is None else
              wall.Mount("write", str(scratch), SCRATCH, wall.OWN, "what the replay writes, in a folder of twinloop's")]
    others = f"{at}/objects"
    if more is not None:
        mounts.append(wall.Mount("read", str(more), f"{SCRATCH}-more", wall.OWN, "the objects of the agent's commits, to read"))
        others += f":{SCRATCH}-more"
    env = {"PATH": "/usr/bin:/bin", "HOME": SCRATCH, "LANG": "C", "GIT_DIR": at, "GIT_OBJECT_DIRECTORY": f"{SCRATCH}/objects",
           "GIT_ALTERNATE_OBJECT_DIRECTORIES": others, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
           "GIT_CONFIG_COUNT": str(len(box_git.QUIET) // 2), "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0",
           "GIT_AUTHOR_NAME": "twinloop", "GIT_AUTHOR_EMAIL": "twinloop@localhost", "GIT_COMMITTER_NAME": "twinloop",
           "GIT_COMMITTER_EMAIL": "twinloop@localhost"}
    for n, pair in enumerate(box_git.QUIET[1::2]):  # no hooks, no watcher: as for every git of yours twinloop runs
        key, _, value = pair.partition("=")
        env[f"GIT_CONFIG_KEY_{n}"], env[f"GIT_CONFIG_VALUE_{n}"] = key, value
    return [*wall.args(mounts, env, Path(SCRATCH), bwrap), "--", "/bin/bash", "-c", script or REPLAY, "replay", base_sha, *words]


@dataclass(frozen=True)
class Part:
    """What of one goal's commits on one branch is in main."""

    state: str
    inside: int = 0
    of: int = 0


def where(project: Path, main: Base, chains: list[list[tuple[str, list[str]]]]) -> dict[str, Part]:
    """For each chain (the goals' commits on one branch, in the order they
    came out: (a key, its commits)), what of each key's commits is in
    `main`. ValueError: it couldn't be worked out, and why."""
    repo = box_git.find(project)
    if not isinstance(repo, box_git.Repo):
        raise ValueError("the project is no git repository")
    if not main.sha:
        raise ValueError(main.why)
    out: dict[str, Part] = {}
    for chain in chains:
        words: list[str] = []
        for key, commits in chain:
            if not commits or not all(box_git.SHA.fullmatch(c) for c in commits) or not key.isalnum():
                raise ValueError("a goal's commits aren't noted as twinloop writes them")
            words += [f"={key}", f"+{commits[0]}:{commits[-1]}", *commits]
        if len(words) > MOST:
            raise ValueError(f"more than {MOST} commits on one branch")
        argv = _argv(repo.common, main.sha, words)
        if argv is None:
            raise ValueError("there is no sandbox here to replay the commits in")
        try:
            r = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=SECONDS, env={}, start_new_session=True)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError(f"the replay didn't end ({type(exc).__name__})") from None
        if r.returncode != 0:
            raise ValueError("the replay failed" + {4: ": the base isn't a commit in your repository"}.get(r.returncode, f" (exit {r.returncode})"))
        key, counts = "", {}
        for line in r.stdout.decode("ascii", "replace").splitlines():
            kind, _, rest = line.partition(" ")
            if kind == "S":
                key = rest
                counts[key] = dict.fromkeys("ELCUG", 0)
            elif kind in "ELCUG" and len(kind) == 1 and key:
                counts[key][kind] += 1
        for key, commits in chain:
            c = counts.get(key)
            if c is None or sum(c.values()) != len(commits):
                raise ValueError("the replay said something twinloop doesn't understand")
            state = GONE if c["G"] else UNSURE if c["C"] or c["U"] else IN if not c["L"] else NOT if not c["E"] else PART
            out[key] = Part(state, c["E"], len(commits))
    return out


# The names of the files each commit changes against its first parent, each ended by a NUL byte.
FILES = r"""
shift
mkdir -p "$GIT_OBJECT_DIRECTORY"
none=$(git hash-object -w -t tree /dev/null) || exit 3
for c in "$@"; do
  git cat-file -e "$c^{commit}" 2>/dev/null || continue
  git diff-tree -r --no-renames --name-only -z "$(git rev-parse -q --verify "$c^1" 2>/dev/null || echo "$none")" "$c" 2>/dev/null
done
"""
MOST_NAMES = 1 << 20  # bytes of file names read


def files(project: Path, commits: list[str]) -> list[str]:
    """The files these commits of yours change, in the order they first come,
    found in the same kind of box as the replay: nothing is written to your
    repository and no hook runs. Commits that are gone are left out.
    ValueError: it couldn't be found out, and why."""
    repo = box_git.find(project)
    if not isinstance(repo, box_git.Repo):
        raise ValueError("the project is no git repository")
    if not all(box_git.SHA.fullmatch(c) for c in commits) or len(commits) > MOST:
        raise ValueError("a goal's commits aren't noted as twinloop writes them")
    if not commits:
        return []
    argv = _argv(repo.common, "-", commits, FILES)
    if argv is None:
        raise ValueError("there is no sandbox here to read the commits in")
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=SECONDS, env={}, start_new_session=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"reading the commits didn't end ({type(exc).__name__})") from None
    if r.returncode != 0:
        raise ValueError(f"reading the commits failed (exit {r.returncode})")
    return list(dict.fromkeys(n for n in r.stdout[:MOST_NAMES].decode("utf-8", "replace").split("\0") if n))
