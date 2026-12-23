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
# A command that needs your approval is sent back to be split when it has
# several lines or chains more commands than this. Length in characters
# doesn't count: a long file path is still one glance.
SPLIT_PIECES = 4


def too_long(cmd: str) -> str | None:
    """Why this command is too long to approve at a glance, or None."""
    body = cmd.strip()
    if "\n" in body:
        return "it has several lines"
    pieces, why = split_pieces(body)
    count = len(pieces) if why is None else len(re.split(r";|&&|\|\||\|", body))
    if count > SPLIT_PIECES:
        return f"it chains {count} commands"
    inner = nested_commands(body)
    if inner:
        return f"it runs commands inside other commands ({', '.join(inner[:3])})"
    return None


WRAPPERS = {"env", "timeout", "nice", "nohup", "stdbuf", "time", "command", "builtin", "exec", "ionice", "chrt",
            "taskset", "setsid", "unbuffer", "caffeinate", "flock", "doas", "sudo", "run0", "pkexec", "su"}
RUNS_A_COMMAND = {"xargs", "parallel", "watch", "eval", "source", ".", "find", "fd", "entr", "ssh", "script",
                  "su", "flatpak-spawn", "systemd-run", "unshare", "chroot", "nsenter", "bwrap", "firejail",
                  "dbus-launch", "gdb", "strace", "ltrace", "valgrind", "perf"}
SHELL_C = {"sh", "bash", "zsh", "dash", "ksh", "fish", "busybox"}


def nested_commands(cmd: str) -> list[str]:
    """How `cmd` runs commands inside other commands: $(...), backticks,
    <(...), ( subshells ), { groups }, sh -c "...", eval, xargs, find -exec
    and the like. Single-quoted text is plain text, except as an argument
    to something that runs it (sh -c '...')."""
    found: list[str] = []
    # outside single quotes: substitutions and subshells
    unquoted = re.sub(r"'[^']*'", "''", cmd)
    if "$(" in unquoted:
        found.append("$(...)")
    if "`" in unquoted:
        found.append("backticks")
    if re.search(r"[<>]\(", unquoted):
        found.append("<(...)")
    if re.search(r"(?:^|[;&|]\s*|\s)\((?!\))", re.sub(r"\$\(|[<>]\(", "", unquoted)):
        found.append("( subshell )")
    if re.search(r"(?:^|[;&|]\s*)\{\s", unquoted):
        found.append("{ group }")
    pieces, why = split_pieces(cmd)
    if why is not None:  # quote-aware split failed: split the original roughly
        pieces = []
        for part in re.split(r"\n|;|&&|\|\||\||&", cmd):
            try:
                pieces.append(shlex.split(part))
            except ValueError:
                pieces.append(part.split())
    for argv in pieces:
        argv = list(argv)
        while argv and "=" in argv[0] and not argv[0].startswith("="):
            argv = argv[1:]
        # wrappers that just run the next word (timeout 5 make) are fine, but
        # look through them for what they run
        while argv and Path(argv[0]).name in WRAPPERS - {"sudo", "doas", "run0", "pkexec", "su"}:
            argv = argv[1:]
            while argv and re.fullmatch(r"-\S*|\d+(?:\.\d+)?[smhd]?|\w+=\S*", argv[0]):
                argv = argv[1:]
        if not argv:
            continue
        prog = Path(argv[0]).name
        if prog in SHELL_C and any(x == "-c" or (x.startswith("-") and "c" in x[1:] and not x.startswith("--"))
                                   for x in argv[1:]):
            found.append(f"{prog} -c")
        elif prog in ("python", "python3", "perl", "ruby", "node", "php") and any(
                re.search(r"\b(?:os\.system|subprocess|system\(|exec\(|spawn|popen|`)", x) for x in argv[1:]):
            found.append(f"{prog} running commands")
        elif prog in RUNS_A_COMMAND:
            if prog in ("find", "fd"):
                if any(x in ("-exec", "-execdir", "-ok", "-okdir", "-x", "--exec", "-X", "--exec-batch")
                       for x in argv[1:]):
                    found.append(f"{prog} -exec")
            else:
                found.append(prog)
    return list(dict.fromkeys(found))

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
REBUILDABLE = {"build", "dist", "target", "out", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache",
               ".ruff_cache", ".tox", ".nox", "htmlcov", ".coverage", "coverage", ".cache", ".next", ".parcel-cache",
               ".turbo", "tmp", ".eggs", "_build", "site", "public/build"}
