"""User-configurable permission rules.

Sources (merged, project after user):
  ~/.config/twinloop/config.toml   [permissions]   your own defaults (trusted)
  <project>/.twinloop.toml         [permissions]   per project (projectfile.py)
  <project>/.twinloop.local.toml   [permissions]   the same, only yours (localfile.py)

    [permissions]
    web   = "docs"           # "docs": known documentation sites (DOC_SITES) don't ask, the
                             #   rest does; "ask": every site asks; "allow" | "deny"
    approval_timeout = 120   # seconds before an unanswered approval is denied
    notify = true            # bell + desktop notification when approval is needed
    long_commands = "split"  # "split": a long shell command that would need your
                             #   approval goes back to the agent, to be run as short
                             #   steps; "ask": ask about it as it is
    secrets = "hide"         # "hide": .env, *.pem ... never go into the box (with --no-box
                             #   reading them asks); "show": they are files like any other
    secret_files = ["*.token"]  # more names kept out like .env: file names or patterns
                             #   (* ? [..]), compared without case, never paths
    not_secret = ["dev.key"]    # names taken off twinloop's own list (secretfiles.py): such
                             #   a file goes into the box. What secret_files names stays out
    installs = "sandbox"     # "sandbox": packages from PyPI and npm are downloaded for the
                             #   box without asking (installs.py); "ask": asks each time
    allow = ["WebFetch(docs.python.org)"]
    deny  = ["Bash(git push*)"]
    ask   = ["Edit(migrations/**)"]

Rule syntax: `Tool` (the whole tool) or `Tool(pattern)`:
  Bash(glob)        matched against each piece of a command (split on ; && || |)
  Read/Edit(glob)   path relative to the project, or absolute (/..., ~/...);
                    * stays in one folder, ** spans folders. Edit also covers
                    Write, MultiEdit and NotebookEdit
  WebFetch(domain)  that host or any subdomain
  mcp_x_y           one tool of the MCP server x; mcp_x: all of them; mcp: all servers
A rule whose tool isn't a known name (KNOWN_TOOLS, or the form of an MCP name),
compared exactly, is an UnknownTool error: it would never match, and nobody
would notice. At start that stops twinloop, in whichever file the rule is.
Precedence: deny > ask > allow. Allow rules are about reading and the web:
in the box nothing else asks, and with --no-box every change and command
does. What a project file makes stricter counts at once; each looser rule
in it needs the user's yes (projectfile.py).
"""

from __future__ import annotations

import difflib
import fnmatch
import json
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

MAX_SECRET_NAMES = 100  # in secret_files, and in not_secret
PROJECT_FILE = ".twinloop.toml"
LOCAL_FILE = ".twinloop.local.toml"  # the same, for you alone (localfile.py)
# web = "docs": pages here are fetched without asking. Exact hosts, and only
# sites whose pages their owners write: no user content (GitHub, docs.rs,
# Stack Overflow, wikis) that could carry instructions for the agent.
DOC_SITES = frozenset({
    "code.claude.com", "docs.claude.com", "platform.claude.com", "docs.anthropic.com",
    "docs.python.org", "packaging.python.org", "docs.pytest.org", "docs.astral.sh", "docs.djangoproject.com",
    "fastapi.tiangolo.com", "developer.mozilla.org", "nodejs.org", "react.dev", "www.typescriptlang.org",
    "doc.rust-lang.org", "docs.docker.com", "kubernetes.io", "docs.github.com", "git-scm.com",
    "www.postgresql.org", "sqlite.org", "www.sqlite.org", "www.gnu.org", "man7.org",
})
EDIT_FAMILY = ("Edit", "Write", "MultiEdit", "NotebookEdit")
# Settings from before the box. They do nothing now, and you're told so.
OLD_SETTINGS = ("edits", "shell", "sandbox")
# The names a rule can be for, exactly as written here. The same lists as in the
# code that offers the tools (tests/test_rule_names.py compares them).
OWN_TOOLS = ("Read", "Write", "Edit", "Glob", "Grep", "Bash",  # workshop.TOOLS
             "Browser", "Screen", "VM", "Question", "Todo", "Skill", "Subagents")
