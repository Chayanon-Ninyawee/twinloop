"""Entry point: wires auth preflight, log, gate, engine and UI together."""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import os
import signal
import stat
import sys
from pathlib import Path

from twinloop import access, limits as own_limits, projectdoors, restart, rewind, sandbox, sites
from twinloop.auth import AuthError, notice, pick, preflight
from twinloop.config import ConfigError, config_path, load_config
from twinloop.engines import ENGINES, at_start as engine_start, make_engine
from twinloop.gate import NO_BUBBLEWRAP, PermissionGate
from twinloop.goal import GoalConfig
from twinloop.inputs import PlainInput, remember
from twinloop.log import EventLog
from twinloop.render import clean, cut
from twinloop.rules import Rules, RulesError, load_toml, parse_rules
from twinloop.transcript import find_last_conversation, load_turns, named
from twinloop.ui import Repl


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="twinloop", description="Personal coding agent with approvals.")
    p.add_argument("task", nargs="*", help="run one task and exit (otherwise: interactive chat)")
    p.add_argument("-C", "--project", type=Path, default=Path.cwd(), help="project root (default: cwd)")
    p.add_argument("--engine", default=None, choices=list(ENGINES), help="default: config file, else claude")
    p.add_argument("--max-steps", type=int, default=200,
                   help="tool calls per task before twinloop asks whether to keep going (default 200)")
    p.add_argument("--max-turns", type=int, default=None, help="hard limit on model turns per task (default: none)")
    p.add_argument("--approval-timeout", type=float, default=None,
                   help="seconds before an unanswered approval is denied (default: config, else 120)")
    p.add_argument("-c", "--continue", dest="cont", action="store_true",
                   help="continue the last conversation in this project (shows it first)")
    p.add_argument("--resume", metavar="ID", default=None, help="continue a specific conversation by id")
    where = p.add_mutually_exclusive_group()
    where.add_argument("--no-box", action="store_true",
                       help="work on your real files and your real computer, and ask before every change and command (to change "
                            "your system or dotfiles); the default is a private copy of the project where nothing asks")
    where.add_argument("--box", action="store_true", help=argparse.SUPPRESS)  # what it does is the default now
    p.add_argument("--model", default=None, help="model alias or id (default: config file, else engine default)")
    return p.parse_args(argv)


def _stdin_pollable() -> bool:
    """epoll can watch ttys, pipes and sockets, but not files or /dev/null."""
    try:
        mode = os.fstat(sys.stdin.fileno()).st_mode
    except (OSError, ValueError):
        return False
    return sys.stdin.isatty() or stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode)


async def _make_readline():
    if not _stdin_pollable():
        async def readline_thread() -> str | None:
            line = await asyncio.to_thread(sys.stdin.readline)
            return line or None

        return readline_thread

    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)

    async def readline() -> str | None:
        data = await reader.readline()
        return data.decode(errors="replace") if data else None

    return readline


async def load_permission_rules(project: Path) -> Rules:
    """Your [permissions] from the user config, refined by the project's
    .twinloop.toml (projectfile.py: looser rules only with your yes)."""
    user_cfg = config_path()
    base = Rules()
    if user_cfg.exists():
        base = parse_rules(load_toml(user_cfg).get("permissions"), str(user_cfg))
    return await projectdoors.rules_for(project, base)


