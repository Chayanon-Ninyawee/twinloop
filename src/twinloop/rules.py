"""User-configurable permission rules.

Sources (merged, project after user):
  ~/.config/twinloop/config.toml   [permissions]   your own defaults (trusted)
  <project>/.twinloop.toml         [permissions]   per project (must be trusted)

    [permissions]
    edits = "auto"           # "auto": ordinary edits inside the project run without asking,
                             #   and :undo reverts them; risky ones (.venv, .husky ...) ask
                             # "ask": every edit asks; "allow": no edit inside the project asks
    web   = "docs"           # "docs": known documentation sites (DOC_SITES) don't ask, the
                             #   rest does; "ask": every site asks; "allow" | "deny"
    sandbox = "auto"         # "auto": shell commands that run without asking are
                             #   sandboxed; ones you approve run normally
                             # "all": every shell command is sandboxed
                             # "off": nothing is sandboxed
    approval_timeout = 120   # seconds before an unanswered approval is denied
    notify = true            # bell + desktop notification when approval is needed
    shell = "sandbox"        # "sandbox": shell commands that need nothing outside the
                             #   project (no network, no git writes, ...) run in the
                             #   sandbox without asking; "ask": they ask
    long_commands = "split"  # "split": a long shell command that would need your
                             #   approval goes back to the agent, to be run as short
                             #   steps; "ask": ask about it as it is
    secrets = "hide"         # "hide": reading .env, *.pem ... asks, and they look empty
                             #   in the sandbox; "show": they are files like any other
    installs = "sandbox"     # "sandbox": packages from PyPI and npm are installed for the
                             #   sandbox only, without asking (installs.py); "ask": they ask
    allow = ["Bash(python3 -m unittest*)", "WebFetch(docs.python.org)"]
    deny  = ["Bash(git push*)"]
    ask   = ["Bash(git commit*)"]

Rule syntax: `Tool` (the whole tool) or `Tool(pattern)`:
  Bash(glob)        matched against each piece of a command (split on ; && || |)
  Read/Edit(glob)   path relative to the project, or absolute (/..., ~/...);
                    * stays in one folder, ** spans folders. Edit also covers
                    Write, MultiEdit and NotebookEdit
  WebFetch(domain)  that host or any subdomain
Precedence: deny > ask > allow. A project file is ignored until the user
trusts it, and trust is dropped whenever the file changes.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

PROJECT_FILE = ".twinloop.toml"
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


@dataclass(frozen=True)
class Rule:
    tool: str
    pattern: str | None = None  # None = the whole tool

    @classmethod
    def parse(cls, text: str) -> "Rule":
        m = _RULE.match(text.strip()) if isinstance(text, str) else None
        if not m:
            raise RulesError(f"bad rule {text!r}; expected Tool or Tool(pattern)")
        tool, pattern = m.group(1), m.group(2)
        if pattern is not None and not pattern.strip():
            raise RulesError(f"empty pattern in {text!r}; use just {tool!r} for the whole tool")
        return cls(tool, pattern.strip() if pattern else None)

    def __str__(self) -> str:
        return self.tool if self.pattern is None else f"{self.tool}({self.pattern})"

    def applies_to(self, tool: str) -> bool:
        if self.tool == "Edit":
            return tool in EDIT_FAMILY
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
class Rules:
    edits: str = "auto"
    web: str = "docs"
    approval_timeout: float = 120.0
    notify: bool = True
    sandbox: str = "auto"
    long_commands: str = "split"
    shell: str = "sandbox"
    secrets: str = "hide"
    installs: str = "sandbox"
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

    def merged(self, other: "Rules") -> "Rules":
        """`other` (the project) refines self (the user): lists add up, scalars
        override."""
        return Rules(
            edits=other.edits, web=other.web, approval_timeout=other.approval_timeout, notify=other.notify,
            sandbox=other.sandbox, long_commands=other.long_commands, shell=other.shell, secrets=other.secrets, installs=other.installs,
            memory=self.memory, memory_auto=self.memory_auto, sites=self.sites,
            allow=self.allow + other.allow, deny=self.deny + other.deny, ask=self.ask + other.ask,
            sources=self.sources + other.sources,
        )

    def describe(self) -> list[str]:
        """Every setting: this is what you're shown before trusting a project's file."""
        out = [f"{name} = {getattr(self, name)}" for name in ("edits", "web", "sandbox", "shell", "secrets", "installs",
                                                             "long_commands", "approval_timeout", "notify")]
        for name in ("allow", "ask", "deny"):
            for r in getattr(self, name):
                out.append(f"{name}: {r}")
        return out


def parse_rules(data: Any, source: str, base: Rules | None = None) -> Rules:
    """Parse a [permissions] table. Unset scalars keep `base`'s values."""
    base = base or Rules()
    if data is None:
        return Rules(edits=base.edits, web=base.web, approval_timeout=base.approval_timeout,
                     notify=base.notify, sandbox=base.sandbox, long_commands=base.long_commands, shell=base.shell, secrets=base.secrets, installs=base.installs,
                     sources=(source,))
    if not isinstance(data, dict):
        raise RulesError(f"{source}: [permissions] must be a table")
    unknown = set(data) - {"edits", "web", "approval_timeout", "notify", "sandbox", "long_commands", "shell", "secrets", "installs", "allow", "deny", "ask"}
    if unknown:
        raise RulesError(f"{source}: unknown permission setting(s): {', '.join(sorted(unknown))}")
    edits = data.get("edits", base.edits)
    web = data.get("web", base.web)
    if edits not in ("auto", "ask", "allow"):
        raise RulesError(f'{source}: edits must be "auto", "ask" or "allow"')
    if web not in ("docs", "ask", "allow", "deny"):
        raise RulesError(f'{source}: web must be "docs", "ask", "allow" or "deny"')
    timeout = data.get("approval_timeout", base.approval_timeout)
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
        raise RulesError(f"{source}: approval_timeout must be a positive number of seconds")
    box = data.get("sandbox", base.sandbox)
    if box not in ("auto", "all", "off"):
        raise RulesError(f'{source}: sandbox must be "auto", "all" or "off"')
    long_commands = data.get("long_commands", base.long_commands)
    if long_commands not in ("split", "ask"):
        raise RulesError(f'{source}: long_commands must be "split" or "ask"')
    shell = data.get("shell", base.shell)
    if shell not in ("sandbox", "ask"):
        raise RulesError(f'{source}: shell must be "sandbox" or "ask"')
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
            return tuple(Rule.parse(x) for x in items)
        except RulesError as exc:
            raise RulesError(f"{source}: {exc}") from None

    return Rules(edits=edits, web=web, approval_timeout=float(timeout), notify=notify, sandbox=box,
                 long_commands=long_commands, shell=shell, secrets=secrets, installs=installs,
                 allow=rules("allow"), deny=rules("deny"), ask=rules("ask"), sources=(source,))


