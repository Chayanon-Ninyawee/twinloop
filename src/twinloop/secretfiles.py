"""Files in the project that usually hold passwords or keys (.env, *.pem ...).

What a tool shows goes to the model. So these never go into the box
(box.py), and with --no-box reading one needs your yes and searches don't
cover them. `secrets = "show"` turns it off.

The list is NAMES and SUFFIXES below, changed by two settings of yours
(rules.py): `secret_files` adds names or patterns, `not_secret` takes names
off the list here. use() sets both for the whole program, so every place
that asks is_secret_name() goes by the same list; the gate calls it whenever
its rules are set (gate.PermissionGate.rules).

Goes by name, so a secret in config.py is not noticed. Files committed to
git are left alone when searching and in the box: git's history shows them
anyway, and with the file gone `git diff` would print all of it.
"""

from __future__ import annotations

import fnmatch
import os
import re
import stat
import subprocess
from pathlib import Path
from typing import Any

from twinloop.policy_paths import resolve_path

NAMES = {".envrc", ".dev.vars", ".netrc", ".pypirc", ".htpasswd", ".git-credentials", "credentials", "credentials.json",
         "service-account.json", "service_account.json", "secrets.json", "secrets.yaml", "secrets.yml", "secrets.toml",
         "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "terraform.tfstate",
         ".twinloop.local.toml"}  # the last one: where folders of yours are (localfile.py)
SUFFIXES = (".env", ".pem", ".key", ".p12", ".pfx", ".jks", ".keystore")
# .env.example and the like: made to be read.
TEMPLATES = {"example", "sample", "template", "dist", "defaults", "schema"}
# Outside your home folder, with / as the project: running programs (with their
# environment), logs, and the administrator's files.
SYSTEM_PRIVATE = ("/proc", "/run", "/var", "/root", "/sys")
# More than this and the list no longer fits a command line.
MAX_FILES = 300
SHOWN = 3  # names in the line at start
MAX_LOOKED = 100_000  # files and folders to look through before one search
# ripgrep types that can't match any of the names above.
SAFE_TYPES = {"py", "python", "js", "ts", "rust", "go", "java", "c", "cpp", "css", "html", "md", "markdown", "ruby",
              "php", "swift", "kotlin"}


# Git keeps a password typed into a remote's address (https://me:TOKEN@host).
GIT_CONFIGS = ("config", "config.worktree")
GIT_PASSWORD = re.compile(
    # a setting that is a password, or has one somewhere in it: its whole value
    rb"^([ \t]*(?:\[[^\]\r\n]*\][ \t]*)?(?:[\w-]*(?:extraheader|password|token)[\w-]*[ \t]*=|"
    rb"[\w-]+[ \t]*=(?=[^\r\n]*(?:password|token|authorization)[ \t]*[=:]))[ \t]*)(?:\\\r?\n|[^\r\n])+"
    rb"|(https?://)[^/\s]+(?=@)"
    rb"|([a-z][a-z0-9+.-]*://[^/\s:@]*:)[^/\s]+(?=@)", re.I | re.M)


def without_passwords(config: bytes) -> bytes:
    """A git config that still works, with *** for every password."""
    return GIT_PASSWORD.sub(rb"\1\2\3***", config)


def _has_password(path: Path) -> bool:
    try:
        return GIT_PASSWORD.search(path.read_bytes()) is not None
    except OSError:
        return False


def git_passwords(root: Path, top: Path | None = None) -> list[str]:
    """Git configs in the project (or below `top`, a resolved folder in it)
    that hold a password: its own, those of submodules and worktrees, and of
    repositories inside it."""
    from twinloop.copyback import KEPT_OUT_DIRS

    root = root.resolve()
    out = []
    for folder, dirs, files in os.walk(top or root):
        inside = ".git" in Path(folder).relative_to(root).parts
        # Skip git's big objects folder, but not a submodule with that name.
        dirs[:] = [d for d in dirs if (d != "objects" or os.path.lexists(os.path.join(folder, d, "HEAD")) if inside
                                       else d not in KEPT_OUT_DIRS)]
        if inside:
            out += [str(Path(folder, n).relative_to(root)) for n in files if n in GIT_CONFIGS and _has_password(Path(folder, n))]
    return sorted(out)


# Yours (use()): patterns for file names, in small letters.
_more: tuple[str, ...] = ()
_less: tuple[str, ...] = ()


