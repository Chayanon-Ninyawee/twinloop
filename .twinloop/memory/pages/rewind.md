# `:rewind`

- Built 2026-12-25 (`rewind.py`, `test_rewind.py`); how it works is in `docs/architecture.md` ("Rewinding"). Tried with the fake engine only: whether a real model picks up well from the rebuilt record isn't known. <!-- src: src/twinloop/rewind.py, tests/test_rewind.py · seen: 2026-12-25 -->
- Decided by the agent, not confirmed by the user: messages sent mid-task can be picked (files then go back to before the whole task); files are refused while a stopped goal's work is in the box; `:rewind undo` leaves later tasks in the log only; memory notes aren't rewound; the record sent to the engine is at most about 200,000 characters. <!-- src: src/twinloop/rewind.py · seen: 2026-12-25 -->
- This also changed `:undo`: a file the user edited between two tasks now goes back only to their version. Undo records from before have no stamps for that. <!-- src: src/twinloop/undo.py · seen: 2026-12-25 -->
- Gotcha: whatever puts a project file back must call `undo._same()`, or older records see twinloop's own write as the user's change. <!-- src: src/twinloop/undo.py · seen: 2026-12-25 -->
