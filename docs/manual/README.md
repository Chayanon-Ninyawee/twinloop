# The twinloop manual

New here? Start with the [front page](../../README.md): install, a first session, and the keys and commands you need first.
These pages are the reference, one per topic.

| Page | What is in it |
|---|---|
| [The chat](chat.md) | typing (vim-style), what you see while a task runs, messages to a working agent, `@` files, dragged files and pictures, side questions, the task list, questions from the agent, models, undo |
| [Conversations](conversations.md) | continuing later, finding an earlier conversation, going back to an earlier message, compaction, moving between twinloop and Claude Code, restarting |
| [Goals](goals.md) | work until a check passes, the agent asks you first, what it decided for you, several goals one after another, mails while you're away |
| [The box](box.md) | what the agent can reach, what comes out and what waits, the doors (folders, programs, commands), running something yourself, `--no-box`, web pages, passwords and keys |
| [Approvals, rules and settings](approvals.md) | the keys that answer a question, being away, your own rules, the settings files, sharing a project's settings |
| [More tools](tools.md) | skills, sub-agents, `:review`, a browser, programs with windows, virtual machines, MCP servers |
| [Memory](memory.md) | the notes kept between sessions, and `CLAUDE.md` / `AGENTS.md` |
| [Logs and development](development.md) | logs, `:usage`, the tests, working on twinloop with twinloop, releases |

How twinloop is built is in [architecture.md](../architecture.md) and [box-design.md](../box-design.md).

## Options at start

```sh
twinloop -C ~/code/myproject                         # the chat
twinloop -C ~/code/myproject "fix the failing test"  # one task, then exit
twinloop -C ~/code/myproject -c                      # continue the last conversation here
```

| Option | What it does |
|---|---|
| `-c`, `--resume ID` | continue the last conversation of this project, or a specific one ([continuing later](conversations.md#continuing-later)) |
| `--model <name>` | the model to start with ([models](chat.md#models)) |
| `--no-box` | work on your real files, and ask before every change and command ([without a box](box.md#without-a-box---no-box)) |
| `--max-steps <n>` | tool calls per task before twinloop asks whether to keep going (200; `y` allows as many again, no answer stops the task) |
| `--max-turns <n>` | a hard limit on model turns (none) |
| `--approval-timeout <seconds>` | how long a question waits before it counts as no (120) |
| `--engine openai` | a provider with an OpenAI-compatible chat API instead of the `claude` CLI ([other providers](chat.md#other-providers---engine-openai)) |
| `--engine fake` | a scripted demo without the network |

## All commands

Commands are typed on the command line: Esc, then `:`. `:help` lists them in twinloop.

| Command | What it does | More |
|---|---|---|
| `:help` | lists the commands | |
| `:model` | shows or switches the model | [Models](chat.md#models) |
| `:new` | starts a fresh conversation | [Conversation](conversations.md#conversation) |
| `:search` | finds earlier conversations of this project, to read or continue | [Finding an earlier conversation](conversations.md#finding-an-earlier-conversation-search) |
| `:rewind` | goes back to before one of your messages: the conversation, the files or both | [Going back](conversations.md#going-back-to-an-earlier-message-rewind) |
| `:compact` | saves to memory, then compacts the context | [Compaction](conversations.md#compaction) |
| `:handoff` | writes the work in progress to memory, for Claude Code or a later session | [Switching](conversations.md#switching-between-twinloop-and-claude-code) |
| `:restart` | ends twinloop and starts it again in this conversation, after you reinstalled it | [Restarting](conversations.md#restarting-after-a-reinstall-restart) |
| `:exit`, `:q` | quits | [Typing](chat.md#typing-vim-style) |
| `:diff` | what the last task changed | [Undo](chat.md#undo) |
| `:undo` | takes back what the last task changed | [Undo](chat.md#undo) |
| `:btw` | a side question while the agent works; the agent isn't told | [A side question](chat.md#a-side-question-while-the-agent-works-btw) |
| `:drop` | files and pictures you dragged in or pasted | [Dragging files in](chat.md#dragging-files-in-drop) |
| `:todo` | the agent's task list for longer work | [The task list](chat.md#the-task-list-todo) |
| `:show` | unfolds long output (Ctrl+O) | [While a task runs](chat.md#while-a-task-runs) |
| `:goal` | `<what you want>`: the agent asks you first and proposes a check, then works until it passes; with a `check:` line it starts as written; `show:` lines are commands whose real output the end shows; several wait their turn | [Goals](goals.md#goals-goal) |
| `:goal merged` | `<number>`: you say that this goal's work is merged into the main branch, where twinloop can't tell by itself; `:goal` alone shows each finished goal's branch and whether its work is in main | [Goals](goals.md#where-a-goals-work-is-its-branch-and-whether-it-is-in-main) |
| `:goal catch up` | rebuilds now every branch of an unmerged goal that is behind the main branch as of your last fetch, also with `catch_up = "needed"`; before a goal or a task twinloop does this by itself; it also tests all unmerged work together again and renews the branch `twinloop/together` | [Goals](goals.md#catching-up-when-the-main-branch-moved) |
| `:notify` | mails to you while you're away | [Mails](goals.md#mails-while-youre-away-notify) |
| `:access` | what the agent can reach, what asks you, what never happens | [What the agent can do](box.md#what-the-agent-can-do) |
| `:waiting` | changes that wait for your yes before they reach the project | [The box](box.md#the-box) |
| `:run` | runs a command yourself, in the box; `:run!` also gives its output to the agent | [Good to know](box.md#good-to-know) |
| `:config` | your editor on twinloop's settings | [Settings in files](approvals.md#settings-in-files-config) |
| `:approvals` | what asked for your approval before, and your answers | [Answering approvals](approvals.md#answering-approvals) |
| `:away` | denies what needs approval at once and lists it for later | [Answering approvals](approvals.md#answering-approvals) |
| `:trust` | reviews and trusts changed `CLAUDE.md`, `AGENTS.md`, memory or skills of the project | [Project instructions](memory.md#project-instructions) |
| `:skill` | starts a skill, or lists them | [Skills](tools.md#skills-skill) |
| `:review` | looks for bugs in your uncommitted changes | [Looking for bugs](tools.md#looking-for-bugs-in-your-changes-review) |
| `:mcp` | what the MCP servers in the box offer | [MCP servers](tools.md#mcp-servers-in-the-box-mcp) |
| `:memory` | shows, reviews, edits or undoes memory | [Memory](memory.md#memory) |
| `:remember` | saves a note from you | [Memory](memory.md#memory) |
| `:forget` | finds matching notes, to delete | [Memory](memory.md#memory) |
| `:usage` | where the tokens and the time went | [Usage](development.md#where-the-tokens-and-the-time-went-usage) |