ENGINE_TOOLS = ("Read", "Glob", "Grep", "Write", "Edit", "NotebookEdit", "Bash", "WebFetch", "WebSearch",  # engines/claude_sdk.TOOLS
                "MultiEdit")  # an edit tool of older versions, which Edit covers too
KNOWN_TOOLS = tuple(dict.fromkeys((*OWN_TOOLS, *ENGINE_TOOLS)))
# An MCP name is known by its form alone: which servers there are changes with
# every project, and a rule can be written before its server. A server's name
# has small letters, digits and hyphens (mcpdoor.NAME), so mcp_Db can't be one.
MCP_FORM = re.compile(r"mcp(?:_[a-z0-9](?:[a-z0-9-]{0,18}[a-z0-9])?(?:_[\w-]+)?)?")
MCP_FORMS = "mcp (all MCP servers), mcp_<server> or mcp_<server>_<tool>, the server in small letters, digits and hyphens"
_RULE = re.compile(r"^([A-Za-z_][\w-]*)(?:\((.*)\))?$", re.S)


def _path_glob(pattern: str) -> "re.Pattern[str]":
    out, i = [], 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
            continue
        if pattern.startswith("**", i):
            out.append(".*")
            i += 2
            continue
        if c == "*":
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("".join(out), re.S)  # a file name can hold a line break


class RulesError(ValueError):
    pass


class UnknownTool(RulesError):
    """A rule for a tool twinloop doesn't know. Such a rule never matches,
    so it isn't left out with a warning like other mistakes in a project
    file: twinloop doesn't start until it's corrected."""


def known_tool(name: str) -> bool:
    """Exactly, capitals included. An MCP name only needs the right form."""
    return name in KNOWN_TOOLS or MCP_FORM.fullmatch(name) is not None


def unknown_tool(text: str, tool: str, source: str, key: str) -> str:
    """What to tell you: which rule, in which file, and the names there are."""
    close = [k for k in KNOWN_TOOLS if k.lower() == tool.lower()] or ["mcp" + tool[3:]] * (tool[:3].lower() == "mcp" and MCP_FORM.fullmatch("mcp" + tool[3:]) is not None)
    close = close or difflib.get_close_matches(tool, KNOWN_TOOLS, 1, 0.5)
    return (f"{source}: the {key} rule {text!r} names a tool twinloop doesn't know: {tool!r}"
            + (f" (did you mean {close[0]}?)" if close else "")
            + f". It would never match. Names count exactly, capitals too. Known: {', '.join(KNOWN_TOOLS)}; for MCP tools {MCP_FORMS}")