CONTAINERS = {"docker", "podman", "kubectl", "minikube", "kind", "vagrant", "virsh", "lxc", "incus", "toolbox",
              "distrobox"}
HOST_ONLY = {"xdg-open", "open", "notify-send", "gio", "wl-copy", "xclip", "xsel", "code", "gh", "glab", "ssh-add",
             "gpg", "pass", "secret-tool", "systemd-run", "loginctl"}
GIT_READ_ONLY = {"status", "diff", "log", "show", "branch", "rev-parse", "ls-files", "blame", "shortlog", "describe",
                 "grep", "cat-file", "ls-tree", "rev-list", "name-rev", "for-each-ref", "show-ref", "help",
                 "version", "--version", "check-ignore", "var", "count-objects", "whatchanged", "reflog"}
# Paths outside the project that are private inside the sandbox (or empty):
# using them needs nothing from you. Anything else outside asks, as reads do.
SYSTEM_DIRS = ("/dev/null", "/dev/stdin", "/dev/stdout", "/dev/stderr", "/tmp/", "/var/tmp/")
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
    nested: list[str] = field(default_factory=list)  # commands run by other commands
    needs_host: list[str] = field(default_factory=list)  # why the sandbox can't do it

    def add(self, level: str, note: str, host: bool = False) -> None:
        if all(n != note for _, n in self.items):
            self.items.append((level, note))
        if host and note not in self.needs_host:
            self.needs_host.append(note)
        if LEVELS.index(level) > LEVELS.index(self.level):
            self.level = level

    @property
    def sandboxable(self) -> bool:
        """Fine to run in the sandbox without asking: nothing risky, and
        nothing it needs is missing in there (network, your home, .git ...)."""
        return self.level != "high" and not self.needs_host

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


def assess(tool: str, inp: dict[str, Any], project: Path,
           recent: list[tuple[str, int]] | None = None) -> Assessment:
    """`recent`: (path, when) changed by sandboxed commands this session."""
    a = Assessment()
    root = project.resolve()
    if tool == "Bash" and recent:
        _recently_changed(str(inp.get("command", "")), recent, a)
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


def _hidden_outside(arg: str, root: Path) -> str | None:
    """Paths the shell builds at run time ({a,b}, ~user, $VAR) can point
    outside the project without looking like it. Option values count too
    (--file=/etc/x)."""
    value = arg.split("=", 1)[1] if arg.startswith("-") and "=" in arg else arg
    if arg.startswith("-") and "=" not in arg:
        return None
    if "$" in value:
        return "uses a variable in a path, which could point anywhere"
    if "{" in value and ("," in value or ".." in value):
        for seg in re.split(r"[{},]", value):
            if seg.startswith(("/", "~")) or ".." in seg:
                return "uses brace expansion that reaches outside the project"
    if re.match(r"~[^/]", value):
        return "uses a ~ path that isn't your home"
    if value.startswith(("/", "~", "..")) and not is_inside(value.replace("*", "x"), root) \
            and not (value.startswith(SYSTEM_DIRS) or value in ("/tmp", "/var/tmp")):
        return "uses files outside the project"
    return None


