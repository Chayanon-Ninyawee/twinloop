# More tools: skills, sub-agents, review, browser, windows, VMs, MCP

What the agent can use beyond files and commands. Part of the [twinloop manual](README.md).

## Skills (`:skill`)

A skill is a folder with instructions for one kind of task, and scripts if it needs them, in the format of [agentskills.io](https://agentskills.io/specification):

```
release-notes/
  SKILL.md            ---
                      name: release-notes
                      description: Writes release notes from the git log. Use it when a version is released.
                      ---
                      1. Run scripts/commits.sh ...
  scripts/commits.sh
```

| Where | For |
|---|---|
| `~/.local/share/twinloop/skills/`, `~/.agents/skills/` | you, in all projects |
| `.twinloop/skills/`, `.agents/skills/` in a project | everyone who works on it |

The agent sees only the names and descriptions, and loads the whole text when a task fits.

| Command | Does |
|---|---|
| `:skill` | lists them, and says why one isn't used |
| `:skill <name> [what to do]` | starts one |
| `:skill new` | shows what the agent proposes, and saves it if you say yes |
| `:skill suggest` | shows which commands the agent ran one after another in 3 or more tasks (`hint_after_tasks`, below), and why one gets no hint |
| `:trust` | shows new and changed skills of the project, to trust them |

- **A project's skills count only after you trusted them**, with exactly these files. If one changes (a `git pull`, the agent), it's left out until you trust it again.
  Yours count at once, unless they are in a folder where the agent's work comes out: then they need your trust too.
- **A skill has no rights.** Its scripts run only in the box. It can't change rules, open doors or approve anything, whatever it says, and twinloop ignores `allowed-tools`.
  It can still give the agent bad advice, so read a project's skill before you trust it.
- **The agent can propose one** after a task. twinloop tells you in one line. `:skill new` shows all of it, then `y` saves it for all your projects and `p` for this one.
  Until then nothing is saved. If it replaces one, the old version is kept in `~/.local/state/twinloop/replaced-skills/`.
- **A skill that was wrong can get better.** After a task in which the agent loaded a skill, twinloop puts a hint in front of your next message in the same
  conversation: if the agent had to work around an instruction that was wrong, out of date or missing, it should propose a new version. The hint names only the skills
  of that task, comes once, and costs no extra turn. A `:goal` counts as one task: its rounds get no hint, the first message after it does. It's only text for the agent:
  nothing is saved or allowed by it, and there is still at most one proposal for a task.
- **`:skill new` shows what a new version changes.** If the proposal has the name of a skill there is, you first see the lines added and removed and the files added
  and removed, against the one the agent loads, and then the whole new text. If the name exists both in your folder and in the project, it says where the other one is,
  and that the diff isn't against it. A proposal with a new name is shown as before.
- **Commands the agent runs again and again can become a skill.** twinloop looks in its own logs of this project, without a model: if the agent ran the same
  Bash commands one after another in at least 3 tasks (`hint_after_tasks`, below), it gets one hint in front of a task, with the commands and the number of tasks, and may propose a skill.
  Commands count as the same without paths, numbers and quoted text; repeats in one task count once, and other projects never. A sequence
  needs at least two steps that do more than read or search (`ls`, `cat`, `grep`, `sed`, `find`, `git status`, `git diff` ... don't count). `:skill suggest` shows you what was
  found. The hint is only text: it saves and allows nothing, and a skill is still saved only by your yes in `:skill new`. There is none for a sequence a usable
  skill already names, none again after your `n` to a proposal for it (kept in `~/.local/state/twinloop/skill-hints.json`; Enter is no answer), none in a `:goal`,
  and each sequence is hinted at most once while twinloop runs. Whether a skill covers a sequence is judged by the commands in its text, so it's a guess.
- **The hints are yours to switch off and tune**:

  ```toml
  [skills]                    # ~/.config/twinloop/config.toml only: a project file can't change these
  hints = true                # false: the agent gets neither hint (after a task with a loaded skill, and for commands that come again)
  hint_after_tasks = 3        # in how many tasks the same commands must come one after another, 2 to 1,000
  ```

  With `hints = false` skills work as before, and `:skill suggest` still shows what was found and says that hints are off.
  `hint_after_tasks` also decides what `:skill suggest` lists. A wrong value (not `true` or `false`, not a whole number, below or above
  what is allowed, an unknown name) stops twinloop at the start and says which line and what is allowed. Both count from the next start.
- Links in a skill, or a name that isn't its folder's, make it unusable. Files that may hold passwords or keys are left out.
- `deny = ["Skill"]` under `[permissions]` turns them off for the agent. They need the box.

## Sub-agents

The agent can start several helpers at the same time, for example to look at four parts of a project at once. They read a lot and
give back a short answer, so the main conversation stays small. The agent decides when to use them; you can also ask for it
("use sub-agents to compare the three parsers").

- **They only read.** Each has Read, Grep and Glob, on the box's copy of your project, in a box where nothing can be changed. No edits, no
  commands, no web, no sub-agents of their own, and they never ask you anything. Your deny rules and hidden files with passwords or keys hold for them too, and what your
  `ask` rules cover is refused. A `deny` or `ask` rule for `Subagents` itself blocks them, or asks you before each start.
- **They know only their task**, as the agent wrote it: not your conversation, the memory notes or `CLAUDE.md` as instructions.
- The agent waits until all have ended. If one fails or reaches a limit, the agent is told which and why, and still gets the other answers.
- **Watch them with Ctrl+O:** each has a tab named after its task, with what it reads and how it ended. Ctrl+C stops all of them with the task.
- **Their box needs the agent's box shut.** A program the agent left running with `&`, such as a server, ends when sub-agents start. The agent is told.
- Their use counts toward your usage and toward a goal's `max_tokens`. Their answers can be wrong, like any model's.

They work with every engine, but only in the box: not with `--no-box`.

```toml
[subagents]                 # ~/.config/twinloop/config.toml only: a project file can't change these
at_once = 4                 # how many may run at the same time, 0 to 10; 0: the agent can't start any
steps = 40                  # tool calls for each
max_tokens = 100000         # new tokens for each, cached ones not counted
model = ""                  # empty: the model the main agent uses at that moment
minutes = 20                # each ends after that long, 1 to 1,440; what it found so far is not lost
answer_chars = 8000         # a longer answer is cut and says so, 500 to 1,000,000
```

At 70% of its tokens, or after its last step, a helper gets no more tools and is told to answer with what it has; the agent is told that parts may be missing.
By default that's enough for about 140 KB of files each, so big reviews need small parts or a higher limit.

If the agent asks for more than `at_once`, none of them starts, and it's told to combine the work into fewer. Each also ends after `minutes` (20), and an
answer longer than `answer_chars` (8,000) is cut and says so; the agent and each sub-agent are told the number in use. The token limit is checked each time the engine reports its use, so
one can go a little over it. A wrong value stops twinloop at the start, with the line and what is allowed.

## Looking for bugs in your changes (`:review`)

`:review` has sub-agents look for bugs in what you haven't committed. A second sub-agent then tries to disprove each finding, and you see only
those that survive.

```
:review
uncommitted changes: 14 files in 3 parts, one sub-agent each
  then one more for each finding, to disprove it · nothing is changed · Ctrl+O watches them · Ctrl+C stops

1 finding that another sub-agent couldn't disprove:
   1  src/login.py:42 · sure: high
      │ With an empty password the check is skipped, so anyone gets in.
  not shown: 2 disproved
  not reviewed, or not all of it:
    uv.lock: made by a tool
  models looked for these: they miss bugs and can be wrong, so code without a finding can still have some · 214,300 new tokens
  :review fix <n ...> or :review fix all gives them to the agent
```

| Command | What it does |
|---|---|
| `:review` | Everything that isn't committed: staged or not, and new files that git doesn't ignore. |
| `:review <commit or branch>` | Everything since then, with what isn't committed. For a branch: since yours left it, so not what others did there. |
| `:review fix <n ...>`, `:review fix all` | Gives those findings to the agent as a task. It checks each one before it changes anything. |

- **Parts and rounds.** The changes are split so that each part takes about a third of what a sub-agent can read; the rest is for the code around
  them. The limits under `[subagents]` hold (see above): with more parts than `at_once`, it works in rounds.
- **The second sub-agent** gets the finding and the files, not the first one's reasons or how sure it was. "Sure" is what the less sure of the two says.
  Findings that were disproved, or couldn't be checked, are only counted. Ctrl+O still has the tabs of the latest sub-agents.
- **What wasn't reviewed is named, with the reason**: a part whose sub-agent failed, was stopped or reached a limit, and files that nobody can or should
  read there: not text, over 512 KB, lock files, submodules, installed packages, twinloop's notes, and names that may hold passwords or keys.
- **It changes nothing**, and never says that the code is free of bugs. Ctrl+C stops it and shows what it has so far.
- **Reading the changes runs nothing from the repository.** twinloop compares the files itself, because `git diff` can start programs that a repository's
  settings name. So a file that a git filter changes (such as `nbstripout`) is compared as it is on your disk.
- It uses tokens: one sub-agent per part and one per finding, each up to `max_tokens`. The last line says how many.
- Only you can start it. It needs the box and runs between tasks, not while the work of a stopped goal waits in the box.

## Testing web apps in a browser

The agent can use a web app the way a person does: open a page, click, type, press keys, choose from lists, scroll, wait for a text, look at
the page and take screenshots, and read console messages and failed requests. Ask for it in your own words ("start the app, fill in the
sign-up form and find out why Send does nothing").

- **It needs Chromium on your computer** (`/usr/bin/chromium-browser`, or `chromium`): on Fedora `sudo dnf install chromium`. Without one, `:access` and the
  agent tell you the command. After installing it, type `:new` or start twinloop again.
- **It runs in the box**, without a window and with an empty profile that is gone when it closes. Your own browser, its profile and its logins are never
  touched. The box has no network, so it only reaches servers the agent started there: not the internet, and not servers on your computer.
- **Screenshots** go to the agent as pictures, and to you: Ctrl+O shows where each one is saved (`~/.local/state/twinloop/screenshots`, the latest 200).
- Pages that ask something (`confirm`, `alert`) get OK, and the agent is told. Downloads are stopped. A missing `favicon.ico` isn't reported, and a page is
  always told it's online (`navigator.onLine`), because many apps stop working otherwise.
- It doesn't ask, like everything in the box. `deny = ["Browser"]` turns it off, and `ask = ["Browser"]` asks before each step.
- The browser ends when the box restarts, for example after an install, when sub-agents start, or when the task ends.

It works with every engine, but only for the main agent and a [goal's tester](goals.md#goals-goal), and only in the box: not with `--no-box`.

## Using programs with windows

The agent can start any Linux program with a window, Wayland or X11, on a screen of its own, and use it: look at it, move the mouse, click, drag, scroll,
type, press keys, and wait until the picture stops changing. Ask for it in your own words ("start the editor, open the settings and check that the
Save button works").

- **It needs `sway`, `grim` and `Xwayland` on your computer**: on Fedora `sudo dnf install sway grim xorg-x11-server-Xwayland`. SwayFX works too. If one
  is missing, `:access` and the agent name it, with the command for your system. After installing, type `:new` or start twinloop again.
- **The screen is in the box** and has no monitor: you don't see windows appear. Your own display, clipboard, keyboard, D-Bus and GPU aren't in the box,
  so nothing there can reach them. Everything is drawn by the processor: fine for normal programs, slow for 3D.
- Only programs in the box can be started: those in `/usr`, in your tool folders (`tools` in your settings), and what the agent built in the project.
- **Screenshots** go to the agent as pictures, and to you: Ctrl+O shows where each one is saved (the same folder as the browser's).
- The screen has 1280x800 pixels at first, and the agent can change that (320x240 to 3840x2160). Bigger ones are scaled down in the pictures; it clicks
  by what it sees in them. With SwayFX both sides are rounded up to a multiple of 4.
- Some programs miss D-Bus, sound, the network or a login keyring, which the box doesn't have. For D-Bus the agent can use `dbus-run-session`.
- It doesn't ask, like everything in the box. `deny = ["Screen"]` turns it off, and `ask = ["Screen"]` asks before each step. Your rules for `Bash(...)`
  also hold for the command that starts a program, but not for what the agent then types into it (a terminal, for example).
- The screen and all programs on it end when the box restarts, for example after an install, when sub-agents start, or when the task ends.

Only for the main agent and a goal's tester, and only in the box, like the browser.

## Testing in a virtual machine

The agent can start a whole other system in the box and use it: read its serial console, look at its screen, type, press keys, click, carry files in and out,
and go back to a snapshot. You choose which systems. Ask for it in your own words ("install the package in the debian VM and check that the service starts").

```toml
# .twinloop.local.toml (:config)
[doors]
images = [{ name = "debian", path = "~/vms/debian-13.qcow2" }]
kvm    = true        # faster, less safe: see below
```

Taking a line out takes the image off the list (the file stays). `:access` shows the images, and whether KVM is open.

- **It needs QEMU on your computer**: on Fedora `sudo dnf install qemu-system-x86-core qemu-img`. If it's missing, `:access` and the agent tell you the
  command for your system. For `uefi`, also `edk2-ovmf` (`ovmf` on Debian).
- **Images** are files you have: qcow2, raw, or an ISO to install from (it gets an empty disk). Only x86-64. twinloop downloads none. Not possible: a layer
  over another image, a packed file, other formats (twinloop says how to convert), and files in the project or in a folder you opened to change.
- **Your image is never changed.** It's in the box read only, and every start writes to a new layer that is thrown away when the VM stops. Snapshots
  last until then too. So an installation from an ISO is gone as well: to keep a system, install it yourself and register the result.
- **The agent can read everything in an image**, also passwords and keys, and Claude's service sees what it reads. Use images without secrets.
- **Its network ends at the box.** The VM reaches servers the agent runs there (at `10.0.2.2`), and the box reaches ports of the VM. No internet, and nothing on your
  computer or your local network. None of your devices or folders are in it. Packages it needs must be in the image or be copied in.
- **Files** travel on a USB stick (FAT, up to about 1 GB) that is plugged into the VM. The system in the VM may have to mount it.
- **Cloud images** have no password. The agent can give them a cloud-init file that makes a user.
- **Screenshots** go to the agent as pictures, and to you, as the browser's do.
- One VM at a time. It ends when the box restarts: after an install, when sub-agents start, and when the task ends.
- It doesn't ask, like everything in the box. `deny = ["VM"]` turns it off, and `ask = ["VM"]` asks before each step.

What a VM may take is set in your own config:

```toml
[vm]               # ~/.config/twinloop/config.toml only: a project file can't change these
memory = 2048      # MB
processors = 2
disk = 10          # GB for what it changes, snapshots included; at most 20
```

The limits for the whole box count too: a VM with more memory than those allow stops the box. The agent could also start QEMU itself with a command: then only the
box's limits hold, and the wall is the same.

**KVM** lets a VM run at nearly the full speed of your processor. Without it QEMU imitates a processor: everything works, but a normal system can take
minutes to start, and twinloop says that it runs slowly. KVM is off until `kvm = true` is in your own file for this project (never the shared one), and twinloop
reminds you at each start while it's on.

The risk: KVM is a part of your computer's kernel, reached through `/dev/kvm`. When it's open, every program in the box can talk to it, not only QEMU. If KVM has a bug,
and such bugs have been found before, a malicious program could use it to get out of the box, with full power over your computer, or to
crash it. Keep your kernel up to date, and leave KVM closed in projects whose packages or code you don't trust. Sub-agents, reviewers and drafts never get it. The check of a goal,
its tester and `:run` do, because they run in the same kind of box as the agent.

Only for the main agent and a goal's tester, and only in the box, like the browser.

## MCP servers in the box (`:mcp`)

An [MCP](https://modelcontextprotocol.io) server is a program that offers tools, for example to look into a database file. twinloop can start one in the box and offer its
tools to the agent:

```toml
# .twinloop.local.toml, or .twinloop.toml to share it (:config)
[doors]
mcp = [{ name = "db", command = "uv run db-server --file data.sqlite" }]
```

A new one starts with the next task. `:mcp` tries them now and shows their tools, and why one can't be used.

- **It must be there already.** The box has no network, so `npx` or `uvx` can't download it at that moment. Install it as a package of the project, or put its program in with `tools` in your settings.
- **Not supported: remote servers** (an `https://` address, `mcp-remote`) **and servers that need a login.** A server has no network, no passwords and no keys, and twinloop
  refuses a command that has an address elsewhere or looks like it holds a key.
- **It can do what a command in the box can, and no more.** It sees the copy of your project, and its changes there come out with the agent's work. It ends with the box: after each task,
  and when sub-agents start. The next use starts it again.
- Its tools are called `mcp_<server>_<tool>`, such as `mcp_db_query`. They don't ask, like everything in the box. `ask = ["mcp_db"]` or `deny = ["mcp_db_query"]` changes that.
- **What a server says is only data**, but the agent reads it, so a bad server can try to trick it. twinloop starts the servers before each task, and
  **if a tool's description changed since you last saw it, you see the old and the new one.**
- If a server crashes or takes too long, the agent gets an error and goes on. A call may take 2 minutes.
- At most 10 servers with 50 tools each. Every tool costs a little of each message, so remove what you don't use.
- One in the shared file asks everyone else at start, with the exact command.

Only the main agent has them, and only in the box: not reviewers, testers, sub-agents, or `--no-box`.
