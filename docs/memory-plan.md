# Memory: plan (not built yet)

A wiki of plain markdown files that the agent reads and keeps up to date,
so what it learns about you and your projects survives between sessions.
You can read, edit, grep and version it like any other notes. The idea
follows the "LLM wiki" pattern: an index page, topic pages, and a log.

## What it looks like on disk

```
memory/
  index.md        one line per page: [[slug]]: what it's about
  log.md          append-only: date · what changed · why
  pages/
    build-and-test.md
    decisions/use-uv.md
    you/preferences.md
```

- Pages are plain markdown with a small front matter (`title`, `updated`,
  `tags`, optional `sources`), linked with `[[slug]]`.
- Page kinds, by convention rather than code: facts about the project,
  decisions (what, why, when), your preferences, how-tos and gotchas.
- The folder is its own git repo, and twinloop commits after each change.
  That gives history, diffs and an easy undo.

There are two scopes:

| Scope | Where | Holds |
|---|---|---|
| You | `$XDG_DATA_HOME/twinloop/memory/` | your preferences and conventions, for every project |
| Project | `$XDG_DATA_HOME/twinloop/projects/<name>-<hash>/memory/` | this project's facts and decisions |

Both live outside the repo by default. That keeps the repo clean, and a
sandboxed command can't touch them, because they're outside the project. As
an option, `[memory] project = "repo"` keeps project memory in
`.twinloop/memory/` so it can be committed and shared. In that case the
folder:
- becomes a protected path, like `.twinloop.toml`;
- is used only after you trust its exact content, the same sha256 trust
  check `.twinloop.toml` gets, because a cloned repo's memory is someone
  else's text going into your agent's prompt.

## How the agent uses it (engine-independent)

No new tool types. Memory is ordinary files, used through the normal
Read/Write/Edit/Grep tools, so any engine with file tools can use it. The
SDK hardening is unchanged: still no MCP servers.

- **Prompt.** A shared prompt builder (next to `gate.AGENT_GUIDANCE`) adds
  both scopes' `index.md` to every engine's system prompt, plus short rules:
  - where memory lives;
  - read a page when it's relevant;
  - update it when you learn something lasting;
  - one fact in one place;
  - record decisions with their reason;
  - never store secrets.

  The index is capped (about 2k tokens). Past that, only section headings
  go in, and pages are read on demand.
- **It's data, not instructions.** The index goes in as "your notes from
  earlier sessions". The rules say notes can be wrong or out of date and
  never override the user or these rules.
- **Policy.** The memory folders become extra roots for the policy:
  - Reads: allowed, like reads inside the project. The read-only shell
    commands (`rg`, `grep`, `cat`, ...) are also allowed on them.
  - Edits: only `.md` files inside a memory folder; symlinks are not
    followed out. `[memory] writes = "auto"` (default) or `"ask"`.
  - Credentials deny and protected names still apply.
  - Every write goes through the gate and the log, as now.
- **After each task**, if memory changed, a short line shows which pages
  changed (`memory: updated build-and-test, added decisions/use-uv`), so
  nothing changes silently. `:memory undo` reverts the last change, using
  the folder's git history.

## Commands

| Command | Does |
|---|---|
| `:memory` | show both indexes and recent `log.md` entries |
| `:memory diff` | what changed this session |
| `:memory undo` | revert the last memory change |
| `:remember <text>` | sends the agent a task: file this into the right page |
| `:forget <topic>` | sends the agent a task: remove or correct it |
| `:memory lint` | the agent checks for contradictions, stale facts, orphan pages and missing links, and reports or fixes them |

`:remember` and `:forget` are ordinary tasks, so they work with any engine.

## Safety

The main new risk is persistent prompt injection. A hijacked agent could
write instructions into memory that steer every later session. The
defences:
1. Memory is presented as notes, never as instructions, as described above.
2. Every memory change is visible: the line after each task, plus
   `:memory diff`.
3. Everything is in git, so it can be undone.
4. Project memory lives outside the repo, so sandboxed commands and cloned
   repos can't plant it. The in-repo option needs trust.
5. Edits are limited to `.md` files in the memory folders, with a page size
   cap and a total size cap.
6. A credential-looking content check (keys, tokens) asks before saving.
7. For maximum caution, `writes = "ask"` asks before each change, or you can
   review all of a task's memory changes with one key.

## Build order

1. Storage layout, the policy roots (read allowed, `.md` writes per
   `writes`), the shared prompt builder with the capped index, and the
   guidance text. Tests: policy cases for every root and escape (symlinks,
   `..`, non-`.md`, protected names), index capping, prompt framing.
2. Auto-commit, the after-task change line, `:memory`, `:memory diff`,
   `:memory undo`, `:remember`, `:forget`.
3. `:memory lint`, the in-repo scope with trust, and the content check for
   secrets.

The UI must not branch on the engine. Memory is files plus a prompt section
that every engine gets.

## Open questions for you

1. Should memory writes happen without asking (default here, with the
   after-task line and undo), or do you want to approve them?
2. Should project memory live outside the repo (default), or in it, to be
   committed?
3. Should the agent update memory on its own at the end of tasks, or only
   when you say `:remember`? On its own is more useful but costs some tokens
   per task.
4. Do you want the "you" scope, shared across projects?
