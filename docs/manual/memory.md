# Memory and project instructions

The notes twinloop keeps between sessions, and `CLAUDE.md` / `AGENTS.md`. Part of the [twinloop manual](README.md).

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

## Project instructions

`CLAUDE.md` and `AGENTS.md` at the project root go into the agent's
instructions, but only text you trusted. twinloop asks at start, showing
what changed since you last trusted it, and `:trust` does the same
mid-session (it applies from `:new`). A file always goes in whole; from 32,000
characters on twinloop warns at start that it's long, because all of it is in every task's prompt, and the agent is told the same. A file changed by the agent or a
`git pull` is left out until you trust it again. twinloop never loads
Claude Code's own settings, so this is the only way these files reach the
agent.