def load_toml(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise RulesError(f"{path}: {exc}") from exc


# -- trust ----------------------------------------------------------------------

def trust_store_path() -> Path:
    state = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(state) / "twinloop" / "trusted.json"


def file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_store(store: Path) -> dict[str, str]:
    try:
        data = json.loads(store.read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def is_trusted(path: Path, store: Path | None = None) -> bool:
    store = store or trust_store_path()
    return _load_store(store).get(str(path.resolve())) == file_digest(path)


def trust(path: Path, store: Path | None = None) -> None:
    store = store or trust_store_path()
    data = _load_store(store)
    data[str(path.resolve())] = file_digest(path)
    store.parent.mkdir(parents=True, exist_ok=True)
    tmp = store.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(store)


@dataclass(frozen=True)
class ProjectFile:
    path: Path
    digest: str
    rules: Rules | None      # None if the file failed to parse
    error: str | None
    trusted: bool


def load_project_file(project: Path, base: Rules, store: Path | None = None) -> ProjectFile | None:
    """Read <project>/.twinloop.toml once: the digest we trust is the digest
    of exactly the bytes we parse."""
    path = project / PROJECT_FILE
    if not path.is_file():
        return None
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    trusted = _load_store(store or trust_store_path()).get(str(path.resolve())) == digest
    try:
        data = tomllib.loads(raw.decode("utf-8"))
        rules = parse_rules(data.get("permissions"), str(path), base)
        return ProjectFile(path, digest, rules, None, trusted)
    except (UnicodeDecodeError, tomllib.TOMLDecodeError, RulesError) as exc:
        return ProjectFile(path, digest, None, str(exc), trusted)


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


def overview(rules: Rules, project: Path) -> list[tuple[str, str]]:
    """What twinloop may do without asking, in plain words (for :perms and
    the startup line)."""
    edits = {"auto": "ordinary files inside the project, without asking (:diff shows it, :undo reverts it); "
                     "tool and hook folders (.venv, .husky ...) ask",
             "allow": "inside the project, without asking", "ask": "asks every time"}[rules.edits]
    web = {"docs": "known documentation sites, without asking; other sites and searches ask", "ask": "asks", "allow": "allowed", "deny": "blocked"}[rules.web]
    rows = [
        ("project", _home(project)),
        ("read", "anything inside the project; outside it asks"),
        ("edit", edits),
        ("shell", "read-only commands (ls, cat, grep, git status ...) run" + (
            "; so does what needs nothing outside the project (build, test ...), in the sandbox; others ask"
            if rules.shell == "sandbox" and rules.sandbox != "off" else "; others ask")),
        ("commit", "git add and git commit -m run without asking if they can't run hooks or other programs"
                   if rules.shell == "sandbox" and rules.sandbox == "auto" else "asks"),
        ("sandbox", {"auto": "commands that run without asking are sandboxed (no network, writes only "
                             "inside the project); ones you approve run normally",
                     "all": "every shell command is sandboxed (no network, writes only inside the project)",
                     "off": "off: allowed commands run with your full permissions"}[rules.sandbox]),
        ("web", web),
        ("installs", "packages from PyPI (uv) and npm, for the sandbox only, without asking; others ask"
                     if rules.installs == "sandbox" and rules.shell == "sandbox" and rules.sandbox != "off" else "ask"),
        ("secrets", ".env, *.pem and the like: reading one asks, and the sandbox hides those not in git"
                    if rules.secrets == "hide" else "not hidden: .env and the like are read like any file"),
        ("always ask", "edits to .twinloop.toml, .git/, .claude/, .envrc"),
        ("never", "Claude login credentials"),
    ]
    if rules.sites and rules.web == "docs":
        rows.append(("trusted sites", ", ".join(rules.sites)))
    for name, label in (("allow", "rule: allow"), ("ask", "rule: ask"), ("deny", "rule: deny")):
        items = getattr(rules, name)
        if items:
            rows.append((label, ", ".join(map(str, items))))
    rows.append(("rules from", ", ".join(_home(s) for s in rules.sources) or "built-in defaults only"))
    return rows


def one_line(rules: Rules, project: Path) -> str:
    edits = {"auto": "edits undoable", "allow": "edits allowed", "ask": "edits ask"}[rules.edits]
    n = len(rules.allow) + len(rules.ask) + len(rules.deny)
    extra = f" · {n} rule{'s' * (n != 1)}" if n else ""
    box = {"auto": "sandboxed", "all": "all sandboxed", "off": "no sandbox"}[rules.sandbox]
    return (f"works in {_home(project)} · reads inside it · {edits} · safe shell auto ({box}), rest asks"
            f" · web {rules.web}{extra}")