async def load_memory(project: Path, rules: Rules):
    """The memory store from your [memory] settings (user config only: a
    project file can't move memory). Memory in the repo that changed outside
    twinloop is shown to the agent only after you trust it."""

    from twinloop.memory import MemoryConfig, Store

    user_cfg = config_path()
    data = load_toml(user_cfg).get("memory") if user_cfg.exists() else None
    store = Store.for_project(project, MemoryConfig.parse(data, str(user_cfg)))
    for s in store.scopes:
        if not s.usable():
            print(f"twinloop: {s.root} goes through a symlink; that memory is ignored", file=sys.stderr)
            continue
        if store.changed_elsewhere(s):
            print(f"twinloop: your {s.name} memory changed since you last worked here (in another project or by "
                  "hand); :memory review lists new notes", file=sys.stderr)
            store.remember_digest(s)
        if not store.changed_outside(s):
            continue
        pages = sorted(store_files(s.root))
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            print(f"twinloop: {s.root} changed outside twinloop; not shown to the agent (:memory trust)",
                  file=sys.stderr)
            store.untrusted.add(s.name)
            continue
        print(f"\n{s.root} changed outside twinloop (Claude Code, a git pull, someone else's notes).")
        print("It goes into the agent's prompt. What changed since you last trusted it:")
        for line in store.changes_since_trusted(s) or [", ".join(pages[:12])]:
            print("    " + cut(line, 160))
        answer = await asyncio.to_thread(input, "Trust it? [y/N] (you can read it first; :memory trust later) ")
        if answer.strip().lower() in ("y", "yes"):
            store.trust(s)
        else:
            store.untrusted.add(s.name)
    # Only usable, trusted memory is writable without asking.
    rules = dataclasses.replace(rules, memory=tuple(str(r) for r in store.writable_roots()), memory_auto=store.auto)
    return store, rules


async def trust_instructions(project: Path) -> None:
    """CLAUDE.md / AGENTS.md go into the prompt only once you trust their
    exact text."""
    from twinloop.instructions import find

    for f in find(project):
        if f.long:  # only a warning: all of it goes in
            print(clean(f"twinloop: {f.long}"), file=sys.stderr)
        if f.trusted or f.data is None:
            continue
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            print(f"twinloop: {f.path.name} not used as instructions (changed or never trusted; :trust in a terminal)",
                  file=sys.stderr)
            continue
        changes = f.diff()
        print(f"\n{f.path} would go into the agent's instructions"
              + (f" ({len(changes)} diff lines since you last trusted it):" if changes else ":"))
        for line in changes[:40]:
            print("    " + cut(line, 160))
        if len(changes) > 40:
            print(f"    … {len(changes) - 40} more lines")
        answer = await asyncio.to_thread(input, f"Use {f.path.name} as instructions? [y/N] ")
        if answer.strip().lower() in ("y", "yes"):
            f.trust()


def no_box_here(why: str, place: bool = False) -> str:
    """The box can't be used (place: because of where the project is): what
    you can do. twinloop never goes on without it by itself."""
    if why == NO_BUBBLEWRAP:
        hint = "  Install the package bubblewrap.\n"
    elif "twinloop's own Python or code" in why:
        hint = ("  To work on twinloop itself, run an installed copy:\n"
                "    uv tool install --force --from . twinloop   # then: twinloop -C .\n")
    else:
        hint = "  Start it in a project's folder.\n" if place else ""
    return (f"twinloop: no box here: {why}.\n{hint}"
            "  Or: twinloop --no-box works on your real files, and asks before every change and command.")


def store_files(root: Path) -> list[str]:
    from twinloop.memory import snapshot

    return list(snapshot(root))