def _recently_changed(cmd: str, recent: list[tuple[str, int]], a: Assessment) -> None:
    """A sandboxed command may have planted code that this (unsandboxed)
    command would run: say so in the approval box."""
    import time as _time

    latest: dict[str, int] = {}
    for path, when in recent:
        path = path.removesuffix(" (deleted)")
        latest[path] = max(when, latest.get(path, 0))
    runs_code = bool(re.search(r"(?:^|[\s;&|(])(?:" + "|".join(sorted(map(re.escape, RUNS_CODE))) + r")\b|\./", cmd))
    named = [p for p in latest if p in cmd or Path(p).name in re.findall(r"[\w.\-/]+", cmd)]
    code = [p for p in latest if CODE_FILES.search(p)] if runs_code else []
    hits = list(dict.fromkeys(named + code))
    if hits:
        when = _time.strftime("%H:%M", _time.localtime(max(latest[p] for p in hits) / 1e9))
        a.add("high", f"runs or uses files a sandboxed command changed this session (last at {when}): "
                      f"{_short(', '.join(hits), 80)}. Check them first (git diff)")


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


def _inner_command(prog: str, args: list[str]) -> str | None:
    if prog in SHELL_C:
        for i, x in enumerate(args):
            if x == "-c" or (x.startswith("-") and not x.startswith("--") and "c" in x[1:]):
                return args[i + 1] if i + 1 < len(args) else None
    if prog in ("xargs", "parallel", "watch", "timeout", "nice", "nohup", "env", "eval", "stdbuf", "setsid"):
        rest = [x for x in args if not x.startswith("-") and not re.fullmatch(r"\d+[smhd]?|\w+=\S*", x)]
        return " ".join(shlex.quote(x) for x in rest) if rest else None
    if prog in ("find", "fd"):
        for i, x in enumerate(args):
            if x in ("-exec", "-execdir", "-ok", "-okdir", "-x", "--exec", "-X", "--exec-batch"):
                rest = []
                for y in args[i + 1:]:
                    if y in (";", "+", "\\;"):
                        break
                    rest.append(y)
                return " ".join(shlex.quote(x) for x in rest) if rest else None
    return None


