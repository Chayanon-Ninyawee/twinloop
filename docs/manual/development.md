# Logs, usage, tests, and working on twinloop itself

Where the logs are, where tokens and time went, and how to work on twinloop with twinloop. Part of the [twinloop manual](README.md).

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

## Working on twinloop with twinloop

Run an installed copy, not the repo: the copy runs the box and the permission checks, so the
agent can't change the code that is guarding it. Run from the repo itself, twinloop refuses to start with a box.

```sh
uv tool install --force --from ~/git/twinloop twinloop   # a stable copy in ~/.local/share/uv/tools
twinloop -C ~/git/twinloop
```

- Changes the agent makes take effect when you reinstall (same command)
  and restart ([`:restart`](conversations.md#restarting-after-a-reinstall-restart)). Do that yourself after reviewing; if the agent tries, it
  asks (network, outside the project).
- The agent runs the test suite in the box, without asking.
- The live tests need your login and the network, so they ask:
  `TWINLOOP_OUTSIDE=1 uv run pytest -q -m live`.
- Commits happen in the box and come to your repo after the task. Pushing asks.
- At first start, trust `CLAUDE.md`: it holds the architecture and the
  rules the agent must follow.

## Tests

```sh
uv run pytest            # offline: fake engine + fake SDK client
uv run pytest -m live    # real CLI, uses your login: the box, a goal, messages during a task, settings can't skip the policy
```

The offline tests run up to 12 at once (`pytest-xdist`): about 1.5 minutes on 16 cores, and 11.5 with `-n0`, one after another.
Live tests, and tests picked with `::` or `-k`, always run one after another.
