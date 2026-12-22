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
