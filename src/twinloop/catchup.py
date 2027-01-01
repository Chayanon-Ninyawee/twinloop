"""Catching up: when the project's main branch moved, the unmerged branches of
the goals are rebuilt on it before new work starts.

    a goal or a task is about to start, or you typed `:goal catch up`
      -> run(): for each branch that holds unmerged work of a goal (goalqueue.py)
         the base (mainline.base, as of your last fetch) is under it   -> nothing
         else replay its commits on the base, in a throwaway box       -> rebuilt()
            every commit is in the base                                -> noted as "in main"
            all replay, catch_up = "needed"                            -> "behind main, still fits"
            all replay -> the check of the last finished goal there, on the rebuilt files
               passed -> out(): your branch is replaced, or the work gets a new name
            one doesn't replay, or that check fails -> the agent gets the branch
               (a task, in the box) -> its rebuild is compared, checked, and comes out the same way
               it can't, or the check fails on its rebuild -> that goal is worked again on the base (again.py)

- twinloop never fetches. The base is what your repository has.
- The replay is git alone (mainline._argv): no model, no project file, no
  hook, your repository read only. What it writes lies in a folder next to
  the box, which no tool reaches, and is thrown away afterwards.
- Every commit of the branch that is not in the base is replayed, also one
  you made there yourself. A commit is left out only when it changes nothing
  on the base, or when you said that its goal is merged. So none is dropped
  silently.
- Only a rebuild whose check passed comes out (exit code 0, in a box of its
  own: Workshop.check_on).
- out() decides outside the box whether your branch is replaced. All of
  this must hold: twinloop made the branch itself; its tip is the one
  twinloop last set; no remote has another commit on it as of your last
  fetch; it is not protected and not the base; you have no uncommitted
  changes on it. In every other case, and in any doubt, the rebuilt work
  gets a new branch name and yours stays as it is. The old tip is written
  down first (undo.Backup), so `:undo` brings the branch back. No branch is
  ever deleted, and nothing is pushed.
- The agent's word decides nothing here. Its rebuild must stand on the base,
  hold a commit with the same message for every commit that is not in the
  base, leave the files you froze alone, and pass the check. Which branch
  it reaches is out()'s choice alone.
- The notes follow (note_rebuilt): each goal points to its commits on the
  rebuilt branch. A goal leaves the unmerged ones only when twinloop itself
  found its commits in the base here, or you said `:goal merged`.
- Never in the middle of a goal: it runs only before one starts, and only
  while nothing of the agent's waits in the box.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from twinloop import box_git, mainline, sandbox
from twinloop.box_git import GitError, git
from twinloop.policy_paths import shown

UP, MERGED, FITS, AGENT, STUCK, NO_CHECK, FAILED, LEFT = "up", "merged", "fits", "agent", "stuck", "no check", "failed", "left"
SECONDS = 120
OUTPUT = 3000  # characters of a failed check that the agent and you are shown

# P <commit> <its parents>: the commits of the branch that the base doesn't have, the oldest first. A: the base is under the branch.
LIST = r"""
base=$1; tip=$2
mkdir -p "$GIT_OBJECT_DIRECTORY"
git cat-file -e "$base^{commit}" 2>/dev/null || exit 4
git cat-file -e "$tip^{commit}" 2>/dev/null || exit 6
git merge-base --is-ancestor "$base" "$tip" 2>/dev/null && echo A
git rev-list --reverse --topo-order --parents --max-count=2001 "$base..$tip" | sed 's/^/P /'
"""

# The commits again on the base, one after the other. For each one line: E it changes nothing there (it is in the base),
# L <old> <new> it was made again, C it doesn't replay, M it is a merge, U not tried after one of those, K left out because
# you said its goal is merged, G it is gone. T <the new tip> ends it. A commit made again keeps its message, author and dates.
REBUILD = r"""
base=$1; shift
mkdir -p "$GIT_OBJECT_DIRECTORY"
none=$(git hash-object -w -t tree /dev/null) || exit 3
tree() { git rev-parse -q --verify "$1^{tree}" 2>/dev/null; }
before() { git rev-parse -q --verify "$1^1" 2>/dev/null || echo "$none"; }
who() { printf '%s\n' "$hdr" | sed -n "s/^$1 //p" | head -n 1; }
again() {
  hdr=$(git cat-file commit "$1" | sed '/^$/q')
  a=$(who author); r=${a#*<}; c=$(who committer); q=${c#*<}
  GIT_AUTHOR_NAME=${a%% <*} GIT_AUTHOR_EMAIL=${r%%>*} GIT_AUTHOR_DATE=${r#*> } \
  GIT_COMMITTER_NAME=${c%% <*} GIT_COMMITTER_EMAIL=${q%%>*} GIT_COMMITTER_DATE=${q#*> } \
  sh -c 'git cat-file commit "$1" | sed "1,/^\$/d" | git commit-tree "$2" -p "$3" -F -' again "$1" "$2" "$3"
}
git cat-file -e "$base^{commit}" 2>/dev/null || exit 4
tip=$base; state=ok; whole=no; all=no
while [ $# -gt 0 ]; do
  case "$1" in
    [+*]*) kind=${1%"${1#?}"}; both=${1#?}; first=${both%%:*}; last=${both##*:}; shift
        [ "$kind" = + ] && whole=no
        if [ "$state" = ok ] && git cat-file -e "$first^{commit}" 2>/dev/null && git cat-file -e "$last^{commit}" 2>/dev/null; then
          t=$(git merge-tree --write-tree --merge-base="$(before "$first")" "$tip" "$last" 2>/dev/null | head -n 1)
          if [ -n "$t" ] && [ "$t" = "$(tree "$tip")" ]; then
            if [ "$kind" = + ]; then whole=yes; else all=yes; fi
          fi
        fi
        continue ;;
    -*) echo "K ${1#-}"; shift; continue ;;
  esac
  c=$1; shift
  if ! git cat-file -e "$c^{commit}" 2>/dev/null; then echo "G $c"; state=stuck; continue; fi
  if [ "$all" = yes ] || [ "$whole" = yes ]; then echo "E $c"; continue; fi
  if [ "$state" != ok ]; then echo "U $c"; continue; fi
  if git rev-parse -q --verify "$c^2" >/dev/null 2>&1; then echo "M $c"; state=stuck; continue; fi
  out=$(git merge-tree --write-tree --merge-base="$(before "$c")" "$tip" "$c" 2>/dev/null); rc=$?
  t=$(printf '%s\n' "$out" | head -n 1)
  if [ $rc -ne 0 ] || [ -z "$t" ]; then echo "C $c"; state=stuck; continue; fi
  if [ "$t" = "$(tree "$tip")" ]; then echo "E $c"; continue; fi
  new=$(again "$c" "$t" "$tip") || exit 5
  [ -n "$new" ] || exit 5
  tip=$new; echo "L $c $new"
done
echo "T $tip"
"""

# The files of one commit, as plain files in an empty folder: with a repository of its own, so that no filter of yours runs.
CHECKOUT = r"""
tip=$2
mkdir -p "$GIT_OBJECT_DIRECTORY"
fmt=sha1; [ ${#tip} = 64 ] && fmt=sha256
rm -rf /twinloop-replay/repo /twinloop-replay/tree /twinloop-replay/index
mkdir /twinloop-replay/tree || exit 7
env -u GIT_DIR git init -q --bare --object-format=$fmt /twinloop-replay/repo || exit 7
export GIT_DIR=/twinloop-replay/repo GIT_WORK_TREE=/twinloop-replay/tree GIT_INDEX_FILE=/twinloop-replay/index GIT_ATTR_NOSYSTEM=1
cd /twinloop-replay/tree || exit 7
git -c core.bare=false read-tree "$tip" || exit 8
git -c core.bare=false checkout-index -a -f || exit 8
"""

# I <commit> <the hash of its message> <empty: it changes nothing against its parent, else full> <its first line>, and after a word "--": F <number> same|other for each path, whether
# the first commit holds it as the second or the third does.
INFO = r"""
shift
mkdir -p "$GIT_OBJECT_DIRECTORY"
while [ $# -gt 0 ] && [ "$1" != -- ]; do
  c=$1; shift
  git cat-file -e "$c^{commit}" 2>/dev/null || continue
  m=$(git cat-file commit "$c" | sed '1,/^$/d' | git hash-object --stdin)
  s=$(git cat-file commit "$c" | sed '1,/^$/d' | head -n 1)
  e=full; [ "$(git rev-parse -q --verify "$c^{tree}")" = "$(git rev-parse -q --verify "$c^1^{tree}" 2>/dev/null)" ] && e=empty
  printf 'I %s %s %s %s\n' "$c" "$m" "$e" "$s"
done
[ "$1" = -- ] || exit 0
new=$2; one=$3; two=$4; shift 4; n=0
at() { git rev-parse -q --verify "$1:$2" 2>/dev/null || echo none; }
for p in "$@"; do
  n=$((n + 1)); x=$(at "$new" "$p")
  if [ "$x" = "$(at "$one" "$p")" ] || [ "$x" = "$(at "$two" "$p")" ]; then echo "F $n same"; else echo "F $n other"; fi
done
"""


def _sandboxed(common: Path, first: str, words: list[str], script: str, scratch: Path, more: Path | None = None) -> str:
    """One of the scripts above in the replay's box. ValueError: it couldn't be done, and why."""
    argv = mainline._argv(common, first, words, script, scratch, more)
    if argv is None:
        raise ValueError("there is no sandbox here to replay the commits in")
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=SECONDS, env={}, start_new_session=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"the replay didn't end ({type(exc).__name__})") from None
    if r.returncode != 0:
        raise ValueError("the replay failed" + {4: ": the base isn't a commit in your repository", 6: ": the branch isn't a commit"}.get(
            r.returncode, f" (exit {r.returncode})"))
    return r.stdout.decode("utf-8", "replace")


def listed(common: Path, base: str, tip: str, scratch: Path, more: Path | None = None) -> tuple[bool, list[tuple[str, list[str]]]]:
    """(the base is under the branch, the commits of the branch that the base doesn't have: each with its parents)."""
    said = _sandboxed(common, base, [tip], LIST, scratch, more).splitlines()
    commits = [(w[1], w[2:]) for line in said if (w := line.split()) and w[0] == "P" and len(w) > 1 and all(box_git.SHA.fullmatch(x) for x in w[1:])]
    if len(commits) > mainline.MOST:
        raise ValueError(f"more than {mainline.MOST} commits on one branch")
    return "A" in said, commits


@dataclass
class Rebuilt:
    """One branch, replayed on the base."""

    base: str
    tip: str                                                     # the branch as it was
    lines: list[tuple[str, str, str]] = field(default_factory=list)  # (E L C M U K G, the commit, what it became)
    new: str = ""                                                # the rebuilt tip; the base itself when nothing is left

    def of(self, kinds: str) -> list[str]:
        return [old for kind, old, _ in self.lines if kind in kinds]

    @property
    def stuck(self) -> tuple[str, str]:
        return next(((kind, old) for kind, old, _ in self.lines if kind in "CMG"), ("", ""))

    @property
    def made(self) -> dict[str, str]:
        return {old: new for kind, old, new in self.lines if kind == "L"}


def rebuilt(common: Path, base: str, tip: str, commits: list[str], owner: dict[str, str], skip: set[str], scratch: Path,
            more: Path | None = None) -> Rebuilt:
    """Replay `commits` (the oldest first) on the base. owner: commit -> its
    goal, so that a goal merged as one commit is found (a squash). skip: the
    commits of goals you said are merged. more: the box's objects, to read
    (together.py: the commits of the goal that is finishing)."""
    words = [f"*{commits[0]}:{commits[-1]}"] if commits and not skip & set(commits) else []
    run: list[str] = []

    def close() -> None:
        if run:
            words.extend([f"+{run[0]}:{run[-1]}", *run])
            run.clear()

    for c in commits:
        if c in skip:
            close()
            words.append(f"-{c}")
            continue
        if run and owner.get(run[-1], "") != owner.get(c, ""):
            close()
        run.append(c)
    close()
    out = Rebuilt(base, tip)
    for line in _sandboxed(common, base, words, REBUILD, scratch, more).splitlines():
        w = line.split()
        if len(w) >= 2 and w[0] in tuple("ELCMUKG") and box_git.SHA.fullmatch(w[1]):
            out.lines.append((w[0], w[1], w[2] if len(w) > 2 and box_git.SHA.fullmatch(w[2]) else ""))
        elif len(w) == 2 and w[0] == "T" and box_git.SHA.fullmatch(w[1]):
            out.new = w[1]
    if [old for _, old, _ in out.lines] != commits or not out.new or any(not new for kind, _, new in out.lines if kind == "L"):
        raise ValueError("the replay said something twinloop doesn't understand")
    return out


def checkout(common: Path, tip: str, scratch: Path, more: Path | None = None) -> Path:
    """The files of that commit, in the scratch folder."""
    _sandboxed(common, "-", [tip], CHECKOUT, scratch, more)
    return scratch / "tree"


def info(common: Path, commits: list[str], scratch: Path, more: Path | None = None,
         frozen: tuple[str, str, str, list[str]] | None = None) -> tuple[dict[str, tuple[str, str]], list[str]]:
    """(commit -> (the hash of its message, its first line), the frozen paths
    that the first commit of `frozen` holds in another version than both the
    second and the third)."""
    words = list(commits) + (["--", *frozen[:3], *frozen[3]] if frozen else [])
    found: dict[str, tuple[str, str]] = {}
    other: list[str] = []
    for line in _sandboxed(common, "-", words, INFO, scratch, more).splitlines():
        kind, _, rest = line.partition(" ")
        w = rest.split(" ", 3)
        if kind == "I" and len(w) >= 3 and box_git.SHA.fullmatch(w[0]):
            found[w[0]] = (w[1] if w[2] == "full" else "", w[3] if len(w) > 3 else "")  # an empty commit stands for no other
        elif kind == "F" and frozen and len(w) == 2 and w[0].isdigit() and w[1] == "other" and 1 <= int(w[0]) <= len(frozen[3]):
            other.append(frozen[3][int(w[0]) - 1])
    return found, other


# -- the door: a rebuilt branch reaches your repository --------------------------------------------


@dataclass(frozen=True)
class Out:
    """What out() did."""

    branch: str                  # where the rebuilt work is now
    replaced: bool               # your branch of that name was replaced; else it is a new name
    why: str = ""                # why it is a new name
    forced: tuple[tuple[str, str], ...] = ()  # (remote, its commit): the copies a replaced branch was pushed to


def why_not_replaced(repo: box_git.Repo, branch: str, old: str, new: str, about: dict, base: Any, protected: Any, held: Any) -> str:
    """Why your branch must stay as it is, or "": every condition holds. Read
    from your repository and your files now, outside the box."""
    root, ref = repo.root, f"refs/heads/{branch}"
    tips = about.get("tips") or []
    if about.get("own") is not True:
        return "you made this branch, not twinloop"
    if box_git.branches(repo.common).get(ref) != old or not tips or tips[-1] != old:
        return "it was changed since twinloop last set it"
    if kept := protected(ref):
        return f"it is the protected branch {kept}"
    if (leads := box_git._leads_to(root, ref)) is not None:
        return f"it is only another name for {leads.removeprefix('refs/heads/')}"
    if not base.remote and base.name.casefold() == branch.casefold():
        return "it is the project's main branch"
    for remote, sha in remote_copies(root, branch):
        if sha not in tips:
            return f"its copy on {remote} holds a commit that twinloop didn't set (as of your last fetch)"
    if ref in box_git.in_use(repo):
        return "it is in use in another worktree or a rebase"
    if box_git.head(repo.own) == ref:
        if git(root, "status", "--porcelain", "--untracked-files=no").strip():
            return "you have uncommitted changes on it"
        raw = git(root, "diff-tree", "-r", "--raw", "-z", "--no-renames", "--no-abbrev", old, new).split(b"\0")
        for meta, name in zip(raw[0::2], raw[1::2]):
            fields, rel = meta[1:].decode().split(" "), os.fsdecode(name)
            if len(fields) < 4:
                continue
            if "160000" in fields[:2] or rel.casefold() == ".gitmodules":
                return f"replacing it would change the submodule {rel} in your files"
            if set(fields[3]) != {"0"} and held(rel) and box_git._blob(root / rel, len(fields[3])) != fields[3]:
                return f"replacing it would put {rel} into your files, which needs your yes"
    return ""


def remote_copies(root: Path, branch: str) -> list[tuple[str, str]]:
    """(remote, commit) for each remote that has a branch of this name, as of
    your last fetch. Read from the refs themselves: a remote that is no longer
    in your settings counts too."""
    remotes = sorted(git(root, "remote").decode("utf-8", "replace").split(), key=len, reverse=True)
    out = []
    for line in git(root, "for-each-ref", "--format=%(objectname) %(refname)", "refs/remotes").decode("utf-8", "replace").splitlines():
        sha, _, ref = line.partition(" ")
        name = ref.removeprefix("refs/remotes/")
        remote = next((r for r in remotes if name.startswith(r + "/")), name.partition("/")[0])
        if name[len(remote) + 1:] == branch and box_git.SHA.fullmatch(sha):
            out.append((remote, sha))
    return out


def fresh_name(repo: box_git.Repo, branch: str, protected: Any) -> str:
    """A branch name nobody has: the old one with a number."""
    taken = {n.removeprefix("refs/heads/").casefold() for n in box_git.branches(repo.common)}
    taken |= {n.partition("/")[2].casefold() for n in git(repo.root, "for-each-ref", "--format=%(refname:lstrip=2)", "refs/remotes").decode(
        "utf-8", "replace").split()}
    stem = branch[:180]
    for n in range(2, 1000):
        name = f"{stem}-{n}"
        if name.casefold() not in taken and not protected(f"refs/heads/{name}") and box_git.branches_named([f"refs/heads/{name}"]):
            return name
    raise GitError("no free branch name")


def take_in(repo: box_git.Repo, objects: Path, new: str, base: Any) -> None:
    """The commits of a rebuilt branch come into your repository's store,
    checked like every commit from the box (`index-pack --strict`). No
    branch moves here. GitError: they didn't come."""
    root = repo.root
    if objects.is_symlink() or any(os.path.lexists(objects / "info" / n) for n in ("alternates", "http-alternates")):
        raise GitError("its commits point to objects outside")
    if git(root, "cat-file", "-t", new, objects=objects).strip() != b"commit":
        raise GitError("the rebuilt branch isn't a commit")
    if git(root, "merge-base", base.sha, new, objects=objects, ok=(0, 1)).decode().strip() != base.sha:
        raise GitError("the rebuilt branch doesn't stand on the base")
    known = git(root, "for-each-ref", "--format=^%(objectname)")
    pack = git(root, "pack-objects", "--revs", "--stdout", "-q", data=f"{new}\n".encode() + known, objects=objects)
    if len(pack) > box_git.MAX_PACK:
        raise GitError(f"more than {box_git.MAX_PACK >> 30} GiB")
    git(root, "index-pack", "--stdin", "--strict", "--fix-thin", data=pack)
    git(root, "rev-list", "--objects", "--quiet", new, "--not", "--all")  # all there, without the scratch folder


def out(repo: box_git.Repo, objects: Path, branch: str, old: str, new: str, about: dict, base: Any, protected: Any, held: Any,
        write: Any) -> Out:
    """The rebuilt commits come into your repository, checked like every
    commit from the box (`index-pack --strict`), and a branch is set to them:
    yours, if why_not_replaced() finds nothing against it, else a new one.
    write(record): called before a branch moves, with what undo needs.
    GitError: nothing was moved."""
    root, ref = repo.root, f"refs/heads/{branch}"
    take_in(repo, objects, new, base)
    try:
        why = why_not_replaced(repo, branch, old, new, about, base, protected, held)
    except (GitError, OSError, ValueError) as exc:
        why = f"twinloop couldn't make sure that it is safe ({exc})"
    if not why:
        copies = tuple(remote_copies(root, branch))
        write({"moved": {ref: [old, new]}, "catch_up": True})
        try:
            if box_git.head(repo.own) == ref:
                git(root, "reset", "--keep", "-q", new)  # your files follow; it refuses when one of them is in the way
            else:
                git(root, "update-ref", "-m", "twinloop: rebuilt on the base", ref, new, old)
            return Out(branch, True, forced=copies)
        except GitError:
            why = "your files are in the way"
    name = fresh_name(repo, branch, protected)
    write({"moved": {f"refs/heads/{name}": [None, new]}, "catch_up": True})
    git(root, "update-ref", "-m", "twinloop: rebuilt on the base", f"refs/heads/{name}", new, "0" * len(new))
    return Out(name, False, why)


# -- the notes ------------------------------------------------------------------------------------


def load(folder: Path) -> dict[str, dict]:
    """branch -> what the last look found: {"base", "tip", "mode", "state", "why"}."""
    try:
        data = json.loads((folder / "catchup.json").read_text())
    except (OSError, ValueError):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}


def save(folder: Path, memo: dict[str, dict]) -> None:
    tmp = folder / "catchup.json.tmp"
    tmp.write_text(json.dumps(memo))
    os.replace(tmp, folder / "catchup.json")


def _write_branches(folder: Path, known: dict) -> None:
    tmp = folder / "branches.json.tmp"
    tmp.write_text(json.dumps(known))
    os.replace(tmp, folder / "branches.json")


def before_notes(folder: Path, branch: str, base: str) -> dict:
    """What note_rebuilt() will change, as it is now: for `:undo` (unnote)."""
    from twinloop import goalqueue

    return {"folder": str(folder), "branch": branch, "base": base, "branches": goalqueue.own_branches(folder),
            "items": {i.id: {"made": copy.deepcopy(i.made), "where": copy.deepcopy(i.where), "again": copy.deepcopy(i.again)} for i in goalqueue.load(folder)
                      if any(e["branch"] == branch for e in i.made)}}  # "again" was added later: an old record has none


def note_rebuilt(folder: Path, branch: str, target: str, base: str, tip: str, made: dict[str, str], inside: set[str],
                 extra: dict[str, list[str]] | None = None) -> None:
    """The rebuilt work of `branch` is on `target` now, at `tip`. Each goal
    points to its commits there (made: old -> new; extra: goal -> further
    new commits of an agent's rebuild). A goal all of whose commits are in
    the base (inside) is noted as found there. Nothing here is the agent's
    word: inside comes from twinloop's own replay."""
    from twinloop import goalqueue

    items, known, last = goalqueue.load(folder), goalqueue.own_branches(folder), base
    chain = sorted(((min(e["at"] for e in i.made if e["branch"] == branch and not e.get("in")), i) for i in items
                    if not i.merged and any(e["branch"] == branch and not e.get("in") for e in i.made)), key=lambda p: p[0])
    for at, item in chain:
        mine = [e for e in item.made if e["branch"] == branch and not e.get("in")]
        commits = [c for e in mine for c in e["commits"]]
        if item.again.get("state") == "failed":  # a try to work it again that did not pass (again.py): the branch is rebuilt now, so that is over
            item.again = {}
        new = [made[c] for c in commits if c in made] + list((extra or {}).get(item.id, ()))
        if new:
            rest = [e for e in item.made if e not in mine]
            item.made = [*rest, {"branch": target, "old": last, "new": new[-1], "commits": new, "at": at}]
            item.where, last = {}, new[-1]
        elif commits and all(c in inside for c in commits):
            for e in mine:
                e["in"] = base
            n = sum(len(e["commits"]) for e in item.made if e["branch"] == branch)
            parts = dict(item.where.get("parts") or {}) if isinstance(item.where.get("parts"), dict) else {}
            keys = {k: v for k, v in (item.where.get("keys") or {}).items() if k != branch} if isinstance(item.where.get("keys"), dict) else {}
            item.where = {"parts": {**parts, branch: [mainline.IN, n, n]}, "keys": keys}  # twinloop found it: the list says so at once
    goalqueue.save(folder, items)
    if tip != base:
        about = known.setdefault(target, {"own": True, "tips": []})
        about["tips"] = [*about["tips"], tip][-goalqueue.MOST_TIPS:]
        about.pop("left", None)
        if target != branch:
            known.setdefault(branch, {"own": False, "tips": []})["moved"] = target
        _write_branches(folder, known)


def unnote(notes: dict) -> None:
    """`:undo` took a rebuilt branch back: the goals point to their old
    commits again, and the branch isn't rebuilt by itself for this base
    (`:goal catch up` does it). Only undo.py calls this, with what twinloop
    itself wrote into its undo record."""
    from twinloop import goalqueue

    folder, branch = Path(str(notes.get("folder", ""))), str(notes.get("branch", ""))
    if not (folder / "queue.json").is_file() or not isinstance(notes.get("items"), dict):
        return
    items = goalqueue.load(folder)
    for item in items:
        if isinstance(was := notes["items"].get(item.id), dict):
            item.made, item.where = goalqueue._made(was.get("made")), {}
            if "again" in was:  # a goal worked again (again.py) is the one from before again
                item.again = was["again"] if isinstance(was["again"], dict) else {}
    goalqueue.save(folder, items)
    known = goalqueue.own_branches(folder)
    for name, about in (notes.get("branches") or {}).items():
        if isinstance(about, dict) and name in known:
            known[name] = about
    for name in [n for n in known if n not in (notes.get("branches") or {})]:
        del known[name]  # the new name that undo just removed
    if branch in known and box_git.SHA.fullmatch(str(notes.get("base", ""))):
        known[branch]["left"] = notes["base"]
    _write_branches(folder, known)
    memo = load(folder)
    memo.pop(branch, None)
    save(folder, memo)


# -- for the agent --------------------------------------------------------------------------------

WORK = "catch-up/{branch}"  # the branch the agent builds in the box. twinloop reads it there, and it never reaches you under this name
TASK = ("twinloop: the branch {branch} is behind {base}, and twinloop could not rebuild it on {base} by itself. {why}\n"
        "Rebuild it now in the box. Start a new branch named {work} at the commit {sha}, which is {base} as the box has it.\n"
        "Then bring these commits of {branch} over in this order, each as one commit with its message unchanged:\n{todo}\n"
        "{inside}"
        "Resolve what doesn't fit, so that the work of every commit is kept. Don't leave a commit out and don't join two of them, "
        "because twinloop compares the messages and refuses a rebuild that misses one.\n"
        "If you think that the work of one of these commits is in {base} already, stop and say so in your reply. "
        "Only the user can say that work is merged.\n"
        "Don't change the branch {branch} itself, and leave the files the user froze as they are.{frozen}\n"
        "When the branch {work} is complete, stop. twinloop then runs this check on its files in a fresh box: {check}\n"
        "Only a rebuild that passes it reaches the user, and twinloop alone decides under which branch name. "
        "Nothing else that you change in this task is kept.")
INSIDE = "These commits of {branch} are in {base} already, so leave them out:\n{done}\n"
SAID_MERGED = "The user said that the goal of these commits is merged, so leave them out too:\n{done}\n"
FROZEN = " The frozen files are {names}."
WHY_COMMIT = "The commit {sha} ({line}) does not replay on it."
WHY_MERGE = "The commit {sha} ({line}) is a merge, which twinloop doesn't replay."
WHY_GONE = "The commit {sha} is gone from the repository."
WHY_CHECK = "Every commit replays, but the check of the branch fails on the result. It ended with {how}, and these are its last lines:\n{output}"


def task_text(branch: str, base: str, sha: str, why: str, todo: list[tuple[str, str]], inside: list[tuple[str, str]],
              merged: list[tuple[str, str]], check: str, frozen: list[str]) -> str:
    """What the agent is told when it gets a branch. Only words: what it builds is compared and checked by twinloop."""
    def rows(commits: list[tuple[str, str]]) -> str:
        return "\n".join(f"- {c[:12]} {shown(line)[:200]}" for c, line in commits)

    more = (INSIDE.format(branch=shown(branch), base=shown(base), done=rows(inside)) if inside else "") + (
        SAID_MERGED.format(done=rows(merged)) if merged else "")
    return TASK.format(branch=shown(branch), base=shown(base), work=shown(WORK.format(branch=branch)), sha=sha, why=why, todo=rows(todo),
                       inside=more, check=shown(check), frozen=FROZEN.format(names=", ".join(shown(f) for f in frozen[:20])) if frozen else "")


# -- the pass -------------------------------------------------------------------------------------


@dataclass
class Job:
    """One branch that holds unmerged work of goals."""

    branch: str
    tip: str
    goals: list[Any]                 # goalqueue.Item, in the order their commits came out there
    check: str = ""                  # of the last finished goal on it
    last: str = ""                   # that goal
    frozen: list[str] = field(default_factory=list)
    skip: set[str] = field(default_factory=set)  # commits of goals you said are merged


def jobs(folder: Path, now: dict[str, str]) -> list[Job]:
    """The branches to look at: those with commits of a goal that neither twinloop found in the base nor you called merged."""
    from twinloop import goalqueue

    found: dict[str, Job] = {}
    order: dict[str, list[tuple[int, Any]]] = {}
    for item in goalqueue.load(folder):
        if item.state == goalqueue.EARLIER:
            continue
        for e in item.made:
            order.setdefault(e["branch"], []).append((e["at"], item))
    for branch, pairs in order.items():
        pairs.sort(key=lambda p: p[0])
        goals = list({id(i): i for _, i in pairs}.values())
        open_ones = [i for i in goals if not i.merged and any(e["branch"] == branch and not e.get("in") for e in i.made)]
        tip = now.get(f"refs/heads/{branch}")
        if not open_ones or tip is None:
            continue
        last = next((i for i in reversed(goals) if i.state == goalqueue.PASSED and i.check), None)
        found[branch] = Job(branch, tip, open_ones, last.check if last else "", last.id if last else "", list(last.freeze) if last else [],
                            skip={c for i in goals if i.merged for e in i.made if e["branch"] == branch for c in e["commits"]})
    return [found[b] for b in sorted(found, key=lambda b: order[b][0][0])]


def _owner(job: Job) -> dict[str, str]:
    return {c: i.id for i in job.goals for e in i.made if e["branch"] == job.branch and not e.get("in") for c in e["commits"]}


class Pass:
    """One look at all branches, for run()."""

    def __init__(self, ui: Any, main: mainline.Base, mode: str, asked: bool, agent: bool):
        self.ui, self.main, self.mode, self.asked, self.agent = ui, main, mode, asked, agent
        self.gate = ui.gate
        self.folder: Path = ui.gate.box.dir
        self.repo = box_git.find(ui.gate.project_root)
        self.memo = load(self.folder)
        self.stop = ""     # why the goals should not go on
        self.on_conflict = getattr(ui.goal_config, "on_conflict", "redo")  # [goal] on_conflict, from your own settings only (again.py)
        self.did = False   # something was said or done

    def _same(self, job: Job) -> dict | None:
        m = self.memo.get(job.branch)
        return m if m and (m.get("base"), m.get("tip"), m.get("mode")) == (self.main.sha, job.tip, self.mode) else None

    def due(self, job: Job) -> bool:
        """Is there anything to do for this branch that the last look didn't settle?"""
        if self.asked:
            return True
        m = self._same(job)
        return m is None or (m.get("state") == AGENT and self.agent)

    def _note(self, job: Job, state: str, why: str = "", tip: str = "") -> None:
        self.memo[job.branch] = {"base": self.main.sha, "tip": tip or job.tip, "mode": self.mode, "state": state, "why": why}
        save(self.folder, self.memo)

    def _scratch(self) -> Path:
        place = self.folder / "catchup" / f"{time.time_ns():020d}"
        place.mkdir(parents=True, mode=0o700)
        return place

    async def one(self, job: Job) -> None:
        ui, r, name, base = self.ui, self.ui.r, shown(job.branch), shown(self.main.name)
        scratch = self._scratch()
        try:
            up, ahead = await asyncio.to_thread(listed, self.repo.common, self.main.sha, job.tip, scratch)
            if up:
                self._note(job, UP)
                if self.asked:
                    r.dim(f"  branch {name}: {base} is under it already")
                return
            commits = [c for c, _ in ahead]
            res = await asyncio.to_thread(rebuilt, self.repo.common, self.main.sha, job.tip, commits, _owner(job), job.skip, scratch)
            kind, at = res.stuck
            self.did = True
            if not kind and not res.made:  # nothing of it is left: every commit is in the base
                inside = set(res.of("E"))
                for e in [e for i in job.goals for e in i.made if e["branch"] == job.branch and not e.get("in")]:
                    if not set(e["commits"]) <= inside:  # the base may hold the commits themselves (you merged without a new commit)
                        _, left = await asyncio.to_thread(listed, self.repo.common, self.main.sha, e["new"], scratch)
                        inside |= set(e["commits"]) - {c for c, _ in left}
                note_rebuilt(self.folder, job.branch, job.branch, self.main.sha, self.main.sha, {}, inside)
                self._note(job, MERGED)
                r.line(f"catching up: all of branch {name} is in {base} · the next work starts from {base}", "green")
                return
            if kind:
                facts, _ = await asyncio.to_thread(info, self.repo.common, commits, scratch)
                line = shown(facts.get(at, ("", ""))[1])[:200]
                why = (WHY_GONE.format(sha=at[:12]) if kind == "G" else (WHY_MERGE if kind == "M" else WHY_COMMIT).format(sha=at[:12], line=line))
                await self._to_agent(job, res, why, f"the commit {at[:12]} ({line}) doesn't replay on {base}" if kind == "C" else why)
                return
            known = self._known(job.branch)
            if self.mode == "needed" and not self.asked:
                self._note(job, FITS)
                return
            if known.get("left") == self.main.sha and not self.asked:
                self._note(job, LEFT, "you took its rebuild back with :undo")
                return
            if not job.check:
                self._note(job, NO_CHECK, "no finished goal on it has a check that could say whether the rebuilt branch works")
                r.warn(f"catching up: branch {name} is behind {base} and stays as it is: {self.memo[job.branch]['why']}")
                return
            r.line(f"catching up: branch {name} is behind {base} · its {len(res.made)} commit{'s' * (len(res.made) != 1)} replay"
                   f"{'s' * (len(res.made) == 1)} on it" + (f", {len(res.of('E'))} are in it already" if res.of("E") else "")
                   + f" · checking: {shown(job.check)}", "bold")
            checked = await ui.busy("the check of the rebuilt branch", self._check(scratch, res.new, job.check))
            if checked is None:
                self.stop = "you stopped it"
                return
            if not checked.passed:
                how = f"exit {checked.code}" if checked.code is not None else checked.why
                r.line(f"  the check fails on the rebuilt branch ({shown(how)})", "yellow")
                why = WHY_CHECK.format(how=shown(how), output=checked.output[-OUTPUT:])
                await self._to_agent(job, res, why, f"the check fails on the rebuilt branch ({how})")
                return
            await self._out(job, scratch / "objects", res.new, res.made, set(res.of("E")))
        except (ValueError, OSError, GitError) as exc:
            self.did = True
            self._note(job, FAILED, str(exc))
            r.warn(f"catching up: branch {name} stays as it is: {shown(str(exc))}")
        finally:
            await asyncio.to_thread(sandbox.remove_tree, scratch)

    def _known(self, branch: str) -> dict:
        from twinloop import goalqueue

        return goalqueue.own_branches(self.folder).get(branch, {})

    async def _check(self, scratch: Path, tip: str, check: str, more: Path | None = None) -> Any:
        tree = await asyncio.to_thread(checkout, self.repo.common, tip, scratch, more)
        return await self.gate.check_rebuilt(tree, check, self.ui.goal_config.check_minutes * 60)

    async def _out(self, job: Job, objects: Path, new: str, made: dict[str, str], inside: set[str],
                   extra: dict[str, list[str]] | None = None, shut: bool = False) -> None:
        """The check passed: the branch comes out, and the notes follow. shut: the caller holds the box shut already."""
        r, name, base = self.ui.r, shown(job.branch), shown(self.main.name)
        notes = before_notes(self.folder, job.branch, self.main.sha)
        self.gate.task_ns = time.time_ns()  # its own step for :undo
        bring = self.gate._rebuilt_out if shut else self.gate.rebuilt_out
        done: Out = await bring(objects, job.branch, job.tip, new, self._known(job.branch), self.main, notes)
        note_rebuilt(self.folder, job.branch, done.branch, self.main.sha, new, made, inside, extra)
        self.memo.pop(job.branch, None)
        self.memo[done.branch] = {"base": self.main.sha, "tip": new, "mode": self.mode, "state": UP, "why": ""}
        save(self.folder, self.memo)
        self.ui.log.write("catch_up", {"branch": job.branch, "now": done.branch, "replaced": done.replaced, "why": done.why,
                                       "base": self.main.sha, "old": job.tip, "new": new, "agent": extra is not None})
        if done.replaced:
            r.line(f"  ✓ the check passed · branch {name} is rebuilt on {base} · :undo brings the old one back", "green")
            for remote, _sha in done.forced:
                r.line(f"  {name} was pushed to {shown(remote)} before, so its next push must be forced. The command for it:", "yellow")
                r.line(f"    git push --force-with-lease {shown(remote)} {name}")
        else:
            r.line(f"  ✓ the check passed · the rebuilt work is on the new branch {shown(done.branch)}, and {name} stays as it is: "
                   f"{shown(done.why)}", "green")
            r.dim(f"  {name} holds nothing new any more · :undo takes the new branch away again")

    async def _to_agent(self, job: Job, res: Rebuilt, why: str, short: str) -> None:
        """A commit doesn't replay, or the check fails: the agent gets the branch, if this is the time for it."""
        ui, r, name, base = self.ui, self.ui.r, shown(job.branch), shown(self.main.name)
        if res.stuck[0] and self.on_conflict == "stop":  # your setting: the agent gets nothing, and nothing is worked again
            self._note(job, STUCK if self.agent else AGENT, f'{short}, and on_conflict is "stop"')
            if self.agent:
                self.stop = f'catching up stopped at branch {job.branch}: {short} (on_conflict = "stop")'
            r.warn(f"catching up: branch {name} is behind {base} and stays as it is: {shown(short)} · on_conflict = \"stop\" under [goal] in "
                   "your settings, so the agent doesn't get it and no goal is worked again")
            return
        if not self.agent:
            self._note(job, AGENT, short)
            r.line(f"catching up: branch {name} is behind {base} and twinloop can't rebuild it by itself: {shown(short)} · "
                   "the agent gets it before the next goal, or now with :goal catch up", "yellow")
            return
        if not job.check:
            self._note(job, NO_CHECK, f"{short}, and no finished goal on it has a check that could say whether a rebuild works")
            r.warn(f"catching up: branch {name} is behind {base} and stays as it is: {shown(self.memo[job.branch]['why'])}")
            return
        r.line(f"catching up: branch {name} is behind {base} · {shown(short)} · the agent gets it", "bold")
        common = self.repo.common
        scratch = self._scratch()
        work = WORK.format(branch=job.branch)
        bad, done = "", None
        try:
            facts, _ = await asyncio.to_thread(info, common, [old for _, old, _ in res.lines], scratch)
            row = lambda kinds: [(c, facts.get(c, ("", ""))[1]) for c in res.of(kinds)]  # noqa: E731
            need = res.of("LCMU")
            text = task_text(job.branch, self.main.name, self.main.sha, why, row("LCMU"), row("E"), row("K"), job.check, job.frozen)
            ui.catching = True
            try:
                done = await ui.run_one(f"catching up: branch {job.branch}", "task", send=text)
            finally:
                ui.catching = False
            if done is None or done.reason in ("cancelled", "error") or ui.exit_requested:
                bad = "the agent stopped before it was done"
            else:
                bad = await self._take(job, scratch, work, need, facts)
        finally:
            await asyncio.to_thread(sandbox.remove_tree, scratch)
            await self.new_box()  # what it built is out or refused: nothing of this task stays in the box
        if not bad:
            return
        from twinloop import again

        item, none = (None, 'on_conflict is "stop"') if self.on_conflict == "stop" else again.goal(job, res)
        if item is None or ui.exit_requested or done is None or done.reason == "cancelled":  # also when you stopped it: nothing more starts
            self._note(job, STUCK, f"{short}, and the agent didn't rebuild it: {bad}")
            self.stop = f"catching up stopped at branch {job.branch}: {bad}"
            r.warn(f"catching up: branch {name} stays as it is: {shown(bad)} · :goal catch up tries again")
            if item is None and self.on_conflict != "stop":
                r.dim(f"  no goal is worked again: {shown(none)}")
            return
        r.line(f"catching up: branch {name} stays as it is: {shown(bad)} · so its goal is worked again", "yellow")
        failed = await again.work(self, job, res, item, f"{why}\n{again.WHY_AGENT.format(bad=bad)}", short)
        if failed:
            self._note(job, STUCK, f"{short}, and {failed}")
            self.stop = failed
            r.warn(f"catching up: {shown(failed)} · nothing is replaced, and branch {name} stays as it is · :goal catch up tries again")

    async def new_box(self) -> None:
        """The box is a copy of your project again. Only for work twinloop itself started here: the agent's rebuild, and a goal worked again (again.py)."""
        try:
            await self.gate.drop_box()
        except (OSError, ValueError) as exc:
            self.ui.r.warn(f"the box couldn't be made new: {shown(str(exc))}")

    async def _take(self, job: Job, scratch: Path, work: str, need: list[str], facts: dict[str, tuple[str, str]]) -> str:
        """The agent's rebuild, read from the box's git while the box is shut.
        Why it doesn't count, or "": it came out."""
        common, base = self.repo.common, self.main
        async with self.gate.box_shut():
            there = self.gate.box.git_of("")
            objects = there / "objects"
            if objects.is_symlink() or any(os.path.lexists(objects / "info" / n) for n in ("alternates", "http-alternates")):
                return "its commits point to objects outside the box"
            tip = box_git.branches(there).get(f"refs/heads/{work}")
            if tip is None:
                return f"it made no branch {work}"
            if await asyncio.to_thread(lambda: git(self.repo.root, "cat-file", "-t", tip, objects=objects, ok=(0, 1, 128)).strip()) != b"commit":
                return f"its branch {work} isn't a commit"
            up, ahead = await asyncio.to_thread(listed, common, base.sha, tip, scratch, objects)
            if not up:
                return f"its branch {work} doesn't stand on {base.name}"
            if not ahead:
                return f"its branch {work} holds no commit"
            if any(len(parents) != 1 for _, parents in ahead):
                return f"its branch {work} holds a merge"
            new = [c for c, _ in ahead]
            if job.tip in new or set(new) & set(need):
                return f"its branch {work} holds the old commits, not new ones on {base.name}"
            theirs, changed = await asyncio.to_thread(info, common, new, scratch, objects, (tip, base.sha, job.tip, job.frozen) if job.frozen else None)
            if changed:
                return f"it changed files you froze: {', '.join(changed[:6])}"
            made, extra, at, owner, last = {}, {}, 0, _owner(job), job.goals[0].id
            for old in need:  # each in its order, by its message: none may be missing
                want = facts.get(old, ("", ""))[0]
                found = next((n for n in range(at, len(new)) if want and theirs.get(new[n], ("",))[0] == want), None)
                if found is None:
                    return f"its rebuild leaves out the commit {old[:12]} ({shown(facts.get(old, ('', ''))[1])[:100]})"
                for c in new[at:found]:  # a commit of its own: with the goal before it
                    extra.setdefault(last, []).append(c)
                if old in owner:
                    made[old], last = new[found], owner[old]
                at = found + 1
            for c in new[at:]:
                extra.setdefault(last, []).append(c)
            self.ui.r.line(f"  the agent's rebuild holds every commit · checking: {shown(job.check)}", "bold")
            tree = await asyncio.to_thread(checkout, common, tip, scratch, objects)
            checked = await self.gate._check_rebuilt(tree, job.check, self.ui.goal_config.check_minutes * 60)
            if not checked.passed:
                return f"the check fails on its rebuild ({f'exit {checked.code}' if checked.code is not None else checked.why})"
            inside = set(c for i in job.goals for e in i.made if e["branch"] == job.branch for c in e["commits"]) - set(need)
            await self._out(job, objects, tip, made, inside, extra, shut=True)
        return ""


async def run(ui: Any, asked: bool = False, agent: bool = False) -> str:
    """Look at the goals' branches, and catch up where the base moved.
    asked: you typed `:goal catch up`, so every branch that is behind is
    rebuilt, also with catch_up = "needed". agent: a branch twinloop can't
    rebuild by itself goes to the agent now (before a goal, or when you
    asked); else it waits. Returns why the goals should not go on, or ""."""
    from twinloop import goalqueue

    def nothing(why: str) -> str:
        if asked:
            ui.r.dim(f"  nothing to catch up: {why}")
        return ""

    gate = getattr(ui, "gate", None)
    if gate is None or not ui._in_box or getattr(gate, "box", None) is None:
        return nothing("goals and their branches need the box")
    folder = gate.box.dir
    repo = box_git.find(gate.project_root)
    if not isinstance(repo, box_git.Repo):
        return nothing("the project is no git repository that twinloop uses")
    if not any(i.made for i in goalqueue.load(folder)):
        return nothing("no goal has made commits that twinloop noted")
    if ui._saved_goal().goal:
        return nothing("a goal stopped with its work in the box, and nothing moves in the middle of a goal")
    try:
        mode = gate.protected.catch_up()[0]
        main = await asyncio.to_thread(goalqueue.look, ui)
    except (OSError, ValueError, AttributeError) as exc:
        return nothing(f"twinloop couldn't read the goals' branches ({exc})")
    if not main.sha:
        return nothing(main.why)
    todo = Pass(ui, main, mode, asked, agent)
    found = [j for j in jobs(folder, box_git.branches(repo.common)) if todo.due(j)]
    if not found:
        return nothing(f"no branch of an unmerged goal is behind {shown(main.name)}" + ("" if not main.remote else " as of your last fetch"))
    try:
        await ui.fill_box()
        if await gate.left_over():
            ui.r.dim("catching up waits: work of the agent's is still in the box")
            return ""
    except (OSError, ValueError) as exc:
        ui.r.warn(f"catching up couldn't start: {shown(str(exc))}")
        return ""
    for job in found:
        await todo.one(job)
        if todo.stop or ui.exit_requested:
            break
    if asked and not todo.did:
        ui.r.dim(f"  nothing to catch up: every branch of an unmerged goal stands on {shown(main.name)}")
    return todo.stop


# -- what `:goal` shows ---------------------------------------------------------------------------


def said(folder: Path, branch: str, tip: str | None, base: mainline.Base) -> str:
    """For the line of a goal's branch in the list: where it stands against the base, if the last look says."""
    m = load(folder).get(branch)
    if not m or m.get("tip") != tip or m.get("base") != base.sha:
        return ""
    state, why = m.get("state"), shown(str(m.get("why") or ""))[:300]
    if state == FITS:
        return "behind main, still fits"
    if state == AGENT:
        return f"behind main, and it no longer fits: {why}"
    if state in (STUCK, NO_CHECK, FAILED, LEFT):
        return f"behind main: {why} · :goal catch up tries again"
    return ""


def old_branches(folder: Path, now: dict[str, str]) -> list[str]:
    """Lines for the list: branches of yours that hold nothing new any more. twinloop deletes none of them."""
    from twinloop import goalqueue

    lines = []
    known, memo = goalqueue.own_branches(folder), load(folder)
    for branch in sorted(known):
        to = known[branch].get("moved")
        if to and f"refs/heads/{branch}" in now and f"refs/heads/{to}" in now:
            lines.append(f"branch {shown(branch)} holds nothing new any more: its work is rebuilt on {shown(to)} · twinloop deletes no branch")
    for branch in sorted(memo):
        if memo[branch].get("state") == MERGED and now.get(f"refs/heads/{branch}") == memo[branch].get("tip"):
            lines.append(f"branch {shown(branch)} holds nothing new any more: all of it is in main · twinloop deletes no branch")
    return lines
