"""A project's `.twinloop.toml`: what is open for it and its rules, shared through git.

    [permissions]            # rules.py
    deny = ["Read(private/**)"]
    web = "ask"

    [git]                    # protected.py
    protected = ["main"]

    [doors]
    check    = "uv run pytest -q"
    folders  = [{ name = "library", access = "read", why = "shared types" }]
    tools    = ["ffmpeg"]
    commands = ["systemctl --user restart myapp"]
    sites    = ["docs.example.org"]
    mcp      = [{ name = "db", command = "uv run db-server" }]

Anyone who can change the repository can write this file, so nothing in it
opens a door by being there (a line you wrote with `:config` is your yes:
projectdoors.edited):
- rules that only make things stricter count at once (more names in
  `secret_files` too; each name in `not_secret` is a question), and so do
  protected branches: a file adds names and never takes one away;
- everything else is a Want: a question for you, one at a time. Your answer is
  kept outside every project and is for exactly those words. A changed one is
  a new question, and one that is gone from the file is closed again;
- a yes goes through the door modules (folderdoor, tooldoor, commanddoor,
  mcpdoor, vmdoor, sites), so what those refuse can't be asked for;
- folders and programs are names. Where they are on this computer is yours to
  say, and never in the file;
- the reason it gives is the project's own words, and shown as such.

`.twinloop.local.toml` is the same for you alone, and out of git (localfile.py).
Only it can name places on your computer: a folder or tool by path, `images`,
`kvm`, `without_tools`. It's read second, and where both ask for
the same thing it counts instead of the shared one.

Only cli.py asks, at start and in a terminal. This module never prints.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from twinloop import localfile, protected
from twinloop.rules import EDIT_FAMILY, LOCAL_FILE, PROJECT_FILE, Rules, RulesError, UnknownTool, parse_rules

FILES = (PROJECT_FILE, LOCAL_FILE)
MAX_WANTS = 20  # of doors, and of rules: more questions than that nobody reads
MAX_BYTES = 256 << 10
# From loose to strict. A setting that isn't here needs a yes for any change.
STRICTER = {"web": ("allow", "docs", "ask", "deny"), "secrets": ("show", "hide"), "installs": ("sandbox", "ask"),
            "long_commands": ("ask", "split")}
SETTINGS = (*STRICTER, "approval_timeout", "notify")
DOORS = {"folders": ("folder", "name"), "tools": ("tool", "name"), "commands": ("command", "command"), "sites": ("site", "host"), "mcp": ("mcp", "name")}
RULE_KINDS = ("setting", "allow", "not_secret")  # what [permissions] can ask for
DOOR_KINDS = ("folder", "tool", "command", "mcp", "site", "image", "kvm")
ONLY_YOURS = ("image", "kvm")  # never in the shared file: an image is a file of yours, and KVM a part of your computer
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}")

LEAVES = "what the agent reads goes to Claude's service, and can leave through every other door"
SETTING_RISKS = {
    ("web", "allow"): "every web page opens without asking: a page can trick the agent, and an address can carry your code out",
    ("web", "docs"): "known documentation sites open without asking",
    ("secrets", "show"): f"files that look like passwords or keys (.env, *.pem ...) go into the box: {LEAVES}",
    ("installs", "sandbox"): "PyPI and npm packages are installed in the box without asking: strangers' code runs there",
    ("long_commands", "ask"): "you're asked about long and nested commands, which are hard to judge",
}


@dataclass(frozen=True)
class Want:
    """One thing the project asks you for."""

    kind: str       # "setting", "allow", "not_secret", or one of DOOR_KINDS
    what: str       # the setting's name, the rule, folder name, program, command, site, MCP server
    how: str = ""   # the setting's value; "read" or "write" for a folder; the command of an MCP server
    why: str = ""   # the file's own words, never part of what your answer is for
    file: str = PROJECT_FILE  # which one asks; not part of it either

    @property
    def key(self) -> str:
        return json.dumps([self.kind, self.what, self.how])

    @property
    def same(self) -> tuple[str, str]:
        """Two wants with this in common can't both be open."""
        return (self.kind, self.what)

    @property
    def title(self) -> str:
        return {"setting": f"the setting {self.what} = {self.how}",
                "allow": f"the rule: always allow {self.what}",
                "not_secret": f"files named {self.what} are no longer secret and go into the box (not_secret)",
                "folder": f"{'read and change' if self.how == 'write' else 'read'} your folder \"{self.what}\"",
                "tool": f"use your program {self.what} in the box",
                "command": f"run exactly this on your computer without asking: {self.what}",
                "mcp": f"start this MCP server in the box, named {self.what}: {self.how}",
                "site": f"open pages on {self.what} without asking, in this project",
                "image": f"start virtual machines from your disk image {self.how}, named {self.what}",
                "kvm": "let every program in the box use /dev/kvm, so virtual machines are fast"}[self.kind]

    @property
    def risk(self) -> str:
        match self.kind:
            case "setting":
                return SETTING_RISKS.get((self.what, self.how), "changes how and when twinloop asks you")
            case "allow":
                return "whatever matches doesn't ask any more"
            case "not_secret":
                return f"that name is on twinloop's list of files that usually hold passwords or keys: {LEAVES}"
            case "folder":
                return LEAVES + ("; whatever else uses that folder then runs the agent's code" if self.how == "write" else "")
            case "tool":
                return "the agent can read it and run it in the box, not on your computer"
            case "command":
                return "it runs with full access to your computer, whenever and as often as the agent likes, also while you're away"
            case "mcp":
                return ("it can do what the agent's commands in the box can (no network), and its tools speak to the agent in the server's own words, "
                        "which can try to trick it")
            case "image":
                return "the agent can read everything in the image, and start it as often as it likes; the file itself is never changed"
            case "kvm":
                return "programs in the box can talk to a part of your computer's kernel: with a bug in it, one could get out of the box"
            case _:
                return "a page can try to trick the agent: say yes only if the site's owner writes its pages"


