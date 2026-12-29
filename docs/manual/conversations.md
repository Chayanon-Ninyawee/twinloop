# Conversations: continue, search, rewind, restart

Continuing later, finding an earlier conversation, going back to an earlier message, compaction, and moving between twinloop and Claude Code. Part of the [twinloop manual](README.md).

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

## Going back to an earlier message (`:rewind`)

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

## Restarting after a reinstall (`:restart`)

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
