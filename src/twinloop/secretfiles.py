"""Files in the project that usually hold passwords or keys (.env, *.pem ...).

What a tool shows goes to the model, so these need your yes: reading one
asks, searches don't cover them, and sandboxed commands see an empty file
in their place (sandbox_run.py). `secrets = "show"` turns it off.

Goes by name, so a secret in config.py is not noticed. Files committed to
git are left alone when searching and in the sandbox: git's history shows
them anyway, and with the file hidden `git diff` would print all of it.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
from pathlib import Path
from typing import Any

from twinloop.policy_paths import resolve_path

NAMES = {".envrc", ".dev.vars", ".netrc", ".pypirc", ".htpasswd", ".git-credentials", "credentials", "credentials.json",
         "service-account.json", "service_account.json", "secrets.json", "secrets.yaml", "secrets.yml", "secrets.toml",
         "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "terraform.tfstate"}
SUFFIXES = (".env", ".pem", ".key", ".p12", ".pfx", ".jks", ".keystore")
# .env.example and the like: made to be read.
TEMPLATES = {"example", "sample", "template", "dist", "defaults", "schema"}
# More than this and the list no longer fits a command line.
MAX_FILES = 300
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


def git_passwords(root: Path) -> list[str]:
    """Git configs in the project that hold a password: its own, those of
    submodules and worktrees, and of repositories inside it."""
    from twinloop.sandbox_run import KEPT_OUT_DIRS

    root = root.resolve()
    out = []
    for folder, dirs, files in os.walk(root):
        inside = ".git" in Path(folder).relative_to(root).parts
        # Skip git's big objects folder, but not a submodule with that name.
        dirs[:] = [d for d in dirs if (d != "objects" or os.path.lexists(os.path.join(folder, d, "HEAD")) if inside
                                       else d not in KEPT_OUT_DIRS)]
        if inside:
            out += [str(Path(folder, n).relative_to(root)) for n in files if n in GIT_CONFIGS and _has_password(Path(folder, n))]
    return sorted(out)


def is_secret_name(name: str) -> bool:
    low = name.casefold()
    if TEMPLATES & set(re.split(r"[._-]", low)):
        return False
    return low in NAMES or low.startswith((".env.", ".env-", ".env_")) or low.endswith(SUFFIXES)


def names_secret(raw: str, root: Path) -> bool:
    """Is this path, as written or with symlinks resolved, an existing file
    with such a name?"""
    full = resolve_path(raw, root)
    if full.name.casefold() in GIT_CONFIGS and ".git" in map(str.casefold, full.parts) and _has_password(full):
        return True
    return (is_secret_name(Path(raw).name) or is_secret_name(full.name)) and full.exists() and not full.is_dir()


def _walk(root: Path, top: Path) -> list[str]:
    """Secret files below `top`, relative to the project. A link counts as
    the file it leads to. Installed packages and .git aren't searched."""
    from twinloop.sandbox_run import KEPT_OUT_DIRS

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
    """What sandboxed commands must not see: secret files not in git."""
    root = root.resolve()
    found = _walk(root, top or root)
    if len(found) > MAX_FILES:
        raise ValueError(f"more than {MAX_FILES} files here look like secrets (.env, *.pem ...); "
                         'set secrets = "show" in [permissions] if they aren\'t')
    if not found:
        return []
    tracked = _git_lists(root, "--literal-pathspecs", "ls-files", "-z", "--", *found)
    return [f for f in found if f not in tracked]


def _cannot_match(tool_input: dict[str, Any], files: list[str]) -> bool:
    """The search is limited to a file type that none of these have."""
    if tool_input.get("type") in SAFE_TYPES and not tool_input.get("glob"):  # with both, ripgrep goes by the glob
        return True
    m = re.fullmatch(r"(?:\*\*/)?\*\.(?:(\w+)|\{(\w+(?:,\w+)*)\})", str(tool_input.get("glob") or ""))
    if not m:
        return False
    ends = tuple("." + e.casefold() for e in (m[1] or m[2]).split(","))
    return not any(f.casefold().endswith(ends) for f in files)


def why_not_search(tool_input: dict[str, Any], raw: str, root: Path) -> str | None:
    """For the agent: why this Grep over a folder doesn't run, or None."""
    top = resolve_path(raw, root)
    if not top.is_dir():
        return None
    files = hidden_files(root, top)
    # A search skips .git, unless it starts there or a glob brings it back.
    if tool_input.get("glob") or ".git" in top.parts:
        files += [f for f in git_passwords(root) if (root.resolve() / f).is_relative_to(top)]
    if not files or _cannot_match(tool_input, files):
        return None
    more = f" and {len(files) - 3} more" if len(files) > 3 else ""
    return (f"Not run, and the user was not asked: {', '.join(files[:3])}{more} may hold passwords or keys, which this "
            "search could show. Search a folder without them, limit it to a file type (type: \"py\" or glob: \"*.py\"), "
            "or use grep in Bash, where they look empty.")


ONLY_NAMES = {"ls", "pwd", "echo", "printf", "find", "stat", "du", "tree", "which", "basename", "dirname", "realpath",
              "true", "git"}


def shown_unsandboxed(pieces: list[str] | tuple[str, ...], root: Path) -> bool:
    """Could this read-only command print a secret file if it isn't
    sandboxed? Any that prints file contents, when there is such a file."""
    return any(p.split(" ")[0] not in ONLY_NAMES for p in pieces) and bool(git_passwords(root) or hidden_files(root))


def why_add_asks(command: str, root: Path) -> str | None:
    """A plain `git add` that would put a secret file into git: easy to miss,
    hard to take back once pushed, and it would no longer be hidden."""
    from twinloop.bashsafe import split_pieces

    root = root.resolve()
    tops: list[Path] = []
    for argv in split_pieces(command.strip())[0]:
        if "add" not in argv[:3]:
            continue
        args = argv[argv.index("add") + 1:]
        paths = [a for a in args if not a.startswith("-")]
        if "--" in args:
            paths = args[args.index("--") + 1:] + paths
        # Git expands patterns itself, quoted or not: those could mean any file.
        tops += [root if set(p) & set("*?[\\") else resolve_path(p, root) for p in paths] or [root]
    if not tops:
        return None
    files = [f for f in hidden_files(root) if any((root / f).is_relative_to(t) for t in tops)]
    if not files:
        return None
    ignored = _git_lists(root, "check-ignore", "--", *files)  # odd names come quoted: they ask
    left = [f for f in files if f not in ignored]
    return f"it would add {', '.join(left[:3])}, which may hold passwords or keys, to git" if left else None