@dataclass(frozen=True)
class ProjectFile:
    path: Path
    error: str = ""                 # nothing in it counts
    door_error: str = ""            # nothing in [doors] counts
    rules: Rules | None = None      # everything it says, as if you had said yes
    strict: Rules | None = None     # only what makes things stricter
    stricter: tuple[str, ...] = ()  # the same, to show
    wants: tuple[Want, ...] = ()    # rules that need a yes
    doors: tuple[Want, ...] = ()
    old_check: bool = False         # it still names a check for goals, from before each goal had its own
    without: tuple[str, ...] | None = None  # your own file: programs twinloop finds by itself and you don't want in the box
    stops: bool = False             # the error is a rule for a tool nobody knows: twinloop doesn't start with it (rules.UnknownTool)

    def with_yes(self, base: Rules, yes: Iterable[str]) -> Rules:
        """Your rules, made stricter by the file, and looser by what you said
        yes to (keys)."""
        assert self.rules is not None and self.strict is not None
        yes, out = set(yes), self.strict
        for w in self.wants:
            if w.key not in yes:
                continue
            if w.kind == "setting":
                out = dataclasses.replace(out, **{w.what: getattr(self.rules, w.what)})
            elif w.kind == "not_secret":
                out = dataclasses.replace(out, not_secret=(*out.not_secret, w.what))
            else:
                out = dataclasses.replace(out, allow=(*out.allow, *(r for r in self.rules.allow if str(r) == w.what)))
        return base.merged(out)


def _text(v: Any, what: str) -> str:
    if not isinstance(v, str) or not v.strip() or len(v) > 500 or not v.isprintable():
        raise RulesError(f"[doors] {what} must be one plain line")
    return v.strip()