def _bash(cmd: str, root: Path, a: Assessment, depth: int = 0) -> None:
    if depth == 0:
        a.nested = nested_commands(cmd)
    lines = cmd.count("\n") + 1
    if depth == 0:
        a.long = lines > LONG_LINES or len(cmd) > LONG_CHARS
    if a.long and depth == 0:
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
            a.add("high", f"writes outside the project: {_short(target)}", host=True)
        elif any(part in (".git", ".claude", ".envrc", ".twinloop.toml", ".vscode") for part in Path(target).parts):
            a.add("high", f"writes a protected file: {_short(target)}", host=True)
        else:
            a.add("low", f"writes {_short(target)}")
    # pipe into an interpreter, especially after a download
    if re.search(r"\|\s*(?:sudo\s+)?(?:" + "|".join(sorted(SHELLS)) + r")\b(?!\s+-m\s+json)", cmd):
        if re.search(r"\b(?:curl|wget|fetch|http)\b", cmd):
            a.add("high", "pipes something downloaded into a shell or interpreter", host=True)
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
            a.add("high", f"runs as root ({prog})", host=True)
            argv, prog, args = argv[1:] or [prog], Path((argv[1:] or [prog])[0]).name, argv[2:]
            line = " ".join(argv)
        if prog in SYSTEM:
            a.add("high", f"changes the system ({prog})", host=True)
        if prog in NETWORK:
            a.add("medium", f"uses the network ({prog})", host=True)
        if prog in CONTAINERS:
            a.add("medium", f"talks to {prog}, which the sandbox can't reach", host=True)
        if prog in HOST_ONLY:
            a.add("medium", f"needs your desktop session ({prog})", host=True)
        if prog == "git" and args:
            sub = args[0]
            if sub == "push":
                force = any(x in ("-f", "--force", "--force-with-lease", "--mirror", "--delete", "-d") or x.startswith("+")
                            for x in args[1:])
                a.add("high" if force else "medium", "force-pushes to a remote (rewrites history)" if force
                      else "pushes to a remote", host=True)
            elif sub in ("fetch", "pull", "clone", "submodule", "ls-remote"):
                a.add("medium", f"uses the network (git {sub})", host=True)
            elif sub in ("reset", "clean", "checkout", "restore", "rebase", "stash") and any(
                    x in ("--hard", "-f", "-fd", "-fdx", "-xdf", "--force", ".") for x in args[1:]):
                a.add("high", f"throws away uncommitted work (git {' '.join(args[:3])})", host=True)
            elif sub in ("commit", "merge", "rebase", "tag", "branch", "am", "cherry-pick", "revert"):
                a.add("low", f"changes git history locally (git {sub})", host=True)
            elif sub == "config":
                a.add("high", "changes git config (can make git run programs)", host=True)
            elif sub not in GIT_READ_ONLY:
                # anything else may write .git, which the sandbox keeps out
                a.add("low", f"changes the git repository (git {sub})", host=True)
        if INSTALLERS.match(line):
            a.add("medium", "installs packages (downloads and runs their install code)", host=True)
        elif prog in RUNS_CODE:
            a.add("medium", f"runs code ({_short(line, 40)})")
        if prog in DELETE:
            targets = _paths_in(argv)
            recursive = any(x.startswith("-") and ("r" in x.lower() or x == "--recursive") for x in args)
            outside = [t for t in targets if not is_inside(t, root)]
            wide = [t for t in targets if t in ("/", "~", "*", ".", "..", "$HOME", "/*", "~/*") or t.endswith("/*")]
            if outside or wide:
                a.add("high", f"deletes {'recursively ' if recursive else ''}outside the project or widely: "
                              f"{_short(' '.join(outside or wide))}", host=True)
            else:
                # Deletions in the sandbox reach the project too. Build output
                # and caches are fine; deleting your own folders asks.
                rebuildable = all(Path(t.rstrip("/")).name in REBUILDABLE or t.endswith(".egg-info")
                                  for t in targets) if targets else False
                a.add("medium" if recursive else "low",
                      f"deletes {'folders' if recursive else 'files'}: {_short(' '.join(targets)) or '?'}",
                      host=recursive and not rebuildable)
        if prog in MOVE:
            dest = _paths_in(argv)[-1:] or []
            if dest and not is_inside(dest[0], root):
                a.add("high", f"{prog} to outside the project: {_short(dest[0])}", host=True)
        if prog in PERMS:
            targets = _paths_in(argv)[1:]
            if any(not is_inside(t, root) for t in targets):
                a.add("high", f"changes permissions outside the project ({prog})", host=True)
            else:
                a.add("low", f"changes permissions ({prog})")
        if prog in ("kill", "pkill", "killall"):
            a.add("medium", f"stops processes ({prog})", host=True)
        for t in argv[1:]:
            why = _hidden_outside(t, root)
            if why and prog not in ("echo", "printf"):
                a.add("medium", f"{why}: {_short(t)}", host=True)
                break
        for t in _paths_in(argv):
            if t.startswith(("~", "/", "..")) and not is_inside(t, root) and prog not in DELETE | MOVE | PERMS:
                if any(s in t for s in (".ssh", ".gnupg", ".aws", ".config", ".netrc", ".claude", "id_rsa", "id_ed25519",
                                        ".kube", ".docker", "keyring", "token", "secret", "password", ".env")):
                    a.add("high", f"touches a secret-looking path: {_short(t)}", host=True)
                    break
                if not (t.startswith(SYSTEM_DIRS) or t in ("/tmp", "/var/tmp")):
                    a.add("medium", f"uses files outside the project ({_short(t)})", host=True)
                    break
        # look inside nested commands too (sh -c "...", xargs cmd, find -exec cmd)
        inner = _inner_command(prog, args)
        if inner and depth < 3:
            _bash(inner, root, a, depth + 1)
