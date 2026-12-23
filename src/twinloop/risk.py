"""What an action that needs approval would do, in plain words, and how
risky it is. Computed by twinloop from the action itself, never taken from
the model's own description (which a prompt injection could fake).

Used against approval fatigue: you read a few lines of facts instead of a
long command, and the riskier it is, the more deliberate the answer has to
be (see ui.Repl.ask).

    low     one key
    medium  keys ignored for a moment after the prompt appears
    high    type "yes"; no "allow for this session"
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from twinloop.bashsafe import split_pieces
from twinloop.policy_paths import is_inside

LEVELS = ("low", "medium", "high")
LONG_LINES = 12
LONG_CHARS = 600
# A command that needs your approval is sent back to be split when it is
# longer than this: one glance should be enough to approve a command.
SPLIT_CHARS = 200
SPLIT_PIECES = 4


def too_long(cmd: str) -> str | None:
    """Why this command is too long to approve at a glance, or None."""
    body = cmd.strip()
    if "\n" in body:
        return "it has several lines"
    if len(body) > SPLIT_CHARS:
        return f"it is {len(body)} characters long"
    pieces, why = split_pieces(body)
    count = len(pieces) if why is None else len(re.split(r";|&&|\|\||\|", body))
    if count > SPLIT_PIECES:
        return f"it chains {count} commands"
    return None

NETWORK = {"curl", "wget", "ssh", "scp", "rsync", "sftp", "ftp", "nc", "ncat", "netcat", "telnet", "socat",
           "http", "https", "aria2c"}
SHELLS = {"sh", "bash", "zsh", "dash", "fish", "ksh", "python", "python3", "perl", "ruby", "node", "deno", "bun",
          "php", "lua", "osascript", "pwsh"}
ROOT = {"sudo", "su", "doas", "pkexec", "run0"}
SYSTEM = {"systemctl", "crontab", "launchctl", "mount", "umount", "mkfs", "fdisk", "parted", "dd", "shutdown",
          "reboot", "useradd", "usermod", "passwd", "chsh", "iptables", "nft", "modprobe", "insmod", "flatpak",
          "dnf", "yum", "apt", "apt-get", "rpm", "snap", "brew"}
RUNS_CODE = {"python", "python3", "node", "npm", "npx", "pnpm", "yarn", "make", "cargo", "go", "pytest", "uv",
             "uvx", "poetry", "pip", "pip3", "ruby", "bundle", "rake", "gradle", "mvn", "dotnet", "deno", "bun",
             "tox", "nox", "just", "cmake", "ninja", "docker", "podman", "java", "php", "perl", "bash", "sh", "zsh"}
INSTALLERS = re.compile(r"^(?:pip3?|uv pip|npm|pnpm|yarn|bun|cargo|gem|go)\s+(?:install|i|add|get)\b")
DELETE = {"rm", "rmdir", "unlink", "shred", "truncate"}
MOVE = {"mv", "cp", "ln", "install", "rsync"}
PERMS = {"chmod", "chown", "chgrp", "setfacl"}
ENCODED = re.compile(r"base64\s+(?:-d|--decode)|xxd\s+-r|\beval\b|\bexec\b|\bsource\b|(?:^|\s)\.\s")
# Files that run code when you build, test, install or open the project.
CODE_FILES = re.compile(
    r"(^|/)(Makefile|makefile|GNUmakefile|setup\.py|setup\.cfg|pyproject\.toml|conftest\.py|noxfile\.py|"
    r"tox\.ini|package\.json|Cargo\.toml|build\.rs|build\.gradle|pom\.xml|Justfile|Taskfile\.ya?ml|"
    r"\.pre-commit-config\.yaml|Dockerfile|docker-compose\.ya?ml|\.github/workflows/.*|.*\.pth|sitecustomize\.py|"
    r".*\.(?:sh|bash|zsh|fish|ps1|bat|cmd))$")


@dataclass
class Assessment:
    level: str = "low"
    items: list[tuple[str, str]] = field(default_factory=list)  # (level, note)
    long: bool = False  # the full input is too long to read comfortably

    def add(self, level: str, note: str) -> None:
        if all(n != note for _, n in self.items):
            self.items.append((level, note))
        if LEVELS.index(level) > LEVELS.index(self.level):
            self.level = level

    @property
    def notes(self) -> list[str]:
        return [n for _, n in self.ranked()]

    def ranked(self) -> list[tuple[str, str]]:
        """Highest risk first; discovery order within a level."""
        return sorted(self.items, key=lambda it: -LEVELS.index(it[0]))


def _has_hidden(v: Any) -> bool:
    from twinloop.render import has_control

    return has_control(v)


def _short(p: str, n: int = 60) -> str:
    return p if len(p) <= n else p[: n - 1] + "…"


def _paths_in(argv: list[str]) -> list[str]:
    return [a for a in argv[1:] if not a.startswith("-")]


def assess(tool: str, inp: dict[str, Any], project: Path) -> Assessment:
    a = Assessment()
    root = project.resolve()
    if _has_hidden(inp):
        a.add("high", "contains hidden control characters (shown as \\x.. in the box)")
    if tool == "Bash":
        _bash(str(inp.get("command", "")), root, a)
    elif tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        _edit(tool, inp, root, a)
    elif tool == "WebFetch":
        host = urlparse(str(inp.get("url", ""))).hostname or "?"
        a.add("medium", f"fetches a web page from {host}; its text goes to the model")
    elif tool == "WebSearch":
        a.add("low", f"searches the web for: {_short(str(inp.get('query', '')))}")
    elif tool in ("Read", "Glob", "Grep", "NotebookRead"):
        a.add("medium", "reads outside the project; the contents go to the model")
    else:
        a.add("medium", f"unknown tool {tool}: twinloop can't tell what it does")
    if not a.items:
        a.add("low", "nothing risky found")
    return a


def _edit(tool: str, inp: dict[str, Any], root: Path, a: Assessment) -> None:
    paths = [v for k, v in inp.items() if "path" in k.lower() and isinstance(v, str) and v]
    for p in paths:
        if not is_inside(p, root):
            a.add("high", f"writes outside the project: {_short(p)}")
        if CODE_FILES.search(p.replace("\\", "/")):
            a.add("medium", f"changes {Path(p).name}, which runs code when you build, test or install")
    body = str(inp.get("content", "")) + str(inp.get("new_string", "")) + str(inp.get("new_source", ""))
    if tool == "Write":
        n = body.count("\n") + 1 if body else 0
        a.add("low", f"writes {n} line{'s' * (n != 1)} to {_short(paths[0]) if paths else '?'}")
    else:
        old = str(inp.get("old_string", ""))
        a.add("low", f"edits {_short(paths[0]) if paths else '?'} "
                     f"(-{old.count(chr(10)) + bool(old)} +{body.count(chr(10)) + bool(body)} lines)")
    if re.search(r"curl[^\n]*\|\s*(?:ba)?sh|wget[^\n]*\|\s*(?:ba)?sh", body):
        a.add("high", "the new content pipes a download into a shell")
    a.long = body.count("\n") >= 40


def _bash(cmd: str, root: Path, a: Assessment) -> None:
    lines = cmd.count("\n") + 1
    a.long = lines > LONG_LINES or len(cmd) > LONG_CHARS
    if a.long:
        a.add("medium", f"long command ({lines} lines, {len(cmd)} characters): twinloop checked all of it for the points listed here, press v to read it")
    pieces, why = split_pieces(cmd)
    if why is not None:
        # Can't split it cleanly (newlines, $(...), redirects...): fall back to
        # a rough split so we still find the commands it runs.
        rough = re.split(r"\n|;|&&|\|\||\||`|\$\(|\(|\)", cmd)
        pieces = []
        for part in rough:
            try:
                argv = shlex.split(part, comments=True)
            except ValueError:
                argv = part.split()
            if argv:
                pieces.append(argv)
        if re.search(r"\$\(|`", cmd):
            a.add("medium", "runs commands inside the command ($(...) or backticks)")
    for target in re.findall(r"(?<![<>&\d])>{1,2}\s*([^\s;&|]+)", cmd):
        if target.startswith("&") or target in ("/dev/null", "/dev/stderr", "/dev/stdout"):
            continue
        if not is_inside(target, root):
            a.add("high", f"writes outside the project: {_short(target)}")
        elif any(part in (".git", ".claude", ".envrc", ".twinloop.toml", ".vscode") for part in Path(target).parts):
            a.add("high", f"writes a protected file: {_short(target)}")
        else:
            a.add("low", f"writes {_short(target)}")
    # pipe into an interpreter, especially after a download
    if re.search(r"\|\s*(?:sudo\s+)?(?:" + "|".join(sorted(SHELLS)) + r")\b(?!\s+-m\s+json)", cmd):
        if re.search(r"\b(?:curl|wget|fetch|http)\b", cmd):
            a.add("high", "pipes something downloaded into a shell or interpreter")
        else:
            a.add("medium", "pipes text into a shell or interpreter")
    if ENCODED.search(cmd):
        a.add("high" if re.search(r"base64|xxd", cmd) else "medium",
              "decodes or evaluates hidden code (base64 -d, eval, source ...)")
    for argv in pieces:
        while argv and ("=" in argv[0] and not argv[0].startswith("=")):
            argv = argv[1:]  # FOO=1 cmd
        if not argv:
            continue
        prog = Path(argv[0]).name
        args = argv[1:]
        line = " ".join(argv)
        if prog in ROOT:
            a.add("high", f"runs as root ({prog})")
            argv, prog, args = argv[1:] or [prog], Path((argv[1:] or [prog])[0]).name, argv[2:]
            line = " ".join(argv)
        if prog in SYSTEM:
            a.add("high", f"changes the system ({prog})")
        if prog in NETWORK:
            a.add("medium", f"uses the network ({prog})")
        if prog == "git" and args:
            sub = args[0]
            if sub == "push":
                force = any(x in ("-f", "--force", "--force-with-lease", "--mirror", "--delete", "-d") or x.startswith("+")
                            for x in args[1:])
                a.add("high" if force else "medium", "force-pushes to a remote (rewrites history)" if force
                      else "pushes to a remote")
            elif sub in ("fetch", "pull", "clone", "submodule", "ls-remote"):
                a.add("medium", f"uses the network (git {sub})")
            elif sub in ("reset", "clean", "checkout", "restore", "rebase", "stash") and any(
                    x in ("--hard", "-f", "-fd", "-fdx", "-xdf", "--force", ".") for x in args[1:]):
                a.add("high", f"throws away uncommitted work (git {' '.join(args[:3])})")
            elif sub in ("commit", "merge", "rebase", "tag", "branch", "am", "cherry-pick", "revert"):
                a.add("low", f"changes git history locally (git {sub})")
            elif sub == "config":
                a.add("high", "changes git config (can make git run programs)")
        if INSTALLERS.match(line):
            a.add("medium", "installs packages (downloads and runs their install code)")
        elif prog in RUNS_CODE:
            a.add("medium", f"runs code ({_short(line, 40)})")
        if prog in DELETE:
            targets = _paths_in(argv)
            recursive = any(x.startswith("-") and ("r" in x.lower() or x == "--recursive") for x in args)
            outside = [t for t in targets if not is_inside(t, root)]
            wide = [t for t in targets if t in ("/", "~", "*", ".", "..", "$HOME", "/*", "~/*") or t.endswith("/*")]
            if outside or wide:
                a.add("high", f"deletes {'recursively ' if recursive else ''}outside the project or widely: "
                              f"{_short(' '.join(outside or wide))}")
            else:
                a.add("medium" if recursive else "low",
                      f"deletes {'folders' if recursive else 'files'}: {_short(' '.join(targets)) or '?'}")
        if prog in MOVE:
            dest = _paths_in(argv)[-1:] or []
            if dest and not is_inside(dest[0], root):
                a.add("high", f"{prog} to outside the project: {_short(dest[0])}")
        if prog in PERMS:
            targets = _paths_in(argv)[1:]
            if any(not is_inside(t, root) for t in targets):
                a.add("high", f"changes permissions outside the project ({prog})")
            else:
                a.add("low", f"changes permissions ({prog})")
        if prog in ("kill", "pkill", "killall"):
            a.add("medium", f"stops processes ({prog})")
        for t in _paths_in(argv):
            if t.startswith(("~", "/")) and not is_inside(t, root) and prog not in DELETE | MOVE | PERMS:
                if any(s in t for s in (".ssh", ".gnupg", ".aws", ".config", ".netrc", ".claude", "id_rsa", "id_ed25519",
                                        ".kube", ".docker", "keyring", "token", "secret", "password", ".env")):
                    a.add("high", f"touches a secret-looking path: {_short(t)}")
                    break