def _doors(data: Any, file: str = PROJECT_FILE) -> tuple[Want, ...]:
    if data is None:
        return ()
    if not isinstance(data, dict):
        raise RulesError("[doors] must be a table")
    if unknown := set(data) - {"check", "images", "kvm", "without_tools", *DOORS}:
        raise RulesError(f"unknown door(s): {', '.join(sorted(unknown))}")
    out: list[Want] = []
    for name, (kind, field) in DOORS.items():
        items = data.get(name, [])
        if not isinstance(items, list):
            raise RulesError(f"[doors] {name} must be a list")
        for item in items:
            by_path = kind in ("folder", "tool") and (item.startswith(("/", "~/")) if isinstance(item, str) else isinstance(item, dict) and "path" in item)
            if by_path and file != LOCAL_FILE:
                raise RulesError(f"[doors] {name}: only a name can be shared, because where it is differs for everyone. A path goes into {LOCAL_FILE}")
            key = "path" if by_path else field
            item = {key: item} if isinstance(item, str) and kind != "mcp" else item
            if kind == "mcp" and not (isinstance(item, dict) and {"name", "command"} <= set(item) <= {"name", "command", "why"}):
                raise RulesError(f"[doors] {name}: expected {{ name = ..., command = ..., why = ... }}")
            if not isinstance(item, dict) or set(item) - {key, "why", *{"folder": ("access",), "mcp": ("command",)}.get(kind, ())}:
                raise RulesError(f"[doors] {name}: expected a text, or {{ {key} = ..., why = ... }}")
            what = _text(item.get(key), f"{name}: {key}")
            why = _text(item["why"], f"{name}: why") if "why" in item else ""
            how = item.get("access", "read") if kind == "folder" else _text(item["command"], f"{name}: command") if kind == "mcp" else ""
            if kind == "folder" and how not in ("read", "write"):
                raise RulesError('[doors] folders: access must be "read" or "write"')
            if by_path:
                if not what.startswith(("/", "~/")):
                    raise RulesError(f"[doors] {name}: {what!r} must be a full path, such as ~/code/library")
            elif kind in ("folder", "tool") and not _NAME.fullmatch(what):
                raise RulesError(f"[doors] {name}: {what!r} must be a name and not a path: where it is differs for everyone")
            if kind == "site":
                what = what.lower()
            if any((w.kind, w.what) == (kind, what) for w in out):
                raise RulesError(f"[doors] {name}: {what!r} is there twice")
            out.append(Want(kind, what, how, why, file))
    if ("images" in data or "kvm" in data) and file != LOCAL_FILE:
        raise RulesError(f"[doors] images and kvm can't be shared: they are files and a device of your computer. They go into {LOCAL_FILE}")
    images = data.get("images", [])
    if not isinstance(images, list):
        raise RulesError("[doors] images must be a list")
    for item in images:
        if not (isinstance(item, dict) and set(item) == {"name", "path"}):
            raise RulesError('[doors] images: expected { name = ..., path = ... }')
        name, path = _text(item["name"], "images: name"), _text(item["path"], "images: path")
        if not path.startswith(("/", "~/")):
            raise RulesError(f"[doors] images: {path!r} must be a full path, such as ~/vms/debian.qcow2")
        if any((w.kind, w.what) == ("image", name) for w in out):
            raise RulesError(f"[doors] images: {name!r} is there twice")
        out.append(Want("image", name, path, file=file))
    if "kvm" in data:
        if not isinstance(data["kvm"], bool):
            raise RulesError("[doors] kvm must be true or false")
        if data["kvm"]:
            out.append(Want("kvm", "kvm", "on", file=file))
    if "without_tools" in data and file != LOCAL_FILE:
        raise RulesError(f"[doors] without_tools can't be shared: it names places on your computer. It goes into {LOCAL_FILE}")
    if "check" in data:  # from before every goal had its own: read, so that an old file still counts, and not used
        _text(data["check"], "check")
    if len(out) > MAX_WANTS:
        raise RulesError(f"[doors] asks for more than {MAX_WANTS} things")
    return tuple(out)


