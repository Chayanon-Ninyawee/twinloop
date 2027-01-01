"""`:access`: everything the agent can reach, from the list that builds the box
(Workshop.plan) and from the gate's own answers. Nothing here is written by
hand that the code could say itself, so the screen can't promise less than
there is.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from twinloop import commanddoor, folderdoor, mcpdoor, projectfile, sandbox, sites, tooldoor, vmdoor, wall
from twinloop.abilities import doors, grouped
from twinloop.browser import missing, pictures
from twinloop.policy import Verdict
from twinloop.policy_paths import shown
from twinloop.screen import missing_text
from twinloop.vm import missing_text as no_vm_text
from twinloop.wall import Mount

Section = tuple[str, list[str]]
TITLES = {"found": "tools twinloop found", "you added it": "tools you added"}


def short(path: str, home: Path) -> str:
    return "~" + path[len(str(home)):] if path == str(home) or path.startswith(f"{home}/") else path


def _some(names: list[str], most: int = 12) -> str:
    return ", ".join(names[:most]) + (f" (+{len(names) - most} more)" if len(names) > most else "")


def _together(paths: list[str]) -> list[str]:
    """Folders with their entries behind them: /a/{b,c}."""
    by: dict[str, list[str]] = {}
    for p in paths:
        by.setdefault(os.path.dirname(p), []).append(os.path.basename(p))
    return [f"{d}/{names[0]}" if len(names) == 1 else f"{d}/{{{_some(names, 20)}}}" for d, names in by.items()]


def who_asked(gate: Any) -> list[Section]:
    """What you opened for this project, by your own command or by a yes to a
    project file, and what you said no to."""
    project, rules = gate.project_root, gate.rules
    answers = projectfile.answered(project)
    lines: list[str] = []
    now: set[str] = set()

    def add(kind: str, what: str, text: str, else_: str = "you opened it", how: str = "") -> None:
        file = next((a.file for w, a in answers if a.yes and (w.kind, w.how, a.opened) == (kind, how, what)), None)
        lines.append(f"{text} · {f'{file} asked, you said yes' if file else else_}")
        now.add(what)

    if gate.shop is not None:
        home = gate.shop.home
        for f in folderdoor.listed(home, project)[0]:
            add("folder", f.path, f"{'read and change' if f.write else 'read'} {short(f.path, home)}", how="write" if f.write else "read")
        for t in tooldoor.listed(home, project):
            if t.yours:
                add("tool", t.path, f"use {short(t.path, home)} in the box", "you added it")
        for c in commanddoor.listed(project):
            again = commanddoor.look(c, home, project, [b.project for b in gate.shop.writable])
            add("command", c, f"run on your computer: {c}" + (f" (asks again: {again}; the next start asks you about it)" if isinstance(again, str) else ""),
                "you allowed it")
        for e in mcpdoor.listed(project):
            add("mcp", e.command, f"start the MCP server {e.name} in the box: {e.command}", "you added it", how=e.command)
            now.add(e.name)
        for i in vmdoor.listed(home, project, [b.project for b in gate.shop.writable]):
            lines.append(f"start VMs from {i.name} ({short(i.path, home)}) · you added it")
        if vmdoor.kvm(project):
            lines.append(f"use {vmdoor.KVM} · you opened it")
    every = sites.load()
    for host in rules.sites if rules else ():
        if host in every:
            lines.append(f"open pages on {host} · you trust it in every project")
            now.add(host)
        else:
            add("site", host, f"open pages on {host}")
    for w, a in answers:
        if a.yes and rules and (w.kind == "setting" and str(getattr(rules, w.what, None)) == w.how
                                or w.kind == "allow" and w.what in map(str, rules.allow)
                                or w.kind == "not_secret" and w.what in rules.not_secret):
            lines.append(f"{w.title} · {a.file} asked, you said yes")
    no = [f"{w.title} · {a.file}" for w, a in answers if not a.yes and w.what not in now]
    return [(title, found) for title, found in (("What you opened, and who asked for it", lines),
                                                ("Asked for, and you said no", no)) if found]


def secrets_in_git(gate: Any) -> list[str]:
    """One line for the project, and one for each folder you opened, that has
    files with a secret name committed to git: the agent can read those."""
    from twinloop.secretfiles import in_git_line

    if gate.box is None or gate.shop is None:
        return []
    out = [in_git_line(found)] if (found := gate.box.in_git()) else []
    for box in gate.shop.folders:
        if found := box.in_git():
            out.append(in_git_line(found, f" in {short(str(box.project), gate.shop.home)}"))
    return out


def rules_from(gate: Any) -> list[Section]:
    """Every allow, ask and deny rule that counts now, with the settings file
    it's written in."""
    from twinloop.rules import rule_files

    found = rule_files(gate.rules, gate.project_root) if gate.rules is not None else []
    return [("Your rules, and the file each comes from", [f"{kind:<6} {rule} · {file or 'not from a file'}" for kind, rule, file in found])] if found else []


