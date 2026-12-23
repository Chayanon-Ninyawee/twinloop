"""What an action that needs approval would do, in plain words, and how
risky it is. Computed by twinloop from the action itself, never taken from
the model's own description (which a prompt injection could fake).

Used against approval fatigue: you read a few lines of facts instead of a
long command, and the riskiest come first. Every answer is one key, but high
risk can't be allowed for the session: it asks every time.
"""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from twinloop.githooks import commit_runs_code
from twinloop.secretfiles import is_secret_name
from twinloop.shelldata import mask
from twinloop.shellscan import SHELL_C, argv_of, inner_command, nested_commands, nested_in, scan, unwrap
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
    pieces, _ = scan(body)
    if len(pieces) > SPLIT_PIECES:
        return f"it chains {len(pieces)} commands"
    inner = nested_commands(mask(body))
    if inner:
        return f"it runs commands inside other commands ({', '.join(inner[:3])})"
    return None


NETWORK = {"curl", "wget", "ssh", "scp", "rsync", "sftp", "ftp", "nc", "ncat", "netcat", "telnet", "socat",
           "http", "https", "aria2c"}
INTERP_RE = re.compile(r"^(?:python[\d.]*|pypy[\d.]*|perl[\d.]*|ruby[\d.]*|node|nodejs|php[\d.]*|lua[\d.]*|"
                       r"deno|bun|Rscript|julia|java)$")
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
CONTAINERS = {"docker", "podman", "kubectl", "minikube", "kind", "vagrant", "virsh", "lxc", "incus", "toolbox",
              "distrobox"}
HOST_ONLY = {"xdg-open", "open", "notify-send", "gio", "wl-copy", "xclip", "xsel", "code", "gh", "glab", "ssh-add",
             "gpg", "pass", "secret-tool", "systemd-run", "loginctl"}
GIT_READ_ONLY = {"status", "diff", "log", "show", "branch", "rev-parse", "ls-files", "blame", "shortlog", "describe",
                 "grep", "cat-file", "ls-tree", "rev-list", "name-rev", "for-each-ref", "show-ref", "help",
                 "version", "--version", "check-ignore", "var", "count-objects", "whatchanged", "reflog"}
# Outside the project, but using them needs nothing from you (the sandbox has
# its own). Anything else outside asks, as reads do.
SYSTEM_FILES = ("/dev/null", "/dev/stdin", "/dev/stdout", "/dev/stderr")
TMP_DIRS = ("/tmp", "/var/tmp")
# Files a git host runs by itself after a push, with the repository's secrets.
CI_FILES = re.compile(r"^(\.github/|\.forgejo/|\.gitea/|\.woodpecker|\.drone\.ya?ml$|\.circleci/|\.buildkite/|\.gitlab-ci\.ya?ml$|azure-pipelines\.ya?ml$|"
                      r"bitbucket-pipelines\.ya?ml$|\.travis\.ya?ml$|Jenkinsfile$)", re.I)
LOCAL_URL = re.compile(r"(?:https?://)?(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?(?:[/?#].*)?", re.I)
MOVE = {"mv", "cp", "ln", "install", "rsync"}
PERMS = {"chmod", "chown", "chgrp", "setfacl"}
ENCODED = re.compile(r"base64\s+(?:-d|--decode)|xxd\s+-r|(?:^|[;&|]\s*)(?:eval|exec|source|\.)\s")
# Programs twinloop knows; anything else is "runs <prog>" (medium) rather
# than "nothing risky found".
KNOWN = {"ls", "pwd", "cat", "head", "tail", "wc", "grep", "egrep", "fgrep", "rg", "find", "file", "stat", "du",
         "tree", "which", "echo", "printf", "basename", "dirname", "realpath", "diff", "cut", "sort", "true", "false",
         "mkdir", "touch", "cp", "mv", "ln", "rm", "rmdir", "chmod", "tee", "uniq", "tr", "sed", "awk", "date",
         "sleep", "test", "[", "cd", "env", "jq", "xxd", "od", "hexdump", "less", "more", "column", "nl", "paste",
         "join", "comm", "cmp", "md5sum", "sha256sum", "sha1sum", "base64", "tar", "gzip", "gunzip", "zip", "unzip",
         "xz", "zstd", "seq", "yes", "expr", "id", "whoami", "uname", "hostname", "df", "free", "ps", "top", "type",
         "command", "readlink", "mktemp", "patch", "git", "fd", "bat", "exa", "eza", "time", "timeout"}