def _split(data: Any, source: str, base: Rules, file: str = PROJECT_FILE) -> tuple[Rules, Rules, tuple[str, ...], tuple[Want, ...]]:
    """(all of it, the stricter part, that part to show, what needs a yes)."""
    full = parse_rules(data, source, base)
    strict, shown, wants = dataclasses.replace(full, allow=(), not_secret=()), [], []
    for name in SETTINGS:
        now, new = getattr(base, name), getattr(full, name)
        if new == now:
            continue
        order = STRICTER.get(name, ())
        if new in order and order.index(new) > order.index(now):
            shown.append(f"{name} = {new}")
        else:
            wants.append(Want("setting", name, str(new), file=file))
            strict = dataclasses.replace(strict, **{name: now})
    shown += [f"{name}: {r}" for name in ("secret_files", "deny", "ask") for r in getattr(full, name)]
    # More secret names only keep files back. A name taken off the list lets files in, like secrets = "show" for those.
    wants += [Want("not_secret", n, file=file) for n in full.not_secret if n not in base.not_secret]
    # Allow rules for commands and edits do nothing (Rules.unused says so): not worth a question.
    wants += [Want("allow", r, file=file) for r in dict.fromkeys(str(r) for r in full.allow if r.tool != "Bash" and r.tool not in EDIT_FAMILY)
              if r not in {str(b) for b in base.allow}]
    if any(len(w.what) > 500 for w in wants):
        raise RulesError("a rule is too long to show you")
    if len(wants) > MAX_WANTS:
        raise RulesError(f"asks for more than {MAX_WANTS} looser rules")
    return full, strict, tuple(shown), tuple(wants)


def load(project: Path, base: Rules, name: str = PROJECT_FILE) -> ProjectFile | None:
    path = project / name
    if name == LOCAL_FILE:
        if not os.path.lexists(path):
            return None
        if why := localfile.why_not(project):
            return ProjectFile(path, error=why)
    elif not path.is_file():
        return None
    try:
        with open(path, "rb") as f:
            raw = f.read(MAX_BYTES + 1)
    except OSError as exc:
        return ProjectFile(path, error=str(exc) or type(exc).__name__)
    return parsed(raw, path, base, name)


def parsed(raw: bytes, path: Path, base: Rules, name: str = PROJECT_FILE) -> ProjectFile:
    """What a file with this content says. It reads nothing."""
    try:
        if len(raw) > MAX_BYTES:
            raise RulesError("it's too big")
        data = tomllib.loads(raw.decode("utf-8"))
        branches = protected.parse(data.get("git"), str(path))  # more protected branches only keep commits back
        rules, strict, shown, wants = _split(data.get("permissions"), str(path), base, name)
        if branches:
            shown += (f"protected branch{'es' * (len(branches) != 1)}: {', '.join(branches)}",)
        if main := protected.base_of(data.get("git"), str(path)):  # it opens nothing: only what work is measured against
            shown += (f"its main branch is {main}",)
        if how := protected.catch_up_of(data.get("git"), str(path)):  # it opens nothing either: when the goals' branches are rebuilt
            shown += ("its goals' branches are rebuilt " + ("as soon as the main branch moved" if how == "always" else "only when they no longer fit"),)
        if (whole := protected.together_of(data.get("git"), str(path))) is not None:  # nor this: whether the goals' work is tested as a whole
            shown += ("the unmerged goals' work is tested together and kept as the branch twinloop/together" if whole else
                      "no branch twinloop/together and no test of all unmerged work together",)
    except UnknownTool as exc:
        return ProjectFile(path, error=str(exc), stops=True)
    except (UnicodeDecodeError, tomllib.TOMLDecodeError, RecursionError, RulesError) as exc:
        return ProjectFile(path, error=str(exc) or type(exc).__name__)
    try:
        doors, door_error = _doors(data.get("doors"), name), ""
    except RulesError as exc:
        doors, door_error = (), str(exc)
    old_check = isinstance(data.get("doors"), dict) and "check" in data["doors"]
    without = None
    if name == LOCAL_FILE and not door_error:
        try:
            without = _without(data.get("doors"))
        except RulesError as exc:
            doors, door_error = (), str(exc)
    return ProjectFile(path, "", door_error, rules, strict, shown, wants, doors, old_check, without)


