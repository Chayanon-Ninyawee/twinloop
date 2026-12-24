# twinloop

A personal coding/PC agent harness. You type a task in a terminal chat, an
agent does it, and you approve every risky action.

v0.1 runs on the Claude Agent SDK, driving your installed `claude` CLI with
your existing Claude Code login.

## Install

Requires Fedora (or any Linux), Python 3.15, [uv](https://docs.astral.sh/uv/)
and a logged-in Claude Code CLI (`claude` on PATH).

```sh
uv sync
```

## Use

```sh
uv run twinloop -C ~/code/myproject          # interactive chat
uv run twinloop -C ~/code/myproject "fix the failing test"   # one task, then exit
```

Options: `--max-steps` (tool calls per task before twinloop asks whether to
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

## Permissions

In short, with no rules set:

- **Without asking**, the agent can read and edit ordinary files in the
  project, build, test and run scripts in the sandbox, install PyPI and npm
  packages for the sandbox only, commit, and open known documentation sites.
- **It asks first** to touch anything outside the project, run a command
  outside the sandbox, use the network (`git push` too), open files with
  passwords or keys, or change files that make other programs run things
  (`.git`, `.envrc`, `.claude` ...).
- **Never**: your Claude login.

`:perms` shows this list for the project you're in, with your settings
applied. twinloop works it out by asking its own policy about an example of
each action, so it matches what really happens.

The details:

| Action                                         | Result |
|------------------------------------------------|--------|
| Read / Glob / Grep inside project              | allowed |
| Read or edit of a file with passwords or keys (`.env`, `*.pem` ...) | asks |
| Read-only shell command inside project         | allowed (sandboxed) |
| Shell command that needs nothing outside the project (build, test, `mkdir`, `cp`, `sed -i`, deleting files or folders, its own `/tmp` and localhost ...) | allowed, in the sandbox |
| `git add <paths>`, `git commit -m "..."` and a new branch (`git switch -c name`), if they can't run hooks or other programs (see Commits below) | allowed |
| Plain package installs from PyPI (`uv`) and npm | allowed, for the sandbox only |
| Shell command that needs more: network, `git push`, other git changes, files outside the project, `sudo`, containers ... | asks |
| Read outside project                           | asks (except the rest of a long tool result the engine saved to a file) |
| Ordinary edit inside the project               | allowed, `:undo` reverts it |
| Edit outside the project, of a file that runs by itself (`*.pth`, `sitecustomize.py`), in a tool or hook folder (`.venv`, `node_modules`, `.husky`, git's `core.hooksPath` ...), or one that can't be backed up | asks |
| Edit of a project file that is in use outside it: your home folder links to it, `.envrc` loads it, or it would hide a program on your `PATH` | asks |
| Web fetch from a known documentation site, or one you trust (`:sites`) | allowed |
| Other web fetch, web search                    | asks (`a` allows the site for the session) |
| Unknown tool                                   | asks |
| Edit of `.twinloop.toml`, `.git/`, `.claude/`, `.envrc`, other tools' settings (`.vscode`, `.cursor`, `mise.toml` ...), or twinloop's own config and records | asks every time, whatever the rules say |
| Edit of a file such a name is a link to (`.vscode -> tools/vscode`, `.git/hooks/pre-commit -> ../../scripts/check`) | asks every time, whatever the rules say |
| Shell command that names one of those          | runs in the sandbox, which drops changes to them; asks if it plainly writes or deletes one, or can't be sandboxed |
| Claude credential files                        | denied, whatever the rules say |
| No answer, error, Ctrl+C at prompt             | denied |

The read-only shell commands are `ls`, `pwd`, `cat`, `head`, `tail`, `wc`,
`grep`, `rg`, `find` (without `-exec`/`-delete`), `git status/diff/log/show/
branch` and a few more (see `bashsafe.py`). They can be chained with `;`,
`&&`, `||` and `|`. Any redirection, `$`, backtick, `cd` or path outside the
project means it isn't one of these: like a test run, it then goes to the
sandbox if it needs nothing outside the project, and asks if it does.

The line under the banner sums this up at startup. `:perms` also lists your
rules, where they came from, and what you allowed for this session.

### The box (`--box`, new)

```sh
twinloop -C ~/code/myproject --box
```

The agent works in a box: a private copy of your project, as if in a virtual
machine that isn't connected to anything. **Inside it nothing asks**: editing any
file, deleting, building, testing, scripts, every git command, servers that keep
running. After each task twinloop brings the work to your project by itself:

- Ordinary files are copied to your project, and `:diff` and `:undo` work as usual. A file you changed too
  keeps your version.
- New commits come with them, as long as they only add to yours. Rewritten
  history, tags and stashes stay in the box, and so do commits on a branch you have open in
  another worktree or are rebasing. Your git hooks don't run for this, because they could
  start a script the agent changed.
- `:undo` takes back the files and the commits of a task together. A branch where you
  committed since, or any branch while you have staged changes, stays as it is, and it says so.
- Files that run by themselves (`.envrc`, `.vscode`, `.claude`, git hooks ...),
  files named like secrets, links that lead out of the project, whatever your `deny` and `ask` rules for
  `Edit(...)` cover, and more than 25 deletions **wait**, and so do commits
  holding them. Nothing stops for it: one line says so, and `:waiting` shows
  each change when you want: `y` puts it in the project, `n` drops it, Enter
  leaves it for later. A `y` is for exactly what you saw.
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
your `PATH` but not in the box. `:tools add ~/tools/mine` puts another program or
folder in, for this project (`everywhere` at the end: for all), and `:tools remove`
takes one out, also one twinloop found. Folders with keys, logins or settings, your
home folder itself and system state can't be added. Only you can do this, the agent can't.

A box that uses more than three quarters of the memory or 2000 processes, or
leaves less than 2 GB on the disk, is stopped and opened again. This is checked twice a second, so
a program can go over for a moment.

Everything else is a door out of the box, each with its own risk:

| Door | Asks? | What it changes for your safety |
|---|---|---|
| Work comes out after a task | no | the code is in your project: read `:diff` before you run it yourself |
| Files that run by themselves | they wait | a yes lets them run on your computer |
| PyPI and npm packages | no | strangers' code runs, in the box only. Your next `uv sync` or `npm install` runs it for real |
| Known documentation sites | no | a page could try to trick the agent |
| Other web pages, web search | yes | the same, from anyone, and the address or search can carry your code out |
| A tool you add (`:tools add`) | only you can | the agent can read everything in it, and Claude's service sees what it reads |
| `TWINLOOP_OUTSIDE=1 <command>` (`git push` ...) | yes (`a` allows the same command for the session, until code it could run changes) | full access to your computer and logins. The work comes out first, so you're shown what the command would run |

The `claude` program itself and its login stay outside the box, with its own file and shell
tools turned off. The agent gets twinloop's, which run inside. The box is off unless you
pass `--box`. It needs bubblewrap, and twinloop stops if it can't be used.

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

#### Goals (`:goal`, with `--box`)

```
:check uv run pytest -q
:goal add CSV export, with tests
```

The agent works until the check passes. **twinloop runs the check itself**, in a fresh
box over the same files: an empty `/tmp`, an empty home folder and none of the programs the agent left running.
Exit code 0 means the goal is reached, and the agent saying so counts for nothing.
If it fails, the agent gets the output and goes on.

- `:check <command>` is kept for the project, and only you can change it. Without one
  (`:check off`) the agent proposes a check. You see it when it runs and in the report,
  but it isn't asked about: it runs in the box, like everything else.
- Until the check passes, only memory notes leave the box. Commands for your computer
  (`git push` ...) don't run and don't ask. The report lists them.
- What you type meanwhile reaches the agent as usual. What you type during a check goes into the next round.
- It stops when the check passes, on Ctrl+C, on an error, at your usage limit, or after 3
  rounds in a row without progress. Progress is a result it hasn't had before:
  fewer failures, or other ones.
- Then the work **stays in the box**: `:goal continue`, `:goal out` (bring it to your project
  anyway) or `:goal drop`. It's still there after a restart. An ordinary task also brings it out.
- One report at the end: the check, what changed, what went through a door,
  and **which test files and test settings the agent touched**. One `:undo` takes back all of it, commits too.

A passing check proves only what it checks. The agent can write a test that proves
nothing, so read the tests the report names. It finds them by their names and can miss
one. If packages were installed in the box, the agent could have changed those as well, and the report says so.

```toml
[goal]                      # ~/.config/twinloop/config.toml
rounds = 3                  # stop after this many rounds without progress
always_continue = false     # true: don't stop for that (:goal always on|off for this session)
max_tokens = 0              # new tokens for a whole goal, cached ones not counted; 0 = no limit
check_minutes = 30          # a check that takes longer counts as failed
```

The usage limit is checked each time the engine reports its use, so a goal can go a little over it.

### Sandbox

This is how it works without `--box`. Shell commands that run without asking, both the built-in read-only ones
and ones your rules allow, run inside a bubblewrap sandbox (`bwrap`,
preinstalled on Fedora). Inside it:

- The command works on an overlay of the project: it sees the project and
  can change it, but its changes go to a private layer first. When it
  exits, twinloop copies the changes into the project, leaving out anything
  under `.git`, `.claude`, `.envrc`, `.twinloop.toml`, `.vscode`, `.idea` or
  `.mcp.json`, or the settings of other tools (`.cursor`, `.zed`,
  `.devcontainer`, `.codex`, `.gemini`, `mise.toml` ...; the full list is
  `PROTECTED` in `sandbox.py`), at any depth, and never following symlinks
  out of the project.
  If the command is killed or times out, nothing is copied.
- Also left out: anything that would run code without anyone reading it
  (`*.pth`, `sitecustomize.py`, `__pycache__`/`*.pyc`), folders that git
  would treat as a repository even under another name, symlinks that
  point out of the project or into a folder that is left out, the folder git
  takes its hooks from (`core.hooksPath`), files in use outside the project
  (see the table above), and whatever your own `deny` and `ask` rules for
  `Edit(...)` cover. Files you change in the project while the
  command runs keep your version. If the changes are huge (over 4 GiB,
  200,000 files or 200 folders deep), nothing is copied. What was left out
  is listed in the command's output.
- The runner that does this is started by absolute path with an empty
  environment, so nothing a command plants (a fake `rm` in `.venv/bin`, ...)
  ever runs outside the sandbox.
- Everything outside the project is read-only, and user data is hidden:
  every home folder (yours is replaced by an empty one with just toolchain
  folders like `~/.local/bin`, `~/.cargo/bin` and uv's Pythons), `/root`,
  `/var` (logs, the journal), `/mnt`, `/media`, `/srv`, any other folder of
  yours at the top of the disk (`/data`, `/nas` ...), and the folders
  next to the project. The OS (`/usr`, `/etc`, `/opt`) stays visible, so a
  command can read system files like `/etc/os-release`.
- Changes inside tool and hook folders (`.venv`, `node_modules`, `.husky`,
  `.githooks`, `.cargo`, `.direnv`, ...) are never copied back: code there
  runs later outside the sandbox, and nobody reviews it.
- `/tmp` is the sandbox's own, kept between the commands of one twinloop
  session and deleted once unused for two days. The real `/tmp` is never
  touched.
- Localhost is the sandbox's own too: a command can start a server and test
  it, but can't reach servers running on your computer.
- There's no network, no D-Bus or ssh-agent, a cleared environment, and no
  way to type into your terminal.
- Package managers run offline (`uv run pytest` works if the project's `.venv`
  is set up, or the agent installed the packages: see Installing packages).

So `allow = ["Bash(uv run pytest*)"]` lets tests run on their own, and
hostile test code still can't leak your keys or plant git hooks. Set
`sandbox = "all"` to sandbox commands you approve too, or `sandbox = "off"`
to turn it off. If bubblewrap can't run, commands that would have been
sandboxed ask you instead.

The sandbox is refused, so those commands ask you instead, when the project
is `/` or your home folder (or contains it), or sits inside `~/.ssh`,
`~/.config` and similar, or your home folder uses all of it through a link
(`~/.config/nvim` -> the project), or contains twinloop's own code or Python (so
working on twinloop's own repo means commands ask: the sandbox runner
would be loading code the command could change). All tool and engine output is shown with control
characters made visible, so command output can't clear the screen, fake an
approval or write your clipboard.

### Answering approvals

Each approval box starts with what the action does, worked out by
twinloop from the action itself (`risk.py`), never from the agent's own
description of it: "deletes outside the project: ~/x", "pipes something
downloaded into a shell", "force-pushes". The riskiest points come first, so a danger buried on line
40 of a long script is the first thing you read. Long commands, files and
diffs are cut to a few lines; `v` shows all of it.

Most shell commands don't ask at all: if a command needs nothing outside
the project, it runs in the sandbox without asking (`shell = "sandbox"`, the
default; `shell = "ask"` asks instead). Its changes land in the project, and
the output lists what changed, flagging files like `Makefile` or
`conftest.py` that run code later. If a sandboxed command fails because of
the sandbox, the agent is told to run it again starting with
`TWINLOOP_OUTSIDE=1`, which always asks you. Note that this means shell
commands can change project files without asking, even with `edits =
"ask"`; use `:diff` to review, or set `shell = "ask"`.

**Edits.** Ordinary edits inside the project don't ask either
(`edits = "auto"`, the default), because you can review and undo them: after
each task one line lists the changed files, `:diff` shows what changed, and
`:undo` reverts it. Edits that could do more than change a file still ask
(see the table above), and so does any edit twinloop can't back up first, or
every edit if the project is your home folder or holds twinloop's own running
code. `edits = "ask"` asks about every edit; `edits = "allow"` never asks
inside the project, except for protected files.

Build and test files (`Makefile`, `conftest.py`, `package.json`, CI files
...) are edited like any other. What they run is sandboxed too; running them
outside the sandbox, or pushing changed CI files, asks with a red note.

**Commits.** The agent can build, test, fix and commit on its own: plain
`git add` and `git commit -m "..."` run without asking, because they only
write the project's own `.git` and you can take them back
(`git reset --soft HEAD~1`; `:undo` reverts files, not commits). They still
ask when a commit could do more:
- the repository has git hooks, or its config runs other programs or signs
  commits;
- it has submodules, or its git data is outside the project;
- any other option is used (`--amend`, `--no-verify`, `-F`, ...).

A new branch from where you are follows the same rules. Switching to an
existing branch asks. `git mv` and `git rm` are sent back to the agent to do
as plain `mv` and `rm` in the sandbox, which `:undo` covers.

Pushing always asks. To be asked about commits too, set
`ask = ["Bash(git commit*)"]`.

**Web pages.** A page can contain text written to trick the agent, and no
model catches all of it. A tricked agent could then leak your code just by
opening an address with the code in it. So only a fixed list of
documentation sites (`DOC_SITES` in `rules.py`), where strangers can't post,
is fetched without asking. Add your own by answering `t` when a page asks, or
with `:sites add docs.example.org`; `:sites` lists them and `:sites remove`
takes one out. They count in every project, and the list is kept outside
your projects, so a repository can't add to it. To keep that safe:
- only that exact host is trusted, over https, never its subdomains;
- `t` isn't offered for sites where strangers can post or host pages
  (GitHub, Reddit, PyPI, `*.vercel.app` ...; the list in `sites.py` can't be
  complete, so trust only sites whose owner writes the pages);
- addresses that could carry data out (a `?query`, long or random-looking
  parts) still ask, even on a site you trust.

`allow = ["WebFetch(example.org)"]` in the settings is looser: any address
there, subdomains included. `web = "ask"` asks for every site. Web searches
ask each time; `a` allows them for the session.

**Passwords and keys.** What the agent reads goes to the model, so files in
the project that usually hold secrets (`.env`, `.env.local`, `*.pem`,
`*.key`, `credentials.json` ...; the list is in `secretfiles.py`) are kept from it:
- reading or changing one asks; `.env.example` and the like don't;
- sandboxed commands see an empty file in its place, and can't delete it. If
  your tests need the real one, the agent has to ask to run them outside;
- a search that could show one is sent back to the agent, without asking you;
- a `git add` that would put one into git asks. Add it to `.gitignore`.

A password or token in a git config, submodules included (`https://me:TOKEN@host/...`) is kept back
too: reading the file asks, and sandboxed commands see `***` in its place.

For other files it goes by name, so a password in `config.py` isn't noticed. Files already
committed to git aren't hidden from searches and sandboxed commands, because
git's history shows them anyway. `secrets = "show"` turns all of this off, and
`allow = ["Read(.env)"]` lets the agent read just that file.

**Installing packages.** Plain installs from PyPI and npm don't ask, because
they only reach the sandbox: `uv add`, `uv sync`, `uv lock`, `uv pip install`,
`npm install` and `npm ci`, with package names only. An install runs
strangers' code, so it happens in two steps:
1. *Download*, in a sandbox that holds nothing of yours but the package lists
   (`pyproject.toml`, `package.json`, lock files). It can reach the package
   registry and nothing else, and package code isn't run.
2. *Install*, by the agent's own command in the normal sandbox: install
   scripts run here, with no network.

The packages go into the sandbox's own copy of `.venv` or `node_modules`,
which its later commands use. Yours don't change, and if you change yours the
copy is dropped. What does change is `pyproject.toml` or `package.json` and
the lock file, so **your own next `uv sync` or `npm install` installs those
packages for real, outside the sandbox**: look at `:diff` first.

Everything else asks as before: URLs, git, local paths, other registries,
`-g`, `uv tool install`, `pip`, `cargo`, system packages. So does a package that can't
be downloaded ready-made. `installs = "ask"` asks about all of them.

**Undo.** Before an edit, or before a sandboxed command's changes are copied
into the project, twinloop keeps the old versions (outside the project,
sparse, up to 8 GiB per project; runs from your current session are never
dropped, older ones after 7 days). `:undo` puts back everything the last
task changed; run it again to go one task further back. Files you changed
since are left alone. Not covered:
- commands you approved to run outside the sandbox (use git for those);
- build output and caches at the top of the project that a command changed
  (a `build` or `dist` folder you committed to git is covered);
- memory notes, which have `:memory undo`.

A sandboxed change that can't be backed up (a huge file) isn't made.

**Mass deletions.** If a sandboxed command would delete or empty more than
25 of your files (build output and caches don't count), none of its
changes are kept, and the agent is told to ask you.

**Access to this computer.** Anything that would let someone in from outside
is flagged at the top of the approval as `GRANTS ACCESS`. That covers:
- SSH keys or config (`authorized_keys`, `sshd_config`) and sudoers;
- user accounts and passwords, firewall changes, remote-login services;
- Tailscale SSH/serve/funnel, tunnels (`ssh -R`, ngrok, cloudflared, ...)
  and remote desktops;
- autostart entries, and GitHub keys or logins.

These are always high risk, never run in the sandbox, and never allowed
"for the session", so you decide each one.

**Planted code.** If an approval would run code (tests, builds, scripts,
`git commit` hooks) after files changed without your approval
(by a sandboxed command or an edit that didn't ask), the approval box says
so at the top and lists the changed files with how much changed in each. That
includes changes from before a restart, for as long as `:undo` keeps them.
Once you've said yes to a run, the next box lists only what changed since. It's
red only if a file that decides what gets run changed (build and test setup,
scripts, hooks, installed tools): red after every normal edit would teach
you to ignore it. `v` shows the exact changes. `s` runs it in the sandbox
instead; the prompt says when it likely fails there (no network, no login).
Documentation and test caches don't count, files that are back to how they
were don't either, and `git commit` counts only if it runs hooks or other
programs.

**Checking the code before you say yes.** Such a run has full access to your
computer, so the box helps you check what changed:
- *Lines worth checking*: the changed lines that use the network, start other
  programs, touch your home folder, logins or keys, delete files, build code
  at run time or hide text, with file and line number. twinloop finds them
  itself by searching for known patterns; the agent has no say in it. **It can
  miss things**, so finding nothing doesn't mean the code is safe, and it
  never lowers the risk shown.
- `v` shows the changes in parts, files with such lines first and the lines
  marked `▶`. Press `v` again for the next part. Each `v` gives you at least
  5 more minutes (30 extra in all); no answer still means no.
- If the code changes while you're reading, your yes doesn't count: nothing
  runs, and you're asked again with the new changes.

`:diff` marks the same lines in what the last task changed.

**Fewer prompts.** After three prompts in one task, the next one is sent back
to the agent once: do everything else first, and check it's really needed.
If it is, the agent runs it again and you're asked. Nothing is ever allowed
or blocked for good because of the count.

Long commands are avoided rather than reviewed. The agent is told to run
shell commands as short, one-line steps. If it still sends a long one
(several lines, more than 4 chained commands, or commands nested in other
commands: `$(...)`, backticks, `sh -c`, `eval`, `xargs`, `find -exec` ...;
length alone doesn't count) that
would need your approval, twinloop sends it back to the agent to split,
without asking you. The read-only steps then run on their own, and what's
left to approve is one short line. Set `long_commands = "ask"` in
`[permissions]` to be asked about long commands instead.

The keys:

- `y` allows it once.
- `s` runs it in the sandbox instead (shell commands only): you can allow a
  script you don't want to read, knowing it can't reach the network, your
  home folder or protected files.
- `a` allows the same thing for the rest of this twinloop session: the same
  exact command, the same file, or the same web host. Identical requests
  that are already waiting are allowed with it. A command that runs outside
  the sandbox asks again once the agent changes code it could run. Protected files and
  high-risk actions don't offer this.
- `t` allows a web page and trusts its site from now on, in every project.
- `n` (or Enter) denies it.
- `e` denies it and asks you for a reason, which is sent to the agent, for
  example "use pytest -x instead".
- `v` shows the whole action, then asks again.

When an approval is waiting, the terminal bell rings. If you haven't
answered after 10 seconds, you also get a desktop notification. If nobody
answers within `approval_timeout` (2 minutes by default), the action is
denied, and the agent is told you're away and should carry on with the rest
of the task and list what still needs your approval at the end. So a
missing answer never runs anything, and it doesn't stall the task either.

**Running something yourself.** `:run <command>`, such as `:run pytest -q`,
runs it in the same sandbox the agent's commands get: no network, an empty home
folder, secret files look empty. If the sandbox can't be used, it doesn't run.
Its changes to the project are kept, and `:undo` reverts them as a step of their
own. Ctrl+C stops it, and then none of its changes are kept. The agent doesn't
see the output. Programs that need the keyboard don't work, and a server
started this way can't be opened in your browser (the sandbox has its own
localhost): use your own terminal for those. It waits until no task is running.

**Leaving for a while?** `:away` (also while a task runs) denies whatever
needs your approval at once, instead of waiting for you each time, and lists
it. Everything that runs without asking still does. The status line says
`AWAY` until you type `:away off`, which shows the list. Nothing on it ran,
and coming back approves nothing: tell the agent to go on, and it asks again
for what it still needs. If the task reaches its step limit while you're away,
it stops there.

`:approvals` shows the latest 20 approvals in this project, also from earlier
sessions: what asked, why, your answer and how long it took. `:approvals all`
shows up to 200. It only reads twinloop's logs.

### Rules

You can put rules in your own config, `~/.config/twinloop/config.toml`,
and/or in a project's `.twinloop.toml`:

```toml
[permissions]
edits = "auto"             # "auto" = ordinary ones don't ask | "ask" | "allow" (see Edits above)
web   = "docs"             # "docs" = known documentation sites don't ask | "ask" | "allow" | "deny"
secrets = "hide"           # "hide" = reading .env, *.pem ... asks, the sandbox hides them | "show"
installs = "sandbox"       # "sandbox" = PyPI and npm packages, for the sandbox only, don't ask | "ask"
approval_timeout = 120     # seconds; then deny and carry on
notify = true              # bell + desktop notification
allow = ["Bash(python3 -m unittest*)", "Bash(npm test)", "WebFetch(docs.python.org)"]
ask   = ["Bash(git commit*)"]
deny  = ["Bash(git push*)"]
```

- Rules are written `Tool` or `Tool(pattern)`.
- `Bash(glob)` is matched against each piece of a command, so an allow
  covers `npm test && git status` but never `npm test; rm -rf ~`.
- `Read(glob)` and `Edit(glob)` take paths relative to the project or
  absolute paths. `Edit` also covers Write, and sandboxed commands can't
  change files that a `deny` or `ask` rule for `Edit` covers. `Read` covers
  only the Read tool: `deny = ["Read(notes/*)"]` doesn't stop `cat` or a
  search of the folder above it.
- `WebFetch(domain)` covers that domain and its subdomains.
- When rules disagree, `deny` beats `ask`, and `ask` beats `allow`.
- Project lists are added to yours. Project values (`edits`, `web`, ...)
  override yours.

A project file can loosen permissions, so twinloop shows you its rules and
asks before using them. The trust is stored in
`~/.local/state/twinloop/trusted.json` and ties to the file's exact
content: if the file changes, you're asked again. Without a terminal, an
untrusted file is ignored. Rules are read once, at startup. Every
auto-allowed action is logged with the rule that allowed it.

### Typing (vim-style)

The input box works like vim, and Enter never sends, so a stray Enter can't
fire off a half-written task.

| Mode | Keys |
|---|---|
| **INSERT** (where you start) | Type normally. Enter = new line. **Ctrl+S sends.** Esc = normal mode. |
| **NORMAL** | vim motions and edits (`h j k l w b 0 $ dd x u p` ...). `i`/`a`/`o` back to typing. Enter just moves down. `:` opens the command line. |
| **Command line** | Shown on its own line under the box. `:w` sends, `:q` quits, `:model`, `:new`, `:diff`, `:undo`, `:perms`, `:help`. Tab completes, Esc cancels. |

The status line shows the current mode. Running a command keeps your
unsent text, so `:model sonnet` in the middle of writing a task is fine.
Typed text is always a task, even if it starts with `:`. Commands only come
from the command line.

Up-arrow history is saved to `~/.local/state/twinloop/history` (commands
to `command-history` next to it). Ctrl+C or Ctrl+D at the prompt exits.
Approvals are single keys (see above) and aren't saved to history. When
stdin is a pipe or a file, twinloop reads plain lines instead, and there a
line starting with `:` is a command.

### While a task runs

Above the box you see the last lines of the model's thinking in small grey
text (if the model shows it), then a live line with what's running, elapsed
time, tokens sent and received, and how full the context is. Replies appear as
they're written. Thinking is only shown, never logged. The finish line shows
the task's totals, and the status line under the box shows context use.

The box stays open, so you can type to the agent without stopping it:

- **Ctrl+S (or `:w`) queues a message.** It waits as `↳ queued: ...`, shown in
  full, until the agent reads it, normally together with the next tool results.
  Then it moves up into the conversation, above the reply to it.
- If the task finishes first, your queued messages become the next task. If
  you cancel it or it fails, they go back into the box instead.
- `:help`, `:perms`, `:model` (from the next task), `:diff`, `:away` and
  `:approvals` work meanwhile.
  `:q!` cancels the task and quits. Other commands wait until it's done.

The same action several times in a row is one line with a count, such as
`⏺ Edit  README.md  ×6`. Repeated commands are only counted together if their
output is the same too, and an action that failed is never hidden in a count.
`:diff` shows what each edit changed.
- **Typing never answers an approval.** If one comes while there's text in the
  box or you've just pressed a key, the box says so and Tab hands over the
  keyboard. Your text is still there afterwards.

Ctrl+C during a task cancels it. A second Ctrl+C force-quits. Ctrl+C or
Ctrl+D at the prompt exits.

If `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or `CLAUDE_CODE_OAUTH_TOKEN`
is set, twinloop warns and stops.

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
- Shell commands can't change memory: sandboxed ones are never copied back
  into `.twinloop`, and commands that name it run in the sandbox or ask.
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
When they find work, a cleanup pass runs once per twinloop run, in the
background, on a cheap model (a `haiku` model, or `lint_model`). The work
it looks for:
- more than 10 stale notes;
- notes tagged `conflict`;
- memory near its size caps.

It re-checks stale notes against the files they name, settles conflicts
(you > files > inferred > web), merges duplicates, and deletes what it
can't support. Its gate only reads and writes trusted memory: it never asks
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
mid-session (it applies from `:new`). A file changed by the agent or a
`git pull` is left out until you trust it again. twinloop never loads
Claude Code's own settings, so this is the only way these files reach the
agent.

## Working on twinloop with twinloop

Run an installed copy, not the repo: the copy runs the sandbox and
the permission checks, so the agent can't change the code that is
guarding it. Run from the repo itself, twinloop turns the sandbox off and
asks for every shell command and edit (and says so at start).

```sh
uv tool install --force --from ~/git/twinloop twinloop   # a stable copy in ~/.local/share/uv/tools
twinloop -C ~/git/twinloop
```

- Changes the agent makes take effect when you reinstall (same command)
  and restart. Do that yourself after reviewing; if the agent tries, it
  asks (network, outside the project).
- `uv run pytest -q` runs in the sandbox without asking: the whole offline
  suite passes there, including the sandbox's own tests.
- The live tests need your login and the network, so they ask:
  `TWINLOOP_OUTSIDE=1 uv run pytest -q -m live`.
- Plain commits don't ask; pushing and other git changes do.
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
project.

## Tests

```sh
uv run pytest            # offline: fake engine + fake SDK client
uv run pytest -m live    # real CLI: checks project settings can't skip the policy
```
