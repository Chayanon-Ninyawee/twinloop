"""What the agent can do without asking, what asks first, and what never runs
(`:access`): abilities() without a box, doors() with one.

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


def _sh(*commands: str) -> Examples:
    return tuple(("Bash", {"command": c}) for c in commands)


def _write(*paths: str) -> Examples:
    return tuple(("Write", {"file_path": p, "content": "x"}) for p in paths)


def _get(url: str) -> Examples:
    return (("WebFetch", {"url": url}),)


def abilities(rules: Any, project: Path) -> list[Ability]:
    """Without a box (--no-box): your real files and your real computer."""
    here = f"{project}/{EXAMPLE}"
    out = [
        Ability("read and search the project's files", (("Read", {"file_path": f"{here}.txt"}),)),
        Ability("look around in it with ls, cat, grep ...", _sh("ls")),
        Ability("look at git's state and history (git status, diff, log)", _sh("git status")),
        Ability("open known documentation sites" + (f", and the sites you trust: {', '.join(rules.sites)}" if rules.sites else ""),
                _get("https://docs.python.org/3/")),
    ]
    if rules.memory:
        out.append(Ability("keep its own memory notes (:memory shows them)", _write(f"{rules.memory[0]}/pages/{EXAMPLE}.md")))
    return out + [
        Ability("read files outside the project", (("Read", {"file_path": f"/{EXAMPLE}.txt"}),)),
        Ability("open files that may hold passwords or keys (.env, *.pem ...)",  # only existing files count as such
                verdict=Verdict.ASK if rules.secrets == "hide" else Verdict.ALLOW),
        Ability("create or change any file, in the project or outside it", _write(f"{here}.txt", f"/{EXAMPLE}.txt")),
        Ability("change files that make other programs run things (.git, .envrc, .claude, .vscode ...), asked every time",
                _write(*(f"{project}/{p}" for p in (".git/config", ".envrc", ".claude/settings.json", ".vscode/tasks.json")))),
        Ability("run any other command, with full access to your computer, your logins and the network: scripts, builds, "
                "installs, deleting, git commit and push, sudo ...",
                _sh(f"python3 {EXAMPLE}.py", f"rm {EXAMPLE}.txt", f"uv pip install {EXAMPLE}", f'git add {EXAMPLE}.txt && git commit -m "x"',
                    "git push", "curl https://example.com", "sudo true")),
        Ability("open any other web page: its address can carry data out", _get(f"https://{EXAMPLE}.com/")),
        Ability("search the web: its text can carry data out", (("WebSearch", {"query": "x"}),)),
        Ability("touch your Claude login, whatever the settings say", verdict=Verdict.DENY),
    ]


def doors(rules: Any, project: Path, protected: tuple[str, ...] = ()) -> list[Ability]:
    """What leaves the box or comes into it (`:access`). Inside it nothing asks.
    protected: the branches you protect ([git] protected)."""
    from twinloop import commanddoor

    names = ", ".join(protected)
    kept = [Ability(f"a push to a branch you protect ({names}): the question says so", _sh(*(f"{OUTSIDE_PREFIX} git push origin {n}" for n in protected))),
            Ability(f"commits on the branches you protect ({names}): they stay in the box, and the branch is never moved or made "
                    "(:config: protected under [git])", verdict=Verdict.DENY)] if protected else []
    return [
        *(Ability(f"exactly this command on your computer, from your home folder: {c}", _sh(f"{OUTSIDE_PREFIX} {c}"))
          for c in commanddoor.listed(project)),
        Ability("ordinary files and new commits go to your project when the task ends (:diff, :undo)", verdict=Verdict.ALLOW),
        Ability("packages from PyPI (uv) and npm, for the box only", _sh(f"uv pip install {EXAMPLE}")),
        Ability("known documentation sites" + (f", and the sites you trust: {', '.join(rules.sites)}" if rules.sites else ""),
                _get("https://docs.python.org/3/")),
        Ability("files that run by themselves (.envrc, .vscode, .claude, hooks), that look like secrets, or many deletions: they "
                "wait in :waiting, and nothing stops for it", verdict=Verdict.ASK),
        Ability("a plain git push, every time: you see the commits and files, and twinloop sends exactly those", _sh(f"{OUTSIDE_PREFIX} git push")),
        Ability("any other command on your computer itself: full access", _sh(f"{OUTSIDE_PREFIX} {EXAMPLE}")),
        Ability("any other web page: its address can carry data out", _get(f"https://{EXAMPLE}.com/")),
        Ability("a web search: its text can carry data out", (("WebSearch", {"query": "x"}),)),
        Ability("other files and folders on your computer", verdict=Verdict.DENY),
        Ability("rewriting commits you already have", verdict=Verdict.DENY),
        *kept,
        Ability("your Claude login, whatever the settings say", verdict=Verdict.DENY),
    ]


STRICT = (Verdict.ALLOW, Verdict.ASK, Verdict.DENY)


def grouped(rules: Any, project: Path,
            preview: Callable[[str, dict[str, Any]], tuple[Decision, str | None]],
            lines: list[Ability] | None = None) -> tuple[dict[Verdict, list[str]], list[str]]:
    """The lines of each group, and why this project is stricter than usual
    (a line ending in [1] is about the first reason). If the examples of a
    line differ, the strictest answer counts."""
    out: dict[Verdict, list[str]] = {v: [] for v in STRICT}
    reasons: list[str] = []
    for a in abilities(rules, project) if lines is None else lines:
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
        out[d.verdict].append(text)
    return out, reasons