def _without(data: Any) -> tuple[str, ...]:
    """`without_tools` under [doors]: it only takes things out, so it needs no yes."""
    items = data.get("without_tools", []) if isinstance(data, dict) else []
    if not isinstance(items, list) or len(items) > 100:
        raise RulesError("[doors] without_tools must be a list of at most 100 paths")
    for item in items:
        if not _text(item, "without_tools").startswith(("/", "~/")):
            raise RulesError(f"[doors] without_tools: {item!r} must be a full path, such as ~/.cargo/bin")
    return tuple(items)


# -- from before doors were lines in a file ---------------------------------------------

def _moved_file() -> Path:
    from twinloop.memory import state_home

    return state_home() / "config_moved.json"


def moved(project: Path) -> bool:
    """Whether what you had opened here by command was written into your own
    file (projectdoors.move). From then on only the files say what is open."""
    try:
        data = json.loads(_moved_file().read_text(encoding="utf-8"))
        return isinstance(data, list) and str(project) in data
    except (OSError, ValueError):
        return False


def set_moved(project: Path) -> None:
    try:
        data = json.loads(_moved_file().read_text(encoding="utf-8"))
        data = [str(x) for x in data] if isinstance(data, list) else []
    except (OSError, ValueError):
        data = []
    p = _moved_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(sorted({*data, str(project)}), indent=1), encoding="utf-8")
    os.replace(tmp, p)


# -- your answers -------------------------------------------------------------------

@dataclass(frozen=True)
class Answer:
    yes: bool
    opened: str = ""  # what your yes opened here (a path, command, site); empty: it was open already
    file: str = PROJECT_FILE  # which one asked


def _file() -> Path:
    from twinloop.memory import state_home

    return state_home() / "project_answers.json"


def _load() -> dict[str, dict[str, dict[str, Any]]]:
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
        return {str(p): {str(k): {"yes": a["yes"] is True, "opened": str(a["opened"]),
                                  "file": LOCAL_FILE if a.get("file") == LOCAL_FILE else PROJECT_FILE} for k, a in v.items()} for p, v in data.items()}
    except (OSError, ValueError, AttributeError, TypeError, KeyError):
        return {}


def answers(project: Path) -> dict[str, Answer]:
    """{Want.key: your answer}. Unreadable: you're asked again."""
    return {k: Answer(**a) for k, a in _load().get(str(project), {}).items()}


def answer(project: Path, key: str, a: Answer | None) -> None:
    """Keep your answer; None forgets it."""
    data = _load()
    mine = data.setdefault(str(project), {})
    if a is None:
        mine.pop(key, None)
    else:
        mine[key] = dataclasses.asdict(a)
    p = _file()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, p)


def settled(project: Path, w: Want) -> Answer | None:
    """Your answer to this, or None: it's a question. A no to the project
    isn't one to your own file, which you may have written because of it."""
    a = answers(project).get(w.key)
    if a is None or a.file == w.file:
        return a
    if not a.yes:
        return None if w.file == LOCAL_FILE else a
    a = dataclasses.replace(a, file=w.file)  # the other file asks for it now
    answer(project, w.key, a)
    return a


def answered(project: Path) -> list[tuple[Want, Answer]]:
    """Everything you answered here, as (what was asked, your answer)."""
    out = []
    for key, a in answers(project).items():
        try:
            kind, what, how = json.loads(key)
        except (ValueError, TypeError):
            continue
        if kind in (*RULE_KINDS, *DOOR_KINDS):
            out.append((Want(kind, str(what), str(how), file=a.file), a))
    return out


def gone(project: Path, wants: Iterable[Want], kinds: Iterable[str]) -> list[tuple[Want, Answer]]:
    """What you answered before and no file asks for any more."""
    now, kinds = {w.key for w in wants}, set(kinds)
    return [(w, a) for w, a in answered(project) if w.kind in kinds and w.key not in now]
