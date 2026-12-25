# The :search command

- Built 2026-12-25 (`search.py`, `Repl.cmd_search` in `ui.py`, `tests/test_search.py`); how it works is in `docs/architecture.md`, "Searching". Not tried with the real CLI, and it needs the user's reinstall. <!-- src: src/twinloop/search.py, src/twinloop/ui.py, tests/test_search.py · seen: 2026-12-25 -->
- Decided by the agent, not confirmed by the user: tool output isn't searched; the current conversation and tasks that never ended are left out; only between tasks (an approval closes the busy box and would cancel the search); picking is `:search read <n>` / `continue <n>`. <!-- src: src/twinloop/search.py, src/twinloop/ui.py · seen: 2026-12-25 -->
- Speed: 480 MB of made-up logs in about 2 s, because `tool_result` lines are skipped before parsing (`transcript._records(skip=)`). That relies on the field order `log.py` writes. <!-- src: tool, src/twinloop/transcript.py, src/twinloop/log.py · seen: 2026-12-25 -->