def use(secret_files: Any = (), not_secret: Any = ()) -> None:
    """Your `secret_files` and `not_secret` count from now on, everywhere."""
    global _more, _less
    _more = tuple(str(p).casefold() for p in secret_files or ())
    _less = tuple(str(p).casefold() for p in not_secret or ())


def use_rules(rules: Any) -> None:
    use(getattr(rules, "secret_files", ()), getattr(rules, "not_secret", ()))


def _named(low: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatchcase(low, p) for p in patterns)


def is_secret_name(name: str) -> bool:
    """Your secret_files first: a name there is secret whatever else says.
    Then twinloop's own list, without templates and without your not_secret."""
    low = name.casefold()
    if _named(low, _more):
        return True
    if TEMPLATES & set(re.split(r"[._-]", low)) or _named(low, _less):
        return False
    return low in NAMES or low.startswith((".env.", ".env-", ".env_")) or low.endswith(SUFFIXES)


def in_private_place(path: Path, root: Path, holds: bool = False) -> bool:
    """With your home folder in the project (--no-box): is this resolved path
    under one of its dot files or folders? Shell history, cookies, tokens and
    key rings are there under any name. The computer's own such places count
    too. holds: also true for a folder that has such places in it."""
    home, root = Path.home().resolve(), root.resolve()
    if not home.is_relative_to(root):
        return False
    if path.is_relative_to(home):
        rel = path.relative_to(home).parts
        return rel[0].startswith(".") if rel else holds
    if any(path.is_relative_to(p) for p in SYSTEM_PRIVATE if Path(p).is_relative_to(root)):
        return True
    return holds and home.is_relative_to(path)


def names_secret(raw: str, root: Path) -> bool:
    """Is this path, as written or with symlinks resolved, an existing file
    with such a name, or in a private place?"""
    full = resolve_path(raw, root)
    if in_private_place(full, root) and not full.is_dir():
        return True
    if full.name.casefold() in GIT_CONFIGS and ".git" in map(str.casefold, full.parts) and _has_password(full):
        return True
    return (is_secret_name(Path(raw).name) or is_secret_name(full.name)) and full.exists() and not full.is_dir()


def _walk(root: Path, top: Path) -> list[str]:
    """Secret files below `top`, relative to the project. A link counts as
    the file it leads to. Installed packages and .git aren't searched."""
    from twinloop.copyback import KEPT_OUT_DIRS

    out: set[str] = set()
    for folder, dirs, files in os.walk(top):
        dirs[:] = [d for d in dirs if d != ".git" and d not in KEPT_OUT_DIRS]
        for name in files:
            if not is_secret_name(name):
                continue
            real = Path(folder, name).resolve()
            try:
                if real.is_relative_to(root) and stat.S_ISREG(os.lstat(real).st_mode):
                    out.add(str(real.relative_to(root)))
            except OSError:
                continue
    return sorted(out)


def _git_lists(root: Path, *args: str) -> set[str]:
    """Names git prints. Nothing on any problem: the files count as secret."""
    from twinloop.githooks import _git

    try:
        code, out = _git(root, "-c", "core.fsmonitor=false", *args)
        return set(out.split("\0" if "-z" in args else "\n")) - {""} if code == 0 else set()
    except (OSError, ValueError, subprocess.SubprocessError):
        return set()


def hidden_files(root: Path, top: Path | None = None) -> list[str]:
    """What the agent must not see: secret files not in git."""
    root = root.resolve()
    found = _walk(root, top or root)
    if len(found) > MAX_FILES:
        raise ValueError(f"more than {MAX_FILES} files here look like secrets (.env, *.pem ...{''.join(', ' + p for p in _more[:3])}); "
                         'in [permissions], name those that aren\'t in not_secret, or set secrets = "show"'
                         + (", and look at your secret_files" if _more else ""))
    if not found:
        return []
    tracked = _git_lists(root, "--literal-pathspecs", "ls-files", "-z", "--", *found)
    return [f for f in found if f not in tracked]


def in_git(root: Path) -> list[str]:
    """Files with a secret name that are committed to git: the agent can read
    them, in the box and in git's history. For you, at start and in `:access`."""
    root = root.resolve()
    found = _walk(root, root)[:MAX_FILES]
    if not found:
        return []
    tracked = _git_lists(root, "--literal-pathspecs", "ls-files", "-z", "--", *found)
    return [f for f in found if f in tracked]


