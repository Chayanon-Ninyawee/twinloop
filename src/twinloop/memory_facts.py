"""What twinloop itself knows about the commits that notes name.

The memory cleanup can't run git, and it once wrote that a real commit doesn't
exist. So twinloop looks the hashes up (`look_up`) and gives it the answers:
a commit exists (with its title), doesn't exist, or that's unknown. Any doubt
means unknown: an incomplete copy of the repository, an unclear hash, a commit
that is still in the box, or notes shared with other projects.

`Facts.refuse` is the other half, on the cleanup's gate. It refuses an edit that
- says something isn't recorded or a commit doesn't exist, unless the lookup
  says so or the notes already did;
- changes what the notes say about a commit nobody could look up;
- brings in a commit hash the notes didn't have.
It reads wording, so it is a safety net for a careless model, not a wall. When
it can't tell, it refuses: the note then stays as it was.

git only reads objects here (box_git's own way of running it: no hooks, no
fetching, no replaced objects). Commands that could start a program the
repository names (`log` and `show`: signatures, filters, pagers) aren't used.
"""

from __future__ import annotations

import os
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from twinloop import box_git
from twinloop import memory as M

EXISTS, MISSING, UNKNOWN = "exists", "missing", "unknown"
MAX_HASHES = 500      # looked up; the rest is unknown
MAX_FOLDERS = 20_000  # searched for repositories in the project
MAX_REPOS = 50
MAX_COMMIT = 1 << 20  # a longer message isn't read for its title
TITLE_MAX = 100
PARTIAL = r"^(extensions\.partialclone|remote\..*\.(promisor|partialclonefilter))$"

# Not part of a longer word, a file name or a UUID.
HASH = re.compile(r"(?<![\w-])(?<![\w-]/)([0-9a-f]{7,40})(?![\w-])(?!\.[a-z])|commit/([0-9a-f]{7,40})(?![\w-])", re.I)
SAID_COMMIT = re.compile(r"(commits?|hash|sha|revision)[\s:(`*]*$", re.I)


@dataclass(frozen=True)
class Commit:
    status: str = UNKNOWN
    title: str = ""


# -- the lookup --------------------------------------------------------------------------

def hashes(text: str) -> list[str]:
    """Commit hashes named in a text, as written but in small letters. Only
    digits, or only letters, is a number or a word unless it's called a commit."""
    out = {}
    for m in HASH.finditer(text):
        h = (m.group(1) or m.group(2)).lower()
        if m.group(1) and (h.isdigit() or h.isalpha()) and not SAID_COMMIT.search(text[max(0, m.start() - 20):m.start()]):
            continue
        out[h] = None
    return list(out)


def _repos(project: Path) -> tuple[list[box_git.Repo], bool]:
    """The repositories in the project, and whether that's surely all."""
    from twinloop.box import ENV_DIRS

    found, sure = [], os.path.lexists(project / ".git")
    closed: list[OSError] = []  # folders that can't be read
    for n, (folder, dirs, files) in enumerate(os.walk(project, onerror=closed.append)):
        if n > MAX_FOLDERS or len(found) >= MAX_REPOS:
            return found, False
        if ".git" in dirs or ".git" in files:
            repo = box_git.find(Path(folder))
            if isinstance(repo, box_git.Repo):
                found.append(repo)
            else:
                sure = False
        dirs[:] = [d for d in dirs if d != ".git" and d not in ENV_DIRS]
    return found, sure and not closed


def _ask(root: Path, names: list[str], objects: Path | None = None) -> tuple[list[list[str]], bool]:
    """What git says about each name: [hash, type, size] or [name, "missing"].
    And whether it had nothing to complain about."""
    out, err = box_git.git_said(root, "--no-replace-objects", "cat-file", "--batch-check=%(objectname) %(objecttype) %(objectsize)",
                                data="".join(n + "\n" for n in names).encode(), objects=objects)
    lines = [x.split(" ") for x in out.decode("utf-8", "replace").splitlines()]
    if len(lines) != len(names):
        raise box_git.GitError("git cat-file: not one answer for each name")
    return lines, not err.strip()