@dataclass(frozen=True)
class Rule:
    tool: str
    pattern: str | None = None  # None = the whole tool
    source: str = field(default="", compare=False)  # the file it's written in, to show you (:access)

    @classmethod
    def parse(cls, text: str, source: str = "") -> "Rule":
        m = _RULE.match(text.strip()) if isinstance(text, str) else None
        if not m:
            raise RulesError(f"bad rule {text!r}; expected Tool or Tool(pattern)")
        tool, pattern = m.group(1), m.group(2)
        if pattern is not None and not pattern.strip():
            raise RulesError(f"empty pattern in {text!r}; use just {tool!r} for the whole tool")
        return cls(tool, pattern.strip() if pattern else None, source)

    def __str__(self) -> str:
        return self.tool if self.pattern is None else f"{self.tool}({self.pattern})"

    def applies_to(self, tool: str) -> bool:
        if self.tool == "Edit":
            return tool in EDIT_FAMILY
        if tool.startswith("mcp_") and re.fullmatch(r"mcp(?:_[^_]+)?", self.tool):  # all MCP servers, or one: their names have no "_"
            return tool.startswith(f"{self.tool}_")
        return self.tool == tool

    # -- matching helpers (callers pick the right one for the tool) -----------

    def matches_text(self, text: str) -> bool:
        return self.pattern is None or fnmatch.fnmatchcase(text.strip(), self.pattern)

    def matches_path(self, path: Path, root: Path) -> bool:
        """Path globs: `*` and `?` stay within one folder, `**` spans folders.
        A relative pattern is relative to the project and never matches
        outside it; an absolute (or ~) pattern matches absolute paths."""
        if self.pattern is None:
            return True
        pat = os.path.expanduser(self.pattern)
        if os.path.isabs(pat):
            target = str(path)
        else:
            try:
                target = str(path.relative_to(root))
            except ValueError:
                return False
            pat = pat.removeprefix("./")
        return _path_glob(pat).fullmatch(target) is not None

    def could_be_below(self, folder: Path, root: Path) -> bool:
        """Could a path under `folder` (in the project) match because of the
        folder's own name? `**` from the project down doesn't count: that
        matches the same files under any name."""
        if self.pattern is None:
            return False
        pat = os.path.expanduser(self.pattern)
        parts = pat.removeprefix("./").strip("/").split("/")
        names = list(folder.relative_to(root).parts)
        if os.path.isabs(pat):
            top = root.parts[1:]
            if len(parts) <= len(top) or any("**" in p or not _path_glob(p).fullmatch(n) for p, n in zip(parts, top)):
                return False
            parts = parts[len(top):]
        if parts[0] == "**":
            return False
        for part, name in zip(parts, names):
            if "**" in part:
                return True
            if _path_glob(part).fullmatch(name) is None:
                return False
        return len(parts) > len(names)

    def matches_url(self, url: str) -> bool:
        if self.pattern is None:
            return True
        # Backslashes and user@ parts are parsed differently by different
        # HTTP clients; such URLs never match a rule (they ask).
        parsed = urlparse(url)
        if "\\" in url or "@" in (parsed.netloc or "") or parsed.scheme not in ("http", "https"):
            return False
        host = (parsed.hostname or "").lower()
        dom = self.pattern.lower().lstrip(".")
        return bool(host) and (host == dom or host.endswith("." + dom))


@dataclass(frozen=True)
class Approvals:
    """[approvals] in the user config: how often and how long twinloop asks.
    A project file can't set any of it. None of these allows anything: a
    question that isn't sent back, or waits longer, still needs your answer."""

    nudge_after: int = 3            # questions in a task before the next is sent back to the agent once; 0: never
    chain: int = 4                  # a command that chains more than this is sent back to be split
    reading_minutes: int = 5        # each v in a question gives you at least this long
    max_reading_minutes: int = 30   # and all of them together at most this
    notify_seconds: int = 10        # a question waits this long before the desktop notification (the bell rings at once); 0: at once

    @classmethod
    def parse(cls, data: Any, source: str) -> "Approvals":
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise RulesError(f"{source}: [approvals] must be a table")
        if unknown := set(data) - set(cls.__dataclass_fields__):
            raise RulesError(f"{source}: unknown approvals setting(s): {', '.join(sorted(unknown))}")
        for name, low, high in (("nudge_after", 0, 1000), ("chain", 1, 100), ("reading_minutes", 1, 120), ("max_reading_minutes", 1, 600),
                                ("notify_seconds", 0, 3600)):
            v = data.get(name, low)
            if not isinstance(v, int) or isinstance(v, bool) or not low <= v <= high:
                raise RulesError(f"{source}: approvals.{name} must be a whole number, {low} to {high}")
        out = cls(**data)
        if out.max_reading_minutes < out.reading_minutes:
            raise RulesError(f"{source}: approvals.max_reading_minutes must be at least reading_minutes ({out.reading_minutes})")
        return out

    @property
    def reading(self) -> float:
        return self.reading_minutes * 60.0

    @property
    def max_reading(self) -> float:
        return self.max_reading_minutes * 60.0


