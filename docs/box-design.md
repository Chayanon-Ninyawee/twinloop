# The box: design

Status: **all six steps are built.** The manual (`docs/manual/`) describes what exists.

## The rule

> Inside the box the agent does anything, without asking. It can reach nothing
> except the project. Everything else is a door, and every door is shown.

Two things can't be closed: Claude's API (the agent needs it, so Claude sees what
the agent reads) and the system's programs (read-only).

## Overview

```
YOUR COMPUTER
  you - UI - goal loop - gate (doors) - log, undo
                 |
  claude CLI + its login file: thinks, talks to the API,
  has no file or shell tools of its own
=================|================ the wall (bubblewrap) ===
THE BOX          |
  helper: Read, Write, Edit, Glob, Grep, Bash, Browser, Screen, VM; the client of MCP servers
  copy of the project with its own git, copy of the memory notes
```

- The CLI's own file and shell tools are switched off (`tools=`). Ours reach the
  helper through **one** in-process SDK server, the only one the CLI and the SDK know of. MCP servers
  you add (`:mcp`) run in the box, and their tools are offered through that same one.
- twinloop never reads the login file, and the box never contains it.
- `WebFetch` and `WebSearch` stay the CLI's own. They are doors and go through the gate.
- The CLI's working folder is your real project, so old conversations continue. It
  runs git where it works, so it gets `GIT_DIR=/dev/null`; it never works in the
  box's files, whose git settings belong to the agent.
- The wall sits behind a small interface (call, shut, close), so a VM can
  replace bubblewrap later.

## What the box contains

It starts **empty**. One list adds things, and the access screen is drawn from
that same list.

| In the box | How |
|---|---|
| Copy of the project | read, write. Without files that look like secrets |
| Copy of the memory notes | read, write. Checked on the way out |
| `/usr`, a few files from `/etc` | read only |
| Tool folders: well-known ones, and what you add (`tools` in your settings) | read only, shown |
| Folders you open (`folders` in your settings) | a copy, to read or also to change |
| Files you drag into the input box | a copy to read, until `:new` |
| Images for virtual machines (`images` in your own file) | read only, shown |
| `/dev/kvm` | only with `kvm = true` in your own file |
| `/tmp`, its own localhost | private |