# Files that run code when you build, test, install or open the project.
CODE_FILES = re.compile(
    r"(^|/)(Makefile|makefile|GNUmakefile|setup\.py|setup\.cfg|pyproject\.toml|conftest\.py|noxfile\.py|"
    r"tox\.ini|package\.json|Cargo\.toml|build\.rs|build\.gradle|pom\.xml|Justfile|Taskfile\.ya?ml|"
    r"requirements[^/]*\.txt|(?:uv|poetry|pdm|yarn|Cargo)\.lock|package-lock\.json|npm-shrinkwrap\.json|pnpm-lock\.yaml|"
    r"\.pnpmfile\.cjs|bunfig\.toml|\.?justfile|gradlew|mvnw|(?:build|settings)\.gradle(?:\.kts)?|Rakefile|Gemfile|"
    r"CMakeLists\.txt|pytest\.ini|lefthook\.ya?ml|compose\.ya?ml|Containerfile|"
    r"(?:vite|vitest|jest|webpack|rollup|babel|eslint|postcss|next|playwright)\.config\.[cm]?[jt]s|"
    r"\.npmrc|\.yarnrc(?:\.yml)?|uv\.toml|\.pre-commit-config\.yaml|Dockerfile|docker-compose\.ya?ml|\.github/workflows/.*|.*\.pth|sitecustomize\.py|"
    r".*\.(?:sh|bash|zsh|fish|ps1|bat|cmd))$")


@dataclass
class Assessment:
    level: str = "low"
    items: list[tuple[str, str]] = field(default_factory=list)  # (level, note)
    long: bool = False  # the full input is too long to read comfortably
    nested: list[str] = field(default_factory=list)  # commands run by other commands
    needs_host: list[str] = field(default_factory=list)  # why the sandbox can't do it
    changed: list[str] = field(default_factory=list)  # files behind the "changed without your approval" note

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


# Things that let someone (or something) into this computer or your accounts
# from outside: always high risk, never sandboxed, never "allow for session",
# and named plainly at the top of the approval.
ACCESS_PATHS = re.compile(
    r"\.ssh/(authorized_keys2?|config|rc|environment)\b|/etc/ssh/|/etc/sudoers|/etc/(passwd|shadow|group|gshadow)\b"
    r"|/etc/pam\.d/|/etc/security/|/etc/polkit-1/|/etc/hosts\.(allow|deny)|/etc/systemd/system/[^ ]*ssh"
    r"|/etc/firewalld/|/etc/tailscale|\.config/autostart/|/etc/xdg/autostart/|\.gnupg/|\.config/systemd/user/",
    re.I,
)
ACCESS_COMMANDS: list[tuple[str, str]] = [
    (r"\btailscale\s+(up|set|serve|funnel)\b", "changes Tailscale (SSH, serve or funnel can open this computer)"),
    (r"\b(zerotier-cli\s+join|ngrok|cloudflared|frpc|frps|bore\s+local|localtunnel|\blt\s+--port|playit)\b",
     "opens a tunnel that can reach this computer from the internet"),
    (r"\bssh\b[^|;&]*\s-[A-Za-z]*R\b", "opens a reverse SSH tunnel back into this computer"),
    (r"\b(x11vnc|wayvnc|krfb|vncserver|x0vncserver|xrdp|rustdesk|anydesk|teamviewer|sunshine)\b",
     "starts or sets up remote desktop access"),
    (r"\bsystemctl\b[^|;&]*\b(enable|start|restart|reload|unmask)\b[^|;&]*\b(sshd?|xrdp|vnc\S*|tailscaled|cockpit\S*)",
     "starts or enables a remote-login service"),
    (r"\b(firewall-cmd|ufw|iptables|ip6tables|nft)\b", "changes the firewall"),
    (r"\b(useradd|usermod|userdel|adduser|passwd|chpasswd|gpasswd|groupadd|visudo)\b", "changes user accounts or passwords"),
    (r"\bloginctl\s+enable-linger\b", "lets your services keep running after you log out"),
    (r"\bgh\s+(ssh-key|gpg-key)\s+add\b|\bgh\s+auth\b", "changes access to your GitHub account"),
    (r"\bssh-keygen\b[^|;&]*\s-f\s*~?/?[^ ]*\.ssh/", "creates or replaces SSH keys"),
]


