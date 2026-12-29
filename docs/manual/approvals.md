# Approvals, rules and settings

How to answer when twinloop asks, the rules that decide what asks, and the settings files. Part of the [twinloop manual](README.md).

## Answering approvals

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
- `w` allows several web requests at once. When the agent asks for more than one page or search at the same moment,
  the question lists the others in full, and `w` allows this one and exactly the listed ones, once each. `y` is still
  for this one alone. One that arrives after the list was shown asks by itself, and so does every request whose address
  or words could carry data out (a query, a long or random-looking part) or whose address can be misread (not plain https, a port, `user@host`,
  letters that look like others). Nothing is fetched before your answer.

  ```
  2 more web requests wait: w allows them with this one, once each
      WebFetch: https://docs.gitlab.com/api/releases/
      WebSearch: forgejo release api
  y yes · w all 3 web requests · a this session · n no · e no + why
  ```

- `t` allows a web page and trusts its site from now on, in this project: it becomes a line in your settings.
- `t` at a command for your computer writes the line that lets exactly this command run without asking, in this project.
  It lasts, so it takes a second key: twinloop shows the line and the file, and only `y` writes it (see below).
- `n` (or Enter) denies it.
- `e` denies it and asks you for a reason, which is sent to the agent, for example "use pytest -x instead".
- `v` shows the whole action, then asks again.

When an approval is waiting, the terminal bell rings. If you haven't answered after 10 seconds (`notify_seconds`, below), you also get a
desktop notification, and later a mail if you [turned that on](goals.md#mails-while-youre-away-notify). If nobody answers within `approval_timeout` (2 minutes by default), the action is denied, and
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

## Rules

You can put rules in your own config, `~/.config/twinloop/config.toml`, and/or in a project's files (`:config` opens each, see [Settings in files](#settings-in-files-config)):

```toml
[permissions]
web   = "docs"             # "docs" = known documentation sites don't ask | "ask" | "allow" | "deny"
secrets = "hide"           # "hide" = .env, *.pem ... stay out of the box, and ask with --no-box | "show"
secret_files = []          # more file names or patterns that are secret, such as "*.token" (see [Passwords and keys](box.md#passwords-and-keys))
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

## Settings in files (`:config`)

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
kvm      = true                                    # faster virtual machines, less safe: see [Testing in a virtual machine](tools.md#testing-in-a-virtual-machine)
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

### Sharing a project (`.twinloop.toml`)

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