def in_git_line(files: list[str], where: str = "") -> str:
    """One line for those, cut to a few names."""
    more = f" and {len(files) - SHOWN} more" if len(files) > SHOWN else ""
    return f"in git{where}, so the agent can read {'it' if len(files) == 1 else 'them'}: {', '.join(files[:SHOWN])}{more}"


def _cannot_match(tool_input: dict[str, Any], files: list[str]) -> bool:
    """The search is limited to a file type that none of these have."""
    if tool_input.get("type") in SAFE_TYPES and not tool_input.get("glob") and not _more:  # with both, ripgrep goes by the glob
        return True
    m = re.fullmatch(r"(?:\*\*/)?\*\.(?:(\w+)|\{(\w+(?:,\w+)*)\})", str(tool_input.get("glob") or ""))
    if not m:
        return False
    ends = tuple("." + e.casefold() for e in (m[1] or m[2]).split(","))
    return not any(f.casefold().endswith(ends) for f in files)


def _too_big(top: Path) -> bool:
    """Too many files to look for secrets in before every search (your home
    folder, with --no-box)."""
    seen = 0
    for _, dirs, files in os.walk(top):
        seen += len(dirs) + len(files)
        if seen > MAX_LOOKED:
            return True
    return False


def why_not_search(tool_input: dict[str, Any], raw: str, root: Path) -> str | None:
    """For the agent: why this Grep over a folder doesn't run, or None."""
    top = resolve_path(raw, root)
    # A name of yours (secret_files) can be of any type.
    if not top.is_dir() or (tool_input.get("type") in SAFE_TYPES and not tool_input.get("glob") and not _more):
        return None
    advice = "Search a folder without them, or limit it to a file type (type: \"py\" or glob: \"*.py\")."
    if in_private_place(top, root, holds=True):
        return ("Not run, and the user was not asked: the dot files and folders in the home folder can hold passwords, history "
                "and keys. Search a folder without them, or Read the one file you need (that asks the user).")
    if _too_big(top):
        return ("Not run, and the user was not asked: this folder has too many files to check for ones with passwords or "
                "keys first. Search a smaller folder, or limit it to a file type (type: \"py\").")
    files = hidden_files(root, top)
    # A search skips .git, unless it starts there or a glob brings it back.
    if tool_input.get("glob") or ".git" in top.parts:
        files += git_passwords(root, top)
    if not files or _cannot_match(tool_input, files):
        return None
    more = f" and {len(files) - 3} more" if len(files) > 3 else ""
    return (f"Not run, and the user was not asked: {', '.join(files[:3])}{more} may hold passwords or keys, which this "
            f"search could show. {advice}")


# Read-only commands that never print what is in a file (git shows only what
# is committed, see hidden_files).
ONLY_NAMES = {"ls", "pwd", "echo", "printf", "find", "stat", "du", "tree", "which", "basename", "dirname", "realpath",
              "true", "git"}
SEARCHES = {"grep", "egrep", "fgrep", "rg"}


def could_show(command: str, root: Path) -> bool:
    """Could this read-only command print a file with passwords or keys? Any
    word counts as a path, and a folder as everything in it."""
    from twinloop.bashsafe import split_pieces

    root = root.resolve()
    for argv in split_pieces(command.strip())[0]:
        if argv[0] in ONLY_NAMES:
            continue
        words = [w for a in argv[1:] for w in (a, a.partition("=")[2]) if w and not w.startswith("-")]
        if any(names_secret(w, root) for w in words):
            return True
        folders = [p for p in (resolve_path(w, root) for w in words) if p.is_dir()]
        if argv[0] in SEARCHES and not folders:
            # Only `grep -n text file`, with flags that take no value, is
            # certain to stay in that file. rg and grep -r search the project.
            flags = [a for a in argv[1:] if a.startswith("-")]
            plain = [a for a in argv[1:] if not a.startswith("-")]
            if not (all(re.fullmatch(r"-[nilcovwhHEFqsx]+", f) for f in flags) and any((root / p).is_file() for p in plain[1:])):
                folders = [root]
        if any(in_private_place(f, root, holds=True) or _too_big(f) or hidden_files(root, f) or git_passwords(root, f) for f in folders):
            return True
    return False


