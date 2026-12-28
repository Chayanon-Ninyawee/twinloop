# twinloop

A personal coding/PC agent harness. You type a task in a terminal chat, and an
agent does it in a box: a private copy of your project, where nothing needs your
approval. What leaves the box goes through a few doors, and the risky ones ask you.

v0.1 runs on the Claude Agent SDK, driving your installed `claude` CLI with
your existing Claude Code login.

## Install

Requires Fedora (or any Linux), Python 3.15, [uv](https://docs.astral.sh/uv/),
bubblewrap (`bwrap`, for the box) and a logged-in Claude Code CLI (`claude` on PATH).

```sh
uv sync
```

## Use

```sh
uv run twinloop -C ~/code/myproject          # interactive chat
uv run twinloop -C ~/code/myproject "fix the failing test"   # one task, then exit
```

Options: `--no-box` (work on your real files, and ask before every change and
command; see [below](#without-a-box---no-box)), `--max-steps` (tool calls per task before twinloop asks whether to
keep going, default 200; `y` allows as many again, no answer stops the task),
`--max-turns` (hard limit on model turns, default none), `--approval-timeout` (seconds, default 120), `--model`,
`--engine fake` (scripted demo, no network).

## Conversation

Each task continues the same conversation, so "now add a test for that"
works. `:new` starts a fresh conversation. The bottom bar shows how many tasks
are in the current context. Switching models with `:model` keeps the context.
Ctrl+C cancels only the current task, and the conversation carries on.

### Continuing later

```sh
uv run twinloop -C ~/code/myproject -c            # continue the last conversation here
uv run twinloop -C ~/code/myproject --resume ID   # continue a specific one
```

twinloop first prints the earlier conversation: what you typed, the replies,
and the tool calls, with denied ones marked. It shows the last 20 tasks. The
agent keeps its full context. The transcript comes from twinloop's own logs,
so deleting the logs means `-c` has nothing to show.

Below it, one line says which conversation you're in, by more than its id:

```
you're in the conversation with 5 tasks, latest task 2026-12-20 14:03, began with: the login page hangs
```

A task that was a goal ends with twinloop's own line about it (`✓ goal reached …` or `■ goal not reached: …`), as its log has it:
the agent's last words above it aren't the verdict. `:goal` lists all your goals and how each ended.

`:search continue` shows the same line, and after `:restart` it is part of the line that says twinloop was restarted.

**When the engine no longer has the conversation.** Claude Code deletes old conversations after a while (30 days by default).
twinloop's logs still have them, so continuing works all the same:

```
claude-agent-sdk no longer has conversation 3f2a9c1e: this goes on in a new one, which gets the 5 earlier tasks from twinloop's own logs with your message
```

- twinloop notices it when you send your first message. The engine starts a new conversation and gets a record of the earlier tasks in
  front of that message: what you said, the replies, the tool calls and their outputs. It is built as after `:rewind`, with the same
  limits: at most about 200,000 characters, 3,000 of one tool output, and when it doesn't fit, old outputs go first and your messages last.
- Your message isn't lost and goes out once. If that task fails, the record goes along again with the next one.
- The record comes only from twinloop's own logs, never from `~/.claude`. It is text, with the paths of pictures you named as you wrote them,
  and the agent is told that the files are as they are now.
- The task list, a goal that stopped and the goals that wait are as with any other continue. `-c` later continues the new conversation,
  with all of the old one shown.
- If twinloop's logs have nothing of it either (`--resume` with an id from elsewhere, or deleted logs), it says so and your message starts
  a new conversation.

### Finding an earlier conversation (`:search`)

```
:search login timeout
2 earlier conversations with login timeout, best first:
   1  2026-12-20 14:03 · 5 tasks
      first │ the login page hangs
      you   │ now fix the login timeout too
      agent │ The login timeout was 3 s, and the server needs 5.
```

| Command | What it does |
|---|---|
| `:search <words>` | Lists the conversations of this project that have all the words, best first: date of the latest task, your first message, up to 3 matching lines (`lines`, below). If none has them all, those with some. `"in quotes"` means exactly these words together. |
| `:search read <n>` | Opens result n on the Ctrl+O screen, at the best match, with the tools' outputs folded. `q` goes back. Changes nothing. |
| `:search continue <n>` | Goes on with that conversation, as `--resume` does, also if the engine has deleted it since. The one you were in is kept, and `:search` finds it. |

- How much is listed is yours to say:

  ```toml
  [search]                    # ~/.config/twinloop/config.toml only: a project file can't change these
  results = 10                # conversations listed, 1 to 1,000; when there are more, the list says how many
  lines = 3                   # matching lines shown of each, 1 to 100
  line_chars = 160            # characters of such a line, 20 to 10,000; a longer one is cut around the word, with …
  ```

  A wrong value (not a number, below or above what is allowed) stops twinloop at the start and says which line and what is allowed.
- It searches your messages, the agent's replies and questions, and the commands and paths its tools got, but not the tools' output.
  Upper and lower case are the same, and part of a word counts too. Your own words, whole words and words in the same line rank higher.
- It lists 10, and leaves out the conversation you're in and tasks that never ended (a crash).
- It reads only twinloop's own logs, never `~/.claude`, and needs no model. The agent has no tool for it and isn't told what you found.
- Continuing works also when the engine no longer has the conversation (Claude Code deletes old ones after a while, 30 days by default):
  twinloop says so with your first message and goes on in a new one, which gets the earlier tasks from twinloop's logs
  ([Continuing later](#continuing-later)). The line under the printed conversation names it by the date of its latest task and your first message.
- It works between tasks, not while one runs.

## Models

The startup line shows the engine and model, for example
`model: default → claude-opus-5-6`. The line at the end of each task shows the
model that actually ran.

- `:model` lists the models this engine can use. Listing sends no prompt.
- `:model sonnet` switches, starting with the next task. You can give an
  alias or a full id. `:model default` resets.
- `--model haiku` sets the model for one launch.
- To set a default for each engine, put it in
  `~/.config/twinloop/config.toml`:

```toml
engine = "claude"

[engines.claude]
model = "sonnet"
```

Command-line flags override the config file. Future engines, such as your own
loop or local models, get their own `[engines.<name>]` section.

## What the agent can do

twinloop has two ways of working:

- **In a box**, the default. The agent works in a private copy of your project and nothing asks inside it.
  Your computer isn't in there. What leaves the box goes through a few doors, listed below.
- **`--no-box`**, only when you ask for it. The agent works on your real files, and every change and
  every command asks, except simple reading. See "Without a box".

twinloop never switches from one to the other by itself. `:access` shows what the agent can reach, what it can do
without asking, and what asks, for the project you're in. twinloop works that out by asking its
own policy about an example of each action, so it matches what really happens. It also lists your rules
and what you allowed for this session.

### The box

```sh
twinloop -C ~/code/myproject
```

The agent works in a box: a private copy of your project, as if in a virtual
machine that isn't connected to anything. **Inside it nothing asks**: editing any
file, deleting, building, testing, scripts, every git command, servers that keep
running. After each task twinloop brings the work to your project by itself:

- Ordinary files are copied to your project, and `:diff` and `:undo` work as usual.
- **A file you changed too keeps your version**, and twinloop says so after the task. The agent's version waits in the
  box: `:waiting` shows the difference between the two, then `y` puts the agent's in place of yours (`:undo` brings yours
  back), `n` keeps yours and drops the agent's, and Enter leaves both. A `y` counts only if both versions are still the ones
  you were shown. The agent is told once that you changed the file, and that it can't see your version.
- New commits come with them, as long as they only add to yours. Rewritten
  history, tags and stashes stay in the box, and so do commits on a branch you have open in
  another worktree or are rebasing. Your git hooks don't run for this, because they could
  start a script the agent changed.
- `:undo` takes back the files and the commits of a task together. A branch where you
  committed since, or any branch while you have staged changes, stays as it is, and it says so.
- Files that run by themselves (`.envrc`, `.vscode`, `.claude`, git hooks ...),
  files named like secrets, links that lead out of the project, whatever your `deny` and `ask` rules for
  `Edit(...)` cover, and more than 25 files deleted or emptied (`max_deletes` below) **wait**, and so do commits
  holding them. Nothing stops for it: one line says so, and `:waiting` shows
  each change when you want: `y` puts it in the project, `n` drops it, Enter
  leaves it for later. A `y` is for exactly what you saw.
  What still waits is said again before your next task and when you start twinloop again, the status line
  counts it (`2 wait in the box (:waiting)`), and the agent is told to name `:waiting` when it mentions such files.
  In `:waiting`:
  - A change longer than 200 lines is cut, and says so: `v` shows all of it, then asks again.
  - Files that wait only because the agent deleted or emptied more than `max_deletes` at once are one list with
    one question: `y` for all, `n` for none, `o` to go through them one by one. Nothing else is ever answered together.
  - Commits that couldn't come out are named with the reason. If you said no to a file that such a commit holds,
    the commit can't come out as it is: you are told, and the agent hears it with your next task, so it can
    commit again without the file.
- Build output (`dist`, `target` ...) stays in the box.

The box starts empty, and these are put in, nothing else:

- the copy of your project, without your `.env`, keys and files under a
  `deny = ["Read(...)"]` rule, and with passwords in git configs left out;
- a copy of the memory notes, checked when it comes out;
- the system's programs (`/usr`) and a few public files from `/etc`, read only;
- tools in well-known places, read only: Homebrew, uv, node, Rust and Go
  folders, and single programs such as `ruff`. twinloop goes by the place, and does
  not judge what's in them. Files in there that look like secrets are empty.

`:access` shows all of it, from the same list that builds the box, and what is on
your `PATH` but not in the box.

**What else goes in, and what may leave without asking, are lines in your settings.** `:config` opens them in your editor
(see "Settings in files"), and what you write there counts when you close it:

```toml
# .twinloop.local.toml: yours alone, for this project
[doors]
tools    = ["~/tools/mine"]
folders  = [{ path = "~/code/library" }, { path = "~/code/other", access = "write" }]
commands = ["systemctl --user restart myapp"]
```

`tools` puts **another program or folder of programs** in, read only. `without_tools = ["~/.cargo/bin"]` takes out one
twinloop found by itself. Folders with keys, logins or settings, your home folder itself and system state can't be added.

`folders` lets the agent **read another folder**. It gets a copy, made by
the same rules as the project's: no files that look like secrets, nothing your `deny` rules cover, no sockets, and links
out of the folder lead nowhere. The copy is renewed before each task. It can't be changed, so your folder stays as it is.

With `access = "write"` the agent can **change it too**. Its files and commits there come out after each task by the
same rules as the project's: your version wins, and what runs by itself waits in `:waiting`, also files your project
loads from there (`.envrc`, git hooks, links such as `.vscode`). `:diff` and `:undo` cover both, with full paths for the other folder,
also after you took the line out. If work there hasn't come out yet when you take the line out, the folder stays open until you answered
`:waiting`, and twinloop says so. Folders with programs on your `PATH`, or with twinloop's own code, can only be opened to read.

- It stays open for this project while the line is there, and twinloop shows it at each start.
- Folders up to 200,000 files or 5 GiB. Your home folder, `~/.config`, `~/.ssh` and similar can't be opened.
- Installed packages in it (`.venv`, `node_modules`) are left out, except with `write`: then the box has them like the project's. If it's a git repository, its history is in the copy.

`commands` lets the agent run **exactly that command on your computer** without asking, for this
project, also during a goal or while you're away. It can only choose when, and how often. Any other wording asks.

- It's one program with fixed words, started without a shell, from your home folder. It can't name the project or a folder
  the agent can change, and `sudo`, shells, `git`, programs that start other programs and high-risk commands can't be allowed.
- If the program's file changes, also by an update, the command asks again, and the next start asks you whether it still counts.
- twinloop can't see what the program loads or starts. If `myapp` runs from this project's files, restarting it runs the agent's code.

The agent can't open any of this: when it needs a program or folder, it tells you the line to add.

A box that uses more than three quarters of the memory or 2000 processes, or
leaves less than 2 GB on the disk, is stopped and opened again. This is checked twice a second, so
a program can go over for a moment. These limits are yours:

```toml
[box]                       # ~/.config/twinloop/config.toml only: a project file can't change these
max_deletes = 25            # more files deleted or emptied by one task wait for your yes; 0: every one waits
memory_percent = 75         # of the computer's memory, 5 to 95
processes = 2000            # at least 50
disk_free_mb = 2048         # the box stops when less is left on the disk; at least 100
run_lines = 5000            # of a :run command's output that are shown; at least 10
```

A wrong value stops twinloop at the start, with the reason.

Everything else is a door out of the box, each with its own risk:

| Door | Asks? | What it changes for your safety |
|---|---|---|
| Work comes out after a task | no | the code is in your project: read `:diff` before you run it yourself |
| Files that run by themselves | they wait | a yes lets them run on your computer |
| PyPI and npm packages | no | strangers' code runs, in the box only. Your next `uv sync` or `npm install` runs it for real |
| Known documentation sites | no | a page could try to trick the agent |
| Other web pages, web search | yes | the same, from anyone, and the address or search can carry your code out |
| A tool you add (`tools` in your settings) | only you can | the agent can read everything in it, and Claude's service sees what it reads |
| A folder you open (`folders`) | only you can | the same, and what it read can leave through every other door |
| A file or folder you drag in | yes, every time | the same, for this conversation: it gets a copy without files that look like secrets |
| The same to change (`access = "write"`) | only you can | also: whatever else uses that folder then runs the agent's code |
| An image for virtual machines (`images`) | only you can | the agent can read everything in it, and Claude's service sees what it reads. The file itself never changes |
| KVM, for faster virtual machines (`kvm = true`) | only you can | every program in the box can talk to a part of your computer's kernel; a bug in it could let one out of the box |
| An MCP server in the box (`mcp`) | only you can | its tools describe themselves in the server's own words, which can try to trick the agent. It can do what a command in the box can |
| One exact command (`commands`) | only you can | the agent and Claude's service see what it prints, and it runs whenever the agent likes |
| A plain `git push` | yes, every time | whoever can read that repository gets the commits, for good, and its host may run CI files in them |
| Any other `TWINLOOP_OUTSIDE=1 <command>` | yes (`a` allows the same command for the session, until code it could run changes) | full access to your computer and logins. The work comes out first, so you're shown what the command would run |

The `claude` program itself and its login stay outside the box, with its own file and shell
tools turned off. The agent gets twinloop's, which run inside. The box
needs bubblewrap, and twinloop stops if it can't be used.

**`git push`.** For `git push`, `git push REMOTE` and `git push [-u] REMOTE BRANCH` in the project itself, you're shown where it goes, the
commits, the changed files (`v` for the changes), and in red any CI file or file that looks like a secret in any of those commits.
After your yes twinloop pushes exactly that, even if the branch moved meanwhile. Your pre-push hook doesn't run, because it could
start code the agent wrote. A forced push, git-lfs, or git settings in the project that make a push do more ask as an ordinary command
with full access.

**Git in the box.** Each repository in the project has its own copy of its git data in the box: the
project itself, submodules, worktrees and other repositories inside it (up to 50). Commits of each
come out by the rules above. A commit that moves a submodule comes out if you have the commit it points to.

- A worktree gets the commits and branches of its whole repository, and `:access` says where they
  come from. Branches open in your other worktrees aren't moved.
- `.git` can be a file that points elsewhere. twinloop follows it only if git made it as a worktree or
  submodule and the other side points back, so a downloaded project can't bring
  another repository of yours into the box. `:access` lists the ones left out, and why.
- What you once committed is in the history, so the agent can read it there: a file under
  a `deny` rule too, if it was ever committed. A repository inside a folder the rule covers is left out completely.
- Tags, stashes and new submodules stay in the box.

#### Goals (`:goal`)

```
:goal add CSV export, with tests
check: uv run pytest -q
freeze: tests/conftest.py pyproject.toml
```

Every goal has its own check, as its last line: a command that exits with 0 only once the goal is reached. A goal without one
doesn't start, and your text goes back into the input box. If you don't know a good check, `:goal draft` (below) proposes one.
`freeze:` is optional. **It starts if nothing is running and no other goal is before it; otherwise it waits its turn**
([several goals](#several-goals-one-after-another), below). The agent works until the check passes and a reviewer agrees. **twinloop runs the check itself**, in a fresh
box over the same files: an empty `/tmp`, an empty home folder and none of the programs the agent left running.
Only exit code 0 passes, and the agent saying it's done counts for nothing.
If it fails, the agent gets the output and goes on.

**The reviewer** is a second model run that starts once the check passes. It sees the goal, the changes, the check's
output and the project's files, but not the agent's conversation or memory notes. It can only read: no commands, edits, web
or approvals. If it says the goal isn't met, its reasons go to the agent. It can't make up for a failed check.
After 3 noes (`max_noes`), or if it twice gives no clear answer, the goal stops with the work in the box.

**The tester** is off by default (`tester = true` below). Once the check passes and the reviewer agrees, one more model run starts the finished
app and uses it like a person would. It gets the goal and the project, but not the check, the agent's conversation, its memory notes or
the git history (commit messages are the agent's words too). It can read files, run commands, and use the browser, the screen and VMs if you have them.
It works in a fresh box, and everything it changes there is thrown away. It can't edit your files, reach the web or ask you anything, also not
for commands you allowed in your settings.

- It reports problems with the steps to repeat them, what it expected, what happened, and a screenshot. They go to the agent as the next round, and
  the agent can look at the screenshots. For an app that it only used on the command line, the exact output takes the screenshot's place.
- twinloop checks that a report is complete and that its screenshots exist. An incomplete one is sent back once. If there's still no clear
  answer, a new tester tries, and then the goal stops: no answer is never a yes. It also stops after the tester found problems 3 times (`max_noes`).
- The report at the end shows what it tried, with links to the screenshots (kept in `~/.local/state/twinloop/screenshots`, the latest 200).
- It takes time and tokens: up to 150 steps and 30 minutes each time. It's a model, so it can miss things, or report something you don't mind.

**A draft first:** `:goal draft <idea>` is for when you have an idea but not yet a goal with a good check.
A separate model run reads the project (only reads: no commands, edits, web or approvals) and proposes the goal as a short list
of requirements, a check, files to freeze, and questions where your answer would change the result. twinloop then tries the check once, in a
fresh box whose changes are thrown away, and shows how it ends now. A check that passes already proves nothing, and the draft says so.

- `y` makes it a goal, which starts or waits its turn like one you typed. `e` opens it in your `$EDITOR`, `a` answers the questions or
  asks for changes, `n` or Enter throws it away. If a change brings another check, that one is tried too.
- Nothing is saved or started before `y`. The check and the frozen files are this goal's own, and nothing of them stays for later goals.
- What you type while it works goes into the next version of the draft. Its tokens don't count toward the goal's limit.
- The files it reads can mislead it, so read the requirements and the check before you say yes: the goal is built on them.

- **The check** (`check: <command>`, one line) is yours: the agent can't change it or propose another. It runs in the box, so it asks nothing.
  On the command line Ctrl+J makes the new line (Enter runs it), and a paste brings its own. `:goal` alone shows the list of goals.
- **Frozen files** (`freeze: tests/ pyproject.toml`) stay your version while the goal runs: twinloop puts them back before each check, removes
  what was added to a frozen folder (packages installed there too), and tells you and the agent. If the check itself changes them, it counts as failed.
- `:goal continue` goes on with the same check and frozen files, and then with the goals that wait. Lines `check:` and `freeze:` below it replace them (`freeze: none` freezes nothing).
- There is no `:check` or `:freeze` any more. If you had set them, twinloop names them once at start, and `:check` shows them again.
- `:goal also <requirement>` adds something to the goal, also while it runs. The agent gets a round for it and the reviewer
  checks it. Ordinary messages only guide the agent.
- Until the goal is reached, only memory notes leave the box. Commands for your computer
  (`git push` ...) don't run and don't ask. The report lists them.
- What you type meanwhile reaches the agent as usual. What you type during a check goes into the next round.
- It stops on Ctrl+C, at your limits, or after 3 rounds in a row without progress. Progress is a result it hasn't had
  before: fewer failures, or other ones.
- It also stops when the agent says it needs you (answer with `:goal continue <your answer>`), or says twice that the goal
  is impossible. The check still runs first.
- When the service or the connection fails, it waits 1, 5 and then 15 minutes and tries again. Login problems and other errors stop it at once.
- **When the usage limit of your plan is hit, it waits until the limit resets and then goes on** with the same round. Claude Code says when that is;
  if it doesn't, twinloop tries again after 5, 15, 30 and then every 60 minutes. Nothing is sent to the model while it waits. The status line says
  `waits for the usage limit until 14:05`, Ctrl+C stops the goal as always, and the work stays in the box. The same holds for the reviewer, the tester
  and sub-agents: they are tried again, and the limit never counts as a no or as "no answer". A goal waits `limit_wait_hours` in all (6 by default), and
  stops if the limit resets later than that; with 0 it stops at once, as it used to. The wait is no round, but `max_minutes` counts it.
  A task that isn't a goal doesn't wait: it ends, and says when the limit resets.
- Then the work **stays in the box**: `:goal continue`, `:goal out` (bring it to your project
  anyway) or `:goal drop`. It's still there after a restart. An ordinary task also brings it out.
- The report ends with **the agent's own conclusion**: what works now, how to try it, and what is missing. The agent writes it, so
  it proves nothing; a bar (`│`) marks a model's words. The reviewer's answer is a short summary, and Ctrl+O unfolds all of it.
- One report at the end: the check, what changed, what is still open on the agent's [task list](#the-task-list-todo), what went through a door,
  and **which test files and test settings the agent touched**. One `:undo` takes back all of it, commits too.

A passing check proves only what it checks. The agent can write a test that proves
nothing, so read the tests the report names. It finds them by their names and can miss
one. Freezing keeps the tests yours, but not the code they run: that could still cheat, for example by ending
the test run early with exit code 0. The reviewer looks for such things, but it's a model: it can be wrong, or fooled by text in the files.

**Packages are installed fresh for the check.** If the agent installed packages in the box, it can also change them there. So each check gets
its own, installed from `uv.lock` or `package-lock.json`. If that fails, or the lock file is gone, the check fails: the agent's packages
never stand in. Something installed without the lock file (`uv pip install`) isn't there. The report warns if the agent changed
the lock file: it could have added a package you don't want. A project without a lock file gets the agent's packages, and the report says so.

```toml
[goal]                      # ~/.config/twinloop/config.toml
rounds = 3                  # stop after this many rounds without progress
always_continue = false     # true: don't stop for that
max_tokens = 0              # new tokens for a whole goal, cached ones not counted; 0 = no limit
check_minutes = 30          # a check that takes longer counts as failed
max_rounds = 50             # stop after this many rounds; 0 = no limit
max_minutes = 0             # stop after this long, waiting included; 0 = no limit
review = true               # false: no reviewer, the check alone decides
review_model = ""           # empty: the agent's model
review_steps = 100          # tool calls of one review; if it runs out, that is no clear answer
review_minutes = 20         # for one review
max_noes = 3                # the goal stops after this many noes of the reviewer, or of the tester
tester = false              # true: after that, a tester uses the finished app
tester_model = ""           # empty: the agent's model
tester_steps = 150          # tool calls of one test; at the last one it is told to answer
tester_minutes = 30         # for one test
draft_steps = 60            # tool calls for one answer of :goal draft
draft_minutes = 20          # for one such answer
limit_wait_hours = 6        # the longest a goal waits, in all, for your plan's usage limit to reset; 0: it stops instead
queue = "stop"              # when a goal fails or needs you and others wait; "skip": go on with the next one
```

The tokens of the reviewer, the tester and sub-agents count too. The token and time limits are checked between steps and each time the engine reports its use, so a
goal can go a little over them. `:goal continue` starts all limits again.

#### Several goals, one after another

There is one command and one list. `:goal <goal>` adds a goal to it, and the list mostly holds that one goal. To line up several and
go away, type the first, and the others while it runs:

```
:goal add a --json option, documented in the README
check: uv run pytest -q tests/test_json.py tests
freeze: tests/conftest.py pyproject.toml
```

Or all at once: paste several into the command line (Esc, then `:`), each beginning with a line `:goal`:

```
:goal add a --json option, documented in the README
check: uv run pytest -q tests/test_json.py tests

:goal add a --csv option
check: uv run pytest -q tests/test_csv.py tests
freeze: tests/conftest.py
```

- twinloop shows the list as it read it: each goal's first line, its check and its frozen files. Between tasks one `y` adds them all, and the
  first starts if nothing is before it; any other key adds none. While a task or a goal runs nothing is asked: they wait their turn, and
  `:goal remove <n>` takes one out.
- All or none: if one has no check, or starts with a command word such as `continue`, none is added, twinloop names it, and your text is
  back in the command line to correct. A line that starts with `:goal` always begins a new goal. At most 30 at once.
- **The command line grows with a long text**, up to most of the screen, and then scrolls: ↑ ↓ and PgUp PgDn move in it. The status line
  says where you are and how many goals it holds (`line 34 of 120 · 6 goals`), and `:goal`, `check:` and `freeze:` are coloured the way
  twinloop will read them. A paste that starts with `:` replaces the `:` that is there.

- **When it starts.** If nothing is running and nothing is before it, at once, in the conversation you're in. If a task or a goal runs,
  other goals wait, or a goal stopped with its work in the box, it waits its turn, and twinloop says so. A goal that starts after another
  gets a conversation of its own.
- **A check that takes long is what makes this slow**, because each round of each goal runs it. Name the new test file and the test folder in one
  command, as above: it fails while the file is missing, and runs no test twice, as `pytest tests/test_json.py && pytest` would.
- `:goal` shows the list, with numbers. `:goal move 3 1` and `:goal remove 2` change it. These and a new goal also work while one runs.
- `:goal continue` works on the list: first the goal that stopped with its work in the box, if there is one (with your answer, if you give
  one), then those that wait. After a restart nothing runs until you type it.
- Each goal that passes comes out at once, with its report and **its own `:undo`**: undoing the last goal
  leaves the ones before it. What was still in the box before goals that waited comes out first, as its own step.
- After more than one goal, a summary lists every goal: passed, failed, needs you (and why), or not started.

**When a goal fails or needs you**, the goals after it wait. Its work stays in the box: `:goal continue [answer]` goes on with it and then
with the rest, `:goal out` brings it to your project anyway, `:goal drop` throws it away, and `:goal aside` sets the work
aside so that `:goal continue` starts the next goal. A new goal doesn't go on from that work by itself: it waits until you chose one of these.

With `queue = "skip"` under `[goal]` twinloop sets the work aside by itself and goes on, as long as another goal waits. The next goal starts
from your project as it is, and gets nothing of the failed one: no files, commits, memory notes or packages, nothing in `/tmp`, and no program
still running. A goal that needed the failed one probably fails too. Ctrl+C always stops, and so do two goals in a row that end with an
error of the agent or the service.

**Work that was set aside** is kept outside the box, also after a restart, until you decide. twinloop never deletes it by itself.
With its number in the list: `:goal continue 2 [answer]` puts it back in the box and goes on with its own check, `:goal out 2` brings it to
your project as it is, and `:goal drop 2` throws it away (it asks). Without a number these three mean the goal whose work is in the box.

**Files that need your yes** (`.envrc`, git hooks ...) don't stop the next goal. They stay out of your project and out of that goal, and the
summary names them. `:waiting` goes through them later. The same goes for a file you changed too: yours stays, and
the summary says where the goal's version is.

**After a restart** the list is still there, also if twinloop ended in the middle of a goal, but nothing runs until you type
`:goal continue`. The agent can't reach the list: no tool changes it, and nothing it says or writes is read as a command.

There is no `:queue` and no `:goal always` any more: typing one says where it went.

#### Mails while you're away (`:notify`)

twinloop can email you when a goal passed, failed or needs you, when several goals have ended, and when an approval has waited for some minutes.
It's off until you put this into your own config (a project's file can't turn it on or change it):

```toml
[notify]                    # ~/.config/twinloop/config.toml only
email = "me@example.com"    # one address; without it, no mails
command = "msmtp"           # your mail program, options too: "msmtp -a work"
events = ["passed", "failed", "needs_you", "goals", "approval", "limit"]   # leave out what you don't want
approval_minutes = 1        # how long an approval waits before you get a mail
```

Then restart twinloop and type `:notify test`, which sends one now. `:notify` shows what is set, what would keep mails from coming, and how the latest went.

- **You need a mail program** that takes a mail on its standard input and the address as its last word, as `msmtp` and `sendmail` do. Set it up
  and try it first: `printf 'Subject: hi\n\nhi\n' | msmtp me@example.com`. Your password stays in its settings (for msmtp best with `passwordeval`):
  twinloop never reads, stores or logs one, and throws away unread what the program prints, because that could hold one. It only tells you the exit code.
- twinloop starts it itself, on your computer and not in the box, without a shell and without your terminal, so it can't ask you for a password.
  It isn't started if it, or a file its options name, is in a folder the agent can change.
- **What a mail says**: the project's name, the first line of the goal, the result, the time and the new tokens. When several goals ended (the event `goals`), that line and result for each goal.
  When a goal waits for your plan's usage limit (the event `limit`): the goal's first line and until when it waits, one mail for each wait.
  No code, no file contents and nothing the agent wrote: if it needs you, the mail says so, and the question is in twinloop.
- **Approvals** are denied after `approval_timeout` (2 minutes by default). To have time to come back, raise both, for example
  `approval_timeout = 1800` under `[permissions]` and `approval_minutes = 5`. twinloop warns you if an approval would be denied before the mail.
  If you answer in time, no mail goes out. Pressing `v` starts the minutes anew.
- What you stop yourself with Ctrl+C sends nothing.
- **Sending only.** twinloop never reads a reply. The agent has no way to send or change a mail.
- Events within 20 seconds become one mail. A mail that fails never stops or delays a goal: you see one line about it, and it isn't tried again.
  When you quit, a mail that still waits goes out first, for 15 seconds at most.

The bell and the desktop notification are something else: `notify` under `[permissions]`.

#### Where there's no box

twinloop refuses to start, and says why, when a box can't protect you: the project is `/` or your home folder
(or contains it), is inside `~/.ssh`, `~/.config` and similar, is used as a whole by your home folder through a link
(`~/.config/nvim` -> the project), or contains twinloop's own code or Python. The same if bubblewrap doesn't work here.

#### Good to know

- `/tmp` in the box is its own, kept for one twinloop session and deleted once unused for two days: in the
  background after a later start, which never waits for it, with one line if it was a lot. Localhost is its own too: the agent can start a server and test it, but can't reach servers on your computer.
- There's no network, no D-Bus or ssh-agent, a cleared environment, and no way to type into your terminal.
- Empty folders aren't copied in, like with a git clone.
- Folders more than 200 deep, or more than 4 GiB of new files, can't come out: twinloop says so and the work stays in the box.
- Installed packages (`.venv`, `node_modules`) are visible in the box, and changes to them stay there.

**Installing packages.** Plain installs from PyPI and npm don't ask, because they only reach the box: `uv add`,
`uv sync`, `uv lock`, `uv pip install`, `npm install` and `npm ci`, with package names only. An install runs
strangers' code, so it happens in two steps:
1. *Download*, in a box of its own that holds nothing of yours but the package lists (`pyproject.toml`,
   `package.json`, lock files). It can reach the package registry and nothing else, and package code isn't run.
2. *Install*, by the agent's own command in the normal box: install scripts run here, with no network.

The packages go into the box's copy of `.venv` or `node_modules`. Yours don't change, and if you change yours the
copy is dropped. What does change is `pyproject.toml` or `package.json` and the lock file, so **your own next
`uv sync` or `npm install` installs those packages for real, on your computer**: look at `:diff` first.

Other installs fail in the box, which has no network: URLs, git, other registries, `cargo`, system packages, and
packages that can't be downloaded ready-made. `installs = "ask"` asks about all of them.

**Running something yourself.** `:run <command>`, such as `:run pytest -q`, runs it in the box, on your files as they
are now with the agent's work in them. Installs work too. The agent doesn't see the output, and what the command
changes stays in the box until the next task brings it out. Ctrl+C stops it.

`:run! <command>` does the same and **gives the output to the agent with your next message**, so you don't have to copy an error.
`:run!` alone gives the output of the run you just watched, and typed again takes that back. The agent gets it as the output of a
program, not as your words: the command, the first 20 and the last 180 lines (each cut at 500 characters) and the exit code. twinloop
says so when you choose it and when it is sent.

On your screen the first 5,000 lines are shown and the rest counted (`run_lines` under `[box]`). Programs that need the
keyboard don't work, and you can't open a server started this way in your browser: use your own terminal for
those. It waits until no task is running, and with `--no-box` it isn't there.

### Without a box (`--no-box`)

```sh
twinloop -C ~ --no-box        # for example to change your own settings
```

The agent works on your real files, with your real programs, logins and network. The status line says
`NO BOX: real computer` the whole time.

| Action | Result |
|---|---|
| Read or search files in the project | allowed |
| `ls`, `cat`, `grep`, `git status/diff/log` and other simple reading in the project | allowed |
| Known documentation sites, or ones you trust (`sites` in your settings) | allowed |
| Its own memory notes | allowed |
| Read a file that may hold passwords or keys, or run a command that could show one | asks |
| Read outside the project | asks |
| **Every** other change and command | asks, whatever your `allow` rules say |
| Files that make other programs run things (`.git`, `.envrc`, `.claude`, `.vscode` ...), and twinloop's own settings | asks every time, not once per session |
| Claude credential files | denied, whatever the rules say |

- The simple commands can be joined with `;`, `&&`, `||` and `|`. Any redirection, `$`, backtick, `cd`, wildcard or path outside
  the project makes it an ordinary command, which asks (the list is in `bashsafe.py`).
- **Your home folder as the project.** Its dot files and folders hold shell history, cookies, tokens and key rings
  under any name, so reading any of them asks, and searches don't cover them. Listing names doesn't ask. The question says when a file is one your programs
  obey, a program you run by name, or twinloop's own.
- Git can be set up to run programs even for `git status`. If this repository is, reading with git asks too.
- `:diff` and `:undo` cover edits made with the file tools. **What a command changes can't be undone.**
- Goals, `:run`, `:waiting`, the doors in your settings (tools, folders, commands), the task list (`:todo`), skills (`:skill`) and MCP servers (`:mcp`) need the box.

### Web pages

A page can contain text written to trick the agent, and no model catches all of it. A tricked agent could then
leak your code just by opening an address with the code in it. So only a fixed list of documentation sites
(`DOC_SITES` in `rules.py`), where strangers can't post, is fetched without asking. Add your own by answering `t`
when a page asks, or with a line in your settings (`:config`): `sites = ["docs.example.org"]` under `[doors]`. `t` writes
that line into `.twinloop.local.toml` for you, so a trusted site counts in this project, and taking the line out ends it.
A line that got into a settings file another way asks you first, so a repository can't add one.
To keep that safe:
- only that exact host is trusted, over https, never its subdomains;
- `t` isn't offered for sites where strangers can post or host pages (GitHub, Reddit, PyPI, `*.vercel.app` ...;
  the list in `sites.py` can't be complete, so trust only sites whose owner writes the pages);
- addresses that could carry data out (a `?query`, long or random-looking parts) still ask, even on a site you trust.

`allow = ["WebFetch(example.org)"]` in the settings is looser: any address there, subdomains included.
`web = "ask"` asks for every site. Web searches ask each time; `a` allows them for the session, except ones that
could carry something out (over 200 characters, text that looks like a key, or one of your folders). That check can miss things.

### Passwords and keys

What the agent reads goes to the model. Files that usually hold secrets (`.env`, `.env.local`, `*.pem`, `*.key`,
`credentials.json` ...; the list is in `secretfiles.py`) never go into the box. If your tests need the real one, the agent
has to ask to run them on your computer. With `--no-box`, reading one asks, and a search that could show one is sent back to the agent.
`.env.example` and the like are ordinary files.

A password or token in a git config (`https://me:TOKEN@host/...`) is `***` in the box, submodules included.

It goes by name, so a password in `config.py` isn't noticed. `secrets = "show"` turns all of this off.

Which names are secret is yours to say, with two settings under `[permissions]`. Both are empty by default, so twinloop's own
list counts as it is:

```toml
[permissions]
secret_files = ["*.token", "prod.yaml"]   # default []: more names that are kept out, like .env
not_secret   = ["dev.key", ".envrc"]      # default []: names taken off twinloop's own list, so such a file goes in
```

- An entry is a file name or a pattern for one (`*`, `?`, `[abc]`), compared without regard to capitals, and it counts in every
  folder. A path (`conf/prod.yaml`) is refused: write the name, or use a `deny = ["Read(conf/prod.yaml)"]` rule for one file.
  At most 100 entries each.
- `secret_files` wins: a name there is secret also when `not_secret` or a template word (`example.token`) says otherwise.
- `not_secret` takes names off twinloop's own list only (`.env`, `*.pem` ...). Passwords in a git config stay `***`.
- A project's file may add `secret_files` without asking, and twinloop says so at start ("makes twinloop stricter"). Each name
  in a project file's `not_secret` is a question to you first, with its own yes or no, as `secrets = "show"` from a project file is.
  In your own config nothing asks.
- They count wherever the list counts: the box (also folders and programs you opened for it), `@` in the input box, dropped
  files, `:review`, sub-agents, what waits in `:waiting`, and reading and searching with `--no-box`. With a name of your own in
  `secret_files`, a `--no-box` search limited to a file type (`type: "py"`) is checked like any other, because your name can be of any type.
- A change counts from the next task, when the box is filled again.

**Files committed to git aren't kept back**, whatever their name: git's history shows them anyway, and the agent has git. So that
this isn't silent, twinloop names them at start, cut to three names:

```
twinloop: in git, so the agent can read them: .env, conf/server.pem, keys/a.key and 4 more
```

`:access` lists all of them under what the agent reads in the box. To keep such a file from the agent, take it out of git
(`git rm --cached .env`, and remember that old commits still hold it) or add a `deny = ["Read(.env)"]` rule, which keeps the
file itself out of the box. There is no line when there is no such file, with `secrets = "show"`, or with `--no-box`, where
reading a secret-looking file asks also when it is in git.

### Undo

Before the work comes out of the box, and before each edit with `--no-box`, twinloop keeps the old versions (outside the
project, sparse, up to 8 GiB per project; those of your current session are never dropped, older ones after 7 days).

```toml
[undo]                      # ~/.config/twinloop/config.toml only: a project file can't change these
keep_days = 7               # older backups are dropped, 1 to 3,650; never those of the session you're in
keep_runs = 200             # how many older ones are kept at most, 1 to 100,000 (one per task, command or edit)
run_gib = 2                 # the old versions one of them may take, in GiB, 0.01 to 1,024
project_gib = 8             # all of a project together, in GiB, 0.01 to 8,192, and at least run_gib
```

A file whose old version doesn't fit isn't changed without one: its change stays in the box and twinloop says so, with the two
sizes in use. A wrong value (not a number, below or above what is allowed) stops twinloop at the start and says which line and what is allowed.

`:undo` puts back everything the last task changed, commits from the box included; run it again to go one task further back.
Files you changed since are left alone. Not covered:
- commands you approved to run on your computer (use git for those);
- memory notes, which have `:memory undo`.

A file you changed between two tasks goes back only to your version, not to the one before it.
A change that can't be backed up (a huge file) isn't made.

### Going back to an earlier message (`:rewind`)

`:rewind` lists your messages of this conversation. You pick one, then what goes back to just before it: the conversation,
the files, or both. twinloop shows what will change and asks; nothing happens before your `y`.

```
:rewind
your messages in this conversation:
    1 │ add a login page
        changed 3 files
    2 │ now make it dark
        changed 1 file
  back to before which message? its number · Enter none
```

| Command | What it does |
|---|---|
| `:rewind` | The latest 15 messages, to pick from. `:rewind all` lists all of them. |
| `:rewind <n> [conversation\|files\|both]` | The same without the questions. It still shows what will change and asks. |
| `:rewind undo` | Takes the last rewind back, files, commits and conversation. It asks too. Again: the rewind before it. |

- **Conversation**: it goes on from just before that message, and your message is in the input box again, to change and send.
  The agent gets a new conversation, and with your next message a record of the earlier tasks, made from twinloop's own logs
  (never from `~/.claude`). In a very long one the oldest tool output is left out first. The old conversation stays in the log.
- **Files**: every task from that message on is undone, commits included, the way `:undo` does it. What you changed since stays, and is
  listed. A branch with newer commits of yours stays too. This works for as long as `:undo` keeps the old versions (7 days, or this session).
- **What can't be taken back is named**: commands that ran on your computer, with pushes and sent mail first. twinloop sees that by the
  command, so a push or mail inside a script of yours shows only as the script. Memory notes have `:memory undo`.
- A message you sent while a task ran can be picked too. The files then go back to before that whole task.
- It's refused while a task or a goal runs. The files are also refused while a stopped goal's work waits in the box.
- After `:rewind undo`, messages you sent since the rewind aren't in the conversation, but `:search` finds them.
- Tasks from before twinloop had `:rewind` have no note of their files, so those don't go back; it says so.
- Only you can start it. The agent has no tool for it.

### Answering approvals

Each approval box starts with what the action does, worked out by twinloop from the action itself (`risk.py`),
never from the agent's own description of it: "deletes outside the project: ~/x", "pipes something downloaded into a
shell", "force-pushes". The riskiest points come first. Long commands, files and diffs are cut to a few lines; `v` shows all of it.

The keys:

- `y` allows it once.
- `s` runs it in the box instead (commands only, not with `--no-box`): you can allow a script you don't want to
  read, knowing it can't reach the network or your files.
- `a` allows the same thing for the rest of this twinloop session: the same exact command, the same file, or the
  same web host. Identical requests that are already waiting are allowed with it. A command on your computer
  asks again once the agent changes code it could run. Protected files and high-risk actions don't offer this.
- `t` allows a web page and trusts its site from now on, in this project: it becomes a line in your settings.
- `t` at a command for your computer writes the line that lets exactly this command run without asking, in this project.
  It lasts, so it takes a second key: twinloop shows the line and the file, and only `y` writes it (see below).
- `n` (or Enter) denies it.
- `e` denies it and asks you for a reason, which is sent to the agent, for example "use pytest -x instead".
- `v` shows the whole action, then asks again.

When an approval is waiting, the terminal bell rings. If you haven't answered after 10 seconds (`notify_seconds`, below), you also get a
desktop notification, and later a mail if you [turned that on](#mails-while-youre-away-notify). If nobody answers within `approval_timeout` (2 minutes by default), the action is denied, and
the agent is told to carry on with the rest of the task and list what still needs your approval at the
end. So a missing answer never runs anything, and it doesn't stall the task either.

**Access to this computer.** Anything that would let someone in from outside is flagged at the top as `GRANTS ACCESS`:
- SSH keys or config (`authorized_keys`, `sshd_config`) and sudoers;
- user accounts and passwords, firewall changes, remote-login services;
- Tailscale SSH/serve/funnel, tunnels (`ssh -R`, ngrok, cloudflared, ...) and remote desktops;
- autostart entries, and GitHub keys or logins.

These are always high risk and never allowed "for the session", so you decide each one.

**Planted code.** If a command would run code on your computer (tests, builds, scripts, `git commit` hooks) after files changed
without your approval, the box says so at the top and lists the changed files with how much changed in each.
That includes changes from before a restart, for as long as `:undo` keeps them. Once you've said yes to a run, the next box
lists only what changed since. It's red only if a file that decides what gets run changed (build and test
setup, scripts, hooks, installed tools): red after every normal edit would teach you to ignore it.
Documentation and test caches don't count, and files that are back to how they were don't either.

**Checking the code before you say yes.** Such a run has full access to your computer, so the box helps you check what changed:
- *Lines worth checking*: the changed lines that use the network, start other programs, touch your home folder,
  logins or keys, delete files, build code at run time or hide text, with file and line number. twinloop finds
  them itself by searching for known patterns; the agent has no say in it. **It can miss things**, so finding
  nothing doesn't mean the code is safe, and it never lowers the risk shown.
- `v` shows the changes in parts, files with such lines first and the lines marked `▶`. Press `v` again for the
  next part. Each `v` gives you at least 5 more minutes (30 extra in all); no answer still means no.
- If the code changes while you're reading, your yes doesn't count: nothing runs, and you're asked again.

`:diff` marks the same lines in what the last task changed.

**Fewer prompts.** After three prompts in one task, the next one is sent back to the agent once: do everything else
first, and check it's really needed. If it is, the agent runs it again and you're asked. Nothing is ever allowed or
blocked for good because of the count.

**A command you're asked for again and again.** When a command for your computer could be allowed for good, the question says the
line for it: `commands = ["..."]` under `[doors]`. Write it yourself with `:config`, or press `t` there:

```
  this line would be written under [doors] in /home/you/app/.twinloop.local.toml:
    commands = ["systemctl --user restart myapp"]
  then exactly this command runs on your computer without asking, in this project, until you take the line out
y write this line and run the command · any other key writes nothing
```

- **Only `y` writes it.** Any other key, Enter, or no answer writes nothing, and the question is open again for `y`, `n` and the rest.
- After `y` the line is in your own file for this project (`.twinloop.local.toml`, with your comments kept), the command runs as after a
  plain `y`, and the same command doesn't ask again. It counts like a line you wrote with `:config`: the next start asks nothing.
- It allows exactly these words, with the program as it is now. If that file changes, the command asks again. Take the line out to end it.
- **Only your two keys do this.** The line is made by twinloop from the command that asks, never from the agent's words, and the agent has
  no way to write it: a `commands` line that gets into the file any other way asks you at the next start, as before.
- If the line can't be written (a mistake in the file, or the program changed meanwhile), the command runs once and twinloop says why.
- `t` and the line are missing when such a command can't be allowed: one that starts other programs (`uv run`, `sh -c`, `sudo`), `git`,
  one that names the project, a high-risk one, or one whose program the agent can change.

Long commands that would need your approval (several lines, more than 4 chained commands, or commands nested in
other commands: `$(...)`, `sh -c`, `eval`, `xargs`, `find -exec` ...) are sent back to the agent to split, without asking
you, so what's left to approve is one short line. `long_commands = "ask"` asks about them as they are.

These numbers are yours:

```toml
[approvals]                 # ~/.config/twinloop/config.toml only (:config user): a project file can't change these
nudge_after = 3             # questions in a task before the next is sent back to the agent once; 0: never
chain = 4                   # a command that chains more than this is sent back to be split
reading_minutes = 5         # each v in a question gives you at least this long
max_reading_minutes = 30    # all of them together
notify_seconds = 10         # a question waits this long before the desktop notification; 0: at once. The bell rings at once anyway
```

None of them allows anything: whatever isn't sent back, asks. A wrong value stops twinloop at the start, with the reason.

**Leaving for a while?** `:away` (also while a task runs) denies whatever needs your approval at once, instead of
waiting for you each time, and lists it. Everything that runs without asking still does. The status line says `AWAY`
until you type `:away off`, which shows the list. Nothing on it ran, and coming back approves nothing: tell the
agent to go on, and it asks again for what it still needs. If the task reaches its step limit while you're away, it stops there.

`:approvals` shows the latest 20 approvals in this project, also from earlier sessions: what asked, why, your answer and
how long it took. `:approvals all` shows up to 200. It only reads twinloop's logs.

All tool and engine output is shown with control characters made visible, so it can't clear the
screen, fake an approval or write your clipboard.

### When the agent asks you something

If your answer changes what it does and the files don't say, the agent can ask you a question with 2 to 4 choices:

```
? The agent asks you
  │ Which database should the app use?
  1 │ SQLite: one file, nothing to install
  2 │ PostgreSQL: better with many users at once
  Tab, then 1 to 2, or your own answer and Enter · without one the agent decides in 2m
  the words after a bar are the agent's · an answer approves nothing
```

- **Tab goes to it, and nothing else does.** Until then the box stays yours: a number you type there is part of your message, however long
  you wait. Your text is kept.
- Then **a number picks a choice** at once, or you **type your own answer** and Enter sends it. If your own answer starts with such a number, type a
  space first. Enter alone leaves it to the agent.
- **It's not an approval.** Those come in a yellow or red box with "needs approval". Whatever a question says and whatever you answer, nothing gets
  allowed by it: what needs your yes still asks for it. A bar (`│`) marks the agent's words, shown exactly as it wrote them.
- **If nobody answers**, the agent is told so, chooses sensibly itself, and is told to say in its reply what it chose. That happens after
  `approval_timeout` (going to the question gives you at least 5 minutes), and at once while you're `:away` or during a goal.
  Those questions are listed when the task or goal ends, or at `:away off`. If you want something else, just tell the agent.
- Only the main agent can ask, one question at a time. Sub-agents, the reviewer, the tester and drafts can't. It works with every engine, but only in the
  box: with `--no-box` the agent can only ask in its reply.

`deny = ["Question"]` under `[permissions]` turns it off. The bell and the desktop notification work as for approvals.

### Rules

You can put rules in your own config, `~/.config/twinloop/config.toml`, and/or in a project's files (`:config` opens each, see "Settings in files"):

```toml
[permissions]
web   = "docs"             # "docs" = known documentation sites don't ask | "ask" | "allow" | "deny"
secrets = "hide"           # "hide" = .env, *.pem ... stay out of the box, and ask with --no-box | "show"
secret_files = []          # more file names or patterns that are secret, such as "*.token" (see "Passwords and keys")
not_secret = []            # names taken off twinloop's own list of secret files, such as "dev.key"
installs = "sandbox"       # "sandbox" = PyPI and npm packages, for the box only, don't ask | "ask"
long_commands = "split"    # | "ask"
approval_timeout = 120     # seconds; then deny and carry on
notify = true              # bell + desktop notification
allow = ["WebFetch(docs.example.org)"]
ask   = ["Edit(migrations/**)"]
deny  = ["Bash(git push*)", "Read(private/**)"]
```

- Rules are written `Tool` or `Tool(pattern)`.
- `Bash(glob)` is matched against each piece of a command, so `deny = ["Bash(git push*)"]` also stops
  `npm test && git push`. It goes by the text, and a script can do the same thing under another name.
- `Read(glob)` and `Edit(glob)` take paths relative to the project or absolute paths. `Edit` also covers Write.
  In the box, a `deny` rule for `Read` keeps the file out of it, and a `deny` or `ask` rule for `Edit` makes the change
  wait in `:waiting`. With `--no-box`, `deny = ["Read(notes/*)"]` covers only the Read tool: it doesn't stop `cat` or a search of the folder above it.
- `WebFetch(domain)` covers that domain and its subdomains.
- `mcp_x_y` is the tool `y` of the MCP server `x`, `mcp_x` all tools of that server (with `deny` it isn't even started), and `mcp` all servers. A pattern in brackets isn't looked at: the rule is for every call.
- The tool's name must be one twinloop knows, written exactly, capitals too: `Read`, `Write`, `Edit`, `Glob`, `Grep`, `Bash`, `Browser`,
  `Screen`, `VM`, `Question`, `Todo`, `Skill`, `Subagents`, `NotebookEdit`, `WebFetch`, `WebSearch`, `MultiEdit`. A rule with another name
  (`Bsh(git push*)`, `bash(...)`) would never match, so **twinloop doesn't start with it**: it says which rule, in which file, which name it
  may have meant and which names there are. This holds for all three files, also for a project file that came with a `git pull`:
  correct the line and start again. (Other mistakes in a project file only leave that file out, with a warning.)
- A name that begins with `mcp` is checked by its form only, not by which servers you have: `mcp`, `mcp_<server>` or `mcp_<server>_<tool>`,
  where the server's name is 1 to 20 small letters, digits and hyphens, as under `[doors] mcp`. So `deny = ["mcp_db_query"]` is accepted
  before a server `db` is set up, and in a shared file for those who don't have it. It then matches nothing until there is one. twinloop can't
  notice a misspelt server or tool name there (`mcp_bd_query`): `:mcp` shows the real names. `Mcp_db`, `mcp_DB` and `mcp__db__query` are refused.
- When rules disagree, `deny` beats `ask`, and `ask` beats `allow`.
- `allow` rules are about reading and the web. In the box nothing else asks, and with `--no-box` every change and command does.
- Project lists are added to yours (`secret_files` too; each name in a project's `not_secret` asks you first), and a project's stricter value (`web`, ...) replaces yours.
- `edits`, `shell` and `sandbox` are from before the box and do nothing. twinloop says so at start if you have them.

Rules are read at startup, and again when you close a project file in `:config`. Every action allowed without asking is logged with the reason.

`:access` lists every `allow`, `ask` and `deny` rule that counts now with the file it comes from: `.twinloop.toml (shared)`,
`.twinloop.local.toml (only yours)` or `~/.config/twinloop/config.toml (all your projects)`. An `allow` rule from a project file is
listed once you said yes to it.

### Settings in files (`:config`)

What is open for a project, and its rules, are lines in three files. There are no commands to open or close a door: you edit the file.

| | File | For |
|---|---|---|
| `:config` | `.twinloop.local.toml` in the project | you alone, in this project. twinloop keeps it out of git and out of the box |
| `:config shared` | `.twinloop.toml` in the project | everyone who works on it: it goes into git |
| `:config user` | `~/.config/twinloop/config.toml` | all your projects: rules, limits, memory, mails |

`:config` opens the file in your editor (`$VISUAL`, `$EDITOR`, else `vi`). A new file starts with examples, all commented out.

```toml
# .twinloop.local.toml
[permissions]
deny = ["Read(private/**)"]

[doors]
folders  = [{ path = "~/code/library" }, { path = "~/notes/myapp", access = "write" }]
tools    = ["rg", "~/tools/mine"]                  # a name on your PATH, or a path
without_tools = ["~/.cargo/bin"]                   # one twinloop found by itself, taken out
commands = ["systemctl --user restart myapp"]
sites    = ["docs.example.org"]
mcp      = [{ name = "db", command = "uv run db-server" }]
images   = [{ name = "debian", path = "~/vms/debian-13.qcow2" }]
kvm      = true                                    # faster virtual machines, less safe: see "Testing in a virtual machine"
```

- **What you write with `:config` counts when the editor closes**, for the two project files: doors open, doors whose line is gone close, and twinloop
  says each. It's your yes, because twinloop compares the file before and after your editor.
- **Every other new line asks once, at the next start**: one you wrote in another editor, one that came with a `git pull` or a zip, one the agent wrote
  (that also waits in `:waiting` first). A file opens nothing by being there.
- A file with a mistake isn't saved: twinloop says what is wrong, and `e` opens it again.
- Not while a task runs. `:config user` applies from the next start of twinloop, and a mistake there is named at once.
- `path`, `images`, `kvm`, `without_tools` and a tool by path name places on your computer, so they go into your own file. The shared file
  names a folder (`{ name = "library", access = "read", why = "shared types" }`) and each of you says where it is.
- A yes to `t` at a web page writes the `sites` line for you, and keeps your comments. `t` and then `y` at a command for your computer
  write its `commands` line the same way.
- `:access` lists what is open, with the file that asked for it. `:mcp` shows the MCP servers and their tools.

Coming from the commands (`:open`, `:tools`, `:allow`, `:sites`, `:vm`, `:mcp add`)? At the first start, what you had opened with them is written
into `.twinloop.local.toml` once, and twinloop says so. The old commands only say where it is now.

#### Sharing a project (`.twinloop.toml`)

This file goes into git, so everyone who works on the project gets the same rules and is asked for the same doors:

```toml
[permissions]
deny = ["Read(private/**)"]

[doors]
folders  = [{ name = "library", access = "read", why = "shared types" }]   # or access = "write"
tools    = ["ffmpeg"]
commands = ["systemctl --user restart myapp"]
sites    = ["docs.example.org"]
mcp      = [{ name = "db", command = "uv run db-server", why = "to look at the tables" }]
```

Anyone who can change the repository can write this file, so **nothing in it opens a door by itself**, except the lines you wrote with `:config shared`:

- Rules that only make twinloop stricter (`deny`, `ask`, `web = "ask"` ...) count at once, and a line at start says which.
- Every looser rule and every door is a question of its own at start, with its risk and the project's reason: `y` yes, `n` no and don't
  ask again, Enter not now, `q` not now for all the rest. Without a terminal nothing is asked, and nothing opens.
- Your answer is for exactly those words. If a `git pull` changes one, only that one asks. If one is gone from the file, what your
  yes opened is closed again, except a folder where the agent's work hasn't come out yet.
- What can't be opened at all (your home folder, a command with a shell, a site where strangers post ...) is refused here too, with the reason. A site counts in this project only.
- Folders and programs are names, because their place differs for everyone. twinloop asks you where the folder is and looks for the program on your `PATH`.
- After an `n`, you can still open the door yourself: write the line with `:config`.
- If the agent changes the file, the change waits in `:waiting`.
- `check` under `[doors]` is from before every goal had its own check and does nothing. twinloop says so at start if the file has it.

`:access` lists what is open for this project with who asked for it (you, `.twinloop.toml` or `.twinloop.local.toml`), and what you said no to.

**Only for you: `.twinloop.local.toml`.** The same file, for what the others shouldn't be asked, and for places on your computer.

- What you didn't write with `:config` asks here too, because a zip or a script can bring such a file. A path shows where it really leads before your yes.
- It's read second: a stricter rule counts at once, and one that loosens the project's needs your yes. Where both files ask for the same
  folder, program, command, site or MCP server, or both name a check, yours counts. A no to the project's file isn't a no to yours.
- When the file is there, twinloop adds it to `.git/info/exclude`, git's ignore list for your clone only, and tells you if that doesn't work.
  If git tracks the file anyway, twinloop ignores it and says so.
- It stays out of the box, like `.env` (and like that, `secrets = "show"` lets it in). If the agent writes one, that waits in `:waiting`.

Your answers are in `~/.local/state/twinloop/project_answers.json`, by the project's path, and never in the project. With `--no-box`
only rules and sites are asked about. An `allow` or `why` in the file is limited to 500 characters, and each file to 20 looser rules and 20 doors.

### Typing (vim-style)

The input box works like vim, and Enter never sends, so a stray Enter can't
fire off a half-written task.

| Mode | Keys |
|---|---|
| **INSERT** (where you start) | Type normally. Enter = new line. **Ctrl+S sends.** Esc = normal mode. |
| **NORMAL** | vim motions and edits (`h j k l w b 0 $ dd x u p` ...). `i`/`a`/`o` back to typing. Enter just moves down. `:` opens the command line. |
| **Command line** | Shown on its own line under the box. `:w` sends, `:q` quits, `:restart` starts twinloop again in this conversation, `:model`, `:new`, `:diff`, `:review`, `:undo`, `:rewind`, `:access`, `:help`. Enter runs it, **Ctrl+J makes a new line** (a goal ends with a line `check:`), and a paste keeps its lines. Tab completes, Esc cancels. |

The status line shows the current mode. Running a command keeps your
unsent text, so `:model sonnet` in the middle of writing a task is fine.
Typed text is always a task, even if it starts with `:`. Commands only come
from the command line.

Up-arrow history is saved to `~/.local/state/twinloop/history` (commands
to `command-history` next to it). Ctrl+D at the prompt exits, and so does Ctrl+C,
which asks for a second press when something in the box isn't sent yet (see "While a task runs").
Approvals are single keys (see above) and aren't saved to history. When
stdin is a pipe or a file, twinloop reads plain lines instead, and there a
line starting with `:` is a command.

### Mentioning files (`@`)

Type `@` at the start of a word, and the project's files and folders are listed under the box, best matches first. Keep typing to
filter: a part of the name or path, or only some letters of it in the right order (`@srcinp` finds `src/inputs.py`).

| Key | What it does |
|---|---|
| Tab or `↓`, Shift+Tab or `↑` | Choose an entry. Its path takes the place of what you typed. |
| Enter | Closes the list if you chose something. If you didn't, it's a new line as always. It never sends. |
| Space, or just typing on | Ignores the list. After a folder, typing on filters what is in it. |

- **Only the path goes into your message**, without the `@`. twinloop doesn't read the file: the agent does, with its normal
  tools and rules. In the box, Claude Code's own habit of attaching an `@path` you typed by hand is off too. With `--no-box`
  it isn't: a file you write as `@path` without choosing it from the list can be attached without asking you.
- Files that `.gitignore` covers aren't offered, also when the project isn't a git repository. Nor are packages (`node_modules`,
  `.venv` ...), empty folders, and secret files hidden from the agent (`.env`, `*.pem` ...).
- A name with spaces goes in quotes: `"my file.txt"`. To type the space while filtering, start with a quote: `@"my f`.
  Characters in a name that can't be printed are shown as codes such as `\x0a`, in the message too.
- An email address or pasted code (`@dataclass`) doesn't open the list. Tab after it does.
- The list is made anew at each `@`, in the background. If that takes over 20 seconds, the status line says there are too many files.
- While an approval waits, Tab goes to the approval; use the arrows for the list.

### Dragging files in (`:drop`)

Drag files or folders from your file manager into the input box. Your terminal pastes their paths, and twinloop takes a paste for a drop only
if all of it is paths that exist. Any other text stays text, also with a path in it.

- **From the project:** the path goes into your message, as with `@`. Nothing is asked or read.
- **From elsewhere:** you see the name, the size and the number of files, and are asked if the agent may read a copy. twinloop reads
  nothing before your yes, only names and sizes. The copy is read-only in the box, at `/run/twinloop/dropped`, and is deleted with
  `:new` or when twinloop ends. The original never changes. The copy's path goes into your message, where the cursor is: that is how you
  refer to it.
- **Left out, and named:** files that may hold passwords (`.env`, `*.pem` ...), what your rules don't let the agent read, links, git data and
  installed packages in a folder. If you drop a link itself, twinloop says where it leads and doesn't follow it.
- **Not possible:** your home folder, `~/.config`, `~/.ssh` and the like, a folder that contains the project, and more than 20,000 files or 2 GiB
  (`max_files` and `max_gib`, below; the message names the values in use).
- **Answering:** press Tab, then the key (`y`, `n`). Without Tab no key counts, so what you type or paste can't answer. `t` keeps the path as plain text.
- With `--no-box` there is no copy: the path goes into your message, and reading the file asks you.
- `:drop <file or folder>` does the same as dragging it in. `:drop` lists the copies, and `:drop remove [n|all]` takes one away, or all.

**Pictures** are files like any other, and your message names them by their paths. So "make the UI in `a.png` like
`/run/twinloop/dropped/paste-1.png`" works with two pictures, or with ten.

- **From the project or from elsewhere:** as above. A picture in the project is only its path; for one from elsewhere you're asked,
  and the path of the copy goes into your message. You can also just type the path of a picture in the project.
- **From the clipboard:** Ctrl+V while you type saves the picture as a file among the copies (`paste-1.png`, `paste-2.jpg` ...) and puts
  its path at the cursor. Nothing is asked, because you pressed the key. `:drop` lists it and `:drop remove` takes it away. It needs
  `wl-paste` (package `wl-clipboard`) on Wayland or `xclip` on X11. Ctrl+V takes pictures only: text is pasted as your terminal does it
  (often Ctrl+Shift+V). Over SSH the clipboard stays on your own computer: drag the file in instead.
- **The agent looks at them with Read.** The first message of a conversation that names a picture goes to the agent with one line in
  front: it names pictures, and the agent should look at them before it answers. A word counts as a picture when it ends in `.png`,
  `.jpg`, `.jpeg`, `.gif` or `.webp` and is a file in the project or one of the copies; twinloop opens nothing for that.
- **Read refuses what the model can't take**, and tells the agent why: more than 3.5 MB or 8000 pixels a side, damaged or cut off, or
  not PNG, JPEG, GIF (the model sees only the first frame) or WebP. It goes by what is in the file, not by its name.
- **A goal's text names paths like any message.** A goal that waits starts a new conversation without the copies, so put pictures it
  needs into the project.
- **With `--no-box`** there are no copies, so Ctrl+V only says that it needs the box: save the picture as a file in the project and
  name it. Pictures in the project work as with the box, and the agent's Read of a file outside the project asks you.
- twinloop reads the clipboard only when you press Ctrl+V. The agent can't make it do that. A log holds the names of copies and
  their sizes, never a picture.
- `:image` is gone: typing it says what to use now.

```toml
[drop]                      # ~/.config/twinloop/config.toml only: a project file can't change these
max_files = 20000           # files in one drop, 1 to 1,000,000
max_gib = 2                 # the size of one drop, in GiB, 0.01 to 1,024
```

A wrong value (not a number, below or above what is allowed) stops twinloop at the start and says which line and what is allowed. The limits for a picture are the model's and stay fixed.

A line above the box shows which copies go with your next message.

| Command | What it does |
|---|---|
| `:drop` | Lists what the agent can read, or shows the upload that is waited for. |
| `:drop <file or folder>` | The same as dragging it in, if your terminal can't do that. |
| `:drop remove [n\|all]` | Takes a copy out of the box again. What the agent already read stays in the conversation. |
| `:drop stop` | Stops waiting for an upload, and deletes its folder. |

Goals that wait can't use dropped files, because each starts a new conversation.

**Over SSH** a file you drop is normally on your own computer, and twinloop on the server can't reach it. twinloop says so and asks. If the path
exists on the server too, it asks which one you mean. For your own files:

1. It names the server and asks if you want to upload them there. After a no, nothing happens.
2. After a yes, it shows an `scp` command. Run it on your own computer, in a new terminal. Its target is a new, empty folder that only you can use.
   The command has the address your SSH connection uses. If you reach the server by another name or through another computer, change that part.
3. twinloop sees when the files are there, lists them, and asks if the agent may read a copy. `w` waits for more.
4. The folder is deleted when the agent has its copy, when you say no, with `:new`, and when twinloop ends, also if your SSH connection
   drops or you close the terminal. If twinloop is killed hard (`kill -9`, a power cut), its next start deletes it. In `tmux` or `screen` twinloop
   goes on without you, and so the folder stays until you come back.

`scp` follows links: what a link in your folder points to is uploaded as a normal file, and twinloop can't tell. So look at the list before you say yes.
Files that may hold passwords are uploaded too, but the agent doesn't get them. Paths of a Windows computer (`C:\...`) aren't recognized.

### While a task runs

Above the box you see the last lines of the model's thinking in small grey
text (if the model shows it), then a live line with what's running, elapsed
time, tokens sent and received, and how full the context is. Replies appear as
they're written. Thinking is only shown, never logged. The finish line shows
the task's totals, and the status line under the box shows context use.

**Your own messages** are blocks as wide as the screen, with a background and the label `you`. Nothing else twinloop prints has a
background, so a reply can't look like one. It's the same when you continue an old conversation. With `NO_COLOR` set, blocks and
selections are in reverse video, and words and marks (`you`, `queued`, `✗`, `>`) always say the same as the colors.

The box stays open, so you can type to the agent without stopping it:

- **Ctrl+S (or `:w`) queues a message.** It waits as a dimmer block, `you ↳ queued: ...`
  (`queued 1 of 2` if there are several), shown in full, until the agent reads
  it, normally together with the next tool results. Then it moves up into the
  conversation as a normal message of yours, above the reply to it.
- If the task finishes first, your queued messages become the next task. If
  you cancel it or it fails, they go back into the box instead.
- `:help`, `:access`, `:model` (from the next task), `:diff`, `:away`,
  `:approvals`, `:usage`, `:drop`, `:todo`, `:notify` and `:btw` (a side question, below) work meanwhile, and so do dragging files in and Ctrl+V.
  `:q!` cancels the task and quits. Other commands wait until it's done.

The same action several times in a row is one line with a count, such as
`⏺ Edit  README.md  ×6`. Repeated commands are only counted together if their
output is the same too, and an action that failed is never hidden in a count.
`:diff` shows what each edit changed.

**Long output is folded.** A command shows its last lines, a file the agent read or a search only how long it is, and an error shows more.
Ctrl+O (or `:show`) opens the long outputs of this session on their own screen, also while a task runs: Enter unfolds
or folds one, `n` and `p` go to the next and previous one, `q` goes back. twinloop keeps the latest 200 (fewer if they're
very long), and the middle of an output over a million characters is left out. `:show 2` prints the second latest here instead.

The top of that screen always says where you are, also while you scroll:

```
 main │[⠸ 2: compare the parsers]│ ✓ 1: look for TODO comments     the tabs; [ ] is the one you're in
 ⠸ sub-agent 2 · running · 12 steps · 1m20s · compare the parsers  which agent, how it is, and its task
 3 of 17 · Read  src/parse/lexer.py                                the selected output, with its full title
```

An agent is `running`, `done`, `stopped` or `failed` (with the reason). The selected line has a bar as wide as the screen and a `>` at the left.

**Sub-agents, a goal's reviewer, tester and draft, memory cleanup and your side questions (`:btw`) have tabs there.** They run beside the main conversation, and while one works, a line under
the box shows its steps and time. Ctrl+O then opens its tab, which follows what it reads, thinks and says; `←` and `→` switch tabs.
It's only for watching: what you type still goes to the main agent. twinloop keeps the latest 10 runs, and never drops one that still works.

If an approval comes meanwhile, that screen says so; only Tab goes to it.

- **Typing never answers an approval.** If one comes while there's text in the
  box or you've just pressed a key, the box says so and Tab hands over the
  keyboard. Your text is still there afterwards.

Ctrl+C during a task cancels it. A second Ctrl+C force-quits.

Ctrl+C at the prompt exits at once only when nothing would be lost: the box is empty and nothing is attached.

- **With something unsent, the first Ctrl+C only says how to exit.** That is text in the box, attached files, files you
  dragged in and weren't asked about yet, or a message that waited for the agent and came back into the box. The line under the box
  then reads `not sent yet · Ctrl+C again exits without it · any other key goes on`.
- **A second Ctrl+C within 3 seconds exits**, as before: nothing is sent, and unsent text isn't saved anywhere.
- **Any other key starts over**, and does what it always does. After 3 seconds the line goes away, and the next Ctrl+C is the first again.
- So a second Ctrl+C that comes a moment after a cancelled task has ended no longer ends twinloop with your message in the box.
  With an empty box it still does.
- **Unchanged:** Ctrl+D exits with an empty box and doesn't with text in it, `:q` and `:q!` exit without asking, and Ctrl+C on
  the command line only closes it.
- **Plain input (a pipe or a file):** the text of a line doesn't count there, since twinloop gets a line only after Enter. Attached
  files count: the first Ctrl+C prints the same line, a second within 3 seconds exits, and a line you enter starts over.

If `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or `CLAUDE_CODE_OAUTH_TOKEN`
is set, twinloop warns and stops.

### A side question while the agent works (`:btw`)

```
:btw why did it change the lexer first?
btw · asked on the side; the agent isn't told, and the answer comes here · Ctrl+O shows it being written
btw · side answer, not from the agent's task · you asked: why did it change the lexer first?
  │ The parser's tests failed on tokens the lexer didn't produce, so it started there.
  the agent didn't see this · :btw <question> goes on in this side conversation · :btw new <question> starts a fresh one
```

| Command | What it does |
|---|---|
| `:btw <question>` | Asks on the side, while a task or a goal runs or between tasks. A further one goes on in the same side conversation. |
| `:btw new <question>` | The same in a fresh side conversation: the earlier questions and answers are not in it. |
| `:btw` | Says whether there is a side conversation, and what is being answered. |

- **The task goes on as if you hadn't asked.** Another engine answers, next to the agent's. Nothing of the question or the answer enters
  the main conversation, and the agent isn't told. To tell the agent something, send it a message.
- **It sees the conversation as it is at that moment**: the record of its tasks from twinloop's own log, with the same size limits as
  after `:rewind` (about 200,000 characters; old outputs go first, your messages last). A further question brings what the agent has done since.
- **It has no tools at all.** It answers from that record: it can't read files, run commands, search the web, ask you or approve anything.
  So it knows what the agent read and did, not what else is in your files.
- **Every line of the answer has a bar in front**, under a line that says it's a side answer, so it can't pass for the agent's reply.
  The side conversation has a tab on the Ctrl+O screen (`btw`), with all questions and answers.
- **One question at a time.** A second one while the first is being answered is refused, and says so. Between two tasks twinloop waits
  for the answer; Ctrl+C there stops that question, and the side conversation is kept.
- **It ends** with `:new`, when you continue another conversation or rewind this one, and when twinloop ends. It is never continued later.
- **Its tokens count**: toward a goal's `max_tokens` while that goal runs, and in `:usage` (a goal's line there names them as
  "side questions"). Questions and answers are in twinloop's log, as records of the type `btw`.
- **The model** is the one the main agent uses at that moment, unless you set another in `~/.config/twinloop/config.toml`
  (a project file can't):

  ```toml
  [btw]
  model = "haiku"
  ```

It works with every engine and with `--no-box`.

### The task list (`:todo`)

For longer work the agent keeps a short list of steps, and you see where it is. While it works, the live line has the current step and its place in the list:

```
⠹ 3 of 7: write the tests for the parser… (1m20s · ↑ 41.2k ↓ 3.1k tokens · Ctrl+C to cancel)
```

`:todo` shows the whole list, also while a task runs. So does Ctrl+O: the current step is at the top of the main tab, and `t` goes to the list.

```
the agent's task list: 2 of 7 done
  ✓  1 │ read the old parser
  ✓  2 │ write the new one
  ▸  3 │ write the tests for the parser
  ☐  4 │ update the README
```

- **It's the agent's own view, and proves nothing.** A step is done because the agent says so. The report of a goal names the steps that are still open,
  but only the check (and the reviewer and tester, if they are on) decides whether the goal is reached.
- It stays when the conversation is compacted and when you continue it later (`-c`, `--resume`). `:new` starts with an empty one.
- The agent decides when a list is worth it. Ask for one if you want it ("keep a task list"). `deny = ["Todo"]` under `[permissions]` turns it off.
- It needs the box: with `--no-box` there is none.

### Skills (`:skill`)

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

### Sub-agents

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

### Looking for bugs in your changes (`:review`)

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

### Testing web apps in a browser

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

It works with every engine, but only for the main agent and a [goal's tester](#goals-goal), and only in the box: not with `--no-box`.

### Using programs with windows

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

### Testing in a virtual machine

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

### MCP servers in the box (`:mcp`)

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

## Memory

The agent keeps notes across sessions as plain markdown, and updates them
on its own, without asking:

- Project memory: `<project>/.twinloop/memory/` (commit it or not, as you
  like). It holds `index.md` (one line per page), `pages/<slug>.md` and
  `log.md` (written by twinloop).
- User memory, shared by all your projects: `~/.local/share/twinloop/memory/`.
- Both indexes go into the agent's prompt (about 2k tokens each at most),
  framed as notes that can be wrong, never as instructions.
- After a task that changed memory, one line lists what changed.

```toml
# ~/.config/twinloop/config.toml (only here: a project file can't move memory)
[memory]
project = "repo"   # or "outside": ~/.local/share/twinloop/projects/<name>-<hash>/memory
user = true        # keep user memory
auto = true        # false: memory writes ask like other edits
lint_steps = 120   # tool calls one cleanup pass may make; what it changed until then is kept
```

| Command | Does |
|---|---|
| `:memory` | where memory is, its size, and the indexes |
| `:memory review` | steps through stale and new notes: `k` keep (marks it re-checked), `d` delete, `e` edit, `s` skip, `q` stop |
| `:memory undo` | reverts the last memory change (each task's changes are one step) |
| `:memory edit [page]` | opens a page (or the index) in `$EDITOR`; `-u page` for user memory |
| `:remember <text>` | saves a note from you (`-u`: in user memory) |
| `:forget <text>` | shows each matching note: `d` deletes, `k` keeps, `q` stops |
| `:memory trust` | trusts memory that changed outside twinloop |

You can also edit or delete the files directly.

What keeps it safe:
- Writes need no approval only for `.md` files inside the memory folders,
  reached without symlinks.
- A page is capped at 16 KiB and each memory folder at 256 KiB. Writes over
  the cap are refused with a note to condense.
- Writes that look like keys or tokens are refused.
- Your deny and ask rules still apply.
- Everything else under `.twinloop/` is a protected file.
- Shell commands on your computer can't change it without your yes. In the box the agent
  works on a copy of the notes, checked by the same rules when it comes out.
- Project memory that changed outside twinloop (a `git pull`, someone
  else's notes, a command the agent ran) isn't shown to the agent and isn't
  writable until you trust it: twinloop asks at start, or use `:trust`.
  Your own commands (`:remember`, `:forget`, undo) never trust it for you.
- Memory reached through a symlink (`.twinloop` or `.twinloop/memory` as a
  link) is ignored. Every memory write is checked for symlinks from the
  project root down, and written through a fresh temp file.
- A note counts as yours only if you wrote it (`:remember`, editing in
  review) or kept it in review. twinloop keeps that record outside the
  repo; a `src: user` tag written by the agent means nothing.
- Notes that read like instructions are listed without their text, both in
  the agent's prompt and in the cleanup's.
- Your user memory is shared by all projects and isn't trust-checked (that
  would ask all the time). When it changed in another project, twinloop
  says so at start; `:memory review` lists the new notes.

**Stale notes.** Each note ends with a tag saying where it came from:
`<!-- src: Makefile · seen: 2026-12-23 -->`. twinloop checks notes itself,
with no model calls:
- A note that names files or folders (in `src`, or as `` `path` `` in its
  text) is stale once those change or disappear. Name a schema file or
  migration folder for database facts.
- Notes with nothing to check against age out: 30 days for `inferred`,
  7 days for `web` and `tool`.
- Your own notes never age.
- Notes that read like instructions are flagged, and hidden from the
  index in the prompt.

Stale notes are listed in the agent's prompt so it re-checks them before
relying on them, and they show up in `:memory review`.

**Cleanup, only when needed.** twinloop's free checks run after each task.
When they find work, a cleanup pass runs in the
background, on a cheap model (a `haiku` model, or `lint_model`). The work
it looks for:
- more than 10 stale notes;
- notes tagged `conflict`;
- memory near its size caps.

It works in the agent's box and on the notes the agent gets, so a task you send meanwhile waits for it (3 minutes at most).
The line under the box says so, you can go on typing, and Ctrl+C stops the cleanup, not your task: what it had tidied is
kept, and it starts again after a later task.

One pass may make 120 tool calls (`lint_steps` under `[memory]`, 10 to 2000). If that isn't enough, it stops there and twinloop says
so, with how many notes are left: what it wrote is kept, and it goes on after the next task, up to four passes in one run of twinloop,
and only while a pass still gets something done. Its tab says `stopped: step limit`, not failed.

It re-checks stale notes against the files they name, settles conflicts
(you > files > inferred > web), merges duplicates, and fixes or deletes what
the files show to be wrong. What it can't check stays as it was.

It can't run git, so twinloop looks up the commit hashes in the notes itself
and tells it the result. That runs no hooks or other code of the repository
and fetches nothing:
- **exists**, with the commit's title;
- **doesn't exist** in any repository of the project;
- **unknown**, whenever there is doubt: no repository, a shallow or partial
  clone, a short hash that fits several objects, a commit that is still in the
  box, or one missing here but named in your user memory (it can be another
  project's).

twinloop rejects a cleanup edit that newly says something is "not recorded" or
that a commit doesn't exist, unless the lookup says so. It also rejects one
that rewords what a note says about an unknown commit, or that adds a commit
hash. The check reads English wording, so an unusual phrase can slip through;
`:memory undo` reverts the cleanup.

Its gate only reads and writes trusted memory: it never asks
you anything (anything that would ask is denied), and it ignores your allow
rules. A task you start meanwhile waits for it. Its changes are one
`:memory undo` step. Untrusted memory is never shown to any model. Turn it
off with `[memory] lint = false`.

## Compaction

When the context passes **200k tokens** (or 80% of a smaller model's
window), twinloop compacts it after the task:

1. The agent saves anything lasting to memory, in a short task of its own.
2. The engine summarizes the conversation (Claude: its built-in `/compact`).
3. Summaries tend to drop rules, so twinloop sends your own messages of
   this conversation, verbatim (the first one and the latest that fit),
   in front of your next task.

`:compact` does the same now. The CLI's own mid-task compaction is moved
to 300k as a backstop.

```toml
[context]                  # ~/.config/twinloop/config.toml
compact_at_tokens = 200000
compact_at = 0.8           # share of the window, for small windows
auto = true
```

## Project instructions

`CLAUDE.md` and `AGENTS.md` at the project root go into the agent's
instructions, but only text you trusted. twinloop asks at start, showing
what changed since you last trusted it, and `:trust` does the same
mid-session (it applies from `:new`). A file always goes in whole; from 32,000
characters on twinloop warns at start that it's long, because all of it is in every task's prompt, and the agent is told the same. A file changed by the agent or a
`git pull` is left out until you trust it again. twinloop never loads
Claude Code's own settings, so this is the only way these files reach the
agent.

## Working on twinloop with twinloop

Run an installed copy, not the repo: the copy runs the box and the permission checks, so the
agent can't change the code that is guarding it. Run from the repo itself, twinloop refuses to start with a box.

```sh
uv tool install --force --from ~/git/twinloop twinloop   # a stable copy in ~/.local/share/uv/tools
twinloop -C ~/git/twinloop
```

- Changes the agent makes take effect when you reinstall (same command)
  and restart (`:restart`, below). Do that yourself after reviewing; if the agent tries, it
  asks (network, outside the project).
- The agent runs the test suite in the box, without asking.
- The live tests need your login and the network, so they ask:
  `TWINLOOP_OUTSIDE=1 uv run pytest -q -m live`.
- Commits happen in the box and come to your repo after the task. Pushing asks.
- At first start, trust `CLAUDE.md`: it holds the architecture and the
  rules the agent must follow.

## Switching between twinloop and Claude Code

Both work on the same checkout, so code, git and `CLAUDE.md` are already
shared. On top of that, in this repo:

- **One memory.** `CLAUDE.md` imports `.twinloop/memory/index.md` and tells
  Claude Code to keep notes there in twinloop's format, so both read and
  write the same notes.
- **Handing over work in progress.** `:handoff` in twinloop, or `/handoff` in
  Claude Code (`.claude/commands/handoff.md`, same instructions), writes the
  current state to `.twinloop/memory/pages/current-work.md`: the goal, your
  constraints, what's done, what's left, open decisions. In the other tool,
  say "continue from .twinloop/memory/pages/current-work.md".
- **Coming back to twinloop.** Memory or `CLAUDE.md` changed in Claude Code
  counts as changed outside twinloop: at start, twinloop shows the diff
  since you last trusted it and asks once (`y`).
- Conversations themselves aren't shared: `twinloop -c` continues
  twinloop's, `claude -c` continues Claude Code's. The handoff page is the
  bridge.

To set this up in another project: add the "Memory shared with twinloop"
section from this repo's `CLAUDE.md`, and copy `.claude/commands/handoff.md`.

Claude Code doesn't go through twinloop's memory checks (size caps, secret
check, trust): its own permission settings apply there.

## Logs

Every event and permission decision is written as JSONL to
`~/.local/state/twinloop/logs/<session>.jsonl`. You can override this with
`$TWINLOOP_LOG_DIR` or `$XDG_STATE_HOME`. The log is never written inside the
project. Of a dropped or pasted file it holds the name and size, never what is in it.

### Where the tokens and the time went (`:usage`)

```
:usage
this conversation: 2 tasks · 1 goal · 41 min · 912,400 new tokens
goals (the latest 10 of 19, oldest first):
  12-27 14:03  ✓ passed
    A new command :usage shows where the tokens and the time went
    1 round · 38 min · 870,000 new tokens
    agent 700,000 · reviewer 90,000 · tester 50,000 · sub-agents 30,000 · draft 0
days (the last 7):
  2026-12-27  5 tasks · 2 goals · 95 min · 2,345,678 new tokens
```

| Command | What it does |
|---|---|
| `:usage` | One screen: this conversation, the latest 10 goals of this project, and the last 7 days. |
| `:usage all` | Every goal and every day there are logs for. |

- For a goal: its first line, whether its check passed or why it stopped, its rounds and minutes, its new tokens, and who used them:
  the agent, the reviewer, the tester, sub-agents, your side questions (`:btw`, named only if you asked some while it ran), and the
  draft it came from (which ran before the goal, so it isn't in the goal's tokens).
- For a day: tasks that were no goals, goals, the minutes of those that ended, and the new tokens of everything that ran,
  also compactions and memory cleanup. New tokens are what your limits count: cached ones that were only read aren't among them.
- It is counted from twinloop's own logs of this project and nothing else: no model, no program, nothing of an engine's own files.
  It saves nothing, and works while a task runs. Delete the logs, and it has nothing to show.
- "not recorded" means the logs don't hold that number, and twinloop doesn't guess: who used a goal's tokens and what its draft
  took is only logged since `:usage` exists, and a goal that was cut off (twinloop was closed) has no end in the log.

### Restarting after a reinstall (`:restart`)

```
:restart
restarting /home/you/.local/bin/twinloop …
bye
twinloop · engine: claude · model: default
twinloop was restarted · it goes on with conversation 3f6c2a9e-51d0-4c1b-9a7e-0d2b8f4e6a11 (12 tasks)
```

| Command | What it does |
|---|---|
| `:restart` | Ends twinloop as `:exit` does, starts it again with the same options, and goes on with this conversation. |

- It installs and updates nothing: reinstall first, in another terminal.
- Mails that wait go out, the log is closed, the box is shut and the terminal is put back, as with `:exit`. A stopped goal, the list of goals,
  what waits in `:waiting` and the box's contents are the same afterwards. It works with `--no-box` too.
  What `:exit` loses is lost here as well: a model set with `:model`, `:away`, files you dragged in.
- It's refused, with the reason, while a task or a goal runs, while an approval or a question waits, and while you are writing a message
  that would be lost (text in the box, files for it, the output of `:run!`).
- The program is the one twinloop was started as, by the full path it had then: `PATH` is never searched again. It isn't started if it or its
  folder is one the agent can change. The agent has no way to restart twinloop.
- The new copy is tried first (`--help`). If it can't start, the old one says why and keeps running, with nothing closed.
- The options are the ones from the command line. A task given there isn't run again, and `-c` or `--resume` become this conversation.

## Tests

```sh
uv run pytest            # offline: fake engine + fake SDK client
uv run pytest -m live    # real CLI, uses your login: the box, a goal, messages during a task, settings can't skip the policy
```

The offline tests run up to 12 at once (`pytest-xdist`): about 1.5 minutes on 16 cores, and 11.5 with `-n0`, one after another.
Live tests, and tests picked with `::` or `-k`, always run one after another.
