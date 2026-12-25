# Skills

- Built 2026-12-25 (`skills.py`, `Repl.cmd_skill` in `ui.py`, `tests/test_skills.py`); design in `docs/box-design.md`, "Skills". Not tried with the real Claude, and it needs the user's reinstall. <!-- src: src/twinloop/skills.py, src/twinloop/ui.py, tests/test_skills.py · seen: 2026-12-25 -->
- Decided by the agent, not confirmed by the user: the folders (`~/.local/share/twinloop/skills`, `~/.agents/skills`, `.twinloop/skills`, `.agents/skills`; not `.claude/skills`); untrusted skills get a note at start, not a question; a proposal gets one line and `:skill new`, not a prompt; a trusted project skill comes before the user's with the same name; strict on the format. <!-- src: src/twinloop/skills.py, src/twinloop/ui.py · seen: 2026-12-25 -->
- No YAML package is installed and the user froze `pyproject.toml` for that goal, so `skills._fields()` reads only the part of YAML that skills use. <!-- src: src/twinloop/skills.py, pyproject.toml · seen: 2026-12-25 -->
- `Skills.why_not_outside()` goes by the command's text, so a copied or disguised script gets past it and then asks like any outside command (known limit, told to the user). <!-- src: src/twinloop/skills.py · seen: 2026-12-25 -->
- The CLI's own `Skill` tool reaches the gate as `claude:Skill` (`_tool_name()`), so it can't pass for twinloop's. <!-- src: src/twinloop/engines/claude_sdk.py · seen: 2026-12-25 -->
- State on 2026-12-25: full suite 3,115 passed, 1 skipped, in 9 min. Left uncommitted, in a tree with other uncommitted work. <!-- src: tool · seen: 2026-12-25 -->