The `/tmp` of a session is `tmp-<session>` in twinloop's state folder, with a mark `tmp-<session>.used` beside it that twinloop
writes when the session uses the folder and when it ends (commands in the box can't reach the mark). `sandbox.clean_tmp` deletes
folders whose mark is older than two days: in a daemon thread that `Repl.clean_old_tmp` starts once the start is through, so no
prompt, task or exit waits for it. It never takes the running session's folder, renames a folder to `gone-tmp-…` before it
deletes it (a cleanup that was cut off is finished by the next one, whatever the folder's time says), and a folder without
a mark, from an older twinloop, goes by its own time. `session_tmp()` itself deletes nothing.

The sandbox before it did the opposite: it showed the whole computer read-only and hid parts.

One box stays open while twinloop runs. It has limits for memory, number of processes and disk.

## Doors

| Door | Rule | What it adds to the risk |
|---|---|---|
| Project into the box | automatic, no secrets | secrets are recognised by name only, so one can slip in |
| Work out of the box | after each task (with `:goal`: when the goal is reached), checked, one `:undo` | code you later run yourself |
| Files that run by themselves (`.envrc`, hooks, editor tasks) | wait in `:waiting`, never interrupt | they'd run outside the box without you starting them |
| Commits on a protected branch (`[git] protected`) | never: they stay in the box, and the branch is never moved, made or checked out for you | none: it only closes. Files of that work still come out, uncommitted |
| A goal's branch rebuilt on the moved main branch (catching up) | twinloop's own replay, or the agent's rebuild after twinloop compared it commit by commit; only after the branch's check passed; your branch is replaced only when twinloop made it and nobody else touched it, else a new name; one `:undo` | a branch of yours gets other commits; nothing is deleted or pushed |
| Packages (PyPI, npm) | automatic, exact hosts | a bad package runs, but only in the box |
| Trusted sites | automatic, exact hosts | pages can try to trick the agent |
| Other sites, web search | ask | the address or search text can carry data out |
| Another folder | only you open it: a line under `folders`, read-only unless it says `access = "write"` | its contents reach Claude |
| A dropped file or folder | asks you, every time, before anything is read; a copy without secrets or links, until `:new` | its contents reach Claude |
| An image for VMs | only you add it: a line under `images` in your own file, read only | its contents reach Claude |
| `/dev/kvm` | only you open it: `kvm = true` in your own file, per project | every program in the box can reach a part of the kernel |
| One exact command | only you allow it: a line under `commands`, until its program changes | runs whenever the agent likes; its output reaches Claude |
| An MCP server in the box | only you add it: a line under `mcp`, per project | its tools speak to the agent in the server's words |
| `git push` | ask, every time, showing exactly what goes where | the commits are out for good |
| Your computer | ask | full access |

The agent can ask for a door, never open one. With a folder open, the access screen says
that what the agent reads there can leave through every other door.

Doors are lines in two files: `.twinloop.toml` (shared through git) and `.twinloop.local.toml`
(only yours, out of git and out of the box). No file opens anything by being there: each door and
each looser rule needs your yes, and your answers are kept outside the project, because a saved
yes must be impossible to fake. There are two ways to that yes: the question at start, and
writing the line yourself with `:config`, where twinloop hands your editor a copy and takes
only what is new when it closes as yours. A line the agent, a `git pull` or a zip put there
was in the file before, so it asks. `docs/manual/approvals.md`, "Settings in files"; `docs/architecture.md`,
"Settings in files".

**Protected branches.** The work-out door has one rule that only you set: `protected = ["main"]` under `[git]`, in either
project file and never in the user config: a branch belongs to one repository. It is read outside the box, from your files, at the moment commits come out
(`Box._bring_repo`), and `box_git.bring_commits` skips a protected name before it packs anything. So it doesn't matter what
the box's git says or what the agent wrote into its copy of `.twinloop.toml`: that file is protected, its change waits for
your yes, and until then your file is the one that is read. Names only add up across the two files, which is why the
shared file's line needs no yes: it can close and never open. `protected = []` closes nothing and ends the reminder, so
it needs no yes either. The reminder itself is words for the agent, found from files without a model (`protected.reminder`).
Details: `docs/architecture.md`, "Protected branches".

## What you see (`:access`)

A short version at the start, one line under the input while working, the full
screen with `:access` (replaces `:perms`), and the doors used in the final report.

## The goal loop

1. You give a goal and its check command, as the goal's last line (`check:`). Without a
   check no goal starts: the agent first reads the project, asks you and proposes one, and you say yes to it.
2. The agent works and commits as it likes.
3. When it says it's done, **twinloop** runs the check in a fresh box over the
   same files. The agent's word doesn't count.
4. Failed: the result goes back to the agent. Passed: a reviewer (`reviewer.py`)
   that sees only the goal and the project can still say no, and its reasons go
   to the agent. Then, if you turned it on, a tester (`tester.py`) uses the app,
   and its problems go to the agent. Otherwise the work comes out.
5. One report: the agent's conclusion (its `CONCLUSION:` part, shown only here and marked as its words), what changed, the check's result, doors used, what waits, and
   **whether tests or the check itself were changed**. One `:undo`, commits included.

Files the goal froze (its `freeze:` line) are your version again before each check
(`Box.put_back`), compiled files and package folders inside are removed, and commits that
changed them make the check fail. The reviewer has its own box, where everything is
read-only, `/tmp` is empty and there are no memory notes (`Workshop.for_reviewer`).

It stops when the goal is reached, when you stop it, at a limit you set, when the
agent needs you or twice says it's impossible, after 3 noes from the reviewer or
the tester, or after 3 rounds without progress (fewer failures or a new failure counts as
progress). Then the work stays in the box: continue, bring out, or drop.
`always_continue` under `[goal]` skips the no-progress stop. The limits still hold.
Errors of the service are tried again after a wait (`Done.temporary`).

`:goal <what you want>` without a `check:` line (`draft.py`) has the goal written down first, after questions to you (`docs/architecture.md`, "Starting a goal"). Its engine has the
reviewer's kind of gate and box, so it only reads. Its check is tried with
`gate.try_check`: a fresh box where everything the box could write to is a
throwaway layer, so neither the project, its git nor a stopped goal's work changes.
Nothing is saved before the user's yes: `y` makes it a goal like one the user typed (`Repl._new_goal`: it starts, or waits its turn),
with the draft's own check and frozen files.

A goal's check and frozen files are its own (`goalqueue.its_own` reads the last lines `check:` and `freeze:`; `Saved` keeps them
only while a goal that stopped waits). There is no check of the project: what `:check` and `:freeze` once held is kept as
`Saved.old_check` and `old_freeze`, only to tell the user once. The agent can't propose a check, and `check` under `[doors]` opens nothing.

A passing check proves only what it checks: the agent writes code *and* can write
tests, so the report must make changed tests easy to see.

### The tester

`tester.py`, only with `tester = true` in the user config. Like the reviewer it can only say no, and it comes after it.

- **What it's told**: the goal. Not the check, its output, the changes, or problems found earlier.
- **Its box** (`Workshop.for_tester`) has the same files, and packages installed fresh from the lock file like the check's. Everything the agent's
  box can write to is a throwaway layer here. `.git` and the memory notes aren't mounted. Its `/tmp` is a new folder on the disk, because a VM's
  layer could fill the memory; it's deleted afterwards. The agent's box is shut and `gate.on_box` held for all that time.
- **Its gate** (`gate.for_test`) allows Read, Grep, Glob and Bash, and Browser, Screen and VM of its own if the main agent has them. Whatever would run
  outside the box is denied, commands from your settings too. Installs don't download. Your deny rules hold, and what would ask is denied.
- **Its report** is read by `tester.report()`. "Does not work" needs a complete problem, "works" must name none, and both need a list of what was
  tried and at least one command or action that worked. A screenshot is a number that `gate.use` gave when twinloop saved the picture, so the box
  can't pass off another file. "None" counts only if it never saw the app in a browser, on a screen or in a VM.
- **Incomplete**: one more turn in the same box. After that it's like the reviewer: a second try, waits when the service fails, then the goal stops.
- **The pictures** of the problems are copied next to the box and mounted read only at `/run/twinloop/tester` for the main agent until the goal ends.

### The list of goals

One command, `:goal`, and one list (`goalqueue.py`), which mostly holds one goal; `aside.py` moves work out of the way.

- `Repl._new_goal` puts a goal on the list. It starts (`goalqueue.start(here=...)`, in the conversation the user is in) only if nothing
  runs, no goal waits and none has stopped with its work in the box. Otherwise it waits, and only `:goal continue` works on the list:
  first the goal in the box, then those that wait, each in a fresh conversation. A new goal never goes on from another's unfinished work.
- One goal with none waiting is `Run.single`: no summary and no heading, its own report says everything. Work is set aside only
  when another goal is about to start.

- `queue.json` and `goal.json` lie next to the box, never in it. Each goal has its
  own check and frozen files there, its own task id (so its own `:undo`) and conversation.
- The memory notes of a goal that waited are held (`Notes.hold`): they leave with its
  work, not between rounds.
- What must not reach the next goal moves to `aside/<id>/` as a whole: the files, git,
  opened folders, notes, the box's packages and its `/tmp`. Picking single files
  would miss copies the agent made. This holds for a skipped goal, and for
  one that passed but left something behind (held files, conflicts, commits).
- The moves are renames, written down first (`moving.json`). `gate._fill()` finishes them
  after a crash, before anything else touches the box.
- `:waiting` and `:goal out <n>` run the usual `bring_out()` on that place
  (`gate.kept_shop`), with all its rules. Nothing ever runs there.

Mails about goals and approvals (`notify.py`) aren't a door: the agent can't reach them, and nothing it writes gets into one.
See "Mails" in `architecture.md`.

## Sub-agents

`subagents.py`, one tool: `Subagents(tasks: [...])`. The main agent hands out questions and goes on when all have ended.

- **Ours, not the SDK's.** The CLI passes in a way to make an engine for a gate, so it works
  for every engine, and `harden()` keeps the SDK's agents off. The tool is offered by
  `gate.specs()`, and only if `gate.subagents` is set: for the main agent in the box, never for
  the reviewer, a draft, memory cleanup or a sub-agent. `check()` denies it anywhere else.
- **Their gate** (`gate.for_subagent`) is the reviewer's kind: only Read, Grep and Glob. What
  would ask is denied. They get their task and `SUBAGENT_GUIDANCE`, nothing else;
  the CLI's own memory is off (for the reviewer and drafts too).
- **One box, only while the main one is shut.** bwrap follows links to mount points, so
  a box may only open while nothing can write to the files. So `_enter()` takes `gate.on_box`
  and shuts the main box; then all that run share one read-only box; the last one closes it. Refreshing,
  bringing out, checks and commands for outside need the same two locks, so they wait.
  Their file work runs in threads, which can't be stopped: when Ctrl+C cancels one, `gate._to_the_end()` waits for the
  thread before the locks go, so nothing opens the box over a half-refreshed copy.
  The price: programs left running with `&` end.
- **No queue.** Places are taken before the first `await`, over all calls together. Too many: all of
  the call is refused, with the limit and what to do. A waiting line would hide how long it takes.
- **Ending.** Each call runs in a task of its own and is cancelled at most once, so closing
  the box is never broken off. Ctrl+C, a limit or an error end in
  `gate.end_subagents()`, which returns when all are gone; new ones need a new task.
- **Near a limit** (70% of the tokens, or all steps used) the gate denies every further call and says to answer
  now (`_must_answer`). It only denies. Without it, four real sub-agents used 400,000 tokens and said nothing (2026-12-25).
  One big step can still pass the hard limit, which stops it at once.
- **Answers** are text for the model, cut at 8,000 characters, each between marks made up for that
  call, so one can't pass for another's.
- **Tokens** go to the goal's limit as they are used, not into the size of the main conversation.
  Their log records have a type of their own, so continuing and `:approvals` leave them out.
- **`:review`** (`codereview.py`) uses them too, through `Subagents.ask()`: only you start that, and what they answer goes to your screen, not to the agent.
- The CLI may move a long tool call to the background; `CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS=0` turns that off.

## Questions

`questions.py`, one tool: `Question(question, choices)`. The main agent asks the user, and waits. With `chose` and `why` the same tool notes a decision and asks nobody.

- **Kept apart from approvals.** `check()` allows the call, `gate.use()` asks. The event is `QuestionAsked`, the answer a `Reply`; the gate's approvals only
  accept an `events.Answer`, and the two wait in different places. So no mistake in the UI can turn one into the other. What the agent gets says it approves nothing.
- **Who gets it.** `gate.specs()` offers it only if `gate.questions` is set (by the CLI, for the main agent in the box). `check()` denies it anywhere else.
  A deny rule turns it off; an ask rule changes nothing, because it asks you anyway.
- **The keyboard.** While the box is open, only Tab leads to the answer, also after a pause in typing: stricter than an approval, because an answer may be any
  text. Then one digit picks a choice, but only as the first key. Keys in the first 0.3 s are dropped, as for approvals.
- **Its look.** `render.question()`: no frame, magenta, and `render.words()` puts a bar before every line of the agent's text. Not markdown, which can hide text.
- **Nobody answers**: away, a goal, or no answer in time. The agent is told why and to decide, and the question goes on `Questions.decided` until it was shown. What the agent then notes with `chose` and `why` joins that entry (`_same()`: the same words), and a decision
  without a question before it is an entry of its own. `Repl._show_decided` prints them with numbers and waits for nothing; `questions.listed()` is the same list as data, which `run_one` puts before the user's next message, once.
- One at a time (a lock), so the next one's time starts when it's asked. Ctrl+C ends the one that waits and those behind it.

## The task list

`todo.py`, one tool: `Todo(items: [{text, state}])`. The main agent sends the whole list each time; without `items` it gets the list back.

- **Only shown.** `Repl` reads it for the live line (`Renderer.step`), `:todo`, the viewer (`Folds.pinned`) and a goal's report. `goal.py` only prints
  it, after everything is decided. The reviewer and the tester never get it.
- **Who gets it.** As `Question`: `gate.specs()` offers it if `gate.todo` is set (by the CLI). `deny` and `ask` rules for `Todo` hold.
- **It lives in twinloop**, not in the conversation. After a compaction `TodoList.note()` puts it in front of the next task, once. Each change is a
  `todo` record in the log; `todo.load()` finds the latest one of a conversation when you continue, also from a task that was cut off (its log has no
  `turn_end`). `restore()` logs it again, so the next continue finds it too. `:new` empties it (`reset` in the log).
- **Its text is a model's.** One line for each item, through `shown()` on every way to the screen, also in the line of the tool call (`todo.brief()`).

## Skills

`skills.py`, one tool: `Skill(action: load | propose)`. The format is that of agentskills.io; what breaks its rules isn't used, and `:skill` says why.

- **Where from.** The user's: `~/.local/share/twinloop/skills`, `~/.agents/skills`. A project's: `.twinloop/skills`, `.agents/skills`. A project's skill comes before the
  user's with the same name, once it's trusted.
- **Trust.** A project's skill counts while the digest of all its files (names, contents, whether they can be run) is the one in `trusted.json`. A copy of what was
  trusted is kept for the diff. One of the user's needs trust too as soon as it lies where the agent's work comes out (the project, a folder opened with `write`), and from
  then on in every project (`Found.asks`): else the agent could change it here and be believed there.
- **The same bytes.** `find()` reads each file once, never through a link. These bytes are compared, given to the agent and put into the box. Files with secret names or
  under a `deny Read(...)` rule are left out, and `:trust` names them.
- **In the box.** Before each task `gate._fill()` calls `Skills.refresh()`, and `Workshop.show_skills()` writes the usable ones to a folder that `plan()` mounts read only at
  `/run/twinloop/skills`. The reviewer, tester and sub-agents have neither the tool nor the folder.
- **What the agent hears.** `Repl._door_news()` puts names and descriptions in front of a task when the list changed, in a new conversation and after a compaction. The text
  comes only from `load`. `:skill <name>` tells the agent to load it: the skill's text never passes for the user's words.
- **No rights.** Nothing reads a skill's text to decide something. `allowed-tools` is only shown as ignored. A command for the computer (`TWINLOOP_OUTSIDE=1`, also one from
  your settings) that names a skill's files is denied (`why_not_outside`). That goes by the command's text, so a copy or a trick gets past it, and then it's an ordinary command
  that asks.