def sections(gate: Any, mounts: list[Mount], preview: Callable) -> list[Section]:
    """What to show, as (title, lines). Lines can hold names from files:
    clean them to print."""
    shop, project, home = gate.shop, gate.project_root, gate.shop.home
    there = [m for m in mounts if m.must or os.path.exists(m.src)]
    lines = []
    for m in sorted(there, key=lambda m: m.group != wall.PROJECT):  # yours first
        if m.how == "layer" and m.group == wall.TOOLS:
            lines.append(f"changes  {short(m.dst, home)} · {TITLES.get(m.note, m.note)}; what it changes there is gone when the box closes")
        elif m.how == "write":
            lines.append(f"changes  {short(m.dst, home)} · {m.note}")
        elif m.how == "layer":
            lines.append(f"changes  {short(m.dst, home)} · {m.note}; what it changes there is gone when the box closes")
        elif m.how == "empty":
            lines.append(f"changes  {short(m.dst, home)} · {m.note}")
    opened = [m for m in there if m.group == wall.FOLDERS and not m.dst.endswith("/.git")]
    lines += [f"reads    {short(m.dst, home)} · {m.note} (:config: [doors] folders)" for m in opened if m.how == "read"]
    for m in there:
        if m.group == wall.DROPPED:
            names = [shown(n) for n in sorted(os.listdir(m.src))] if os.path.isdir(m.src) else []
            lines.append(f"reads    {m.dst} · {m.note}, after your yes: {f'{_some(names)} (:drop remove takes them out)' if names else 'nothing now'}")
    system = sorted(m.dst for m in there if m.group == wall.SYSTEM and m.how != "link")
    lines.append(f"reads    {_some([p for p in system if not p.startswith('/etc/')])} · the system's programs")
    lines.append(f"reads    /etc: {_some([p.removeprefix('/etc/') for p in system if p.startswith('/etc/')], 30)}")
    own = sorted(m.dst for m in there if m.group == wall.OWN and m.how == "read")
    lines.append(f"reads    {_some(own)} · twinloop's own, with no real accounts or names")
    tools = [m for m in there if m.group == wall.TOOLS and m.note != "covered"]
    hidden = sum(m.note == "covered" for m in there)
    for note, title in TITLES.items():
        paths = sorted(short(m.dst, home) for m in tools if m.note == note and m.how != "layer")
        for text in _together(paths):
            lines.append(f"reads    {text} · {title}")
    if hidden:
        lines.append(f"         {hidden} file{'s' * (hidden != 1)} in those look like secrets or are sockets, and are empty in the box")
    for box, where in ((shop.copy, ""), *((b, f" in {short(str(b.project), home)}") for b in shop.folders)):
        if found := box.in_git():
            lines.append(f"reads    files named like secrets{where}, because they are in git: {_some(found)} · take one out of git "
                         "(git rm --cached) and it stays out of the box")
    if gate.subagents is not None:
        lines.append(f"starts   sub-agents, up to {gate.subagents.cfg.at_once} at once · they only read what it can read here, and end with the task")
    if gate.questions is not None and preview("Question", {"question": "?", "choices": ["1", "2"]})[0].verdict is Verdict.ALLOW:
        lines.append("asks     you questions with a few choices · an answer is only text for the agent and approves nothing")
    if gate.todo is not None and preview("Todo", {"items": []})[0].verdict is Verdict.ALLOW:
        lines.append("keeps    a task list for longer work, which you see (:todo) · nothing is decided by it")
    if gate.skills is not None and preview("Skill", {"action": "load", "name": "x"})[0].verdict is Verdict.ALLOW:
        names = [s.name for s in gate.skills.usable()]
        lines.append(f"loads    skills ({_some(names, 10) if names else 'there are none now'}) · their scripts run only in the box; it can propose a new "
                     "one, which is saved only after you saw it and said yes (:skill)")
    if gate.mcp is not None:
        for e in gate.mcp.wanted():
            s = gate.mcp.found.get(e.name)
            now = (f"your rule denies it: {rule}" if (rule := gate.mcp.denied(e.name)) else "not started yet" if s is None else
                   "it can't be used now (:mcp says why)" if s.why else f"tools: {_some([t.name for t in s.tools]) or 'none'}")
            lines.append(f"starts   the MCP server {e.name}: {e.command} · it has what a command in the box has, no network, and ends with the box · {now}")
    program = gate.browser.program() if gate.browser is not None else None
    if program:
        how = preview("Browser", {"action": "read"})[0].verdict
        does = {Verdict.ALLOW: "starts   ", Verdict.ASK: "asks for "}.get(how)
        if does:
            lines.append(f"{does}a browser of its own ({program}), to test web apps · it reaches only servers in the box, has none of your logins, "
                         f"and ends with the box; screenshots are kept for you in {short(str(pictures()), home)}")
    no_screen = gate.screen.missing() if gate.screen is not None else []
    if gate.screen is not None and not no_screen:
        does = {Verdict.ALLOW: "starts   ", Verdict.ASK: "asks for "}.get(preview("Screen", {"action": "windows"})[0].verdict)
        if does:
            lines.append(f"{does}a screen of its own (headless sway), for programs with windows · your display, clipboard, keyboard, D-Bus and GPU "
                         f"aren't there, and it ends with the box; screenshots are kept for you in {short(str(pictures()), home)}")
    images = [m for m in there if m.group == wall.IMAGES]
    fast = any(m.group == wall.DEVICES for m in there)
    lines += [f"reads    {short(m.src, home)} · {m.note} for VMs, never changed (:config: [doors] images)" for m in images]
    lines += [f"uses     {m.dst} · {m.note}: every program in the box can use it (:config: kvm under [doors])" for m in there if m.group == wall.DEVICES]
    no_vm = gate.vm.missing() if gate.vm is not None else []
    if gate.vm is not None and not no_vm:
        does = {Verdict.ALLOW: "starts   ", Verdict.ASK: "asks for "}.get(preview("VM", {"action": "stop"})[0].verdict)
        if does and images:
            lines.append(f"{does}a virtual machine from your images, one at a time · {gate.vm.limits()}; it reaches only the box, and ends with it; "
                         + ("KVM is open" if fast else "KVM is closed, so it's slow (kvm = true under [doors], in your own file only)"))
        elif does:
            lines.append(f"         no virtual machine: your settings name no image ([doors] images, in your own file only) · KVM is {'open' if fast else 'closed'}")
    out: list[Section] = [("In the box, without asking (it has no network)", lines)]

    found, _ = grouped(gate.rules, project, preview, doors(gate.rules, project, tuple(shown(n) for n in gate.protected.now().names)))
    for verdict, title in ((Verdict.ALLOW, "Doors that open by themselves"), (Verdict.ASK, "Doors that need your yes"),
                           (Verdict.DENY, "Never")):
        if found[verdict]:
            out.append((title, found[verdict]))

    out += who_asked(gate)
    out += rules_from(gate)

    left = []
    secret = shop.copy.kept_back()
    if secret:
        left.append(f"files that look like secrets, or that your rules don't let it read: {_some(secret)}")
    for box in shop.folders:
        if hidden_there := box.kept_back():
            left.append(f"the same in {short(str(box.project), home)}: {_some(hidden_there)}")
        left += [f"not added: {short(str(box.project), home)}: {why}" for why in box.git_left_out]
    for folder, names in tooldoor.not_in_the_box(there, sandbox.SANDBOX_PATH or os.environ.get("PATH", ""), project).items():
        left.append(f"programs in {short(folder, home)}: {_some(names, 8)}")
    left += [f"not added: {r}" for r in [*shop.remarks, *shop.folder_notes, *shop.copy.git_left_out]]
    if gate.browser is not None and not program:
        left.append(missing())
    if no_screen:
        left.append(missing_text(no_screen))
    if no_vm:
        left.append(no_vm_text(no_vm))
    if left:
        out.append(("Not in the box (:config: under [doors], tools puts a program in and folders a folder, to read or to change)", left))
    always = ["Claude's service sees whatever the agent reads. The box can't change that."]
    if opened:
        always.append("What it reads in the folders you opened can leave through every door above: a web address, a search, a "
                      "command on your computer, and files it writes in your project.")
    if changes := [short(m.dst, home) for m in opened if m.how == "write"]:
        always.append(f"Its work in {_some(changes)} comes out after each task like the project's. Whatever else uses that folder "
                      "then runs the agent's code.")
    if fast:
        always.append("With KVM open, programs in the box can talk to a part of your computer's kernel. With a bug in it, one could get out of the box.")
    out.append(("Always", always))
    return out


def one_line(gate: Any) -> str:
    """Under the input while you work."""
    tools = {m.dst for m in gate.shop.mounts if m.group == wall.TOOLS and m.note != "covered"}
    web = getattr(gate.rules, "web", "ask")
    n, w, c = len(gate.shop.folders), len(gate.shop.writable), len(commanddoor.listed(gate.project_root))
    kvm = ", KVM" if any(m.group == wall.DEVICES for m in gate.shop.mounts) else ""
    return f"box: this project, " + (f"{n} open folder{'s' * (n != 1)}{f' ({w} to change)' if w else ''}, " if n else "") + f"{len(tools)} tool{'s' * (len(tools) != 1)}" + (", web docs" if web == "docs" else "") + (f", {c} command{'s' * (c != 1)} on your computer" if c else "") + kvm