@dataclass(frozen=True)
class Rules:
    web: str = "docs"
    approval_timeout: float = 120.0
    notify: bool = True
    long_commands: str = "split"
    secrets: str = "hide"
    installs: str = "sandbox"
    secret_files: tuple[str, ...] = ()  # more names that are secret, and names that are not: see secretfiles.use()
    not_secret: tuple[str, ...] = ()
    # Memory folders (set by the CLI from [memory], never from a project file):
    # .md writes there need no approval when memory_auto (memory.write_problem).
    memory: tuple[str, ...] = ()
    memory_auto: bool = True
    # Where the engine saves results too long to show the model (set by the
    # gate for each check, never from a config file): files there are readable.
    results: str | None = None
    # Sites you trusted for good (sites.py; set by the CLI and the gate, never
    # from a config file). Only used with web = "docs".
    sites: tuple[str, ...] = ()
    allow: tuple[Rule, ...] = ()
    deny: tuple[Rule, ...] = ()
    ask: tuple[Rule, ...] = ()
    sources: tuple[str, ...] = field(default=())
    unused: tuple[str, ...] = ()  # what these files set that does nothing any more, for you

    def merged(self, other: "Rules") -> "Rules":
        """`other` (the project) refines self (the user): lists add up, scalars
        override."""
        return Rules(
            web=other.web, approval_timeout=other.approval_timeout, notify=other.notify,
            long_commands=other.long_commands, secrets=other.secrets, installs=other.installs,
            secret_files=tuple(dict.fromkeys(self.secret_files + other.secret_files)),
            not_secret=tuple(dict.fromkeys(self.not_secret + other.not_secret)),
            memory=self.memory, memory_auto=self.memory_auto, sites=self.sites,
            allow=self.allow + other.allow, deny=self.deny + other.deny, ask=self.ask + other.ask,
            sources=self.sources + other.sources, unused=self.unused + other.unused,
        )

    def describe(self) -> list[str]:
        """Every setting, for the log."""
        out = [f"{name} = {getattr(self, name)}" for name in ("web", "secrets", "installs", "long_commands",
                                                             "approval_timeout", "notify")]
        for name in ("secret_files", "not_secret", "allow", "ask", "deny"):
            for r in getattr(self, name):
                out.append(f"{name}: {r}")
        return out


def parse_rules(data: Any, source: str, base: Rules | None = None) -> Rules:
    """Parse a [permissions] table. Unset scalars keep `base`'s values."""
    base = base or Rules()
    if data is None:
        return Rules(web=base.web, approval_timeout=base.approval_timeout, notify=base.notify, long_commands=base.long_commands,
                     secrets=base.secrets, installs=base.installs, sources=(source,))
    if not isinstance(data, dict):
        raise RulesError(f"{source}: [permissions] must be a table")
    unknown = set(data) - {"web", "approval_timeout", "notify", "long_commands", "secrets", "secret_files", "not_secret", "installs", "allow", "deny",
                           "ask", *OLD_SETTINGS}
    if unknown:
        raise RulesError(f"{source}: unknown permission setting(s): {', '.join(sorted(unknown))}")
    web = data.get("web", base.web)
    if web not in ("docs", "ask", "allow", "deny"):
        raise RulesError(f'{source}: web must be "docs", "ask", "allow" or "deny"')
    timeout = data.get("approval_timeout", base.approval_timeout)
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
        raise RulesError(f"{source}: approval_timeout must be a positive number of seconds")
    long_commands = data.get("long_commands", base.long_commands)
    if long_commands not in ("split", "ask"):
        raise RulesError(f'{source}: long_commands must be "split" or "ask"')
    secrets = data.get("secrets", base.secrets)
    if secrets not in ("hide", "show"):
        raise RulesError(f'{source}: secrets must be "hide" or "show"')
    installs = data.get("installs", base.installs)
    if installs not in ("sandbox", "ask"):
        raise RulesError(f'{source}: installs must be "sandbox" or "ask"')
    notify = data.get("notify", base.notify)
    if not isinstance(notify, bool):
        raise RulesError(f"{source}: notify must be true or false")

    def rules(key: str) -> tuple[Rule, ...]:
        items = data.get(key, [])
        if not isinstance(items, list):
            raise RulesError(f"{source}: {key} must be a list of rules")
        try:
            found = tuple(Rule.parse(x, source) for x in items)
        except RulesError as exc:
            raise RulesError(f"{source}: {exc}") from None
        for r, text in zip(found, items):
            if not known_tool(r.tool):
                raise UnknownTool(unknown_tool(text, r.tool, source, key))
        return found

    def names(key: str) -> tuple[str, ...]:
        items = data.get(key, [])
        if not isinstance(items, list) or len(items) > MAX_SECRET_NAMES:
            raise RulesError(f"{source}: {key} must be a list of at most {MAX_SECRET_NAMES} file names")
        for x in items:
            if not isinstance(x, str) or not x.strip() or len(x) > 100 or not x.isprintable():
                raise RulesError(f"{source}: {key}: {x!r} must be a file name or a pattern for one, such as \"*.token\"")
            if "/" in x or x.strip() in (".", ".."):
                raise RulesError(f"{source}: {key}: {x!r} must be a file name without folders (it counts in every folder), such as \"*.token\"")
        return tuple(dict.fromkeys(x.strip().casefold() for x in items))

    allow = rules("allow")
    unused = [f"{name} = {data[name]!r}" for name in OLD_SETTINGS if name in data]
    unused += [f"allow: {r}" for r in allow if r.tool == "Bash" or r.tool in EDIT_FAMILY]
    return Rules(web=web, approval_timeout=float(timeout), notify=notify, long_commands=long_commands, secrets=secrets,
                 installs=installs, secret_files=names("secret_files"), not_secret=names("not_secret"), allow=allow, deny=rules("deny"), ask=rules("ask"), sources=(source,),
                 unused=(f"{source}: {', '.join(unused)}",) if unused else ())


