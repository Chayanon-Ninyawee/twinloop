"""PermissionGate: the single choke point every engine must call before a tool
runs. Policy -> (maybe) human approval -> final allow/deny. Fails closed.
"""

from __future__ import annotations

import asyncio
import dataclasses
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from twinloop.events import Answer, ApprovalNeeded, Event
from twinloop.log import EventLog
from twinloop.policy import EDIT_TOOLS, OUTSIDE_PREFIX, Decision, Verdict, _edit_paths, decide
from twinloop.undo import EditBackup

Emit = Callable[[Event], Awaitable[None]]
Policy = Callable[[str, dict[str, Any], Path], Decision]


# Told to the agent when nobody answers, so it keeps going instead of stalling.
NO_ANSWER = ("no answer from the user within {seconds}s (they may be away), so this action was not run. "
             "Do not retry it now. Continue with the parts of the task that don't need it, and at the end "
             "list the actions that still need the user's approval.")
# The same while the user is away (:away): denied at once.
AWAY = ("Not run: this needs the user's approval and they are away. It's on a list they will see when they are back. "
        "Do not retry it, and do not look for another way to do the same thing. Continue with the parts of the task "
        "that don't need it, and at the end list the actions that still need the user's approval. Once the user is "
        "back and says to go on, you can ask again.")
_GONE = Answer(False)  # compared by identity: the user went away while it was waiting


@dataclass
class Missed:
    """An action that was denied because you were away."""

    tool: str
    input: dict[str, Any]
    reason: str
    risk: str
    times: int = 1


@dataclass(frozen=True)
class GateResult:
    allowed: bool
    reason: str
    sandbox: bool = False  # run it with gate.runnable_input(), never as-is
    reviewed: bool = False  # you approved this very action (not "this session")


def _sandbox_available() -> bool:
    from twinloop import sandbox

    return sandbox.available()


# Shown to the agent (not the user) when a long command is sent back.
SPLIT_MESSAGE = (
    "Not run, and the user was not asked: this command needs approval and {why}, which is too long to "
    "review at a glance. Run it again as separate short commands, one step per call, each on one line. "
    "Read-only steps then run without approval. Don't move the same "
    "logic into a script file to run it in one go."
)

# Sent back instead of asking about `git mv` / `git rm` (risk.instead_of_git).
USE_PLAIN_MV = (
    "Not run, and the user was not asked: use plain `mv` or `rm` instead, which run in the sandbox without "
    "approval and can be undone, and then `git add` the old and new paths. Git records it the same way."
)

# After this many approval prompts in one task, the next one is sent back
# once. It never blocks an action for good: what's still needed asks.
PROMPTS_BEFORE_NUDGE = 3
NUDGE = (
    "Not run yet, and the user was not asked: this task has asked for approval {n} times since the last "
    "reminder, and people stop reading prompts that come too often. First do everything that needs no approval, and "
    "check whether this action is really needed. If it is, run it again and the user will be asked."
)

# Each `v` in an approval gives you this long to read, up to MAX_READING in
# all. No answer still denies. Engines must wait at least that long.
READING = 300.0
MAX_READING = 1800.0

# You said yes to code that changed while you were reading it.
CHANGED_MEANWHILE = (
    "Not run: the user said yes, but files this command could run changed after they were shown the changes ({files}). "
    "Wait until your other commands and edits are finished, then run it again: the user will see the new changes."
)

# While a goal is worked on (goal.py).
AFTER_THE_GOAL = (
    "Not now: this would run outside the box, and unfinished work stays in the box until the goal's check passes. Do not retry "
    "it, and do not look for another way to do the same thing. Go on without it; the user gets a list of what's left at the end."
)

# For every engine's system prompt: fewer, shorter approvals.
AGENT_GUIDANCE = (
    "You are running inside twinloop, a harness where a human approves shell commands, network calls "
    "and edits that aren't known to be safe. Ordinary edits inside the project with your edit tools run "
    "without approval, and the user can review and undo them. Keep shell commands short and simple: one step per "
    "call, one line, no long chains with && or ;, no heredocs or multi-line scripts. Read-only commands "
    "(ls, cat, grep, rg, find, git status/diff/log, ...) run without approval, so prefer them, and "
    "use separate calls instead of combining them with commands that change things. Don't nest commands "
    "($(...), backticks, sh -c, xargs, find -exec): run the inner command first and use its output in "
    "the next call. Long or nested commands that need approval are sent back to you to split. "
    "Commands that need nothing outside the project run in a sandbox without approval: no network, "
    "an empty home folder, and changes to .git or to settings like .envrc, .vscode and .claude are not kept "
    "(change those settings with your edit tools: the user is asked). That includes deleting and renaming project "
    "files (use mv and rm, not git mv and git rm). The sandbox has its own /tmp, kept between your commands "
    "but not visible to your file tools, and its own localhost: to test a server, start it and call it in "
    "the same command. Files that may hold passwords or keys (.env, *.pem ...) look empty there, and reading "
    "one asks the user: work from .env.example or the code where you can. Packages install without approval, for "
    "the sandbox only, with one plain command per call: uv add <names>, uv sync, uv lock, uv pip install <names> or "
    "-r <file>, npm install <names>, npm ci (names from PyPI or npm; no URLs, paths or other indexes). Check that a "
    "package is the real, well-known one before adding it: the user may install it outside the sandbox later. "
    "If a command needs more than that "
    "(network, files outside the project), start it with TWINLOOP_OUTSIDE=1 and the user "
    "will be asked. Work in a loop on your own: change, build, test, fix, until it works, and only then "
    "run what needs an approval, once. To commit, use one call: git add <paths> && git commit -m \"one "
    "line\" (no TWINLOOP_OUTSIDE=1, no other options); it runs without approval unless the repository has "
    "hooks or signing, and so does a new branch (git switch -c <name>). Commit only if the user or the project's instructions want commits; never push "
    "unless asked."
)

