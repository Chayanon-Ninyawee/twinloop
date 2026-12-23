"""Reading a shell command the way bash would, well enough to see what it
runs: top-level pieces, and every way a command can run another command.

Used by risk.py for the approval summary and for the "split it" rule. It
errs towards finding nesting: a false "nested" only sends a command back to
be split; a missed one could hide what you approve.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

RESERVED = {"if", "then", "elif", "else", "fi", "for", "while", "until", "do", "done", "case", "esac",
            "function", "coproc", "select", "time", "trap", "!", "[[", "]]"}
# Variables that make programs load or run other code.
INJECT_VARS = {"BASH_ENV", "ENV", "LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT", "PROMPT_COMMAND", "PYTHONSTARTUP",
               "PYTHONPATH", "PYTHONHOME", "NODE_OPTIONS", "NODE_PATH", "PERL5OPT", "PERL5LIB", "RUBYOPT", "RUBYLIB",
               "GIT_SSH", "GIT_SSH_COMMAND", "GIT_EXTERNAL_DIFF", "GIT_PAGER", "GIT_EDITOR", "GIT_ASKPASS",
               "GIT_CONFIG", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_PARAMETERS", "GIT_DIR", "GIT_EXEC_PATH", "PAGER",
               "EDITOR", "VISUAL", "SHELLOPTS", "BASHOPTS", "IFS", "PS4", "LESSOPEN", "LESSCLOSE", "MANPAGER",
               "SUDO_ASKPASS", "SSH_ASKPASS", "DYLD_INSERT_LIBRARIES", "JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS"}
INJECT_PREFIXES = ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_", "LD_", "BASH_FUNC_")

# Programs that just run the rest of the line (after their own options).
WRAPPERS = {"env", "timeout", "nice", "nohup", "stdbuf", "time", "command", "builtin", "exec", "ionice", "chrt",
            "taskset", "setsid", "unbuffer", "flock", "sudo", "doas", "run0", "pkexec", "caffeinate", "systemd-run",
            "chronic", "ts", "xvfb-run", "dbus-run-session", "firejail", "proot", "fakeroot", "strace", "ltrace",
            "valgrind", "perf", "gdb", "nsenter", "unshare", "chroot", "watch", "entr", "script", "busybox"}
# Options of those that take a value as the next word.
VALUE_OPTS = {
    "env": {"-u", "--unset", "-C", "--chdir", "-S", "--split-string"},
    "timeout": {"-s", "--signal", "-k", "--kill-after"},
    "nice": {"-n", "--adjustment"}, "ionice": {"-c", "-n", "-p", "-t"}, "chrt": {"-p"},
    "sudo": {"-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-U", "-R"}, "doas": {"-u", "-C"},
    "run0": {"-u", "--user", "-D", "--chdir"}, "flock": {"-w", "--timeout", "-E", "--conflict-exit-code"},
    "systemd-run": {"-u", "--unit", "-p", "--property", "--slice", "-E", "--setenv"},
    "strace": {"-o", "-e", "-p", "-s", "-u"}, "ltrace": {"-o", "-e", "-p", "-s", "-u"}, "watch": {"-n", "--interval"},
    "stdbuf": set(), "taskset": set(), "perf": {"-o", "-e"}, "gdb": {"-ex", "-x"},
}
# Positional words before the command (timeout DURATION cmd, flock FILE cmd).
POSITIONAL = {"timeout": 1, "flock": 1, "taskset": 1, "chrt": 1}
# Launchers whose subcommand runs a program: uv run X, npx X ...
LAUNCHERS = {"uv": ("run", "tool"), "uvx": (None,), "npx": (None,), "pnpm": ("exec", "dlx"),
             "yarn": ("exec", "dlx"), "poetry": ("run",), "pipx": ("run",), "bundle": ("exec",),
             "pdm": ("run",), "hatch": ("run",), "rye": ("run",), "conda": ("run",), "mamba": ("run",),
             "pixi": ("run", "exec"), "bunx": (None,), "deno": ("run",), "nix": ("shell", "run"), "devbox": ("run",)}
LAUNCHER_VALUE_OPTS = {"--with", "-w", "--python", "-p", "--from", "--package", "-n", "--name", "-e", "--env-file",
                       "--project", "--directory", "--group", "--extra", "-c", "--command"}

SHELL_C = {"sh", "bash", "zsh", "dash", "ksh", "mksh", "fish", "ash", "busybox", "yash", "tcsh", "csh"}
INTERP = re.compile(r"^(?:python[\d.]*|pypy[\d.]*|perl[\d.]*|ruby[\d.]*|node|nodejs|php[\d.]*|lua[\d.]*|luajit|"
                    r"tclsh|wish|Rscript|julia|osascript|pwsh|powershell)$")
CODE_RUNS_CMD = re.compile(r"\b(?:os\.system|os\.popen|os\.exec\w*|os\.spawn\w*|subprocess|pty\.spawn|system\s*\(|"
                           r"exec\s*\(|spawn|popen|child_process|execSync|Runtime\.getRuntime|IO\.popen|`|%x)")
AWK = {"awk", "gawk", "mawk", "nawk", "busybox-awk"}
RUNS_A_COMMAND = {"xargs", "parallel", "eval", "source", ".", "ssh", "su", "at", "batch", "flatpak-spawn",
                  "bwrap", "dbus-launch", "tmux", "screen", "expect", "sg", "newgrp", "fc"}
SEPARATORS = re.compile(r"\|\||&&|;;|[;&|\n]")


def scan(cmd: str) -> tuple[list[str], list[str]]:
    """(top-level pieces as text, nesting found). Quotes and backslashes are
    honoured: $(...) and backticks count inside double quotes, not inside
    single quotes."""
    pieces: list[str] = []
    found: list[str] = []
    cur: list[str] = []
    i, n = 0, len(cmd)
    single = double = False
    at_start = True  # at a command position

    def push() -> None:
        text = "".join(cur).strip()
        if text:
            pieces.append(text)
        cur.clear()

    while i < n:
        c = cmd[i]
        nxt = cmd[i + 1] if i + 1 < n else ""
        if single:
            cur.append(c)
            if c == "'":
                single = False
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            cur.append(cmd[i:i + 2])
            i += 2
            at_start = False
            continue
        if double:
            cur.append(c)
            if c == '"':
                double = False
            elif c == "$" and nxt == "(":
                found.append("$(...)")
            elif c == "`":
                found.append("backticks")
            i += 1
            continue
        if c == "'":
            single = True
            cur.append(c)
            at_start = False
            i += 1
            continue
        if c == '"':
            double = True
            cur.append(c)
            at_start = False
            i += 1
            continue
        if c == "$" and nxt == "(":
            found.append("$(...)")
        elif c == "`":
            found.append("backticks")
        elif c in "<>" and nxt == "(":
            found.append("<(...)")
        elif c == "(" and at_start:
            found.append("( subshell )")
        elif c == "(" and nxt == ")":
            found.append("function definition")
        elif c == "{" and at_start and (nxt.isspace() or nxt == ""):
            found.append("{ group }")
        m = SEPARATORS.match(cmd, i)
        if m:
            push()
            i = m.end()
            at_start = True
            continue
        if c.isspace():
            cur.append(c)
            i += 1
            continue
        if at_start:
            word = re.match(r"[^\s;&|()<>]+", cmd[i:])
            if word and word.group(0) in RESERVED:
                found.append(f"{word.group(0)} (shell syntax)")
            if word and "=" in word.group(0) and re.match(r"[A-Za-z_]\w*=", word.group(0)):
                pass  # an assignment: still at command position
            else:
                at_start = False
        cur.append(c)
        i += 1
    push()
    return pieces, list(dict.fromkeys(found))


def argv_of(piece: str) -> list[str]:
    try:
        return shlex.split(piece, comments=False)
    except ValueError:
        return piece.split()


def unwrap(argv: list[str], found: list[str] | None = None) -> list[str]:
    """Strip assignments, wrappers and launchers to reach the program that
    actually runs. Notes code-loading variables in `found`."""
    found = found if found is not None else []
    for _ in range(8):
        while argv and re.match(r"[A-Za-z_]\w*=", argv[0]):
            name = argv[0].split("=", 1)[0]
            if name in INJECT_VARS or name.startswith(INJECT_PREFIXES):
                found.append(f"sets {name}")
            argv = argv[1:]
        if not argv:
            return argv
        prog = Path(argv[0]).name
        if prog in WRAPPERS:
            rest = argv[1:]
            vals = VALUE_OPTS.get(prog, set())
            while rest and rest[0].startswith("-") and rest[0] != "--":
                opt = rest.pop(0)
                if prog == "env" and (opt in ("-S", "--split-string") or opt.startswith(("-S", "--split-string="))):
                    s = opt.split("=", 1)[1] if "=" in opt else (opt[2:] if len(opt) > 2 and not opt.startswith("--")
                                                                 else (rest.pop(0) if rest else ""))
                    rest = argv_of(s) + rest
                    found.append("env -S")
                    break
                if opt in vals and "=" not in opt and rest:
                    rest.pop(0)
            if rest and rest[0] == "--":
                rest = rest[1:]
            if prog == "env":
                while rest and re.match(r"[A-Za-z_]\w*=", rest[0]):
                    name = rest[0].split("=", 1)[0]
                    if name in INJECT_VARS or name.startswith(INJECT_PREFIXES):
                        found.append(f"sets {name}")
                    rest = rest[1:]
            rest = rest[POSITIONAL.get(prog, 0):]
            if prog == "busybox" and rest and Path(rest[0]).name in SHELL_C:
                pass
            argv = rest
            continue
        if prog in LAUNCHERS:
            subs = LAUNCHERS[prog]
            rest = argv[1:]
            while rest and rest[0].startswith("-"):
                opt = rest.pop(0)
                if opt in LAUNCHER_VALUE_OPTS and rest:
                    rest.pop(0)
            if None in subs:
                argv = rest
                continue
            if rest and rest[0] in subs:
                rest = rest[1:]
                if prog == "uv" and rest[:1] == ["run"]:  # uv tool run
                    rest = rest[1:]
                while rest and rest[0].startswith("-"):
                    opt = rest.pop(0)
                    if opt in LAUNCHER_VALUE_OPTS and rest:
                        rest.pop(0)
                if rest and rest[0] == "--":
                    rest = rest[1:]
                argv = rest
                continue
        return argv
    return argv


def nested_in(argv: list[str]) -> list[str]:
    """How one command (argv) runs other commands."""
    found: list[str] = []
    if argv and "{" in argv[0] and ("," in argv[0] or ".." in argv[0]):
        found.append("brace expansion builds the command")
    argv = unwrap(argv, found)
    if not argv:
        return found
    prog = Path(argv[0]).name
    args = argv[1:]
    if prog in SHELL_C:
        if any(x == "-c" or re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", x) for x in args) or not args:
            found.append(f"{prog} -c" if args else f"{prog} reading commands")
    elif INTERP.match(prog):
        code = " ".join(args)
        if CODE_RUNS_CMD.search(code):
            found.append(f"{prog} code that runs commands")
    elif prog in AWK:
        prog_text = next((x for x in args if not x.startswith("-")), "")
        if re.search(r"system\s*\(|\|\s*getline|getline\s*<|\"\s*\|\s*|print[^;]*\|", prog_text):
            found.append(f"{prog} running commands")
    elif prog in ("sed", "gsed"):
        script = " ".join(x for x in args if not x.startswith("-") or x.startswith("-e"))
        if re.search(r"(?:^|[;\n{}]|\d)\s*e(?:\s|$|;)|/[gpIiMm0-9]*e[gpIiMm0-9]*(?:\s|$|;)|(?:^|[;\n])\s*w\s", script):
            found.append("sed e/w command")
    elif prog in ("tar", "bsdtar", "gtar"):
        if any(re.match(r"--(?:to-command|use-compress-program|checkpoint-action|info-script|new-volume-script|rsh-command)", x)
               or x in ("-I", "-F") for x in args):
            found.append("tar runs a program")
    elif prog == "git":
        if any(x == "-c" or x.startswith("--config-env") for x in args):
            found.append("git -c (can make git run programs)")
        if any(x in ("--exec", "-x") or x.startswith("--exec=") for x in args) and "rebase" in args:
            found.append("git rebase --exec")
        if ("submodule" in args and "foreach" in args) or ("bisect" in args and "run" in args):
            found.append("git runs a command")
    elif prog in ("less", "more", "man"):
        if any(x.startswith("+") and "!" in x for x in args):
            found.append(f"{prog} +!")
    elif prog in ("vim", "vi", "nvim", "ex", "view", "emacs", "nano"):
        if any(x in ("-c", "--cmd", "-S", "--eval", "-x") or x.startswith("+") for x in args):
            found.append(f"{prog} runs editor commands")
    elif prog in ("find", "fd", "fdfind"):
        if any(x in ("-exec", "-execdir", "-ok", "-okdir", "-x", "--exec", "-X", "--exec-batch") for x in args):
            found.append(f"{prog} -exec")
    elif prog in RUNS_A_COMMAND:
        found.append(prog)
    elif prog in ("make", "gmake") and any(x.startswith("SHELL=") or x.startswith(".SHELLFLAGS") for x in args):
        found.append("make SHELL=")
    return found


def nested_commands(cmd: str) -> list[str]:
    pieces, found = scan(cmd)
    for piece in pieces:
        found += nested_in(argv_of(piece))
    return list(dict.fromkeys(found))


def inner_command(argv: list[str]) -> str | None:
    """The command a command runs, when it's a plain string we can analyse
    (sh -c '...', xargs cmd, find -exec cmd, env -S '...')."""
    argv = unwrap(argv)
    if not argv:
        return None
    prog, args = Path(argv[0]).name, argv[1:]
    if prog in SHELL_C:
        for i, x in enumerate(args):
            if x == "-c" or re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", x):
                return args[i + 1] if i + 1 < len(args) else None
    if prog in ("xargs", "parallel", "eval", "ssh", "su", "nohup"):
        rest = [x for x in args if not x.startswith("-")]
        if prog == "ssh" and rest:
            rest = rest[1:]
        return " ".join(shlex.quote(x) for x in rest) if rest else None
    if prog in ("find", "fd", "fdfind"):
        for i, x in enumerate(args):
            if x in ("-exec", "-execdir", "-ok", "-okdir", "-x", "--exec", "-X", "--exec-batch"):
                rest = []
                for y in args[i + 1:]:
                    if y in (";", "+", "\\;"):
                        break
                    rest.append(y)
                return " ".join(shlex.quote(x) for x in rest) if rest else None
    return None
