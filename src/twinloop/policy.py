"""The one permission policy. Pure: (tool, input, project root) -> Decision.

Rules (v0.1):
- read inside the project            -> allow (files with passwords or keys ask: secretfiles.py)
- read outside the project           -> ask
- ordinary edit inside the project   -> allow, if the gate can back it up
- edit outside it, in a tool or hook folder, or otherwise risky -> ask
- read-only shell command in project -> allow (see bashsafe.py)
- shell command that needs nothing outside the project -> allow, sandboxed
- plain `git add` / `git commit -m` / new branch -> allow, if it can't run other programs (githooks.py)
- any other shell command            -> ask
- web fetch from a known docs site or one you trust (sites.py) -> allow; any other network tool -> ask
- anything that names Claude login credential files -> deny
- unknown tool                       -> ask
Errors are not handled here; the gate turns any exception into deny.
"""

from __future__ import annotations

import os
import re

import dataclasses
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from twinloop import secretfiles
from twinloop.homelinks import hides_program, in_use, is_own, on_path, protected_ends
from twinloop.policy_paths import is_inside, resolve_path  # noqa: F401  (re-exported)
from twinloop.memory import anchor_for, memory_root_of, no_symlinks, write_problem


class Verdict(str, Enum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


@dataclass(frozen=True)
class Decision:
    verdict: Verdict
    reason: str
    # For "ask": what an "allow for this session" answer would cover, e.g.
    # "Bash:make test" or "Edit:/abs/path". None = must ask every time.
    remember: str | None = None
    # Run it in the sandbox (Bash only). See rules.sandbox.
    sandbox: bool = False
    # Allowed only because it can be undone: the gate must back the files up
    # first, and ask if it can't.
    undoable: bool = False
    # Allowed to run outside the sandbox although nobody was asked. Only for
    # plain git commits (githooks.is_plain_commit + why_commit_asks).
    unboxed: bool = False


# tool name -> input field holding the path it reads ("" = optional, defaults to cwd)
READ_TOOLS: dict[str, str] = {
    "Read": "file_path",
    "Glob": "path",
    "Grep": "path",
    "NotebookRead": "notebook_path",
}
# Fields that hold glob patterns that may escape the search root.
PATTERN_FIELDS: dict[str, tuple[str, ...]] = {"Glob": ("pattern",), "Grep": ("glob",)}

EDIT_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"})
SHELL_TOOLS = frozenset({"Bash", "BashOutput", "KillShell", "KillBash", "Monitor"})
NETWORK_TOOLS = frozenset({"WebFetch", "WebSearch"})

# Best-effort tripwire: twinloop must never read or touch Claude login tokens.
CREDENTIAL_MARKERS = (".credentials.json", ".claude/.credentials", "claude-code-credentials")


def _mentions_credentials(value: Any) -> bool:
    if isinstance(value, str):
        return any(m in value for m in CREDENTIAL_MARKERS)
    if isinstance(value, dict):
        return any(_mentions_credentials(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(_mentions_credentials(v) for v in value)
    return False


def _pattern_escapes(pattern: str) -> bool:
    # {a,..} is a way out too, so braces and commas split it like slashes.
    return re.search(r"(^|[{,])[/~]", pattern) is not None or ".." in re.split(r"[/\\{},]", pattern)


# Files that control code execution or twinloop itself: editing them always
# asks, every time, whatever the rules say.
# Same list as the sandbox's (twinloop.sandbox.PROTECTED), at any depth:
# sub/.git/config is as dangerous as .git/config.
PROTECTED_PARTS = (".git", ".claude", ".twinloop.toml", ".twinloop", ".envrc", ".vscode", ".idea", ".mcp.json",
                   ".cursor", ".zed", ".devcontainer", ".codex", ".gemini", ".mise.toml", "mise.toml", ".mise",
                   "mise.local.toml", ".mise.local.toml", ".windsurf", ".continue", ".kiro", ".roo", ".opencode",
                   "opencode.json", "opencode.jsonc", ".exrc", ".nvimrc", ".nvim.lua")
PROTECTED_MARKERS = (".twinloop.toml", ".twinloop/", ".envrc", ".git/", ".claude/", ".vscode/", ".idea/", ".mcp.json",
                     ".cursor/", ".zed/", ".devcontainer/", ".codex/", ".gemini/", "mise.toml", ".mise/", "mise.local.toml",
                     ".windsurf/", ".continue/", ".kiro/", ".roo/", ".opencode/", "opencode.json", ".exrc", ".nvimrc",
                     ".nvim.lua")


def _is_protected(path: Path, root: Path) -> bool:
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        parts = path.parts[-2:]  # outside the project: still catch ~/x/.git/config, ~/.envrc
    return any(p in PROTECTED_PARTS for p in parts) or is_own(path)


def _rough_pieces(cmd: str) -> list[str]:
    """Split on shell separators without understanding quotes. Only used to
    find deny/ask matches in commands we can't parse properly."""
    import re

    return [p.strip() for p in re.split(r"&&|\|\||;|\||\n|`|\$\(", cmd) if p.strip()]


def _edit_paths(tool_input: dict[str, Any]) -> list[str]:
    """Every path an edit might write. The agent writes the input, so a decoy
    `file_path` next to the `notebook_path` NotebookEdit really uses must not
    hide it: all path-like fields count."""
    return [v for k, v in tool_input.items() if "path" in k.lower() and isinstance(v, str) and v]


def _match(rules: tuple[Any, ...], tool: str, tool_input: dict[str, Any], root: Path, pieces: list[str],
           *, every: bool = False):
    """First rule that matches this call, else None. With several paths, a
    deny/ask rule matches if ANY path does; an allow rule (every=True) only
    if ALL do."""
    for r in rules:
        if not r.applies_to(tool):
            continue
        if r.pattern is None:
            return r
        if tool == "Bash":
            if any(r.matches_text(p) for p in pieces):
                return r
        elif tool in READ_TOOLS or tool in EDIT_TOOLS:
            if tool in EDIT_TOOLS:
                raws = _edit_paths(tool_input)
            else:
                raw = tool_input.get(READ_TOOLS[tool]) or "."
                raws = [raw] if isinstance(raw, str) else []
            hits = [r.matches_path(resolve_path(x, root), root) for x in raws]
            if not every:  # a rule that says no also holds for the path as written, links and all
                hits += [r.matches_path(Path(os.path.abspath(root / Path(x).expanduser())), root) for x in raws]
            if hits and (all(hits) if every else any(hits)):
                return r
        elif tool == "WebFetch":
            if isinstance(tool_input.get("url"), str) and r.matches_url(tool_input["url"]):
                return r
    return None


# The agent starts a command with this (a harmless variable assignment) when
# it needs to run outside the sandbox: such commands always ask you.
OUTSIDE_PREFIX = "TWINLOOP_OUTSIDE=1"
SANDBOX_FIRST = "needs nothing outside the project, so it runs in the sandbox"


def decide(tool: str, tool_input: dict[str, Any], project_root: Path, rules: Any = None) -> Decision:
    """allow / ask / deny for one tool call. For Bash it also says whether the
    command must run sandboxed: with sandbox = "auto" (default) everything
    that runs without asking is sandboxed and commands you approve are not;
    "all" sandboxes every command; "off" none."""
    d = _decide(tool, tool_input, project_root, rules)
    if tool != "Bash" or d.verdict is Verdict.DENY:
        return d
    mode = getattr(rules, "sandbox", "auto") if rules is not None else "auto"
    box = mode == "all" or (mode == "auto" and d.verdict is Verdict.ALLOW and not d.unboxed)
    return dataclasses.replace(d, sandbox=box) if box else d


def _memory_edit(tool: str, tool_input: dict[str, Any], root: Path, rules: Any) -> Decision | None:
    """None unless every path this edit writes is inside a memory folder.
    Then: allow (memory needs no approval), or deny with the reason (too big,
    secret, symlink, not .md), or ask when memory updates are turned off."""
    mroots = tuple(Path(m) for m in getattr(rules, "memory", ()))
    if tool not in EDIT_TOOLS or not mroots:
        return None
    raws = _edit_paths(tool_input)
    if not raws or not all(isinstance(x, str) and x for x in raws):
        return None
    if any(".." in Path(x).parts for x in raws):
        return None  # never a memory write: falls through to protected/ask
    paths = [Path(os.path.abspath(Path(x).expanduser() if Path(x).expanduser().is_absolute() else root / x))
             for x in raws]
    tops = [memory_root_of(p, mroots) for p in paths]
    if any(t is None for t in tops):
        return None
    for p, t in zip(paths, tops):
        assert t is not None
        if problem := write_problem(tool, tool_input, p, t, anchor_for(t, root)):
            return Decision(Verdict.DENY, f"memory: {problem}")
    if not getattr(rules, "memory_auto", True):
        return Decision(Verdict.ASK, f"memory update (memory.auto = false): {', '.join(raws)}")
    return Decision(Verdict.ALLOW, "memory note (needs no approval; :memory undo reverts it)")


def _own_result(raw: str, folder: str | None) -> bool:
    """Is `raw` a plain file directly in the folder where the engine saves
    results too long for the conversation? The call that made it was already
    allowed, so reading the rest needs no second yes."""
    if not folder:
        return False
    p, top = Path(raw), Path(folder)
    return (p.is_absolute() and p.parent == top and p.name not in ("", ".", "..") and not p.is_symlink()
            and p.is_file() and p.stat().st_nlink == 1 and p.resolve().parent == top.resolve())


def _why_edit_asks(tool: str, tool_input: dict[str, Any], raws: list[str], root: Path) -> str | None:
    """edits = "auto": why this edit inside the project still asks, or None
    for an ordinary one. Held to what the sandbox would copy back. Build and
    test files (Makefile, conftest.py ...) are ordinary: a sandboxed `sed -i`
    can change them anyway, what they run is sandboxed too, and running them
    outside asks with a red note. Every path is checked as written and with
    symlinks resolved."""
    from twinloop.githooks import hooks_folder
    from twinloop.risk import assess
    from twinloop.sandbox_run import GITDIR_MARKERS, CopyBack

    ends = [resolve_path(raw, root) for raw in raws]
    if any(p.is_relative_to(root / hooks) for hooks in hooks_folder(root) for p in ends):
        return "git runs what is in this folder (core.hooksPath)"
    if any(p.is_relative_to(root / used) for used in in_use(root) for p in ends):
        return "used outside the project: your home folder links to it, or direnv loads it"
    folders, rest = on_path(root)
    if any(hides_program(str(p.relative_to(root)), folders, rest) for p in ends if p.is_relative_to(root)):
        return "this folder is on your PATH, and the file would run in place of a program you have"
    real = {k: str(resolve_path(v, root)) if "path" in k.lower() and isinstance(v, str) and v else v
            for k, v in tool_input.items()}
    for inp in (tool_input, real):
        a = assess(tool, inp, root)
        if a.level != "low":
            return a.notes[0]
    for raw in raws:
        p = Path(raw).expanduser()
        full = resolve_path(raw, root)
        for path in (Path(os.path.abspath(p if p.is_absolute() else root / p)), full):
            if path == root or not path.is_relative_to(root):
                continue  # as written it's elsewhere; resolved it's inside (checked by the caller)
            rel = str(path.relative_to(root))
            for name in (rel, rel.casefold()):
                if CopyBack.protected(name):
                    return "protected file"
                if CopyBack.tool_dir(name):
                    return "in a tool or hook folder, whose code runs later"
                if CopyBack.auto_runs(name):
                    return "this kind of file runs code by itself"
        if full == root:
            return "not a file"
        try:
            if full.stat().st_nlink > 1 and full.is_file():
                return "the file is hard-linked, so the edit could change another file too"
        except FileNotFoundError:
            pass
        below = full
        while below != root:  # a folder git would treat as a repository, whatever its name
            folder = below.parent
            names = {below.name} | (set(os.listdir(folder)) if folder.is_dir() else set())
            if GITDIR_MARKERS <= names:
                return f"{folder.name} looks like a git repository's own folder"
            below = folder
    return None


def _decide(tool: str, tool_input: dict[str, Any], project_root: Path, rules: Any = None) -> Decision:
    from twinloop.bashsafe import analyze
    from twinloop.githooks import is_plain_commit, why_commit_asks
    from twinloop.rules import DOC_SITES, Rules

    if not isinstance(tool_input, dict):
        raise TypeError(f"tool input must be a dict, got {type(tool_input).__name__}")
    rules = rules or Rules()
    root = project_root.resolve()

    if _mentions_credentials(tool_input):
        return Decision(Verdict.DENY, "touches Claude login credentials")

    analysis = None
    commit = False
    pieces: list[str] = []
    if tool == "Bash":
        cmd = tool_input.get("command")
        if not isinstance(cmd, str):
            return Decision(Verdict.ASK, "shell command without a command string")
        analysis = analyze(cmd, root)
        pieces = list(analysis.pieces) if analysis.plain else _rough_pieces(cmd)
        pieces.append(cmd.strip())
        # A rule for `git commit*` also covers it with our prefix in front.
        pieces += [p[len(OUTSIDE_PREFIX):].strip() for p in pieces if p.startswith(OUTSIDE_PREFIX + " ")]
        # Only add/commit: the message is text, whatever file names it mentions.
        commit = rules.shell == "sandbox" and rules.sandbox == "auto" and is_plain_commit(cmd, root)

    if r := _match(rules.deny, tool, tool_input, root, pieces):
        return Decision(Verdict.DENY, f"denied by rule {r}")

    memory = _memory_edit(tool, tool_input, root, rules)
    # Protected files: ask every time; rules and session approvals can't skip it.
    # (Memory pages under .twinloop/memory are the one carve-out: memory.write_problem.)
    if tool in EDIT_TOOLS and memory is None:
        ends = [root / e for e in protected_ends(root)]
        for raw in _edit_paths(tool_input):
            full = resolve_path(raw, root)
            if _is_protected(full, root):
                return Decision(Verdict.ASK, f"protected file: {raw}")
            if any(full.is_relative_to(e) for e in ends):
                return Decision(Verdict.ASK, f"protected file: {raw} (a protected name is a link to it)")
    # A command that names one never runs outside the sandbox unasked, whatever
    # the rules say. In the sandbox it can: copy-back drops such changes.
    names_protected = (tool == "Bash" and analysis is not None and not analysis.safe and not commit
                       and any(m in tool_input["command"] for m in PROTECTED_MARKERS))

    if r := _match(rules.ask, tool, tool_input, root, pieces):
        return Decision(Verdict.ASK, f"rule {r} always asks")

    if memory is not None:
        return memory

    if tool in READ_TOOLS:
        field = READ_TOOLS[tool]
        raw = tool_input.get(field)
        if raw is None or raw == "":
            if tool in ("Read", "NotebookRead"):
                return Decision(Verdict.ASK, f"{tool} without a path")
            raw = "."
        if not isinstance(raw, str):
            return Decision(Verdict.ASK, f"{tool} with a non-string path")
        for pf in PATTERN_FIELDS.get(tool, ()):
            pat = tool_input.get(pf)
            if isinstance(pat, str) and _pattern_escapes(pat):
                return Decision(Verdict.ASK, f"{tool} pattern may leave the project: {pat}", f"{tool}:pattern:{pat}")
        if is_inside(raw, root):
            if (tool != "Glob" and rules.secrets == "hide"
                    and not _match(rules.allow, tool, tool_input, root, pieces, every=True)):
                if secretfiles.names_secret(raw, root):
                    return Decision(Verdict.ASK, f"file that may hold passwords or keys: {raw}",
                                    f"Read:{resolve_path(raw, root)}")
                if tool == "Grep" and (why := secretfiles.why_not_search(tool_input, raw, root)):
                    return Decision(Verdict.DENY, why)
            return Decision(Verdict.ALLOW, "read inside project")
        mroots = tuple(Path(m) for m in getattr(rules, "memory", ()))
        p = Path(os.path.abspath(Path(raw).expanduser() if Path(raw).expanduser().is_absolute() else root / raw))
        if ".." not in Path(raw).parts and (top := memory_root_of(p, mroots)) is not None and no_symlinks(
                p, anchor_for(top, root)):
            return Decision(Verdict.ALLOW, "read memory")
        if tool in ("Read", "Grep") and _own_result(raw, getattr(rules, "results", None)):
            return Decision(Verdict.ALLOW, "rest of a tool result from this conversation")
        if r := _match(rules.allow, tool, tool_input, root, pieces, every=True):
            return Decision(Verdict.ALLOW, f"allowed by rule {r}")
        return Decision(Verdict.ASK, f"read outside project: {raw}", f"Read:{resolve_path(raw, root)}")

    if tool in EDIT_TOOLS:
        raws = _edit_paths(tool_input)
        if not raws:
            return Decision(Verdict.ASK, f"{tool} without a path")
        inside = all(is_inside(x, root) for x in raws)
        if r := _match(rules.allow, tool, tool_input, root, pieces, every=True):
            return Decision(Verdict.ALLOW, f"allowed by rule {r}")
        if rules.edits == "allow" and inside:
            return Decision(Verdict.ALLOW, "edits inside the project are allowed (edits = allow)")
        where = "edit" if inside else "edit outside project"
        key = "Edit:" + "|".join(sorted(str(resolve_path(x, root)) for x in raws))
        if rules.edits == "auto" and inside:
            why = _why_edit_asks(tool, tool_input, raws, root)
            if why is None and rules.secrets == "hide" and any(secretfiles.names_secret(x, root) for x in raws):
                why = "may hold passwords or keys, and the result shows part of the file to the model"
            if why is None:
                return Decision(Verdict.ALLOW, "ordinary edit inside the project (:undo reverts it)", key,
                                undoable=True)
            return Decision(Verdict.ASK, f"edit: {', '.join(raws)} ({why})", key)
        return Decision(Verdict.ASK, f"{where}: {', '.join(raws)}", key)

    if tool == "Bash":
        assert analysis is not None
        cmd = tool_input["command"].strip()
        if analysis.safe:
            if rules.sandbox == "off" and rules.secrets == "hide" and secretfiles.shown_unsandboxed(pieces[:-1], root):
                return Decision(Verdict.ASK, "could show a file with passwords or keys (the sandbox, which hides "
                                             "them, is off)", f"Bash:{cmd}")
            return Decision(Verdict.ALLOW, "read-only command inside the project")
        why = why_commit_asks(root) if commit else None
        if commit and why is None and rules.secrets == "hide":
            why = secretfiles.why_add_asks(cmd, root)
        if commit and why is None:
            return Decision(Verdict.ALLOW, "local git commit or new branch (only writes the project's own .git)",
                            unboxed=True)
        box_first = (rules.shell == "sandbox" and rules.sandbox != "off"
                     and not re.match(rf"\s*{OUTSIDE_PREFIX}(?:\s|$)", cmd))
        if names_protected:  # before the allow rules: they could run it outside the sandbox
            from twinloop.risk import assess

            if box_first and assess("Bash", tool_input, root, boxed=True).sandboxable:
                return Decision(Verdict.ALLOW, f"{SANDBOX_FIRST} (it names a protected file, which it can't change there)")
            return Decision(Verdict.ASK, "command touches a protected file")
        whole = next((r for r in rules.allow if r.tool == "Bash" and r.pattern is None), None)
        if whole is not None:
            return Decision(Verdict.ALLOW, f"allowed by rule {whole}")
        if analysis.plain and analysis.pieces:
            used = []
            for piece, ok in zip(analysis.pieces, analysis.piece_safe):
                if ok:
                    continue
                r = next((r for r in rules.allow if r.tool == "Bash" and r.matches_text(piece)), None)
                if r is None:
                    break
                used.append(str(r))
            else:
                return Decision(Verdict.ALLOW, f"allowed by rule {', '.join(dict.fromkeys(used))}")
        if box_first:
            from twinloop import installs
            from twinloop.risk import assess

            if rules.installs == "sandbox" and installs.plan(cmd, root):
                return Decision(Verdict.ALLOW, installs.REASON)
            a = assess("Bash", tool_input, root, boxed=True)
            if a.sandboxable:
                return Decision(Verdict.ALLOW, f"{SANDBOX_FIRST} ({analysis.reason})")
        return Decision(Verdict.ASK, f"git commit: {why}" if why else f"shell command ({analysis.reason})",
                        f"Bash:{cmd}")

    if tool in NETWORK_TOOLS:
        if rules.web == "deny":
            return Decision(Verdict.DENY, "web use is denied (web = deny)")
        if tool == "WebFetch":
            from urllib.parse import urlparse

            url = str(tool_input.get("url", ""))
            parsed = urlparse(url)
            # Clients disagree on where these go, so a deny rule may have
            # missed the real host: ask every time, whatever is allowed.
            if ("\\" in url or "@" in (parsed.netloc or "") or parsed.scheme not in ("http", "https")
                    or not re.fullmatch(r"[a-z0-9_-]+(\.[a-z0-9_-]+)*|[0-9a-f:.]+", parsed.hostname or "")):
                return Decision(Verdict.ASK, f"web fetch of an unusual URL: {url[:200]}")
        if rules.web == "allow":
            return Decision(Verdict.ALLOW, "web use is allowed (web = allow)")
        if r := _match(rules.allow, tool, tool_input, root, pieces):
            return Decision(Verdict.ALLOW, f"allowed by rule {r}")
        if tool == "WebFetch":
            host = parsed.hostname
            # Exact hosts only, and the default port: nobody else can put a
            # page there or read what a URL sends.
            if rules.web == "docs" and (parsed.netloc or "").lower() in DOC_SITES and parsed.scheme == "https":
                return Decision(Verdict.ALLOW, f"known documentation site: {host} (web = docs)")
            if rules.web == "docs" and host in rules.sites:
                from twinloop.sites import trusted_url

                if trusted_url(url, rules.sites):
                    return Decision(Verdict.ALLOW, f"site you trust: {host} (:sites)")
                return Decision(Verdict.ASK, f"web fetch: {host} is a site you trust, but this address could carry "
                                             "data out", f"WebFetch:{host}")
            return Decision(Verdict.ASK, f"web fetch: {host}", f"WebFetch:{host}")
        return Decision(Verdict.ASK, "web search", "WebSearch")

    if r := _match(rules.allow, tool, tool_input, root, pieces):
        return Decision(Verdict.ALLOW, f"allowed by rule {r}")
    if tool in SHELL_TOOLS:
        return Decision(Verdict.ASK, "shell tool", tool)
    return Decision(Verdict.ASK, f"unknown tool: {tool}", tool or None)