async def amain(args: argparse.Namespace) -> int:
    project = args.project.expanduser().resolve()
    if not project.is_dir():
        print(f"twinloop: project dir not found: {project}", file=sys.stderr)
        return 2
    sandbox.SANDBOX_PATH = os.environ.get("PATH", "")
    os.environ["PATH"] = sandbox.path_outside(project)

    try:
        cfg = load_config()
    except ConfigError as exc:
        print(f"twinloop: {exc}", file=sys.stderr)
        return 2
    engine_name = args.engine or cfg.engine or "claude"
    if engine_name not in ENGINES:
        print(f"twinloop: unknown engine {engine_name!r} in config", file=sys.stderr)
        return 2
    model = args.model or cfg.model_for(engine_name)

    cli_path, cli_env = None, None
    if engine_name == "claude":
        try:
            signed_in = preflight(on_env=cfg.on_env)
            sign_in = pick(cfg.sign_ins, project)  # yours alone: never from a project's file
        except (AuthError, ValueError) as exc:
            print(f"twinloop: {exc}", file=sys.stderr)
            return 2
        cli_path = signed_in.cli_path
        if sign_in is not None:
            cli_env = sign_in.env
            print(f"twinloop: {sign_in.line()}", file=sys.stderr)
        for line in notice(signed_in.found, cli_env):  # never silent: a key is billed differently from a plan
            print(f"twinloop: {line}", file=sys.stderr)

    try:  # what another engine needs: its settings, from your config alone, and where its requests go
        engine_settings, lines = engine_start(engine_name, cfg.engines.get(engine_name), str(config_path()), boxed=not args.no_box, model=model)
    except ValueError as exc:
        print(f"twinloop: {exc}", file=sys.stderr)
        return 2
    for line in lines:  # never silent: your code goes there
        print(f"twinloop: {line}", file=sys.stderr)

    boxed = not args.no_box
    if boxed:  # before anything asks you to trust files here
        why = sandbox.unusable_reason(project)
        if why or not sandbox.available():
            print(clean(no_box_here(why or NO_BUBBLEWRAP, place=True)), file=sys.stderr)
            return 2
    # Without a box the project can be your home folder, where the logs are:
    # changing them asks every time (homelinks.is_own).
    holds_home = Path.home().resolve().is_relative_to(project)
    log = EventLog(forbid_inside=None if holds_home and not boxed else project)
    try:
        rules = await load_permission_rules(project)
        memory, rules = await load_memory(project, rules)
        rules = dataclasses.replace(rules, sites=sites.for_project(project))
    except (RulesError, ValueError) as exc:
        print(clean(f"twinloop: {exc}"), file=sys.stderr)  # it can quote a rule from a project's file
        log.close()
        return 2
    for text in rules.unused:
        print(clean(f"twinloop: does nothing any more, so you can delete it: {text}"), file=sys.stderr)
    timeout = args.approval_timeout or rules.approval_timeout
    log.write("start", {"project": str(project), "engine": engine_name, "model": model, "max_steps": args.max_steps,
                        "rules": rules.describe(), "rule_sources": list(rules.sources)})
    from twinloop import protected
    from twinloop.openbox import BoxConfig
    from twinloop.rules import Approvals

    try:
        own = load_toml(config_path()) if config_path().exists() else {}
        limits = BoxConfig.parse(own.get("box"), str(config_path()))
        mine = own_limits.load(own, str(config_path()))
        mine.use()  # [undo], [drop], [search], [skills]: before anything is backed up, dropped or searched
        approvals = Approvals.parse(own.get("approvals"), str(config_path()))
        protected.parse(own.get("git"), str(config_path()))  # [git] protected: a mistake stops the start, like the others
    except (RulesError, ValueError) as exc:
        print(f"twinloop: {exc}", file=sys.stderr)
        log.close()
        return 2
    try:
        gate = PermissionGate(project, log, approval_timeout=timeout, max_steps=args.max_steps, rules=rules, box=boxed, box_config=limits, approvals=approvals,
                              protected=protected.Reader(project, config_path()))
        await gate.fill_box()  # before the engine starts in it
        for line in await asyncio.to_thread(access.secrets_in_git, gate):
            print(clean(f"twinloop: {line}"), file=sys.stderr)
        await projectdoors.move(project, gate, log)  # once: what you opened by command becomes lines in your own file
        await projectdoors.Doors(project, gate, log).run()
    except (OSError, ValueError) as exc:
        if not boxed:
            raise
        print(clean(no_box_here(str(exc))), file=sys.stderr)
        log.close()
        return 2
    from twinloop import instructions

    gate.prompt_sections.append(lambda: instructions.prompt_section(project))
    gate.prompt_sections.append(memory.prompt_section)
    await trust_instructions(project)
    from twinloop.browser import Browser
    from twinloop.compaction import ContextConfig
    from twinloop.mcpservers import Servers
    from twinloop.notify import Mailer, NotifyConfig
    from twinloop.questions import Questions
    from twinloop.screen import Screen
    from twinloop.skills import Skills
    from twinloop.subagents import SubagentConfig, Subagents
    from twinloop.todo import TodoList, load as load_todo
    from twinloop.vm import VM, VMConfig

    user_cfg = config_path()
    try:
        settings = load_toml(user_cfg) if user_cfg.exists() else {}
        context = ContextConfig.parse(settings.get("context"), str(user_cfg))
        goals = GoalConfig.parse(settings.get("goal"), str(user_cfg))
        subs = SubagentConfig.parse(settings.get("subagents"), str(user_cfg))
        vms = VMConfig.parse(settings.get("vm"), str(user_cfg))
        mails = NotifyConfig.parse(settings.get("notify"), str(user_cfg))
    except ValueError as exc:
        print(f"twinloop: {exc}", file=sys.stderr)
        log.close()
        return 2
    if boxed:
        gate.browser = Browser(gate)  # before the engine asks which tools there are
        gate.screen = Screen(gate)
        gate.vm = VM(gate, vms)
        gate.questions = Questions(gate)
        gate.todo = TodoList(gate)
        gate.skills = Skills(gate)
        gate.mcp = Servers(gate)
    backstop = context.compact_at_tokens + 100_000 if context.auto else None
    engine = make_engine(engine_name, gate, project, cli_path=cli_path, cli_env=cli_env, settings=engine_settings, max_turns=args.max_turns, model=model,
                         compact_window=backstop)
    if boxed and subs.at_once:
        def make_subagent(sgate):
            # One turn more than its steps: the one that answers.
            return make_engine(engine_name, sgate, project, cli_path=cli_path, cli_env=cli_env, settings=engine_settings, max_turns=subs.steps + 3, model=subs.model or engine.model)

        gate.subagents = Subagents(gate, make_subagent, subs)

    if sys.stdin.isatty() and sys.stdout.isatty():
        from twinloop.inputs import PromptInput

        repl = Repl(engine, log, None, gate=gate, notify=gate.rules.notify, memory=memory)  # type: ignore[arg-type]
        repl.input = PromptInput(model_names=repl.model_choices, toolbar=repl.toolbar)
    else:
        repl = Repl(engine, log, PlainInput(await _make_readline()), gate=gate, memory=memory)
    repl.context, repl.goal_config, repl.search_limits, repl.skill_config = context, goals, mine.search, mine.skills
    repl.btw_model = mine.btw.model  # [btw]: for side questions; empty: the main agent's model
    repl.notify_after = float(approvals.notify_seconds)  # yours, under [approvals]
    repl.started = tuple(restart.options(args))

    def agents_folders() -> list[Path]:
        """Where the agent can put a program or a settings file."""
        return [p for p in (project, *(b.project for b in (gate.shop.writable if gate.shop is not None else []))) if boxed or not holds_home]

    repl.mail = Mailer(mails, project, folders=agents_folders, failed=repl.mail_failed, log=log)
    if memory.lint and memory.auto:
        from twinloop.memory_lint import lint_rules

        def make_lint_engine():

            trusted = tuple(str(x.root) for x in memory.scopes if x.name not in memory.untrusted)
            lrules = dataclasses.replace(lint_rules(gate.rules), memory=trusted)  # untrusted memory: protected
            lgate = gate.for_notes(lrules, max_steps=memory.lint_steps)
            lgate.prompt_sections.append(memory.prompt_section)
            return make_engine(engine_name, lgate, project, cli_path=cli_path, cli_env=cli_env, settings=engine_settings, max_turns=2 * memory.lint_steps)  # the gate's step limit ends it first

        repl.lint_engine = make_lint_engine

    def make_review_engine():
        return make_engine(engine_name, gate.for_review(goals.review_steps), project, cli_path=cli_path, cli_env=cli_env, settings=engine_settings, max_turns=goals.review_steps,
                           model=goals.review_model or engine.model)

    def make_draft_engine():
        dgate = gate.for_draft(goals.draft_steps)
        dgate.prompt_sections.append(lambda: instructions.prompt_section(project))
        return make_engine(engine_name, dgate, project, cli_path=cli_path, cli_env=cli_env, settings=engine_settings, max_turns=goals.draft_steps, model=engine.model)

    def make_tester_engine(tgate):
        from twinloop import tester

        # Some turns more than its steps: those that answer.
        return make_engine(engine_name, tgate, project, cli_path=cli_path, cli_env=cli_env, settings=engine_settings, max_turns=goals.tester_steps + 5, model=goals.tester_model or engine.model)

    def make_btw_engine():
        # No box and no tools: with --no-box too. One turn answers; nothing in it can need a second.
        return make_engine(engine_name, gate.for_side(), project, cli_path=cli_path, cli_env=cli_env, settings=engine_settings, max_turns=2, model=mine.btw.model or engine.model)

    repl.btw_engine = make_btw_engine
    repl.tester_engine = make_tester_engine
    repl.review_engine, repl.draft_engine = make_review_engine, make_draft_engine
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGINT, repl.on_sigint)
    for sig in (signal.SIGHUP, signal.SIGTERM):
        if signal.getsignal(sig) != signal.SIG_IGN:  # nohup
            loop.add_signal_handler(sig, repl.on_hangup, sig)
    cid = rewound = None
    if args.resume or args.cont:
        rewound = None if args.resume else rewind.unsent(log.path.parent, project, engine.name)
        cid = args.resume or find_last_conversation(log.path.parent, project, engine.name)
        if rewound is not None:
            await rewind.go_on(repl, rewound)
        elif cid is None:
            repl.r.warn("nothing to continue in this project yet; starting a new conversation")
        else:
            turns = load_turns(log.path.parent, cid)
            if args.resume and not turns:
                repl.r.warn(f"no logged tasks for conversation {cid}; resuming it anyway")
            await repl.adopt(cid, turns, load_todo(log.path.parent, cid))
    if restart.CAME_BACK and not args.task:  # by `:restart`: one line, and the conversation isn't printed again
        restart.CAME_BACK = False
        repl.restarted = restart.line(cid if repl.engine.conversation_id else None, len(repl.turns), rewound is not None, named(repl.turns))
        repl._pending_transcript = None
    try:
        if args.task:
            repl.flush_transcript()
            repl.clean_old_tmp()
            task = " ".join(args.task)
            if sys.stdin.isatty():
                remember(task)
            if cid or rewound:
                repl.r.user_message(task)
            done = await repl.run_one(task)
            while (more := repl.take_queued()) is not None:  # typed while it ran
                done = await repl.run_one(more)
            return 0 if done and done.reason == "completed" else 1
        await repl.loop()
        return 0
    finally:
        loop.remove_signal_handler(signal.SIGINT)
        try:
            await repl.end_side("twinloop ends")
            await engine.cancel()
            await gate.end_subagents()
            await engine.close()
            await repl.drops.clear()
            gate.browser = gate.screen = gate.vm = gate.questions = gate.todo = gate.skills = gate.mcp = None  # they end with the box
            if gate.shop is not None:
                await gate.shop.close()
            await repl.close_mail()
            log.write("exit", {"reason": "normal"})
            log.close()
        finally:
            repl.drops.clear_now()  # also if something above failed, such as a terminal that is gone


def main(argv: list[str] | None = None) -> None:
    restart.at_start(sys.argv[0])
    try:
        while True:
            code = asyncio.run(amain(parse_args(argv)))
            failed = restart.go()  # after `:restart` the new copy takes over here, and this doesn't come back
            if failed is None:
                sys.exit(code)
            why, argv = failed
            restart.as_at_start()
            print(clean(f"twinloop: the new copy couldn't start ({why}): the one that ran goes on"), file=sys.stderr)
    except KeyboardInterrupt:  # Ctrl+C before the chat starts (e.g. at the trust question)
        print("\ntwinloop: interrupted", file=sys.stderr)
        sys.exit(130)


if __name__ == "__main__":
    main()
