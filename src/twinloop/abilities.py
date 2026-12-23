"""What the agent can do without asking, what asks first, and what never runs
(`:perms`).

Each line comes with example actions, and the real policy says which group
they belong in (`PermissionGate.preview`). So the list follows your settings
and this project, and can't promise something the gate doesn't do.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from twinloop.policy import OUTSIDE_PREFIX, Decision, Verdict

EXAMPLE = "twinloop-example"  # a name no rule of yours is likely to be about
Examples = tuple[tuple[str, dict[str, Any]], ...]


@dataclass(frozen=True)
class Ability:
    text: str
    examples: Examples = ()
    verdict: Verdict | None = None  # when no example is needed, or none can tell
    outside: bool = False  # of little use inside the sandbox


def _sh(*commands: str) -> Examples:
    return tuple(("Bash", {"command": c}) for c in commands)


def _write(*paths: str) -> Examples:
    return tuple(("Write", {"file_path": p, "content": "x"}) for p in paths)


def _get(url: str) -> Examples:
    return (("WebFetch", {"url": url}),)


def abilities(rules: Any, project: Path) -> list[Ability]:
    here = f"{project}/{EXAMPLE}"
    out = [
        Ability("read and search the project's files", (("Read", {"file_path": f"{here}.txt"}),)),
        Ability("create and edit ordinary project files (:diff shows it, :undo reverts it)", _write(f"{here}.txt")),
        Ability("look around with ls, cat, grep, git status, git diff ...", _sh("ls", "git status")),
        Ability("build, test, run scripts, and move or delete project files",
                _sh(f"python3 {EXAMPLE}.py", f"mv {EXAMPLE}.txt {EXAMPLE}2.txt", f"rm {EXAMPLE}.txt")),
        Ability("install packages from PyPI (uv) and npm", _sh(f"uv pip install {EXAMPLE}")),
        Ability("commit to git, and start a new branch",
                _sh(f'git add {EXAMPLE}.txt && git commit -m "x"', f"git switch -c {EXAMPLE}")),
        Ability("open known documentation sites" + (", and the sites you trust" if rules.sites else ""),
                _get("https://docs.python.org/3/")),
    ]
    if rules.memory:
        out.append(Ability("keep its own memory notes (:memory shows them)", _write(f"{rules.memory[0]}/pages/{EXAMPLE}.md")))
    return out + [
        Ability("read files outside the project", (("Read", {"file_path": f"/{EXAMPLE}.txt"}),)),
        Ability("change files outside the project", _write(f"/{EXAMPLE}.txt")),
        Ability("open files that may hold passwords or keys (.env, *.pem ...)",  # only existing files count as such
                verdict=Verdict.ASK if rules.secrets == "hide" else Verdict.ALLOW),
        Ability("run a command outside the sandbox, where it has full access to your computer",
                _sh(f"{OUTSIDE_PREFIX} python3 {EXAMPLE}.py"), outside=True),
        Ability("use the network from a command, git push and pull included",
                _sh("git push", "git pull", "curl https://example.com"), outside=True),
        Ability("change git history or settings in other ways (reset, rebase, config ...)",
                _sh("git reset --hard", "git rebase main", "git config a.b c"), outside=True),
        Ability("change the system or who can get in (sudo, services, SSH, firewall)",
                _sh("sudo true", "systemctl restart sshd"), outside=True),
        Ability("change files that make other programs run things (.git, .envrc, .claude, .vscode ...), every time",
                _write(*(f"{project}/{p}" for p in (".git/config", ".envrc", ".claude/settings.json", ".vscode/tasks.json")))),
        Ability("change tool and hook folders (.venv, node_modules, .husky ...)", _write(f"{project}/.husky/{EXAMPLE}")),
        Ability("open any other web page", _get(f"https://{EXAMPLE}.com/")),
        Ability("search the web", (("WebSearch", {"query": "x"}),)),
        Ability("touch your Claude login, whatever the settings say", verdict=Verdict.DENY),
    ]


def box_abilities(rules: Any, project: Path) -> list[Ability]:
    """The same with --box."""
    here = f"{project}/{EXAMPLE}"
    out = [
        Ability("read, create, edit, move and delete anything in the box, its copy of the project",
                (("Read", {"file_path": f"{here}.txt"}), *_write(f"{here}.txt", f"{project}/.envrc", f"{project}/.vscode/tasks.json"),
                 *_sh(f"rm -rf {EXAMPLE}"))),
        Ability("run any command there: build, test, scripts, servers", _sh(f"python3 {EXAMPLE}.py", "make")),
        Ability("use git there in every way: commit, reset, rebase, hooks", _sh('git commit -qm "x"', "git reset --hard", "git config a.b c")),
        Ability("install packages from PyPI (uv) and npm into the box", _sh(f"uv pip install {EXAMPLE}")),
        Ability("bring ordinary files and new commits to your project when the task ends (:diff, :undo)", verdict=Verdict.ALLOW),
        Ability("open known documentation sites" + (", and the sites you trust" if rules.sites else ""),
                _get("https://docs.python.org/3/")),
    ]
    if rules.memory:
        out.append(Ability("keep its own memory notes (:memory shows them)", _write(f"{rules.memory[0]}/pages/{EXAMPLE}.md")))
    return out + [
        Ability("bring out files that run by themselves (.envrc, .vscode, .claude, hooks), look like secrets, or many "
                "deletions: they wait for you in :waiting, and nothing stops for it", verdict=Verdict.ASK),
        Ability("read files outside the project, your .env and other secret files included", (("Read", {"file_path": f"/{EXAMPLE}.txt"}),)),
        Ability("change files outside the project", _write(f"/{EXAMPLE}.txt")),
        Ability("run a command on your computer itself, git push included", _sh(f"{OUTSIDE_PREFIX} git push")),
        Ability("open any other web page", _get(f"https://{EXAMPLE}.com/")),
        Ability("search the web", (("WebSearch", {"query": "x"}),)),
        Ability("rewrite commits you already have", verdict=Verdict.DENY),
        Ability("touch your Claude login, whatever the settings say", verdict=Verdict.DENY),
    ]


STRICT = (Verdict.ALLOW, Verdict.ASK, Verdict.DENY)


def grouped(rules: Any, project: Path,
            preview: Callable[[str, dict[str, Any]], tuple[Decision, str | None]], box: bool = False) -> tuple[dict[Verdict, list[str]], list[str]]:
    """The lines of each group, and why this project is stricter than usual
    (a line ending in [1] is about the first reason). If the examples of a
    line differ, the strictest answer counts."""
    out: dict[Verdict, list[str]] = {v: [] for v in STRICT}
    reasons: list[str] = []
    for a in box_abilities(rules, project) if box else abilities(rules, project):
        if a.verdict is not None:
            out[a.verdict].append(a.text)
            continue
        found = [preview(tool, inp) for tool, inp in a.examples]
        d, why = max(found, key=lambda f: STRICT.index(f[0].verdict))
        text = a.text
        if why:
            if why not in reasons:
                reasons.append(why)
            text += f" [{reasons.index(why) + 1}]"
        elif d.verdict is Verdict.ALLOW and d.sandbox and not box:
            text += " (only in the sandbox, where it can't do much)" if a.outside else " (sandboxed)"
        out[d.verdict].append(text)
    return out, reasons