def _title(root: Path, full: str) -> str:
    raw = box_git.git(root, "--no-replace-objects", "cat-file", "commit", full).decode("utf-8", "replace")
    message = raw.partition("\n\n")[2].strip()
    title = " ".join(message.split("\n\n")[0].split())
    title = "".join(c for c in M.INVISIBLE_RE.sub("", title) if c.isprintable())
    if M.suspicious(title) or M.SECRET_RE.search(title):
        return ""  # anyone's commit can be in there
    return title if len(title) <= TITLE_MAX else title[:TITLE_MAX] + "…"


def _in_repo(repo: box_git.Repo, wanted: list[str]) -> tuple[dict[str, Commit], bool]:
    """(what it knows about these, whether "missing" can be believed)."""
    if box_git.git(repo.root, "config", "--get-regexp", PARTIAL, ok=(0, 1)).strip():
        return {}, False  # a partial clone: git might want to fetch what isn't there
    sure = not os.path.lexists(repo.common / "shallow")
    found: dict[str, Commit] = {}
    answers, _ = _ask(repo.root, [f"{h}^{{commit}}" for h in wanted])
    for h, a in zip(wanted, answers):
        if len(a) == 3 and a[1] == "commit":
            if a[0].startswith(h):
                found[h] = Commit(EXISTS, _title(repo.root, a[0]) if int(a[2]) <= MAX_COMMIT else "")
            else:  # a tag's own hash, or a branch with such a name
                found[h] = Commit()
    rest = [h for h in wanted if h not in found]
    if rest:  # really nothing, or several, or no commit?
        answers, quiet = _ask(repo.root, rest)
        found |= {h: Commit() for h, a in zip(rest, answers) if a[-1] != "missing"}
        # Its own complaints about an unclear hash don't count against the others.
        sure = sure and (quiet or _ask(repo.root, [h for h in rest if h not in found] or ["0" * 40])[1])
    return found, sure


def _box_gits(box_dir: Path) -> list[Path]:
    """The box's repositories, also those of goals that were set aside."""
    from twinloop import aside

    out = []
    for top in (box_dir, *(aside.place(box_dir, k) for k in aside.every(box_dir))):
        out += [top / "git", *sorted((top / "gits").glob("*"))]
    return [p for p in out if p.is_dir() and not p.is_symlink()]


def look_up(project: Path, wanted: Iterable[str], box_dir: Path | None = None) -> dict[str, Commit]:
    """Each hash, looked up in the project's repositories. Never raises."""
    names = list(dict.fromkeys(wanted))
    out = {h: Commit() for h in names}
    left = names[:MAX_HASHES]
    if not left:
        return out
    try:
        repos, sure = _repos(project)
    except (OSError, ValueError):
        return out
    unclear: set[str] = set()
    for repo in repos:
        try:
            found, believe = _in_repo(repo, left)
        except (box_git.GitError, OSError, ValueError):
            sure = False
            continue
        sure = sure and believe
        out |= {h: c for h, c in found.items() if c.status == EXISTS}
        unclear |= found.keys()
        left = [h for h in left if out[h].status != EXISTS]
        if not left:
            return out
    if not sure:
        return out
    left = [h for h in left if h not in unclear]
    try:  # the agent's commits that aren't in your repository (yet)
        for own in _box_gits(box_dir) if box_dir is not None and left else ():
            if (own / "objects").is_symlink() or any(os.path.lexists(own / "objects" / "info" / n) for n in ("alternates", "http-alternates")):
                return out
            answers, quiet = _ask(repos[0].root, left, own / "objects")
            if not quiet:
                return out
            left = [h for h, a in zip(left, answers) if a[-1] == "missing"]
            if not left:
                break
    except (box_git.GitError, OSError, ValueError):
        return out
    return out | {h: Commit(MISSING) for h in left}


# -- what a note claims ---------------------------------------------------------------------