# The same while the agent works in a box.
BOX_GUIDANCE = (
    "You are running inside twinloop. You work in a box: a private copy of the project in {project}, without network. "
    "Inside it nothing needs approval: edit, delete, build, test, run scripts and use git as you like, and work in a loop "
    "on your own (change, build, test, fix) until it works. Nothing else of the user's computer is in the box: not their "
    "home folder, and only the programs in /usr and in the tool folders on your PATH. If you need another program or "
    "folder, say so at the end; only the user can add one (:tools add). When the "
    "task ends, twinloop copies your changes and commits to the user's project by itself, so don't try to. Files "
    "that run by themselves on the user's computer (.envrc, .vscode, .claude, git hooks ...) and commits holding them wait "
    "for the user's yes: mention them at the end. New commits only: rewriting commits the user already has isn't taken "
    "over. Files that may hold passwords or keys (.env, *.pem ...) aren't in the box: work from .env.example or the "
    "code. Build output (dist, target, build ...) stays in the box. A server started with & keeps running until the task "
    "ends or the box restarts (installing packages restarts it). Packages install "
    "with one plain command per call: uv add <names>, uv sync, uv lock, uv pip install <names> or -r <file>, npm install "
    "<names>, npm ci (names from PyPI or npm; no URLs, paths or other indexes). Check that a package is the real, "
    "well-known one before adding it. Only what leaves the box asks the user: other web pages than documentation "
    "sites, web search, and commands that start with TWINLOOP_OUTSIDE=1, which run on the user's "
    "real computer (for the network or their login, such as git push). Avoid those unless the task needs them; keep "
    "them short, one step per call. Commit only if the user or the project's instructions want commits; never push unless asked."
)


