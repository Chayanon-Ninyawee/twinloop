# twinloop

A coding agent for your terminal that works in a box. You type a task, and the
agent does it in a private copy of your project where nothing needs your
approval. Its work reaches your real files after each task, with an undo. What
could harm you (the network, your computer, files that run by themselves) goes
through a few doors, and those ask you.

It runs on the Claude Agent SDK, which drives the unmodified `claude` CLI. That
CLI signs in by itself: twinloop reads or stores no key or token of yours.
twinloop is not made or endorsed by Anthropic.

This page gets you through a first session. Everything else is in the
[manual](docs/manual/README.md).

## What you need

- Linux, with bubblewrap (`bwrap`) for the box
- Python 3.15 and [uv](https://docs.astral.sh/uv/)
- the Claude Code CLI (`claude` on your PATH) and an Anthropic API key: see [Signing in](#signing-in)

## Install

Clone this repository, then install a copy from it:

```sh
uv tool install --from ./twinloop twinloop
```

To update, pull and run the same command with `--force`.

## Signing in

twinloop has no sign-in of its own. The `claude` CLI does it, and twinloop only tells you at start which way is in use.

- **An API key** is the way Anthropic names for tools built on the Agent SDK. Get one in the
  [Claude Console](https://platform.claude.com/) and set it before you start:

  ```sh
  export ANTHROPIC_API_KEY=...
  ```

  It is billed for each use, and `:usage` shows the tokens.
- **Without a key** the CLI uses the login it has saved (`claude`, then `/login`). If that is a Claude subscription,
  your plan's terms decide whether you may use it with a tool like this one: Anthropic's
  [page on it](https://code.claude.com/docs/en/legal-and-compliance) is short, so read it first. twinloop promises
  nothing about it.

- **Another provider or a gateway** (Amazon Bedrock, Google Cloud, Microsoft Foundry, an address of your own) works
  through the CLI's own [variables](https://code.claude.com/docs/en/env-vars). twinloop passes them on and names at
  start what it found, so your code never goes somewhere else without a line saying so.

- **Without Claude**: `--engine openai` runs twinloop on any provider with an OpenAI-compatible chat API (OpenAI, OpenRouter, a local model), with the key in `OPENAI_API_KEY`: [other providers](docs/manual/chat.md#other-providers---engine-openai).

Keys and tokens stay in your environment: twinloop has no file for them. What isn't a secret can stand in your config
(`~/.config/twinloop/config.toml`, opened with `:config`), as a sign-in for the projects you name:

```toml
[auth.work]
set = { CLAUDE_CODE_USE_BEDROCK = "1", AWS_REGION = "us-east-1" }
projects = ["~/git/work"]
```

A project's own files can't do this: where your code is sent is yours alone to say. More in the manual:
[Signing in](docs/manual/chat.md#signing-in).

## A first session

Start it in a project:

```sh
twinloop -C ~/code/myproject
```

1. **Type a task**, for example `find out why the login test fails and fix it`.
2. **Send it with Ctrl+S.** Enter only makes a new line, so a half-written task is never sent by accident.
3. **Watch it work.** Edits, commands and tests run in the box without asking. You can keep typing: Ctrl+S sends the
   agent a message that it reads without stopping. Ctrl+C cancels the task.
4. **Look at the result.** When the task ends, its changes are in your project. Press Esc, then type `:diff` and Enter
   to see them, or `:undo` to take them back.
5. **Go on.** The next task continues the same conversation, so "now add a test for that" works. `:new` starts a fresh one.
6. **Leave** with `:q`. Later, `twinloop -C ~/code/myproject -c` continues where you were.

One task without the chat:

```sh
twinloop -C ~/code/myproject "fix the failing test"
```

## The keys you need

The input box works like vim, in a small way:

| You want to | Press |
|---|---|
| send what you typed | **Ctrl+S** |
| a new line | Enter |
| type a command | Esc, then `:` and the command, then Enter |
| cancel the running task | Ctrl+C |
| read long output that was folded | Ctrl+O |
| quit | `:q`, or Ctrl+D |

## The commands you need first

| Command | What it does |
|---|---|
| `:help` | lists all commands |
| `:diff` | what the last task changed |
| `:undo` | takes the last task's changes back (again: one further back) |
| `:new` | starts a fresh conversation |
| `:model <name>` | shows or switches the model |
| `:access` | what the agent can reach, what asks you, what never happens |
| `:waiting` | changes that wait for your yes before they reach the project |
| `:goal` | works until a check of yours passes ([goals](docs/manual/goals.md)) |
| `:btw <question>` | a side question while the agent works; the agent isn't told |
| `:q` | quits |

All commands, each with a link to its part of the manual: [the list](docs/manual/README.md#all-commands).

## What is safe without thinking about it

- **Your computer isn't in the box.** The agent sees a copy of your project and the programs in `/usr`. It doesn't see
  your home folder, and there is no network in the box.
- **Passwords and keys stay out.** Files named like secrets (`.env`, `*.pem` ...) are never copied in.
- **Everything has an undo.** twinloop keeps the old versions before the work comes out, and `:undo` brings them back,
  commits included.
- **Files that run by themselves wait for you.** Changes to `.envrc`, git hooks, `.vscode` and the like stay in the box
  until you say yes in `:waiting`.
- **What leaves the box asks.** A web page outside the documentation sites, a command on your real computer, `git push`:
  you get a question that says what the action does, and one key answers it (`y` yes, `n` or Enter no). No answer
  means no.

How all of this works, and how to open more (a folder, a program, a command, a site):
[the box](docs/manual/box.md) and [approvals, rules and settings](docs/manual/approvals.md).

## When you want more

| | |
|---|---|
| [The chat](docs/manual/chat.md) | typing, messages while a task runs, `@` files, dragged files and pictures, side questions, undo, models |
| [Conversations](docs/manual/conversations.md) | continue, search, go back to an earlier message, restart |
| [Goals](docs/manual/goals.md) | let it work until a check passes, several goals in a row, mails while you're away |
| [The box](docs/manual/box.md) | what is inside, the doors out, `--no-box`, web pages, passwords and keys |
| [Approvals, rules and settings](docs/manual/approvals.md) | answering questions, your own rules, the settings files |
| [More tools](docs/manual/tools.md) | skills, sub-agents, `:review`, a browser, programs with windows, virtual machines, MCP servers |
| [Memory](docs/manual/memory.md) | the notes it keeps between sessions, `CLAUDE.md` and `AGENTS.md` |
| [Logs and development](docs/manual/development.md) | logs, `:usage`, the tests, working on twinloop with twinloop, releases |

How twinloop is built: [docs/architecture.md](docs/architecture.md) and [docs/box-design.md](docs/box-design.md).

## Good to know before you rely on it

- It is version 0.1, made for one person on their own computer. It is not a service for several users.
- The box needs Linux. With `--no-box` the agent works on your real files and asks before every change and command.
- To work on twinloop itself, run an installed copy and not the repository:
  [why](docs/manual/development.md#working-on-twinloop-with-twinloop).