def _access(tool: str, inp: dict[str, Any], a: "Assessment") -> None:
    if tool == "Bash":
        text = " ".join(str(inp.get("command", "")).split())
    elif tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        text = " ".join(str(inp.get(k, "")) for k in ("file_path", "notebook_path", "path"))
    else:
        return
    hits = []
    if m := ACCESS_PATHS.search(text):
        hits.append(f"changes who can log in or act as you ({m.group(0).strip('/')})")
    if tool == "Bash":
        hits += [why for pat, why in ACCESS_COMMANDS if re.search(pat, text, re.I)]
    for why in dict.fromkeys(hits):
        a.add("high", f"GRANTS ACCESS to this computer or your accounts: {why}", host=True)


def in_tmp(path: str, root: Path) -> bool:
    """A temp file as written, with no `..`, variable or brace that could
    make it something else. Not a folder that holds the project."""
    if not path.startswith("/") or any(c in path for c in "$~`{}\\\"'"):
        return False
    p = Path(os.path.normpath(path))
    return any(p == Path(t) or p.is_relative_to(t) for t in TMP_DIRS) and not root.is_relative_to(p)


def only_localhost(args: list[str]) -> bool:
    """Every address in a curl/wget call is this computer."""
    urls = [x for x in args if "://" in x or LOCAL_URL.fullmatch(x)]
    return bool(urls) and all(LOCAL_URL.fullmatch(x) for x in urls)


def instead_of_git(cmd: str) -> bool:
    """`git mv` / `git rm`: plain mv and rm do the same in the sandbox, where
    the change is tracked and undoable. (Run outside it, git mv could rename
    a harmless-looking file to conftest.py without anyone being told.)"""
    for piece in scan(cmd)[0]:
        argv = argv_of(piece)
        if argv[:2] in (["git", "mv"], ["git", "rm"]) and "--cached" not in argv:
            return True
    return False


def assess(tool: str, inp: dict[str, Any], project: Path,
           recent: list[tuple[str, int]] | None = None, boxed: bool = False) -> Assessment:
    """`recent`: (path, when) changed without your approval, not shown to you yet.
    `boxed`: judge it as run in the sandbox, where /tmp is private and
    localhost is the sandbox's own. Use only to decide whether it can run
    there: a command that runs outside must be judged without it."""
    a = Assessment()
    root = project.resolve()
    _access(tool, inp, a)
    if tool == "Bash" and recent:
        _recently_changed(str(inp.get("command", "")), recent, root, a)
    if _has_hidden(inp):
        a.add("high", "contains hidden control characters (shown as \\x.. in the box)")
    if tool == "Bash":
        _bash(str(inp.get("command", "")), root, a, boxed=boxed)
    elif tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        _edit(tool, inp, root, a)
    elif tool == "WebFetch":
        host = urlparse(str(inp.get("url", ""))).hostname or "?"
        a.add("medium", f"fetches a web page from {host}; its text goes to the model")
    elif tool == "WebSearch":
        a.add("low", f"searches the web for: {_short(str(inp.get('query', '')))}")
    elif tool in ("Read", "Glob", "Grep", "NotebookRead"):
        raw = str(inp.get("file_path") or inp.get("path") or inp.get("notebook_path") or "")
        if is_secret_name(Path(raw).name):
            a.add("medium", f"shows {_short(Path(raw).name)} to the model: it may hold passwords or keys")
        if not is_inside(raw or ".", root):
            a.add("medium", "reads outside the project; the contents go to the model")
        elif not a.items:
            a.add("medium", "the contents go to the model")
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
    escapes = value.startswith(("/", "~")) or ".." in value.replace("\\", "/").split("/")
    if escapes and not is_inside(value.replace("*", "x"), root) \
            and not (value in SYSTEM_FILES or in_tmp(value, root)):
        return "uses files outside the project"
    return None