SPLIT = re.compile(r"(?<=[.;!?])\s+|\s*<!--\s*|\s*-->\s*|\s+·\s+")
BULLET = re.compile(r"\s*([-*+]|\d+[.)]|#+)\s+")
NOT = r"(?:\bnot|n't|\bnever|\bcannot|\bno longer)"
FEW = r"(?:[\w./-]+ ){0,3}"
# Says that something was never written down: nothing the cleanup can know.
NO_RECORD = re.compile(rf"{NOT} (?:\w+ ){{0,2}}recorded\b|\bunrecorded\b|\bno (?:\w+ )?records? (?:of|for|exists?|was|is|found)\b")
# Says that a commit isn't there. Counts where a commit is talked about.
NO_COMMIT = re.compile(
    rf"\bno (?:such|matching|known|real|corresponding) (?:git )?(?:commit|hash|object|revision)|"
    rf"\bno (?:git )?commit (?:named|called|with|by|of|like|exists?|found|hash|[0-9a-f]{{7,40}}\b)|"
    rf"\bno (?:\w+ )?(?:entry|trace|sign|evidence)\b|"
    rf"{NOT} (?:\w+ ){{0,2}}(?:exist|found|find|verified|verify|confirmed|confirm|located|locate|traceable|committed|present|there)\b|"
    rf"{NOT} (?:an? |real |valid |actual |known |existing )+(?:git )?commit\b|"
    rf"(?:{NOT}|\babsent|\bmissing) {FEW}(?:in|from|part of) {FEW}(?:\.?git\b|history|reflog|log\b|repo(?:sitory)?\b)|"
    rf"\bnon-?existent\b|\bnon-?existing\b|\bunverified\b|\bunverifiable\b|\buncommitted\b|"
    rf"\b(?:commit|hash|[0-9a-f]{{7,40}}) (?:is |was |seems |looks )?(?:missing|gone|unknown|invalid|bogus|wrong|fake|made up)\b|"
    rf"\b(?:missing|unknown|invalid|bogus|wrong|fake|made-up) (?:git )?(?:commit|hash)\b")
ABOUT_COMMITS = re.compile(r"\b(?:commits?|committed|uncommitted|hash(?:es)?|sha|revision|git|history|reflog)\b")
# "It doesn't exist": about what the note said just before.
GOES_ON = re.compile(rf"\W*(?:it|this|that|which|{NOT}|does|did|is|was|could|can|no|non-?exist\w*|missing|unverified)\b")


def _items(text: str) -> Iterator[str]:
    """Each note with its continuation lines, which are part of it."""
    now: list[str] = []
    for line in text.splitlines():
        if now and (not line.strip() or BULLET.match(line)):
            yield " ".join(now)
            now = []
        if line.strip():
            now.append(line.strip())
    if now:
        yield " ".join(now)


def _plain(text: str) -> str:
    """Without formatting, so that `**not** recorded` reads as what it says."""
    text = M.INVISIBLE_RE.sub("", unicodedata.normalize("NFKC", text)).casefold()
    text = re.sub(r"[\u2018\u2019\u02bc]", "'", re.sub(r"&nbsp;", " ", text))
    text = re.sub(r"\b(does|do|did|is|was|are|were|could|can|has|have|had)nt\b", r"\1n't", text)
    return " ".join(re.sub(r"[`*_~\"()\[\],:]", " ", text).split()).strip(" .;!?-")


@dataclass
class _Read:
    """What some pages say about commits."""

    said: dict[str, set[str]] = field(default_factory=dict)  # hash -> the sentences that name it
    claims: Counter = field(default_factory=Counter)  # (sentence, the hashes it's about) -> how often


def _read(pages: Iterable[str]) -> _Read:
    out = _Read()
    for page in pages:
        for item in _items(page):
            whole = hashes(item)
            for sentence in SPLIT.split(BULLET.sub("", item, count=1)):
                plain, own = _plain(sentence), hashes(sentence)
                for h in own:
                    out.said.setdefault(h, set()).add(plain)
                if NO_RECORD.search(plain) or (NO_COMMIT.search(plain) and (
                        own or ABOUT_COMMITS.search(plain) or (whole and GOES_ON.match(plain)))):
                    out.claims[(plain, tuple(sorted(own or whole)))] += 1
    return out


def _texts(snap: dict[str, bytes]) -> dict[str, str]:
    return {rel: data.decode("utf-8", "replace") for rel, data in snap.items() if rel != M.LOG}


