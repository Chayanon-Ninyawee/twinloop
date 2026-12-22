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

Options: `--max-steps` (tool calls per task, default 30), `--max-turns`
(default 30), `--approval-timeout` (seconds, default 300), `--model`,
`--engine fake` (scripted demo, no network).

## Conversation

Each task continues the same conversation, so "now add a test for that"
works. `/history` lists the tasks in this conversation, and `/history 2` replays
task 2 in full, including tool calls and your approval answers. `/new` starts a fresh conversation. The bottom bar shows how many tasks
are in the current context. Switching models with `/model` keeps the context.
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

- `/model` lists the models this engine can use. Listing sends no prompt.
- `/model sonnet` switches, starting with the next task. You can give an
  alias or a full id. `/model default` resets.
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

What asks and what doesn't:

| Action                              | Result |
|-------------------------------------|--------|
| Read / Glob / Grep inside project   | allowed |
| Read outside project                | asks |
| Any edit or write                   | asks |
| Any shell command                   | asks |
| Web fetch / search                  | asks |
| Unknown tool                        | asks |
| Claude credential files             | denied |
| No answer, error, Ctrl+C at prompt  | denied |

In a terminal you get line editing and arrow-key history, saved to
`~/.local/state/twinloop/history`. Alt+Enter adds a newline. Tab completes
`/commands` and model names. A bottom bar shows the engine and model. Your
answers to approvals are not saved to history. When stdin is a pipe or file,
twinloop falls back to plain line reading.

Ctrl+C during a task cancels it. A second Ctrl+C force-quits. Ctrl+C or
Ctrl+D at the prompt exits.

If `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or `CLAUDE_CODE_OAUTH_TOKEN`
is set, twinloop warns and stops.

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
