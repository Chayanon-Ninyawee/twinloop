"""Decide whether a shell command is *read-only and project-local*, and split
it into pieces for rule matching. Conservative by design: anything we can't
reason about is "not safe", which means the user is asked. It never
auto-allows on its own; policy.py uses it.

A command is safe only if ALL of these hold:
- no newlines, no `$` (variables, $(...), $'..'), no backticks, no `#`
  comments, no redirections, no background `&`, no subshells/grouping
- every piece (split on ; && || |) is a plain call to a command on the
  built-in read-only list, with no dangerous flags
- every path-like argument resolves inside the project

Each Bash call starts in the project root (the CLI is told to return there
after every command), and `cd` is not on the list, so relative paths are
resolved against the project root.
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from pathlib import Path

from twinloop.policy_paths import is_inside

SEPARATORS = {";", "&&", "||", "|"}
# Characters that make a command impossible to reason about statically.
FORBIDDEN_CHARS = ("\n", "\r", "`", "$", "\x00")
# Operator tokens shlex may produce that are never allowed in a safe command.
FORBIDDEN_TOKENS = {">", ">>", "<", "<<", "<<<", "&", "(", ")", ">&", "<&", "&>", ">|", "|&", ";;", "&&&"}

SIMPLE_SAFE = {
    "ls", "pwd", "cat", "head", "tail", "wc", "grep", "egrep", "fgrep", "rg",
    "find", "file", "stat", "du", "tree", "which", "echo", "printf",
    "basename", "dirname", "realpath", "diff", "cut", "sort", "true",
}
# Flags that write files, run other programs or read a list of other files.
# Long options also match every abbreviation GNU getopt accepts (--o = --output).
BAD_FLAGS: dict[str, tuple[str, ...]] = {
    # (also: options that follow symlinks, which can lead out of the project)
    "find": ("-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls",
             "-L", "-follow", "-files0-from"),
    "rg": ("--pre", "--pre-glob", "--hostname-bin", "-L", "--follow"),
    "grep": ("-R", "--dereference-recursive"),
    "egrep": ("-R", "--dereference-recursive"),
    "fgrep": ("-R", "--dereference-recursive"),
    "sort": ("-o", "--output", "--compress-program", "--files0-from", "-T", "--temporary-directory"),
    "wc": ("--files0-from",),
    "tree": ("-o", "-R", "-l", "--fromfile"),
    "du": ("--files0-from", "-L", "--dereference"),
    "file": ("-C", "--compile", "-f", "--files-from"),
}
GIT_BAD_FLAGS = ("--output", "--output-directory", "--ext-diff", "--textconv", "--no-index",
                 "--open-files-in-pager", "--contents")
# Unquoted, these make bash expand words in ways we don't model (braces,
# globs, tildes), so a command using them can't be judged statically.
EXPANDING_CHARS = frozenset("{}*?[]~")
GIT_SAFE = {"status", "diff", "log", "show", "branch", "rev-parse", "ls-files", "blame", "shortlog", "describe"}
GIT_BRANCH_SAFE_FLAGS = {"-a", "-r", "-v", "-vv", "--list", "--all", "--remotes", "--show-current", "--no-color", "--color"}


@dataclass(frozen=True)
class Analysis:
    pieces: tuple[str, ...]  # normalized pieces, for rule matching
    plain: bool              # no forbidden constructs (so rules may match per piece)
    safe: bool               # plain and every piece is built-in read-only
    reason: str
    piece_safe: tuple[bool, ...] = ()  # per piece: built-in read-only?


def _tokens(command: str) -> list[str] | None:
    lex = shlex.shlex(command, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        return list(lex)
    except ValueError:  # unbalanced quotes
        return None


def split_pieces(command: str) -> tuple[list[list[str]], str | None]:
    """Pieces as argv lists, or an explanation why the command isn't plain."""
    for ch in FORBIDDEN_CHARS:
        if ch in command:
            return [], f"contains {ch!r}"
    toks = _tokens(command)
    if toks is None:
        return [], "unbalanced quotes"
    pieces: list[list[str]] = [[]]
    for t in toks:
        if t in SEPARATORS:
            pieces.append([])
        elif t in FORBIDDEN_TOKENS or (t and set(t) <= set("<>&|;()")):
            return [], f"uses {t!r}"
        elif t.startswith("#"):
            return [], "contains a comment"
        else:
            pieces[-1].append(t)
    if any(not p for p in pieces):
        return [], "empty command piece"
    return pieces, None