def _recently_changed(cmd: str, recent: list[tuple[str, int]], root: Path, a: Assessment) -> None:
    """A sandboxed command or an edit may have planted code that this (unsandboxed)
    command would run: say so in the approval box."""
    import time as _time

    latest: dict[str, int] = {}
    for path, when in recent:
        path = path.removesuffix(" (deleted)")
        latest[path] = max(when, latest.get(path, 0))
    progs = set()
    for piece in scan(cmd)[0]:
        argv = unwrap(argv_of(piece))
        if argv:
            progs.add(Path(argv[0]).name)
            if argv[0].startswith(("./", "/")):
                progs.add("<script>")
            if Path(argv[0]).name == "git" and "commit" in argv and (argv[1] != "commit" or commit_runs_code(root)):
                progs.add("<script>")  # its hooks
            if Path(argv[0]).name == "git" and "push" in argv:
                ci = sorted(p for p in latest if CI_FILES.search(p))
                if ci:
                    a.changed = ci
                    a.add("high", f"pushes CI files changed without your approval ({_short(', '.join(ci))}): the git "
                                  "host runs them with your repository's secrets")
    runs_code = bool(progs & (RUNS_CODE | {"<script>"})) or any(INTERP_RE.match(p) for p in progs)
    # `git add x` or `cat x` only names a file. Programs we don't know may run it.
    only_names = not runs_code and progs <= NAMES_ONLY and not nested_commands(mask(cmd))
    named = [] if only_names else [p for p in latest if p in cmd or Path(p).name in re.findall(r"[\w.\-/]+", cmd)]
    # Running code after such a change can run whatever it planted:
    # tests, hooks, build files, the venv. List what changed.
    code = sorted((p for p in latest if not _never_code(p)),
                  key=lambda p: (not CODE_FILES.search(p), p)) if runs_code else []
    found = list(dict.fromkeys(named + code))
    a.changed = list(dict.fromkeys(a.changed + found))
    if found:
        # Red on every run after a normal edit would teach you to ignore red:
        # it's for files that decide what gets run, which tests rarely need.
        setup = [p for p in found if _decides_what_runs(p)]
        n = len(found)
        last = _time.localtime(max(latest[p] for p in found) / 1e9)
        when = _time.strftime("%H:%M" if last[:3] == _time.localtime()[:3] else "%d %b %H:%M", last)
        a.add("high" if setup else "medium",
              f"can run code from {n} file{'s' * (n != 1)} changed without your approval, which you haven't been "
              f"shown yet (last at {when})" + (f", including {_short(', '.join(setup[:3]))}" if setup else ""))


def _decides_what_runs(path: str) -> bool:
    """Build and test setup, scripts, hooks and installed tools."""
    from twinloop.sandbox_run import CopyBack

    return any(CODE_FILES.search(p) or CopyBack.tool_dir(p) or CopyBack.auto_runs(p) or CopyBack.protected(p)
               for p in (path, path.casefold()))


# Programs that don't run the files they are given (awk and sed can: -f).
NAMES_ONLY = KNOWN - {"awk", "sed", "command", "env", "time", "timeout"}
# Data that tools write and documentation: nothing runs these on its own.
# (.txt isn't here: requirements.txt and CMakeLists.txt matter.)
DATA_DIRS = {".pytest_cache", ".ruff_cache", "htmlcov"}
DOC_SUFFIXES = (".md", ".rst", ".adoc")


def _never_code(path: str) -> bool:
    return bool(DATA_DIRS & set(Path(path).parts)) or path.lower().endswith(DOC_SUFFIXES)


def _edit(tool: str, inp: dict[str, Any], root: Path, a: Assessment) -> None:
    paths = [v for k, v in inp.items() if "path" in k.lower() and isinstance(v, str) and v]
    for p in paths:
        if not is_inside(p, root):
            a.add("high", f"writes outside the project: {_short(p)}")
        if CODE_FILES.search(p.replace("\\", "/")):
            a.add("low", f"changes {Path(p).name}, which runs code when you build, test or install")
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


def _clean_argv(argv: list[str]) -> list[str]:
    """Drop shell syntax around a command (if/then/do, { }, ( ), f() {)
    and expand a brace-built command word ({rm,-rf,src} -> rm -rf src)."""
    from twinloop.shellscan import RESERVED

    argv = list(argv)
    for _ in range(6):
        if not argv:
            break
        w = argv[0]
        if w in RESERVED or w in ("{", "(", "}", ")", "!"):
            argv.pop(0)
        elif re.fullmatch(r"[\w.-]+\(\)\{?", w):
            argv.pop(0)
        elif w.startswith(("(", "{")) and len(w) > 1 and not re.fullmatch(r"\{[^{}]*,[^{}]*\}", w):
            argv[0] = w[1:]
        else:
            break
    while argv and argv[-1] in ("}", ")", "fi", "done", "esac"):
        argv.pop()
    if argv and re.fullmatch(r"\{[^{}]*,[^{}]*\}", argv[0]):
        argv = argv[0][1:-1].split(",") + argv[1:]
    return argv