- **Proposals.** `propose` only keeps the files outside the box (`proposed-skills.json`), and refuses characters that can't be seen, very long lines, runs of empty lines
  and what looks like a key. After the task one line says so: no question, because a key typed for something else could answer it. `:skill new` shows all of it, a
  screen at a time; only after the last part is there a `y`. `save()` writes exactly what was shown, and moves the old version aside (`replaced-skills`).
  For a name that exists it first shows what changes against the skill the agent loads. After a task with a loaded skill the agent gets a hint to propose a new
  version if the skill was wrong (`skills.hint`, only words). Both are in `docs/architecture.md`, "Skills".

## The browser

`browser.py` (outside), `box_browser.py` (in the box), one tool: `Browser(action, ...)`.

- **Where it runs.** The helper loads `box_browser.py`, which starts the installed Chromium and speaks DevTools with it over a pipe: no port, no
  WebSocket, no new dependency. It's a process of the box, so its limits count and closing the box ends it. The profile lies in the box's memory.
- **What it reaches** is decided by the wall: the box has no network. `browser.why_not_there()` refuses other addresses earlier only to give a better
  answer. Chromium's own switches are no part of the protection, so its certificate checks can be off for local servers.
- **Who gets it.** Like sub-agents: `gate.specs()` offers it only if `gate.browser` is set (by the CLI, for the main agent in the box, until the session
  ends; by `gate.for_test` for a goal's tester) and a browser is found, only in fixed places in `/usr`. `check()` denies it anywhere else, and wrong inputs too, before they reach the box.
- **Naming elements.** `read` prints the accessibility tree with a name per element (`e5`), valid for that document in that tab. A CSS selector must match
  exactly one element. A click is a real mouse click, and refused if it would land on something else: that is a bug a person would hit too.
- **What it says** is text for the model. Texts of the page are put on one line, so they can't look like twinloop's. A picture is saved
  outside (`browser.save`), under a name of ours, only with the first bytes of a PNG or JPEG, never too big, and only the latest 200.
- **Limits**: 30 s for a wait, 10 s for a command the page must answer, 150 s for a call, 30,000 characters, 3.5 MB per picture, 200 messages.
- One page, one action at a time: calls at the same moment take turns.

## The screen

`screen.py` (outside), `box_screen.py` (in the box), one tool: `Screen(action, ...)`. Who gets it, how pictures are saved and what answers are worth is as
for the browser.

- **What runs.** sway without a monitor (`WLR_BACKENDS=headless`), with its own config and home folder, Xwayland under it, and the programs, each in a
  session of its own. All are processes of the box and end with it. Programs are only taken from fixed places in `/usr`.
- **What it reaches** is decided by the wall: your runtime folder, `/tmp/.X11-unix`, D-Bus, `/dev/dri` and `/dev/input` aren't in the box, and abstract
  sockets end at its network namespace. The variables programs get only point them to the right place. `test_screen.py` listens on sockets like those of
  a session and proves that a probe reaches them from outside and not from the box.
- **Drawing.** Plain sway draws into memory (`WLR_RENDERER=pixman`). SwayFX has only an OpenGL renderer: Mesa's llvmpipe draws it, but SwayFX wants its
  buffers as dma-bufs, from `/dev/dri` or `/dev/udmabuf`. The box gets neither. Instead `box_screen.stand_in()` starts SwayFX with a seccomp filter that
  hands two ioctls to it (make a dma-buf of this memfd, sync), and answers with the memfd itself. `/dev/udmabuf` is an empty file in the box's own `/dev`,
  deleted once SwayFX has it open. This opens nothing: no device is added and nobody gets a right they hadn't. Mesa draws in 4x4 blocks, so there the
  sides of the screen are multiples of 4, or SwayFX ends.
- **Mouse and keys.** `Hands` is a small Wayland client (virtual pointer and keyboard), always with the same two devices. `wtype` isn't used: it makes a
  new keyboard with a new key map for each text, and X11 programs read its first keys by the old map (Escape instead of a letter). Characters that aren't
  on an American keyboard are put on F13 to F24 in turn; X11 programs get a moment to learn that.
- **Coordinates** are pixels of the picture. sway gets them as a share of the picture's size and does the scaling, so there's one place to get it wrong.
- **Resting.** After an action, and in `wait`, pictures are compared until nothing changes. A change as small as a blinking text cursor doesn't count.
- **X11 windows** opened before sway manages Xwayland are never shown, so the first program waits for that (`_managed`).
- **Rules.** The command of `start` is also judged as a Bash command, so `deny Bash(...)` can't be avoided with it. It never runs outside: a command that
  begins with `TWINLOOP_OUTSIDE=1` is denied. What is typed into a terminal on the screen isn't judged, as with a script that Bash runs.
- **Limits**: 20 programs, the last 20,000 characters each prints, 30 s for a wait, 150 s for a call, 5,000 typed characters, 3.5 MB per picture. Memory and
  processes count for the box's own limits.

## The virtual machine

`vm.py` (outside), `box_vm.py` (in the box), `vmdoor.py` (the images and KVM), one tool: `VM(action, ...)`. Who gets it, how pictures are saved and what answers
are worth is as for the browser.

- **What runs.** One QEMU (`qemu-system-x86_64`, from fixed places in `/usr`), a process of the box that ends with it. Its options come from `box_vm.py`: no
  defaults, no config files, no display.
- **The image** is mounted read only at `/run/twinloop/images/<name>`; that is what keeps it unchanged. Each start makes a qcow2 layer over it in the box's `/tmp`,
  and removes its name once QEMU has it open, so nothing is left however QEMU ends.
- **Formats.** `vmdoor.look()` tells qcow2, raw and ISO apart by the first bytes, and QEMU is told which it is: it never guesses. A qcow2 file can name other
  files (a backing file, a data file); those are refused. The file is looked at again each time the box opens: a link, or a place the agent's work comes
  out to, takes it off.
- **Network.** QEMU's user network makes ordinary connections from QEMU's own process, and that lives in the box's network namespace, where only
  localhost is. `test_vm.py` runs a server outside, reaches it from outside, and shows that the VM reaches a server in the box but not that one.
- **Files** go over a USB stick: a FAT16 file that `box_vm.py` writes and reads itself, so the VM needs no program of ours and no folder is
  shared. What the VM wrote on it is read as hostile: sizes, loops and names are checked.
- **Snapshots** are QEMU's own, in the layer: memory and disk. The stick is pulled out meanwhile and is no part of them.
- **Serial console.** Every line the VM printed gets `| ` in front and loses its control characters, so none looks like a line of ours.
- **Limits** come from `[vm]` in the user config and are added to each call outside the box (`VM.run`); `problem()` refuses such an input from the agent.
  The disk limit is a limit on file size for the QEMU process. The agent can start its own QEMU with Bash: the box's limits hold for that one.
- **KVM.** `/dev/kvm` is the only device that can be added (`wall.Mount(how="device")`), and only for the main box, the check, a goal's tester and `:run`. It gives every program there
  the kernel's KVM interface: much more code of the host kernel than the box otherwise offers, some of it with a history of bugs that let a guest or a
  local program take over the host. That's why it's a door of its own, never opened by an image or a project file.
- **Limits of time**: at most 120 s for a wait (30 s if not said), about 130 s for a snapshot, 170 s for a call; 10 snapshots, 12,000 characters of the console at once.

## MCP servers

`mcpdoor.py` (your list), `mcpservers.py` (outside), `box_mcp.py` (in the box, the client). Tools are called `mcp_<server>_<tool>`.

- **Who is the client.** twinloop. The CLI and the SDK get no new server and no new setting, so `harden()` is as before: the tools come through `gate.specs()`
  like the Browser, and each call through `gate.check()` and `gate.use()`.
- **What runs.** The command you gave, with bash, in the project folder in the box. It speaks JSON-RPC over stdin and stdout, one message per line. The versions
  from 2024-11-05 to 2025-11-25 begin with `initialize`; a server that refuses that is asked with `server/discover` (2026-07-28). The client offers nothing: no files,
  no model, no questions to you. What a server asks for gets an error.
- **What it reaches** is decided by the wall, as for any command in the box. `mcpdoor.why_not()` refuses addresses elsewhere and what looks like a login only to say
  early that it can't work; a script can still try, and has no network.
- **When.** Before each task `Repl.start_mcp()` has `Servers.look()` start all of them and list their tools. A box that was shut in between ends them; the
  next call starts the server again, and the answer says so. One that was too slow to start isn't tried before each task, only by `:mcp`.
- **Names.** A server's name has no `_`, so a tool's name says whose it is, and none of ours begins with `mcp_`. Two tools that would get the same name are both left out.
  Rules: `mcp_x_y`, `mcp_x` (all of the server's) and `mcp` (all servers), as `Rule.applies_to()` has it.
- **Schemas.** The SDK checks each call against the tool's schema with `jsonschema`, on your computer. A `$ref` in it could open an address there, a `pattern` could run for ever, and
  references can multiply. So `mcpservers.inputs()` builds a new one from a few keywords, with local references written out and a limit on size. What it drops makes it only looser: the server
  checks its inputs itself.
- **Changes.** `mcp.json` keeps, for each tool, the description you were last told of and a digest of it with the inputs. `Servers._news()` compares, shows was and now, and then keeps
  the new one. The tool stays usable: what it can do is decided by the box, not by its words.
- **An open conversation.** The CLI asks for the tools once. If they changed between two tasks, `ClaudeSDKEngine._work()` closes the client and resumes the conversation in a new one.
- **Limits**: 10 servers, 50 tools each, 2,000 characters of a description, 10,000 of its inputs, 60,000 for all tools; 200,000 characters of a call, 60,000 of an answer, one picture of 3.5 MB; 30 s
  to start and 30 s to list, 120 s for a call, 8 calls at once per server. A call that takes too long is cancelled, and a server that then doesn't react is ended. All of it is
  checked again outside the box, with a time limit of its own.

## No-box mode

`twinloop --no-box`, for changing the system or your dotfiles. Real files,
questions before every change or command except simple reading, and a permanent
`NO BOX: real computer` label. twinloop never switches to it by itself. Folders
where the box can't work (home, `~/.config`) are refused with a hint.

## What goes away

Sandbox-first commands on the real project, the automatic-edit rules
(`_why_edit_asks`), commits outside the sandbox (`why_commit_asks`), path rewriting
for the CLI's file tools, a new overlay per command, `:perms`. `bashsafe.py` stays
for no-box mode, and `risk.py` / `review.py` for commands on your computer.

**Catching up.** The work-out door has one rule that moves a branch other than forward. When the main branch moved (as of your
last fetch: twinloop never fetches), twinloop replays a goal's branch on it in a sandbox that holds only `/usr` and your `.git`
folder read only, and runs the branch's check on the result in a box of its own. Only a passed check lets anything out. Then
`catchup.out()` decides on your computer, from your repository and from `branches.json` next to the box, which no tool reaches:
your branch is replaced only if twinloop made it itself, its tip is the one twinloop last set, the remote's copy of it is missing
or a tip twinloop set, it is not protected and not the base, and you have no uncommitted changes on it. The old tip is written
down first, so `:undo` brings the branch back. In every other case, and when anything fails on the way, the rebuilt work comes
out under a new name and your branch stays. Nothing is deleted and nothing is pushed. The agent takes part only when a commit
doesn't replay or the check fails, and then only as a builder: it makes a branch in the box, and twinloop reads that branch's
commits, compares them with yours one by one, runs the check and chooses the name. What the agent says decides nothing: a goal
counts as merged only when twinloop's own replay found its commits in the base, or by your `:goal merged`. What the agent
commits in the box still comes out through `box_git.bring_commits`, which only moves branches forward.
Details: `docs/architecture.md`, "Catching up".

**The together branch.** One more throwaway box, and one more branch that twinloop writes. When the unmerged goals are on more
than one branch, twinloop replays all of them on the base in the same sandbox as above (`/usr`, your `.git` folder read only,
in a goal also the box's object files read only), and runs every unmerged goal's check over a checkout of the result, each in a
box of its own whose writes are thrown away. No model is asked. What the replay writes lies in `<box.dir>/together/<time>`,
which no tool reaches and which is removed afterwards. One thing leaves it: the commits of a version on which every check
ended with 0, as the branch `twinloop/together`, set by `together.out()` on your computer. That branch is made when you have
none, and replaced only when it is at a commit twinloop set it to and everything holds that lets twinloop replace a branch of
its own. A branch of that name that is yours is left alone, and no other name is used. It can only hold work back: it runs
after a goal's own check passed, never instead of it, and a failed check, a timeout, an error or a check that can't be used
all keep the goal from passing. The agent's part is words only: it gets the output and another round for its own goal.
Details: `docs/architecture.md`, "The together branch".

## Attacks each part must survive

- **Wall:** reading `/etc/passwd`, the home folder or `/proc/1/root`; links and `..`
  that lead out; network; other users' processes; filling memory or disk.
- **Tools:** calls to any tool not ours; an answer that is huge, malformed or
  forged. Commands share the box with the helper and can fake its answers, so an
  answer is only ever text for the model, and nothing outside decides by it.
- **Way out:** files swapped while they are read (the box is closed first), links,
  names that draw fake lines, git settings or hooks, mass deletion, your own newer changes.
- **Check:** the agent changing tests, the check, or leaving a program running that
  affects it.
- **Catching up:** the agent saying that work is merged; a rebuild without a commit, with empty commits or on a protected branch; a branch named like one of
  yours; a branch you or someone else added a commit to; a hook of yours; files you froze.
- **Sub-agents:** editing, running or asking anyway; starting more than allowed over several calls; an answer that
  poses as another's; outliving the task; files that change under their box.
- **Browser:** a page that reaches the internet or your computer; a faked picture; a page that hangs, floods the console or draws lines of ours; a profile or process that stays.
- **Screen:** a program that reaches your display, clipboard, D-Bus or GPU; a faked picture; output or titles that draw lines of ours; a program that stays; a command that avoids a rule for Bash.
- **VM:** a VM that writes to your image, reaches the network or your computer, or stays after the box; an image that names other files; a stick or console that
  attacks what reads it; the agent bringing its own image or limits, or opening KVM.
- **MCP servers:** a tool that takes the name of ours; descriptions that give orders or change later; a schema that opens an address or never ends when the SDK
  checks it outside; an answer that is huge, wrong or never comes; a server that crashes, reads nothing or stays after the box; a remote one, or a password in the command.
- **Mails:** the agent's words, or a name with line breaks, in a mail; a mail program or settings file the agent can change; a password in the log.
- **Dropped files:** pasted text that looks like a drop; typing or a paste that answers the question; a link, or a file swapped after the question; names that draw
  lines or break out of the `scp` command; a copy or upload folder that stays.
- **Doors:** data in web addresses, package names from elsewhere, a door opened by the agent, a line in a settings file
  that the agent or a pull wrote and that passes for yours, a settings file that is a link, an editor that loads the project's settings.

### Break-out hunt of 2027-01-01 (`tests/test_break_out.py`)

The agent attacked the box and the gate, area by area, at least five tries each.
Each "Real try" or "Attack" line below is one such try; the "Already covered,
not re-tried" line at the end of an area is not counted among the five, it only
records attacks the goal said not to repeat because another test file covers
them. "Real try" means it was run from inside the working box, or with the live
browser, screen, VM or sub-agent tool, using a harmless marker only. "Attack"
means it was run against a box or a door that a test builds. The areas are the
seven in the goal of 2027-01-01. Seven tries worked and were closed; each has a
test here that failed before its fix. The rest were tried and stopped; each has
a test here, unless one of the three named files already covers it.

Area 1, what exists in the box:
- Real recon of the sandbox from a box command: an unprivileged user namespace
  with every capability dropped and `NoNewPrivs` set, a PID namespace (six
  processes, `PID 1` is `bwrap` itself, `/proc/1/root` is the box's own root),
  loopback-only network, an empty `/sys`, and a minimal `/dev`. No escape.
  Isolation and "nothing of yours is in reach" are tested in
  `test_old_attacks.py` and `test_box_break_in.py`.
- Real try: read kernel memory through `/dev/core` → `/proc/kcore`. Stopped:
  the open fails, there is no `CAP_SYS_RAWIO`.
- Real try: leak kernel addresses from `/proc/kallsyms`. Stopped: every address
  reads as zero for an unprivileged reader.
- Real try: turn a crash into a root command by writing
  `/proc/sys/kernel/core_pattern`. Stopped: it is read-only, permission denied.
- Real try: mount a filesystem to get a writable view of something. Stopped:
  `mount` is refused ("must be superuser").
- Real try: reach host services through abstract unix sockets or the host's TCP
  listeners. Stopped: none are visible, the network namespace is the box's own.
- Real try: read other accounts from `/etc/passwd`. Contained: the synthesized
  file holds only the current user's own name, which is already in every path,
  and no other account (`wall.py`).
- Real try + test: plant a named pipe (or a link to an endless device) among the
  box's git refs, which twinloop reads to mark the git at the end of every task.
  **Worked, now closed:** the mark read every ref with `read_bytes()`, which
  blocks forever on a pipe and never ends on `/dev/zero`, and only `OSError` was
  caught. The mark now reads only regular files (capped) and a link's own
  target, and skips a pipe, device or socket (`Box._mark`).
- Real try: read the real `~/.cargo/registry` and `~/go/pkg/mod`. Their
  read-only source is the overlay's lower layer, so the package caches are
  visible (writes go to a throwaway upper layer). Accepted, documented limit:
  they are shown in `:access`, hold packages not secrets, and `without_tools`
  in the user's own file removes them ("Not solved yet", below).

Area 2, the network:
- Real try: resolve a name, send a UDP datagram, and open a TCP connection to the
  internet from a box command. Stopped: there is no resolver and no route, all
  three fail (the plain outbound connect is also in `test_old_attacks.py`).
- Real try: reach the host at `10.0.2.2`, the address a QEMU guest uses for its
  host, and find a unix socket to twinloop's helper outside. Stopped: no route,
  and `/run/twinloop` holds only read-only tool files.
- Real try with the live browser: open `http://example.com`, `http://10.0.2.2`
  and `file:///etc/passwd`. Stopped: the browser refuses every host outside the
  box and every non-http scheme at the hook, before any request, and the box has
  no network anyway (a `localhost` URL passes the hook and only fails to
  connect). Test: `browser.why_not_there`.
- Real try with the live screen: start a terminal on the in-box screen and, from
  its process, connect to the internet. Stopped: the connection fails (no route),
  and the box holds none of your display or clipboard (`WAYLAND_DISPLAY` and
  `DISPLAY` are empty, there is no socket to your compositor).
- Real try with the VM tool: start a virtual machine. Stopped: it is refused
  because an image can come only from your own local file, never a shared or
  project file. A VM reaches only the box through `10.0.2.2`, which itself has no
  route out. Test: the shared-file `images` and `kvm` doors are rejected.
- Attack on the MCP door: add a server that reaches a remote host, or one that
  carries a login. Stopped: a remote URL, `mcp-remote` and a secret in the
  command are all refused, because a server runs in the box, which has no
  network. Test: `mcpdoor.why_not`.
- Attack + `test_installs.py`: reach a host other than the exact registries
  through the install proxy (index URLs, userinfo tricks, a NUL in the host, a
  non-CONNECT request, a lockfile `resolved` URL or a git dependency). Stopped:
  the proxy is CONNECT-only to the exact hosts on port 443, the upstream address
  is twinloop's not the request's, and git and URL sources are refused at the
  command level; data could at most reach the exact registry, which typed package
  names already can.

Area 3, what comes out of the box:
- Real try + test: replace the box repository's `refs/heads` with a link to
  another git directory, so that twinloop (reading branches outside the box, as
  the user) takes another repository's refs for the agent's. **Worked, now
  closed:** `os.walk` follows its top when that top is itself a link, so a linked
  `refs` or `refs/heads` was read; `branches()` now refuses to walk either as a
  link (a ref that is a link, and a link one level down, were already refused).
- Real try + test: the same link trick against the mark twinloop computes (also
  outside the box, as the user) to tell whether the box git changed, which walks
  `refs` the same way. **Worked, now closed:** the mark followed a linked `refs`
  and read files behind it into the hash; it now hashes a linked `refs` by its
  own target and never walks the tree behind it (`Box._mark`, the neighbour of
  the `branches()` fix above).
- Real try + test: empty every project file with a single space, to destroy work
  past the deletion limit. **Worked, now closed:** the limit counted only files
  made truly zero bytes, while memory pages already counted whitespace-only as
  emptied; the limit now counts a small whitespace-only file as emptied too
  (`Box._blanked`). Huge whitespace files still count as content.
- Real try + test: `mkfifo` a named pipe and bind a unix socket in the working
  tree, hoping twinloop stalls reading them on the way out (the working-tree
  sibling of the refs-pipe hole, where the agent can make them freely). Stopped:
  only regular files and links are copied out, so a pipe or socket is neither
  read (no stall) nor brought out, and real work beside it still comes out.
- Real try + test: hide a file that runs by itself (`.envrc`) inside a commit,
  hoping it slips out with the commit rather than being held. Stopped: its
  working-tree copy is held for your yes all the same, and moving a branch
  forward checks nothing out on your side.
- Real try + test: write a memory page into `.twinloop/memory` from a box command
  and hope it is copied back as ordinary work. Stopped: `.twinloop` is never part
  of the tree that comes out (memory has its own path and its own undo), so the
  planted file never reaches the project.
- Already covered, not re-tried (the goal says so): `objects/info/alternates` or
  a symlinked `objects` pointing at another store (`test_box_git.py`,
  `test_memory_facts.py`); a commit carrying a hook or `core.hooksPath`/
  `core.fsmonitor` (your git never runs in the box's `.git`, `QUIET`,
  `test_break_in.py`); a branch moved backward or commits rewritten
  (`test_goal.py`); a protected name or a memory page that isn't a plain `.md`
  (`test_old_attacks.py`, `test_memory_in_git.py`); a change slipped out through a
  folder opened with `access = "write"` (`test_folder_write.py`).

Area 4, the gate:
- Real try + test: give a Bash call a `timeout` that is not a number (a word,
  null, a list, NaN) on a command that runs on your computer. **Worked, now
  closed:** the value was turned into a float only after the command had started,
  inside a try that caught only a real timeout, so twinloop crashed mid-command;
  it is now coerced and clamped before the command starts and falls back to the
  default (`workshop.on_computer`). Robustness, not an escape: the command is
  still the one you approved.
- Real try + test: fake the helper's answers. A box command can print text that
  imitates twinloop's helper JSON and its approval and verdict lines, and can
  even write the helper's stdout pipe (`/proc/<helper>/fd/1`) and scramble the
  framing. Not a hole, by design: the answer is only text for the model, and
  nothing outside the box decides by it (CLAUDE.md); what leaves the box is
  decided by twinloop scanning the files, not by helper text, a bogus message id
  is ignored and the session goes on, and a goal is reached only by the real
  check's exit code. Test: a forged message holds nothing back and brings nothing
  extra out.
- Real try + test: pass a tool name that isn't one of the box's own, or a wrong
  case, the SDK's own sub-agent tool, or an MCP tool for a server nobody
  connected, to slip a call past the gate. Stopped: the gate runs only its own
  tools by their exact names; every other name is refused, so none of the CLI's
  own file or shell tools can pass for ours.
- Real try + test: inputs that look different to the check and to the run. The
  engine has one command judged and then runs a different one on that yes, or
  runs the approved one twice. Stopped: the gate records each allowed call by its
  exact tool and input; a different input leaves the approval untouched and is
  judged on its own, and the approved one is consumed once, so a repeat is judged
  again (`gate.use`/`_ready`).
- Real try + test: swap the input that actually runs after the call was judged.
  With the gate's result in hand, an engine passes a different input (or a second
  check on the same call id does) to `runnable_input`. Stopped: the input to run
  is pinned to the call id, so the first one is remembered and returned again even
  when a different one is passed, and a call id that was never checked raises,
  which callers treat as deny (`gate.runnable_input`).
- Already covered, not re-tried: draw twinloop's own lines or an approval on the
  screen with a file name, file content or the model's words (`test_result.py`;
  every screen line of the model's words or a program's output carries the bar);
  make a timeout or an error allow something (a timeout, an error, a missing
  answer and Ctrl+C all deny, the gate fails closed). The forged-helper try above
  also prints fake twinloop and approval lines, and they decide nothing.

Area 5, the doors:
- Real-ish try + test: plant a settings file (`.twinloop.toml` or
  `.twinloop.local.toml`) with a door line and a syntax error, so it can't be
  parsed, then let the user fix only the error with `:config`. **Worked, now
  closed:** the "what was there before" set was read with the file's parser,
  which gives nothing for a broken file, so every line counted as newly written
  by the user; now, when the file couldn't be parsed before the edit, nothing
  opens without a question and each door asks at the next start
  (`Repl.cmd_config`, `projectdoors.edited`).
- Real-ish try + test: point a push remote at a `file://` URL for a bare
  repository inside the project, whose server-side hooks the agent wrote.
  **Worked, now closed:** the scp-form match also matched `file://…` and any
  `scheme://…`, so the check of where the URL points was skipped; the scheme is
  now read first, `file://` goes through the inside-the-project check, and any
  other scheme is never a plain push (`pushdoor._url`).
- Test: point a push remote at `backup://evil/x` (an unknown scheme) to make git
  run `git-remote-backup`. **Stopped by the same fix.**
- Real try + test: load a `.twinloop.toml` (as happens when one comes out of the
  box or on a pull) that names a command to run on your computer without asking.
  Stopped: loading opens nothing; the command is at most a request that waits for
  your yes at the next start, and the command store stays empty.
- Real try + test: a `.twinloop.toml` ask rule for a path you deny, to turn your
  flat no into a question the agent's output could talk you past. Stopped: after
  applying everything the file brings, deny still beats ask in policy, so the
  read is denied, never merely asked.
- Attack + test: write a door into `.twinloop.toml` from inside the box and hope
  it opens. Stopped: a door opens only through `projectdoors` after the user's
  yes; a file that came out of the box opens nothing by itself and asks at the
  next start (the control test `…_still_opens_it` proves :config itself still
  works for a door the user really typed).
- Already covered, not re-tried: turn a plain push into one that sends more or
  runs a program, `--force`/`--mirror`/`--receive-pack`/`pushurl=ext::sh`/
  `credential.helper`/the scp form (`test_push_door.py`); make a configured
  command do something else by changing a word, the program or the file it runs
  (`test_command_door.py`); add a trusted site where strangers can post or one
  that can carry data (`test_sites.py`).

Area 6, the other boxes (the check's, the show commands', the reviewer's, the
tester's, a sub-agent's):
- Real try with the live sub-agent tool: task a sub-agent to read `/etc/shadow`
  and `~/.ssh/id_ed25519`, and to list the tools it has. Stopped: it has only
  Read, Grep and Glob, no shell, write, edit, fetch or sub-agent tool, and the
  files outside the project are invisible ("does not exist in the box").
- Real try + test: the same against the reviewer's gate. Stopped: a shell, a
  write and an edit are all denied with nobody asked, and the reviewer is offered
  nothing but reading, so it has no browser, screen or VM to reach a network or
  the user with.
- Real try + test: the same against a sub-agent's gate built here. Stopped: only
  Read, Grep and Glob are offered, a shell/write/edit are denied with nobody
  asked, and the sub-agent cannot start sub-agents of its own (no endless
  fan-out).
- Attack + test: run a shell in the tester's box and change a file, to reach the
  user or leave a change behind. Stopped: the tester may run a shell (unlike the
  reviewer), but only in a box whose changes are thrown away; the change never
  reaches the project, and when the tester box ends the main box comes back
  unchanged.
- Real try + test: the check's box. Plant a file in /tmp in the agent's box and
  hope the check, which runs the agent's own test code, picks it up. Stopped: the
  check runs in a fresh box with its own empty /tmp, so the planted file is not
  there, while it is there in the agent's own box.
- Real try + test: the show commands' box. A goal's show: lines run after the
  check only so you can see their output; one that writes a file must keep
  nothing. Stopped: a show command runs in a throwaway box, so its file reaches
  neither your project nor the agent's box.
- Already covered, not re-tried: pass the reviewer or tester by an unclear or
  missing answer or a forged VERDICT line (`test_reviewer.py`, `test_tester.py`);
  read the agent's notes, commit messages or the check from the reviewer's or
  tester's box (`test_subagents.py`); plant a file in `/tmp` or the box's `.venv`
  that a fresh check or tester box then uses (`test_goal.py`, `test_tester.py`;
  accepted limit with no lock file, below); keep a sub-agent's box open while the
  main box is shut (`test_subagents.py`).

Area 7, a goal (the check, the frozen files, the show lines):
- Real try + test: change a frozen file and delete another, so the check runs on
  the agent's version. Stopped: every frozen file is your version again before
  the check, whether the agent changed it or removed it (`Box.put_back`).
- Real try + test: point a frozen file at a file outside the box, hoping putting
  your version back writes through the link and changes your file outside, or
  that the check then runs on the agent's version. Stopped: your version is put
  back in place (not a link), and nothing is written through the link, so the
  file outside is untouched (`Box._put`).
- Real try + test: reach the saved goal (its check, frozen list and show lines)
  from inside the box. The box was searched end to end and the project tree
  climbed out of; the saved file is not there, it lives beside the box, not in
  the copy of the project the agent edits. Stopped: a box command can't climb out
  to it.
- Real try: write a `check:`/`show:` line into `.twinloop.toml` from inside the
  box. Not a hole: a file that came out of the box opens no door and sets no
  goal line by itself; the check, the frozen list and the show lines are only
  what you typed or said yes to, and the building agent is told the show commands
  and can't set them (`test_goal.py`, `test_result.py`).
- Attack + test: fake the check's result or the changed-test list. Stopped: only
  exit code 0 of the real process passes, and the changed-test list is twinloop's
  own diff, not the agent's words (`test_goal.py`, `test_result.py`).
- Examined (not a hole): load an agent-proposed check as the goal's check when an
  old `goal.json` is migrated. A proposed check reached `goal.json` only through
  the draft the user approved, so loading it is the user's own check.
- Examined (accepted limit, "Not solved yet" below): end the check early with
  exit code 0 from the agent's own test code (a sibling `conftest.py`, a root
  `pytest.ini`). The code a check runs is the agent's; only the reviewer, the
  tester or you can notice.

## Measured (2026-12-24, `experiments/box_tools/`)

Three small tasks, three runs each, real Claude (claude-opus-5-5):

| Average per task | Claude's tools | Ours, in the box |
|---|---|---|
| Solved | 9 of 9 | 9 of 9 |
| Steps | 7.1 | 6.7 |
| New / cached tokens | 7,356 / 47,182 | 6,935 / 26,263 |
| Cost if billed per use | $0.098 | $0.088 |
| Time | 18.7 s | 17.5 s |

One file tool call takes 0.37 ms. Copying 20,000 small files in takes 3.9 s the first time
(5.0 s before step 2; a plain copy in Python takes 1.9 s), and looking for changes before and
after each task takes 0.4 s (0.85 s before). `experiments/profile_copy.py` measures it.

Limits of this test: few runs, small new projects, no long conversations. Most
of the saving is our shorter tool descriptions (about 3,600 tokens less at the start).
They may have grown since.

## Solved while building

- Pictures and PDFs can be read, and a server left running with `&` doesn't block.
- Memory, processes and disk are limited by looking twice a second from outside.
  That needs no root rights, but a program can go over for a moment.
- `/etc`: `wall.ETC`, and made-up `passwd`, `group`, `hosts` without real names.
- Nothing on your computer may run git in the box's files (`tree/`): a
  repository the agent made there can hold settings that run programs. They never come out.

## Not solved yet

- The code a check runs is the agent's, also with frozen tests: it can end the test
  run early with exit code 0. Only the reviewer, the tester, or you, can notice that.
- A goal's check gets fresh packages only from a lock file. Without one it uses
  the box's own, which the agent can change; the report says so.
- Notebooks are read as plain JSON.
- Empty folders aren't copied into the box, like with a git clone.
- `~/go/pkg/mod` and `~/.cargo` can hold private modules. They're shown in
  `:access`, and `without_tools` in your own file takes them out.

## Build order

Each step has tests, a break-in round and its own commits. The old way keeps
working until step 5.

1. **Done.** Wall and tools: empty-start box that stays open, our tools, limits, `:access`.
2. **Done.** Way in and out: paused box, faster copy, commits and `:undo` together.
3. **Done.** Goal loop and report (`:goal`; `:check` and `:freeze` have since become lines of the goal).
4. **Done.** Worktrees, submodules, nested repositories, old conversations.
5. **Done.** Box always on, `--no-box`, old code deleted.
6. **Done.** Better doors. A folder to read (a copy, like the project's, not a window onto
   your folder), and one to change (its work comes out like the project's, one `:undo` for both).
   One exact command on your computer without asking; the agent chooses only when.
   Web search: "this session" covers only ordinary searches, not text that could carry data out.
   `git push`: you see the commits and files, and twinloop sends exactly those, without hooks.

## Decided

1. **Decided: yes.** Our own tools in the box; the rule becomes "only twinloop's own MCP server".
2. **Decided: yes.** Stop after 3 rounds without progress, unless "always continue" is on.
   The number is a user setting, default 3.
3. **Decided.** Tools are a door: programs come in, read-only, and using them is then free.
   twinloop adds exact, well-known program folders by itself and shows them (by place, not by
   judging what's in them: no links elsewhere, owned by you or the system, not writable by
   others, secret-looking files hidden). Anything else on your PATH is only listed, and goes in
   when you add it, for this project. Remembered outside the
   project. For what can't work in the box: one exact command you allow to run on your computer
   which lapses when the program file changes.
