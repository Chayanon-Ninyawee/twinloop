# The box, and what leaves it

What the agent can reach, the doors out of the box, working without a box, web pages, and passwords and keys. Part of the [twinloop manual](README.md).

## What the agent can do

twinloop has two ways of working:

- **In a box**, the default. The agent works in a private copy of your project and nothing asks inside it.
  Your computer isn't in there. What leaves the box goes through a few doors, listed below.
- **`--no-box`**, only when you ask for it. The agent works on your real files, and every change and
  every command asks, except simple reading. See [Without a box](#without-a-box---no-box).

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
- While commits of the agent's are still in the box, your own new commits don't go in, and twinloop says so: the box's
  git would lose them. That ends by itself once no branch in the box holds a commit of its own, also when the agent
  only changed to another branch.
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
(see [Settings in files](approvals.md#settings-in-files-config)), and what you write there counts when you close it:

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

#### Protected branches

Many projects take work only through pull requests: nothing is committed on `main` directly. One line makes twinloop keep to that:

```toml
[git]
protected = ["main"]
```

It is a setting of one project, because a branch belongs to one repository. It can stand in the project's `.twinloop.toml`, for
everyone who works on it, and in your own `.twinloop.local.toml`, for a project whose shared file you can't or don't want to
change. The names of both count together. The shared file can add names and can never take one of yours away, so its line counts
at once, without a question. Your settings for all projects (`~/.config/twinloop/config.toml`) don't take this line: twinloop
stops at the start and says where it belongs.

- twinloop never moves a protected branch, never makes one, and never moves your checkout to one. A commit the agent makes on
  one stays in the box. You're told after the task and in `:waiting`, and the agent hears it with your next message.
- The agent is told which branches are protected, so it works on a branch of its own. That branch comes out as always, and
  your checkout follows it: you push it and open the pull request yourself.
- This is decided where commits come out of the box, from your files outside it. Nothing the agent does in the box changes it:
  a change it makes to `.twinloop.toml` waits for your yes like every change to that file, and counts only after it.
- Upper and lower case count as the same name (`Main` is `main`): on many disks they are the same file.
- The question for a `git push` says in red when it goes to a protected branch. The question for any other git command on your
  computer says when the command names one. That note is a reading aid and can miss a command. `:access` lists the branches.
- The files the agent changed still come into your project as uncommitted changes, as for every commit that waits.
- It holds for the box. With `--no-box` every commit is a command that asks you anyway.

**The reminder.** While neither of the two files has the line, twinloop looks for signs that a project works by pull
requests: tests that run on pull requests (`.github/workflows`, `.gitlab-ci.yml`), release-please, or other branches on the
remote as of your last fetch. If it finds one and you are on the main branch, the agent is asked to tell you before it commits
there, once in each task, with both lines to copy. It asks nothing and goes on with the work.

```toml
[git]
protected = []
```

This says that commits on the main branch are fine here. It protects nothing, takes no name of another file away, and ends the
reminder. It can stand in either of the two files, also in the shared one, because that is the project's choice. You can also
ask the agent to write either line into `.twinloop.toml`: that change waits for your yes in `:waiting`.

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