class PermissionGate:
    def __init__(
        self,
        project_root: Path,
        log: EventLog | None = None,
        *,
        approval_timeout: float = 120.0,
        max_steps: int = 200,
        policy: Policy = decide,
        rules: Any = None,
        sandbox_available: Callable[[], bool] | None = None,
        box: bool = False,
    ):
        self.project_root = project_root.resolve()
        # box.Box: the agent works on a private copy of the project, and
        # workshop.Workshop runs its tools there (boxed.py judges them).
        self.box: Any = None
        self.shop: Any = None
        self.on_box = asyncio.Lock()  # one refresh or bring-out at a time
        self._checked: set[str] = set()  # calls that were judged
        self._ready: list[tuple[str, dict[str, Any], GateResult]] = []  # allowed, not run yet
        self.notes_out: list[str] = []  # memory pages the agent changed in the box, since the task began
        self.notes_refused: list[str] = []
        self.log = log
        self.approval_timeout = approval_timeout
        self.max_steps = max_steps
        self.policy = policy
        self.rules = rules
        self.sandbox_available = sandbox_available or _sandbox_available
        # "Allow for this session" answers; kept across tasks, not across runs
        # of twinloop. Keys come from policy.Decision.remember.
        self.session_allowed: set[str] = set()
        # When the request you allowed was shown: a command lapses once code
        # it could run changes after that (see _lapsed).
        self._allowed_at: dict[str, int] = {}
        self.started_ns = time.time_ns()  # sandboxed changes after this are "this session"
        # Extra system-prompt sections (memory), read when an engine opens a
        # conversation; every engine puts system_prompt() into its prompt.
        self.prompt_sections: list[Any] = []
        # Set by engines that save results too long for the conversation to
        # files: that conversation's folder. The agent may read what's in it.
        self.results_dir: str | None = None
        # :away. Only ever turns "ask" into "deny"; set by the user alone.
        self.away = False
        self.missed: list[Missed] = []
        # While a goal is worked on: the task id all its rounds share, so one
        # :undo takes back everything.
        self.goal: int | None = None
        self.doors: dict[str, int] = {}  # what the task reached outside the box, and how often
        self.start_run()
        if box:
            if why := self._why_no_sandbox():
                raise ValueError(why)  # never quietly without the box
            from twinloop.workshop import Workshop

            self.box = self._make_box()
            self.shop = Workshop(self.box, self.started_ns)

    # -- the box ---------------------------------------------------------------

    def _make_box(self) -> Any:
        from twinloop import sandbox
        from twinloop.box import Box
        from twinloop.githooks import hooks_folder
        from twinloop.homelinks import in_use, on_path, protected_ends

        root = self.project_root
        return Box(root, sandbox.state_dir(create=True),
                   unread=[r for r in getattr(self.rules, "deny", ()) if r.tool in ("Read", "Grep") and r.pattern is not None],
                   kept_folders=[*hooks_folder(root), *in_use(root), *protected_ends(root)],
                   kept_rules=self._edit_rules(), on_path=on_path(root),
                   show_secrets=getattr(self.rules, "secrets", "hide") == "show",
                   notes=next((str(Path(m).relative_to(root)) for m in getattr(self.rules, "memory", ()) if Path(m).is_relative_to(root)),
                              None))

    async def fill_box(self) -> list[str]:
        """Before a task: take in what you changed. Returns the files both of
        you changed (the box keeps the agent's version)."""
        if self.box is None:
            return []
        async with self.on_box, self.shop.shut():
            return await asyncio.to_thread(self._fill)

    def _fill(self) -> list[str]:
        # What must not change can be new since last time (a new link, a hooks folder).
        self._notes_leave()
        self.box = self.shop.copy = self._make_box()
        self.shop.memory = [Path(m) for m in getattr(self.rules, "memory", ())]
        return self.shop.refresh()

    def _notes_leave(self) -> None:
        done, refused = self.shop.notes.bring_out(getattr(self.rules, "memory_auto", True))
        self.notes_out += done
        self.notes_refused += refused

    async def empty_box(self, approved: dict[str, Any] | None = None, wait: bool = True) -> tuple[Any, list[str], list[str]]:
        """After a task, and before a command runs on the project itself:
        (what came out, branches moved, commits that wait). The box is closed
        meanwhile, so nothing in it can swap a file under us. wait: let calls
        that are running finish first."""
        def leave() -> tuple[Any, list[str], list[str]]:
            self._notes_leave()
            res = self.box.bring_out("the agent's work", approved=approved, session=self.started_ns, task=self.task_ns)
            return res, *self.box.bring_commits(session=self.started_ns, task=self.task_ns)

        async with self.on_box, self.shop.shut(wait):
            res, moved, waiting = await asyncio.to_thread(leave)
        if self.log:
            self.log.write("box_out", {"changed": res.changed, "held": [h.path for h in res.held], "conflicts": res.conflicts,
                                       "failed": res.failed, "branches": moved, "commits_wait": waiting,
                                       "approved": sorted(approved or {}), "notes_refused": self.notes_refused})
        return res, moved, waiting

    # -- a goal (goal.py): several runs of the engine that count as one task ----

    def begin_goal(self) -> None:
        self.doors = {}
        self.goal = time.time_ns()

    def end_goal(self) -> None:
        """task_ns stays the goal's until the next task: the work comes out under it."""
        if self.goal is not None:
            self.task_ns, self.goal = self.goal, None

    async def notes_leave(self) -> None:
        """Between a goal's rounds only the memory notes come out."""
        async with self.on_box, self.shop.shut(False):
            await asyncio.to_thread(self._notes_leave)

    def why_not_check(self, command: str) -> str | None:
        """Why a check the agent proposed can't be used, or None. It gets no
        more than the agent's own commands: the box, and your deny rules."""
        if not command.strip() or len(command) > 2000 or not command.isprintable():
            return "it must be one plain line"
        try:
            d = self._judge("Bash", {"command": command}, self.rules)
        except Exception as exc:
            return f"policy error: {exc!r}"
        return None if d.verdict is Verdict.ALLOW and d.sandbox else d.reason

    async def run_check(self, command: str, seconds: float) -> tuple[Any, dict[str, str]]:
        """Run a goal's check in a fresh box: (how it ended, what the agent
        changed so far)."""
        async with self.on_box, self.shop.shut():
            res = await self.shop.run_check(command, seconds)
            changed = await asyncio.to_thread(self.box.changed)
        if self.log:
            self.log.write("check", {"command": command, "exit": res.code, "why": res.why, "seconds": round(res.seconds, 1)})
        return res, changed

    async def drop_box(self) -> None:
        """You throw away what the agent did in the box. Only ui.py calls this."""
        async with self.on_box, self.shop.shut(False):
            await asyncio.to_thread(self.box.drop)
            await asyncio.to_thread(self._fill)
        if self.log:
            self.log.write("box_dropped", {})

    def _count_door(self, tool: str, tool_input: dict[str, Any], result: GateResult) -> None:
        from twinloop import installs

        if tool == "WebFetch":
            from twinloop.sites import host_of

            name = f"web page on {host_of(str(tool_input.get('url', ''))) or '?'}"
        elif tool == "WebSearch":
            name = f"web search: {tool_input.get('query', '')}"
        elif tool == "Bash" and not result.sandbox:
            name = f"on your computer: {tool_input.get('command', '')}"
        elif tool == "Bash" and result.reason.startswith(installs.REASON):
            name = f"packages: {tool_input.get('command', '')}"
        else:
            return
        self.doors[name] = self.doors.get(name, 0) + 1

    async def use(self, tool: str, tool_input: dict[str, Any], emit: Emit) -> Any:
        """Run one of the box's tools (workshop.SPECS) for an engine. Only
        runs a call that check() allowed, once each; any other is checked
        here first."""
        from twinloop import installs
        from twinloop.boxed import in_memory
        from twinloop.openbox import Answer as Result
        from twinloop.workshop import on_computer

        found = next((c for c in self._ready if c[0] == tool and c[1] == tool_input), None)
        if found is None:
            res = await self.check(f"direct-{time.time_ns()}", tool, tool_input, emit)
            found = next((c for c in self._ready if c[2] is res), None)
            if found is None:
                return Result(res.reason, True)
        self._ready.remove(found)
        res = found[2]
        if tool == "Bash" and not res.sandbox:
            try:
                return await on_computer(str(tool_input["command"]), self.project_root, tool_input.get("timeout", 120))
            finally:  # it may have changed the project: the box follows
                try:
                    await self.fill_box()
                except (OSError, ValueError) as exc:
                    if self.log:
                        self.log.write("box_error", {"error": repr(exc)})
        fetch = None
        if tool == "Bash" and res.reason.startswith(installs.REASON):
            fetch = installs.plan(str(tool_input["command"]), self.box.tree)
        if tool in EDIT_TOOLS and (where := in_memory(str(tool_input.get("file_path", "")), self.shop)):
            self.shop.notes.asked.add(where[0])
        return await self.shop.run(tool, tool_input, fetch)

    def _judge(self, tool: str, tool_input: dict[str, Any], rules: Any) -> Decision:
        if self.shop is not None:
            from twinloop.boxed import decide_boxed
            from twinloop.rules import Rules

            return decide_boxed(tool, tool_input, self.shop, rules or Rules())
        if rules is not None:
            return self.policy(tool, tool_input, self.project_root, rules)
        return self.policy(tool, tool_input, self.project_root)

    def start_run(self) -> None:
        self.steps = 0
        self._asked = 0  # approval prompts since the task began or the last nudge
        self.limit_hit = False
        self._step_limit = self.max_steps  # goes up each time you say "keep going"
        self._limit_lock = asyncio.Lock()  # parallel calls: ask once
        self._approved: set[str] = set()
        self._sandboxed: set[str] = set()
        self._runnable: dict[str, dict[str, Any]] = {}
        self._checked = set()
        self._ready = []
        self.notes_out = []
        self.notes_refused = []
        self._pending: dict[str, asyncio.Future[Answer]] = {}
        self._keys: dict[str, str] = {}  # waiting requests that "this session" may answer: id -> key
        self._fetches: dict[str, dict[str, Any]] = {}  # waiting web fetches: id -> input
        self.task_ns = self.goal or time.time_ns()  # id of this task's undo records
        if self.goal is None:
            self.doors = {}
        # Backups of edits that are running. Leftovers of a run that never
        # ended stay as they were first written (:undo then skips the file).
        self._edits: dict[str, EditBackup] = {}

    # -- undo for the agent's edits ----------------------------------------------

    def _back_up(self, tool_id: str, tool: str, tool_input: dict[str, Any], reviewed: bool = False) -> str | None:
        """Save the files this edit will change. None if done, else why not."""
        try:
            self._edits[tool_id] = EditBackup(self.project_root, tool, _edit_paths(tool_input),
                                              session=self.started_ns, task=self.task_ns, reviewed=reviewed)
            return None
        except Exception as exc:
            return str(exc) or repr(exc)

    def finished(self, tool_id: str) -> None:
        """Engines call this right after a tool ran (or failed), so :undo can
        tell the agent's change from later ones. Safe to repeat; never raises."""
        backup = self._edits.pop(tool_id, None)
        if backup is None:
            return
        try:
            backup.finish()
        except Exception as exc:
            if self.log:
                self.log.write("undo_error", {"id": tool_id, "error": repr(exc)})

    def end_run(self) -> None:
        """The task is over: complete the backups no result came back for."""
        for tool_id in list(self._edits):
            self.finished(tool_id)

    def _sandbox_mode(self) -> str:
        return getattr(self.rules, "sandbox", "off") if self.rules is not None else "off"

    def _long_commands(self) -> str:
        return getattr(self.rules, "long_commands", "split") if self.rules is not None else "split"

    def _why_no_sandbox(self) -> str | None:
        """None if commands can be sandboxed here, else the reason."""
        from twinloop import sandbox

        try:
            if not self.sandbox_available():
                return "the sandbox (bubblewrap) can't run here"
            return sandbox.unusable_reason(self.project_root)
        except Exception as exc:
            return f"the sandbox check failed ({exc!r})"

    def _why_no_undo(self) -> str | None:
        """None if edits here may run unasked. Same limits as the sandbox
        (your home folder, twinloop's own running code ...), except that
        bubblewrap isn't needed."""
        from twinloop import sandbox

        try:
            return sandbox.unusable_reason(self.project_root)
        except Exception as exc:
            return f"the project check failed ({exc!r})"

    def preview(self, tool: str, tool_input: dict[str, Any]) -> tuple[Decision, str | None]:
        """What would happen to this action, for `:perms`: never used to
        decide anything. Also why this project is stricter than usual, if it
        is. Answers for this session aren't looked at."""
        try:
            d = self._judge(tool, tool_input, self.rules)
        except Exception as exc:
            return Decision(Verdict.DENY, f"policy error: {exc!r}"), "twinloop couldn't check it"
        why = None
        if d.sandbox:
            why = self._why_no_sandbox()
            if why and self._sandbox_mode() == "all":
                return Decision(Verdict.DENY, d.reason), why
        elif d.verdict is Verdict.ALLOW and d.undoable:
            why = self._why_no_undo()
        if why:
            return Decision(Verdict.ASK, d.reason), why
        commit = "git commit: "
        return d, d.reason.removeprefix(commit) if d.reason.startswith(commit) else None

    def was_approved(self, tool_id: str) -> bool:
        return tool_id in self._approved

    def deny_pending(self) -> None:
        """Answer every open approval with deny (used on Ctrl+C / shutdown)."""
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_result(Answer(False))

    def set_away(self, away: bool) -> None:
        """While away, whatever would ask is denied at once and kept in
        `missed`. Requests that are already waiting are denied too."""
        self.away = away
        if self.log:
            self.log.write("away_mode", {"on": away})
        if away:
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_result(_GONE)

    def _miss(self, tool_id: str, tool: str, tool_input: dict[str, Any], reason: str, risk: str, tell: str = "") -> GateResult:
        if self.log:
            self.log.write("away", {"id": tool_id, "tool": tool, "input": tool_input, "reason": reason, "risk": risk})
        for m in self.missed:
            if m.tool == tool and m.input == tool_input:
                m.times += 1
                break
        else:
            self.missed.append(Missed(tool, dict(tool_input), reason, risk))
        return GateResult(False, tell or AWAY)

    def _lapsed(self, key: str, tool: str, tool_input: dict[str, Any]) -> bool:
        """You allowed this command for the session, but the agent has since
        changed code it could run, so it's no longer what you allowed. Only
        for commands that run outside the sandbox. In doubt: ask again."""
        if tool != "Bash":
            return False
        from twinloop.risk import assess
        from twinloop.undo import changed_since

        try:
            recent = changed_since(self.project_root, self._allowed_at.get(key, self.started_ns))
            return bool(assess(tool, tool_input, self.project_root, recent=recent).changed)
        except Exception:
            return True

    def _allow_for_session(self, key: str, shown_ns: int) -> None:
        """You allowed `key` for the session: answer the other requests for
        exactly the same thing that are already waiting (parallel calls).
        High-risk ones never have a key here, so they still ask."""
        self.session_allowed.add(key)
        self._allowed_at[key] = shown_ns
        for tool_id, k in list(self._keys.items()):
            fut = self._pending.get(tool_id)
            if k == key and fut is not None and not fut.done():
                fut.set_result(Answer(True, remember=True))

    def _site_to_offer(self, tool: str, tool_input: dict[str, Any], decision: Decision) -> str | None:
        """The host this fetch lets you trust for good, if any."""
        from twinloop import sites

        if tool != "WebFetch" or getattr(self.rules, "web", None) != "docs" or not decision.remember:
            return None
        host = sites.host_of(str(tool_input.get("url", "")))
        return host if host and host not in self.rules.sites and sites.why_not(host) is None else None

    def trust_site(self, host: str, trusted: bool = True) -> None:
        """You trust this site for good, or no longer. Waiting fetches that
        this allows are answered too."""
        from twinloop import sites

        if self.rules is None:
            return
        now = sites.add(host) if trusted else sites.remove(host)
        self.rules = dataclasses.replace(self.rules, sites=now)
        self.session_allowed.discard(f"WebFetch:{host}")
        if self.log:
            self.log.write("site", {"host": host, "trusted": trusted})
        if trusted:
            for tool_id, tool_input in list(self._fetches.items()):
                fut = self._pending.get(tool_id)
                if fut is None or fut.done():
                    continue
                if self.policy("WebFetch", tool_input, self.project_root, self.rules).verdict is Verdict.ALLOW:
                    fut.set_result(Answer(True))

    async def check(self, tool_id: str, tool: str, tool_input: dict[str, Any], emit: Emit) -> GateResult:
        first = tool_id not in self._approved
        result = await self._check(tool_id, tool, tool_input, emit)
        if result.allowed:
            if first and self.box is not None:
                self._ready.append((tool, dict(tool_input), result))
                self._count_door(tool, tool_input, result)
            if first and self.box is None and tool in EDIT_TOOLS and tool_id not in self._edits:
                # You or a rule allowed it: undoable when possible, but it
                # doesn't depend on that (outside the project it never is).
                self._back_up(tool_id, tool, tool_input, reviewed=result.reviewed)
            self._approved.add(tool_id)
            if result.sandbox:
                self._sandboxed.add(tool_id)
        if self.log:
            self.log.write(
                "decision",
                {"id": tool_id, "tool": tool, "allowed": result.allowed, "reason": result.reason,
                 "sandbox": result.sandbox, "step": self.steps},
            )
        return result

    def system_prompt(self) -> str:
        """AGENT_GUIDANCE plus the extra sections. A section that fails is
        left out (it's only context)."""
        parts = [BOX_GUIDANCE.format(project=self.project_root) if self.box is not None else AGENT_GUIDANCE]
        for section in self.prompt_sections:
            try:
                text = section()
            except Exception:
                continue
            if text:
                parts.append(text)
        return "\n\n".join(parts)

    def runnable_input(self, tool: str, tool_input: dict[str, Any], result: GateResult,
                       tool_id: str | None = None) -> dict[str, Any]:
        """The input to actually run. For a sandboxed Bash call, the command is
        wrapped in bubblewrap. Engines must run THIS, not the original.

        With tool_id, the first answer is remembered and returned again for
        that id (so a second permission check never re-wraps or swaps in a
        different input)."""
        if tool_id is not None and tool_id in self._runnable:
            return self._runnable[tool_id]
        if self.box is not None:
            if tool_id not in self._checked:
                raise ValueError("this call wasn't checked")
            run = tool_input  # the box's own tools run it as it is: see use()
        elif not result.sandbox:
            run = tool_input
        else:
            cmd = tool_input.get("command") if tool == "Bash" else None
            if not isinstance(cmd, str):
                raise ValueError(f"cannot sandbox {tool}")  # callers treat errors as deny
            from twinloop import sandbox

            from twinloop import installs
            from twinloop.policy import SANDBOX_FIRST

            # Only when the policy allowed it as an install, never for an `s` answer.
            fetch = installs.plan(cmd, self.project_root) if (result.reason or "").startswith(installs.REASON) else None
            run = {**tool_input, "command": sandbox.wrap(cmd, self.project_root, fetch=fetch,
                                                         hint=SANDBOX_FIRST in (result.reason or ""),
                                                         task=self.task_ns, kept_rules=self._edit_rules(),
                                                         **self._sandbox_view())}
        if tool_id is not None:
            self._runnable[tool_id] = run
        return run

    def _sandbox_view(self) -> dict[str, Any]:
        """What every sandboxed command gets: this session's /tmp, and secret
        files hidden. Raises ValueError if they can't be."""
        from twinloop.githooks import hooks_folder
        from twinloop.homelinks import in_use, on_path, protected_ends
        from twinloop.secretfiles import hidden_files
        from twinloop.undo import committed_tops

        show = getattr(self.rules, "secrets", "hide") == "show"
        kept = [*hooks_folder(self.project_root), *in_use(self.project_root), *protected_ends(self.project_root)]
        return {"session": self.started_ns, "hide": [] if show else hidden_files(self.project_root), "redact": not show,
                "yours": committed_tops(self.project_root), "kept_folders": kept,
                "on_path": on_path(self.project_root)}

    def _edit_rules(self) -> list[str]:
        """Your deny and ask rules for edits: a shell command must not change
        those files either. (A bare `Edit` is about the tools, not files.)"""
        from twinloop.rules import EDIT_FAMILY

        rules = (*getattr(self.rules, "deny", ()), *getattr(self.rules, "ask", ()))
        return [str(r) for r in rules if r.tool in EDIT_FAMILY and r.pattern is not None]

    def user_command(self, command: str) -> list[str]:
        """The argv for a command YOU typed (`:run`). Always in the sandbox:
        raises ValueError when that isn't possible, never runs it outside.
        Never call this with anything from a model. It's a task of its own
        for :undo."""
        from twinloop import installs, sandbox

        if why := self._why_no_sandbox():
            raise ValueError(why)
        if self.box is not None:  # on the agent's copy, as it is now
            return self.shop.user_argv(command)
        fetch = (installs.plan(command, self.project_root)
                 if getattr(self.rules, "installs", None) == "sandbox" else None)
        return sandbox.runner_argv(command, self.project_root, fetch=fetch, task=time.time_ns(), **self._sandbox_view())

    async def _keep_going(self, tool_id: str, step: int, emit: Emit) -> bool:
        """The task used up its steps: ask whether it may have as many again.
        Anything but a yes ends the task (limit_hit). A yes only lifts the
        limit; the action itself is still checked as usual."""
        async with self._limit_lock:
            if self.limit_hit:
                return False
            if step <= self._step_limit:  # a parallel call already asked
                return True
            if self.away or self.goal is not None:  # nobody to say yes: stop here (a goal goes on with its check)
                self.limit_hit = True
                if self.log:
                    self.log.write("step_limit", {"step": step, "continued": False, "limit": self._step_limit})
                return False
            ask_id = f"{tool_id}:steps"
            fut: asyncio.Future[Answer] = asyncio.get_running_loop().create_future()
            self._pending[ask_id] = fut
            ok = False
            try:
                await emit(ApprovalNeeded(
                    ask_id, "Keep going?", {"tool calls so far": step - 1, "allow this many more": self.max_steps},
                    f"step limit ({self._step_limit}) reached", timeout=self.approval_timeout, risk="low",
                    notes=[("low", f"the agent has made {step - 1} tool calls on this task: y lets it carry on, "
                                   "n stops the task")], _future=fut))
                ans = await asyncio.wait_for(fut, self.approval_timeout)
                ok = isinstance(ans, Answer) and ans.ok is True
            except asyncio.CancelledError:
                raise
            except Exception:  # no answer, UI error: stop
                ok = False
            finally:
                self._pending.pop(ask_id, None)
                if not ok:
                    self.limit_hit = True
            if ok:
                self._step_limit += self.max_steps
            if self.log:
                self.log.write("step_limit", {"step": step, "continued": ok, "limit": self._step_limit})
            return ok

    async def _what_changed(self, paths: list[str], seen: dict[str, int]) -> tuple[
            list[tuple[str, str]], list[tuple[str, list[str]]], set[str], list[Any] | None]:
        """For the approval box: (path, summary) and the diff of each file, the
        files that are back to how they were, and the lines worth checking.
        If the diffs can't be made (or not quickly), the files are still
        listed, and the lines are None."""
        from twinloop.review import worth_checking
        from twinloop.undo import rebuildable, session_diff, summarize_diff

        def look() -> tuple[list[tuple[str, list[str]]], list[Any]]:
            diff = session_diff(self.project_root, 0, set(paths), seen=seen)
            return diff, worth_checking(diff)

        try:
            diff, checks = await asyncio.wait_for(asyncio.to_thread(look), 5)
        except Exception:
            return [(p, "changed") for p in paths], [], set(), None
        found = dict(diff)
        same = {p for p in paths if p not in found and not rebuildable(p)}
        order = [p for p in paths if p not in same]
        return ([(p, summarize_diff(found[p]) if p in found else "build output") for p in order],
                [(p, found[p]) for p in order if p in found], same, checks)

    def _level(self, tool: str, tool_input: dict[str, Any]) -> str:
        from twinloop.risk import assess

        try:
            return assess(tool, tool_input, self.project_root).level
        except Exception:
            return "high"

    def _changed_meanwhile(self, tool_input: dict[str, Any], shown_ns: int) -> list[str]:
        """Files this command could run that changed after you were shown it:
        your yes wasn't about those."""
        from twinloop.risk import assess
        from twinloop.undo import changed_since

        try:
            recent = changed_since(self.project_root, shown_ns)
            return assess("Bash", tool_input, self.project_root, recent=recent).changed if recent else []
        except Exception:  # in doubt: ask again
            return ["twinloop couldn't tell which"]

    def _mark_seen(self, diff: list[tuple[str, list[str]]], shown_ns: int) -> None:
        """Next time, show only what changed after this. A file whose changes
        couldn't be shown stays on the list."""
        from twinloop.undo import mark_seen

        try:
            mark_seen(self.project_root, [p for p, lines in diff if lines and lines[0].startswith("--- ")], shown_ns)
        except Exception as exc:  # you'll see them again
            if self.log:
                self.log.write("seen_error", {"error": repr(exc)})

    async def _check(self, tool_id: str, tool: str, tool_input: dict[str, Any], emit: Emit) -> GateResult:
        if tool_id in self._approved:
            return GateResult(True, "already approved", sandbox=tool_id in self._sandboxed)
        self.steps += 1
        step = self.steps
        if self.limit_hit or (step > self._step_limit and not await self._keep_going(tool_id, step, emit)):
            return GateResult(False, f"step limit reached ({self._step_limit}); the task was stopped here")

        try:
            rules = self.rules
            if self.results_dir and rules is not None:
                rules = dataclasses.replace(rules, results=self.results_dir)
            decision = self._judge(tool, tool_input, rules)
            self._checked.add(tool_id)
            leaves = self.box is not None and tool == "Bash" and decision.verdict is Verdict.ASK and not decision.sandbox
            if leaves and self.goal is not None:
                return self._miss(tool_id, tool, tool_input, decision.reason, self._level(tool, tool_input), AFTER_THE_GOAL)
            if leaves and not self.away:
                # It would run on the project itself: the work goes there
                # first, so it runs on that and you're shown what's new.
                await self.empty_box()
        except Exception as exc:  # policy bug -> deny
            return GateResult(False, f"policy error: {exc!r}")

        box = bool(getattr(decision, "sandbox", False))
        why_not = self._why_no_sandbox() if box else None
        if why_not:
            if self.box is not None:  # a yes would run it on the project instead of the copy
                return GateResult(False, f"the box can't run commands right now: {why_not}")
            if decision.verdict is Verdict.ALLOW:
                decision = Decision(Verdict.ASK, f"{decision.reason}, but {why_not}",
                                    getattr(decision, "remember", None))
            box = False
            if self._sandbox_mode() == "all":
                return GateResult(False, f"sandbox = \"all\" but {why_not}, so nothing runs")

        if decision.verdict is Verdict.ALLOW and getattr(decision, "undoable", False):
            # Runs without asking only because :undo can revert it.
            why_not = self._why_no_undo() or self._back_up(tool_id, tool, tool_input)
            if why_not:
                decision = Decision(Verdict.ASK, f"edit that :undo couldn't revert: {why_not}", decision.remember)

        if decision.verdict is Verdict.ALLOW:
            return GateResult(True, decision.reason + (" · sandboxed" if box else ""), sandbox=box)
        if decision.verdict is Verdict.DENY:
            return GateResult(False, decision.reason)
        if decision.verdict is not Verdict.ASK:
            return GateResult(False, f"unexpected verdict {decision.verdict!r}")

        if (decision.remember and decision.remember in self.session_allowed
                and (box or not self._lapsed(decision.remember, tool, tool_input))):
            return GateResult(True, f"allowed earlier this session ({decision.reason})", sandbox=box)

        if tool == "Bash" and self._long_commands() == "split":
            from twinloop.risk import too_long

            why_long = too_long(str(tool_input.get("command", "")))
            if why_long:
                return GateResult(False, SPLIT_MESSAGE.format(why=why_long))
        if tool == "Bash" and decision.remember and getattr(self.rules, "shell", None) == "sandbox" \
                and self._sandbox_mode() != "off" and self._why_no_sandbox() is None:
            from twinloop.risk import instead_of_git

            if instead_of_git(str(tool_input.get("command", ""))):
                return GateResult(False, USE_PLAIN_MV)
        if self.rules is not None and not self.away:
            if self._asked >= PROMPTS_BEFORE_NUDGE:
                asked, self._asked = self._asked, 0
                return GateResult(False, NUDGE.format(n=asked))
            self._asked += 1
        shown_ns = time.time_ns()
        changes: list[tuple[str, str]] = []
        diff: list[tuple[str, list[str]]] = []
        checks: list[Any] | None = None
        try:
            from twinloop.risk import assess

            from twinloop.undo import changed_since, load_seen

            # Also from before a restart: what counts is whether you saw it.
            seen = load_seen(self.project_root) if tool == "Bash" else {}
            recent = changed_since(self.project_root, 0, seen=seen) if tool == "Bash" else None
            risk = assess(tool, tool_input, self.project_root, recent=recent)
            if risk.changed and recent:
                changes, diff, same, checks = await self._what_changed(risk.changed, seen)
                if same:  # back to how they were: nothing left to warn about
                    risk = assess(tool, tool_input, self.project_root, recent=[r for r in recent if r[0] not in same])
        except Exception as exc:  # never let the analysis hide an action: treat as high
            from twinloop.risk import Assessment

            risk = Assessment()
            risk.add("high", f"twinloop couldn't analyse this ({exc!r}): read it carefully")
        can_sandbox = (tool == "Bash" and not box and isinstance(tool_input.get("command"), str)
                       and self._why_no_sandbox() is None)
        # No await between this check and registering `fut`: set_away() must
        # find every request that is waiting.
        if self.away:
            return self._miss(tool_id, tool, tool_input, decision.reason, risk.level)
        fut: asyncio.Future[Answer] = asyncio.get_running_loop().create_future()
        self._pending[tool_id] = fut
        # high risk: decide every time, never "for the session"
        key = decision.remember if risk.level != "high" else None
        if key is not None:
            self._keys[tool_id] = key
        site = self._site_to_offer(tool, tool_input, decision)
        if tool == "WebFetch":
            self._fetches[tool_id] = dict(tool_input)
        loop = asyncio.get_running_loop()
        clock = asyncio.timeout(None)

        def more_time() -> float:
            until = min(max(clock.when() or 0, loop.time() + READING),
                        asked_at + self.approval_timeout + MAX_READING)
            if clock.when() is not None and not clock.expired():
                clock.reschedule(until)
            return max(0.0, until - loop.time())

        try:
            async with clock:
                asked_at = loop.time()
                await emit(ApprovalNeeded(tool_id, tool, dict(tool_input), decision.reason,
                                          can_remember=key is not None,
                                          _on_remember=(lambda: self._allow_for_session(key, shown_ns)) if key is not None else None,
                                          timeout=self.approval_timeout, risk=risk.level, notes=risk.ranked(),
                                          long=risk.long, can_sandbox=can_sandbox, sandboxed=box,
                                          needs_outside=bool(risk.needs_host) or str(
                                              tool_input.get("command", "")).lstrip().startswith(OUTSIDE_PREFIX),
                                          changes=changes, _diff=diff, _checks=checks, _more_time=more_time,
                                          _future=fut, site=site,
                                          _on_site=(lambda: self.trust_site(site)) if site else None))
                asked_at = loop.time()
                clock.reschedule(asked_at + self.approval_timeout)
                ans = await fut
        except TimeoutError:
            return GateResult(False, NO_ANSWER.format(seconds=round(self.approval_timeout)))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return GateResult(False, f"approval error: {exc!r}")
        finally:
            self._pending.pop(tool_id, None)
            self._keys.pop(tool_id, None)
            self._fetches.pop(tool_id, None)
        if not isinstance(ans, Answer):
            return GateResult(False, f"approval error: bad answer {ans!r}")
        if ans is _GONE:
            return self._miss(tool_id, tool, tool_input, decision.reason, risk.level)
        if ans.ok:
            if ans.sandbox and can_sandbox:
                return GateResult(True, f"approved by user, sandboxed ({decision.reason})", sandbox=True)
            if tool == "Bash" and not box:
                if late := self._changed_meanwhile(tool_input, shown_ns):
                    if key is not None:
                        self.session_allowed.discard(key)
                    self._asked = max(0, self._asked - 1)
                    return GateResult(False, CHANGED_MEANWHILE.format(files=", ".join(late[:5])))
                self._mark_seen(diff, shown_ns)
            if ans.remember and decision.remember and risk.level != "high":
                self.session_allowed.add(decision.remember)
                self._allowed_at[decision.remember] = shown_ns
                return GateResult(True, f"approved by user for this session ({decision.reason})", sandbox=box)
            return GateResult(True, f"approved by user ({decision.reason})", sandbox=box, reviewed=True)
        if ans.reason:
            return GateResult(False, f"denied by user ({decision.reason}). The user says: {ans.reason}")
        return GateResult(False, f"denied by user ({decision.reason})")
