# Sub-agents

- Built 2026-12-25 as a goal (`subagents.py`, tool `Subagents`); design in `docs/box-design.md`, "Sub-agents". Its live test `test_live_two_sub_agents` passed on 2026-12-25. All 9 other live tests passed too, after the `harden()` change. Open: the user's reinstall. <!-- src: src/twinloop/subagents.py, tests/test_subagents.py, docs/box-design.md · seen: 2026-12-25 -->
- The main box is shut while they run, because a program in it could swap a file under a box that is opening. Known price: the agent's `&` programs end. Don't "fix" that by keeping both open. <!-- src: src/twinloop/subagents.py, src/twinloop/wall.py · seen: 2026-12-25 -->
- In tests, FakeEngine marks a tool as executed before its box is open: wait with `working(kids, n)`, not on the event. <!-- src: tests/test_subagents.py · seen: 2026-12-25 -->