class Facts:
    """The commits that trusted notes name, and what the notes said about
    them when the cleanup began."""

    def __init__(self, roots: dict[Path, str], before: dict[str, dict[str, str]], found: dict[str, dict[str, Commit]]):
        self.roots = {Path(os.path.abspath(r)): name for r, name in roots.items()}  # memory folder -> scope
        self.found = found  # scope -> hash -> what git says
        self.before = {name: _read(pages.values()) for name, pages in before.items()}
        self._claimed = sum((r.claims for r in self.before.values()), Counter())

    @classmethod
    def gather(cls, store: M.Store, gate: Any = None) -> Facts:
        """Never reads notes you haven't trusted. Runs git: not in the event loop."""
        scopes = [s for s in store.scopes if s.name not in store.untrusted and s.usable()]
        before = {s.name: _texts(M.snapshot(cls._place(gate, s.root))) for s in scopes}
        named = {name: list(dict.fromkeys(h for text in pages.values() for h in hashes(text))) for name, pages in before.items()}
        wanted = [h for some in named.values() for h in some]
        box = getattr(gate, "box", None)
        known = look_up(store.project, wanted, box.dir if box is not None else None) if store.project is not None else {}
        found = {name: {h: known.get(h, Commit()) for h in some} for name, some in named.items()}
        # Notes about you are shared by your projects: it can be another one's commit.
        found["user"] = {h: Commit() if c.status == MISSING else c for h, c in found.get("user", {}).items()}
        return cls({s.root: s.name for s in scopes}, before, found)

    def listed(self) -> str:
        """For the prompt."""
        out = []
        for scope, some in self.found.items():
            for h, c in some.items():
                says = {EXISTS: f'exists, titled "{c.title}"' if c.title else "exists (title not shown)",
                        MISSING: "doesn't exist in this project's repositories"}.get(c.status, "unknown: twinloop couldn't look it up")
                out.append(f"- `{h}` ({scope} memory): {says}")
        return "\n".join(out[:MAX_HASHES]) or "(none)"

    # -- the check of an edit ---------------------------------------------------------

    def refuse(self, tool: str, inp: dict[str, Any], gate: Any) -> str | None:
        """Why this edit can't be made, or None. The gate has already made
        sure that it only writes a proper page of trusted memory."""
        from twinloop.policy import _edit_paths

        for raw in _edit_paths(inp):
            page = Path(raw).expanduser()
            page = Path(os.path.abspath(page if page.is_absolute() else gate.project_root / page))
            root = M.memory_root_of(page, tuple(self.roots))
            if root is None:
                return "twinloop can't check this edit against the notes"
            now = {}
            for top, name in self.roots.items():
                copy = self._place(gate, top)
                now[name] = _texts(M.snapshot(copy))
                if top == root:
                    new = M._new_text(copy / page.relative_to(top), tool, inp)
                    if new is None:
                        return "couldn't work out the page's new content"
                    now[name][page.relative_to(top).as_posix()] = new
            if why := self.problem(self.roots[root], now):
                return why
        return None

    @staticmethod
    def _place(gate: Any, root: Path) -> Path:
        """Where the cleanup reads and writes these notes: in the box, a copy."""
        shop = getattr(gate, "shop", None)
        for given in shop.notes.given if shop is not None else ():
            if os.path.abspath(given) == os.path.abspath(root) and shop.notes.copy_of(given).is_dir():
                return shop.notes.copy_of(given)
        return root

    def problem(self, scope: str, now: dict[str, dict[str, str]]) -> str | None:
        """What's wrong with these notes (scope -> page -> text), compared to
        those the cleanup began with. `scope` is the one being changed."""
        read = {name: _read(pages.values()) for name, pages in now.items()}
        known = self.found.get(scope, {})
        for h in read[scope].said:
            if h not in known and not any(h in some for some in self.found.values()):
                return (f"the notes didn't name the commit `{h}`, and you can't check it. Don't add or change "
                        "commit hashes")
        claims = sum((r.claims for r in read.values()), Counter()) - self._claimed
        for sentence, about in claims:
            if not about or any(known.get(h, Commit()).status != MISSING for h in about):
                which = "; ".join(f"`{h}` {self._says(known.get(h, Commit()))}" for h in about) or "it names no commit twinloop looked up"
                return (f'you can\'t know this: "{sentence[:160]}" ({which}). Leave the note as it was. If this isn\'t '
                        "about a commit, say it in a sentence of its own")
        for h, c in known.items():
            if c.status == UNKNOWN and not self.before[scope].said.get(h, set()) <= set().union(
                    *(r.said.get(h, set()) for r in read.values())):
                return (f"twinloop couldn't look up the commit `{h}`, so what the notes say about it stays word for word. "
                        "To move it, write it in the new place first")
        return None

    @staticmethod
    def _says(c: Commit) -> str:
        return {EXISTS: "exists", MISSING: "doesn't exist"}.get(c.status, "couldn't be looked up")