def _piece_safe(argv: list[str], root: Path) -> str | None:
    """None if this piece is safe, else the reason it isn't."""
    cmd = argv[0]
    if "/" in cmd or "=" in cmd:
        return f"{cmd} is not a plain command"
    args = argv[1:]
    if cmd == "git":
        if not args or args[0] not in GIT_SAFE:
            return "git subcommand is not read-only" if args else "bare git"
        sub, rest = args[0], args[1:]
        for bad in GIT_BAD_FLAGS:
            if any(_has_flag(a, bad) for a in rest):
                return f"git {sub} {bad} can write, run programs or read outside"
        if sub == "branch" and any(a.startswith("-") and a not in GIT_BRANCH_SAFE_FLAGS for a in rest):
            return "git branch with a modifying option"
        if sub == "branch" and any(not a.startswith("-") for a in rest):
            return "git branch with a name (creates a branch)"
        args = rest
    elif cmd not in SIMPLE_SAFE:
        return f"{cmd} is not on the read-only list"
    for bad in BAD_FLAGS.get(cmd, ()):
        if any(_has_flag(a, bad) for a in args):
            return f"{cmd} {bad} can write or run programs"
    for a in args:
        if a.startswith("-"):
            if "/" in a or "~" in a:
                return f"option with a path: {a}"
            continue
        if not is_inside(a, root):  # every operand is treated as a path
            return f"path outside the project: {a}"
    return None


def _has_flag(arg: str, flag: str) -> bool:
    if arg == flag or arg.startswith(flag + "="):
        return True
    if flag.startswith("--") and arg.startswith("--") and len(arg) > 2:
        name = arg.split("=", 1)[0]
        return flag.startswith(name)  # an abbreviation, e.g. --o for --output
    # short flag, possibly bundled or with an attached value: -o, -ofile, -uo
    if len(flag) == 2 and arg.startswith("-") and not arg.startswith("--"):
        return flag[1] in arg[1:]
    return False


def unquoted_expansions(command: str) -> set[str]:
    """Characters from EXPANDING_CHARS that bash would act on: outside quotes
    and not backslash-escaped."""
    found: set[str] = set()
    quote: str | None = None
    i = 0
    while i < len(command):
        c = command[i]
        if quote == "'":
            if c == "'":
                quote = None
        elif quote == '"':
            if c == "\\":
                i += 1
            elif c == '"':
                quote = None
        elif c == "\\":
            i += 1
        elif c in ("'", '"'):
            quote = c
        elif c in EXPANDING_CHARS:
            found.add(c)
        i += 1
    return found


def analyze(command: str, root: Path) -> Analysis:
    pieces, why = split_pieces(command.strip())
    if why is not None:
        return Analysis((), False, False, why)
    norm = tuple(" ".join(p) for p in pieces)
    if exp := unquoted_expansions(command):
        return Analysis(norm, True, False, f"uses shell expansion ({''.join(sorted(exp))})",
                        tuple(False for _ in pieces))
    reasons = [_piece_safe(argv, root) for argv in pieces]
    flags = tuple(r is None for r in reasons)
    first = next((r for r in reasons if r is not None), None)
    if first is not None:
        return Analysis(norm, True, False, first, flags)
    return Analysis(norm, True, True, "read-only command inside the project", flags)
