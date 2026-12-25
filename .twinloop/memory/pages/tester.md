# The tester of a goal (built 2026-12-25)

- Not tried with a real model yet: only scripted engines, with a real browser and VM. Watch how often its reports are refused as incomplete, and what a test costs. <!-- src: src/twinloop/tester.py, tests/test_tester.py · seen: 2026-12-25 -->
- Decided by the agent, not confirmed by the user: it runs after the reviewer, sees no git history (commit messages are the agent's words), stops the goal after 3 times with problems, and may give the exact output instead of a screenshot if it only used the command line. <!-- src: inferred, src/twinloop/goal.py · seen: 2026-12-25 -->
- A new `Workshop` knows its VM images only after `plan()`, so `for_tester` calls it before the first tool call. <!-- src: src/twinloop/workshop.py · seen: 2026-12-25 -->
