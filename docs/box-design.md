# The box: design

Status: **all six steps are built.** The README describes what exists.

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
  helper: Read, Write, Edit, Glob, Grep, Bash
  copy of the project with its own git, copy of the memory notes
```

- The CLI's own file and shell tools are switched off (`tools=`). Ours reach the
  helper through **one** in-process SDK server, the only MCP server there is.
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
| Tool folders: well-known ones, and what you add (`:tools add`) | read only, shown |
| Folders you open (`:open`) | a copy, to read or also to change |
| `/tmp`, its own localhost | private |

The sandbox before it did the opposite: it showed the whole computer read-only and hid parts.

One box stays open while twinloop runs. It has limits for memory, number of processes and disk.

## Doors

| Door | Rule | What it adds to the risk |
|---|---|---|
| Project into the box | automatic, no secrets | secrets are recognised by name only, so one can slip in |
| Work out of the box | after each task (with `:goal`: when the goal is reached), checked, one `:undo` | code you later run yourself |
| Files that run by themselves (`.envrc`, hooks, editor tasks) | wait in `:waiting`, never interrupt | they'd run outside the box without you starting them |
| Packages (PyPI, npm) | automatic, exact hosts | a bad package runs, but only in the box |
| Trusted sites | automatic, exact hosts | pages can try to trick the agent |
| Other sites, web search | ask | the address or search text can carry data out |
| Another folder | only you open it: `:open PATH`, read-only unless you add `write` | its contents reach Claude |
| One exact command | only you allow it: `:allow COMMAND`, until its program changes | runs whenever the agent likes; its output reaches Claude |
| `git push` | ask, every time, showing exactly what goes where | the commits are out for good |
| Your computer | ask | full access |

The agent can ask for a door, never open one. With a folder open, the access screen says
that what the agent reads there can leave through every other door.

A project can ask for doors too, in `.twinloop.toml` (shared through git) or
`.twinloop.local.toml` (only yours, out of git). Neither file opens anything: each door and each
looser rule needs your yes at start, and your answers are kept outside the project, because a
saved yes must be impossible to fake. README, "Sharing a project".

## What you see (`:access`)

A short version at the start, one line under the input while working, the full
screen with `:access` (replaces `:perms`), and the doors used in the final report.

## The goal loop

1. You give a goal and, if you like, a check command. Without one, the agent
   proposes one and you see it.
2. The agent works and commits as it likes.
3. When it says it's done, **twinloop** runs the check in a fresh box over the
   same files. The agent's word doesn't count.
4. Failed: the result goes back to the agent. Passed: a reviewer (`reviewer.py`)
   that sees only the goal and the project can still say no, and its reasons go
   to the agent. Otherwise the work comes out.
5. One report: the agent's conclusion (its `CONCLUSION:` part, shown only here and marked as its words), what changed, the check's result, doors used, what waits, and
   **whether tests or the check itself were changed**. One `:undo`, commits included.

Files you froze (`:freeze`) are your version again before each check
(`Box.put_back`), compiled files and package folders inside are removed, and commits that
changed them make the check fail. The reviewer has its own box, where everything is
read-only, `/tmp` is empty and there are no memory notes (`Workshop.for_reviewer`).

It stops when the goal is reached, when you stop it, at a limit you set, when the
agent needs you or twice says it's impossible, after 3 noes from the reviewer, or
after 3 rounds without progress (fewer failures or a new failure counts as
progress). Then the work stays in the box: continue, bring out, or drop.
"Always continue" skips the no-progress stop. The limits still hold.
Errors of the service are tried again after a wait (`Done.temporary`).

`:goal draft <idea>` (`draft.py`) writes the goal down first. Its engine has the
reviewer's kind of gate and box, so it only reads. Its check is tried with
`gate.try_check`: a fresh box where everything the box could write to is a
throwaway layer, so neither the project, its git nor a stopped goal's work changes.
Nothing is saved before the user's yes.

A passing check proves only what it checks: the agent writes code *and* can write
tests, so the report must make changed tests easy to see.

### The goal queue

`goalqueue.py` runs several goals, `aside.py` moves work out of the way.

- `queue.json` and `goal.json` lie next to the box, never in it. Each goal has its
  own check and frozen files there, its own task id (so its own `:undo`) and conversation.
- A queued goal's memory notes are held (`Notes.hold`): they leave with its
  work, not between rounds.
- What must not reach the next goal moves to `aside/<id>/` as a whole: the files, git,
  opened folders, notes, the box's packages and its `/tmp`. Picking single files
  would miss copies the agent made. This holds for a skipped goal, and for
  one that passed but left something behind (held files, conflicts, commits).
- The moves are renames, written down first (`moving.json`). `gate._fill()` finishes them
  after a crash, before anything else touches the box.
- `:waiting` and `:queue out` run the usual `bring_out()` on that place
  (`gate.kept_shop`), with all its rules. Nothing ever runs there.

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
- **Doors:** data in web addresses, package names from elsewhere, a door opened by the agent.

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
  run early with exit code 0. Only the reviewer, or you, can notice that.
- A goal's check uses the packages installed in the box, which the agent can change.
  The report says so; a check with freshly installed packages would settle it.
- Notebooks are read as plain JSON.
- Empty folders aren't copied into the box, like with a git clone.
- `~/go/pkg/mod` and `~/.cargo` can hold private modules. They're shown in
  `:access`, and `:tools remove` takes them out.

## Build order

Each step has tests, a break-in round and its own commits. The old way keeps
working until step 5.

1. **Done.** Wall and tools: empty-start box that stays open, our tools, limits, `:access`.
2. **Done.** Way in and out: paused box, faster copy, commits and `:undo` together.
3. **Done.** Goal loop and report (`:goal`, `:check`).
4. **Done.** Worktrees, submodules, nested repositories, old conversations.
5. **Done.** Box always on, `--no-box`, old code deleted.
6. **Done.** Better doors. `:open PATH` to read (a copy, like the project's, not a window onto
   your folder), and `:open PATH write` (its work comes out like the project's, one `:undo` for both).
   `:allow COMMAND`: one exact command on your computer without asking; the agent chooses only when.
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
   when you add it: `:tools add PATH`, for this project, or `everywhere`. Remembered outside the
   project. For what can't work in the box: one exact command you allow to run on your computer
   (`:allow`), which lapses when the program file changes.