def _bash(cmd: str, root: Path, a: Assessment, depth: int = 0, boxed: bool = False) -> None:
    from twinloop.sandbox_run import CopyBack

    lines = cmd.count("\n") + 1
    if depth == 0:
        a.long = lines > LONG_LINES or len(cmd) > LONG_CHARS
    if a.long and depth == 0:
        a.add("medium", f"long command ({lines} lines, {len(cmd)} characters): twinloop checked all of it for the points listed here, press v to read it")
    cmd = mask(cmd)  # sed scripts and grep patterns aren't paths or variables
    if depth == 0:
        a.nested = nested_commands(cmd)
    texts, nesting = scan(cmd)
    pieces = [_clean_argv(argv_of(t)) for t in texts]
    if nesting:
        a.add("medium", f"runs commands inside other commands ({', '.join(nesting[:3])})")
    if depth < 3:  # look inside substitutions too
        for inner in re.findall(r"\$\(([^()]*)\)|`([^`]*)`|[<>]\(([^()]*)\)", cmd):
            text = next((x for x in inner if x), "")
            if text.strip():
                _bash(text, root, a, depth + 1, boxed)
    for target in re.findall(r"(?<![<>&\d])>{1,2}\s*([^\s;&|]+)", cmd):
        if target.startswith("&") or target in ("/dev/null", "/dev/stderr", "/dev/stdout"):
            continue
        if not is_inside(target, root):
            tmp = in_tmp(target, root)
            a.add("medium" if tmp else "high", f"writes outside the project: {_short(target)}",
                  host=not (tmp and boxed))
        elif CopyBack.protected(target.strip("\"'")):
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
    for orig in pieces:
        found: list[str] = []
        argv = unwrap(list(orig), found)
        prefix = orig[:len(orig) - len(argv)] if argv else orig
        if any(Path(x).name in ROOT for x in prefix) or (orig and Path(orig[0]).name in ROOT):
            a.add("high", f"runs as root ({' '.join(prefix[:2]) or orig[0]})", host=True)
        for f in found:
            if f.startswith("sets "):
                a.add("high", f"{f}, which can make programs load other code", host=True)
        if not argv:
            continue
        nest = [f for f in nested_in(list(orig)) if not f.startswith("sets ")]
        if nest:
            a.add("medium", f"runs commands inside other commands ({', '.join(nest[:3])})")
        prog = Path(argv[0]).name
        args = argv[1:]
        line = " ".join(argv)
        if prog in ROOT:  # bare `sudo` etc.
            a.add("high", f"runs as root ({prog})", host=True)
        if not (prog in KNOWN or prog in SYSTEM or prog in NETWORK or prog in CONTAINERS or prog in HOST_ONLY
                or prog in RUNS_CODE or prog in DELETE or prog in MOVE or prog in PERMS or INTERP_RE.match(prog)
                or prog in ("kill", "pkill", "killall") or prog in SHELL_C):
            a.add("medium", f"runs {_short(prog, 30)}, which twinloop doesn't recognise")
        if prog in SYSTEM:
            a.add("high", f"changes the system ({prog})", host=True)
        if prog in NETWORK:
            local = boxed and prog in ("curl", "wget", "http", "https") and only_localhost(args)
            a.add("medium", f"uses the network ({prog})", host=not local)
        if prog in CONTAINERS:
            a.add("medium", f"talks to {prog}, which the sandbox can't reach", host=True)
        if prog in HOST_ONLY:
            a.add("medium", f"needs your desktop session ({prog})", host=True)
        if prog == "git" and args:
            gargs = list(args)
            while gargs and gargs[0].startswith("-"):
                opt = gargs.pop(0)
                if opt == "-c" or opt.startswith("--config-env"):
                    a.add("high", "git -c can make git run programs", host=True)
                if opt in ("-c", "-C", "--git-dir", "--work-tree", "--namespace", "--exec-path") and gargs:
                    gargs.pop(0)
            args = gargs or [""]
            sub = args[0]
            flags = [x for x in args[1:] if x.startswith("-")]
            destructive = (
                (sub == "clean" and any("f" in x.lstrip("-") or x == "--force" for x in flags))
                or (sub == "reflog" and args[1:2] in (["expire"], ["delete"]))
                or (sub == "branch" and any(x in ("-D", "--delete", "-d", "-M", "-C", "--force", "-f") for x in flags))
                or (sub == "update-ref" and "-d" in flags) or sub in ("filter-branch", "filter-repo", "prune", "gc")
                or (sub == "stash" and args[1:2] in (["drop"], ["clear"]))
                or (sub in ("checkout", "switch") and any(x in ("-f", "--force", "--discard-changes") for x in flags))
            )
            if destructive:
                a.add("high", f"can destroy work or history (git {' '.join(args[:3])})", host=True)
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
        if prog in ("find", "fd", "fdfind") and any(x in ("-delete", "--delete") for x in args):
            roots = [x for x in args if not x.startswith("-")][:1] or ["."]
            a.add("medium", f"deletes everything it finds ({prog} -delete) under {_short(roots[0])}", host=True)
        if prog == "rsync" and any(x.startswith("--delete") or x.startswith("--remove-source") for x in args):
            a.add("high", "deletes files that aren't in the source (rsync --delete)", host=True)
        if prog in DELETE:
            targets = [t for t in _paths_in(argv) if not (boxed and in_tmp(t, root))]
            recursive = any(x.startswith("-") and ("r" in x.lower() or x == "--recursive") for x in args)
            outside = [t for t in targets if not is_inside(t, root)]
            wide = [t for t in targets if t in ("/", "~", "*", ".", "..", "$HOME", "/*", "~/*") or t.endswith("/*")]
            if outside or wide:
                a.add("high", f"deletes {'recursively ' if recursive else ''}outside the project or widely: "
                              f"{_short(' '.join(outside or wide))}", host=True)
            else:
                # In the sandbox these reach the project too, but :undo restores
                # them, and more than MAX_DELETES files are never deleted.
                a.add("medium" if recursive else "low",
                      f"deletes {'folders' if recursive else 'files'}: {_short(' '.join(targets)) or '?'}",
                      host=any(CopyBack.protected(t) for t in targets))  # kept out of the sandbox's changes
        if prog in MOVE:
            dest = _paths_in(argv)[-1:] or []
            if dest and not is_inside(dest[0], root):
                tmp = in_tmp(dest[0], root)
                a.add("medium" if tmp else "high", f"{prog} to outside the project: {_short(dest[0])}",
                      host=not (tmp and boxed))
            # The sandbox drops what arrives there, but a moved file would be
            # gone from its old place. (-t DIR: the folder comes first.)
            named = [t for x in args for t in x.split("=") if CopyBack.protected(t)]
            if named and (prog == "mv" or (dest and dest[0] in named) or any(x.startswith(("-t", "--t")) for x in args)):
                a.add("medium", f"{prog} to or from a protected file: {_short(named[0])}", host=True)
        if prog in PERMS:
            targets = [t for t in _paths_in(argv)[1:] if not (boxed and in_tmp(t, root))]
            if any(not is_inside(t, root) for t in targets):
                a.add("high", f"changes permissions outside the project ({prog})", host=True)
            elif any(x.startswith("-") and ("R" in x or x == "--recursive") for x in args):
                wide = any(t in (".", "*", "./", "..") for t in targets)
                a.add("high" if wide else "medium", f"changes permissions recursively ({prog} -R)", host=wide)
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
            if boxed and in_tmp(t, root):
                continue
            if t.startswith(("~", "/", "..")) and not is_inside(t, root) and prog not in DELETE | MOVE | PERMS:
                if any(s in t for s in (".ssh", ".gnupg", ".aws", ".config", ".netrc", ".claude", "id_rsa", "id_ed25519",
                                        ".kube", ".docker", "keyring", "token", "secret", "password", ".env")):
                    a.add("high", f"touches a secret-looking path: {_short(t)}", host=True)
                    break
                if not (t in SYSTEM_FILES or in_tmp(t, root)):
                    a.add("medium", f"uses files outside the project ({_short(t)})", host=True)
                    break
        if not boxed and prog not in ("echo", "printf", "ls"):  # sandboxed, they look empty
            secret = next((x for t in argv[1:] for x in re.split(r"[=@:,]", t) if is_secret_name(Path(x).name)), None)
            if secret and prog in NETWORK:
                a.add("high", f"could send a file with passwords or keys over the network: {_short(secret)}", host=True)
            elif secret:
                a.add("medium", f"uses a file that may hold passwords or keys: {_short(secret)}")
        # look inside nested commands too (sh -c "...", xargs cmd, find -exec cmd)
        inner = inner_command(list(orig))
        if inner and depth < 3:
            _bash(inner, root, a, depth + 1, boxed)