def load_toml(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise RulesError(f"{path}: {exc}") from exc


# -- trust (CLAUDE.md and AGENTS.md: instructions.py) ------------------------------

def trust_store_path() -> Path:
    state = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(state) / "twinloop" / "trusted.json"


def _load_store(store: Path) -> dict[str, str]:
    try:
        data = json.loads(store.read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def trust_digest(path: Path, digest: str, store: Path | None = None) -> None:
    store = store or trust_store_path()
    data = _load_store(store)
    data[str(path.resolve())] = digest
    store.parent.mkdir(parents=True, exist_ok=True)
    tmp = store.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(store)


def _home(p: Path | str) -> str:
    s, home = str(p), str(Path.home())
    return "~" + s[len(home):] if s == home or s.startswith(home + "/") else s


def file_of(source: str, project: Path) -> str:
    """The settings file a rule is written in, as you know it."""
    if not source:
        return ""
    p = Path(source)
    if p == project / PROJECT_FILE:
        return f"{PROJECT_FILE} (shared)"
    if p == project / LOCAL_FILE:
        return f"{LOCAL_FILE} (only yours)"
    return f"{_home(p)} (all your projects)" if p.is_absolute() else source


def rule_files(rules: Rules, project: Path) -> list[tuple[str, str, str]]:
    """(allow, ask or deny; the rule; the file it comes from) for every rule that counts now."""
    return [(kind, str(r), file_of(getattr(r, "source", ""), project)) for kind in ("allow", "ask", "deny") for r in getattr(rules, kind, ())]


def overview(rules: Rules, project: Path) -> list[tuple[str, str]]:
    """Your own rules and where they come from (for :access without a box,
    under the list of what asks and what doesn't: abilities.py)."""
    rows = [("project", _home(project))]
    if rules.sites and rules.web == "docs":
        rows.append(("trusted sites", ", ".join(rules.sites)))
    rows += [(f"rule: {kind}", f"{rule} · {file}" if file else rule) for kind, rule, file in rule_files(rules, project)]
    rows.append(("rules from", ", ".join(_home(s) for s in rules.sources) or "built-in defaults only"))
    return rows


def no_box_line(rules: Rules, project: Path) -> str:
    """For startup with --no-box."""
    web = {"docs": "documentation sites are open", "ask": "web asks", "allow": "web is open", "deny": "web is blocked"}[rules.web]
    return f"NO BOX: the agent works on your real files in {_home(project)}. Every change and command asks, except simple reading · {web}"
