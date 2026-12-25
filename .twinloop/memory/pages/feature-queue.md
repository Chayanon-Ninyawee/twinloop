# Feature queue (planned 2026-12-25)

- The user added goals to `:queue` themselves from drafts in the chat (they said "all"; the agent can't see the list). First ten: clearer screen (`test_look`), browser, GUI apps (headless sway), VMs, a tester that uses the app, pictures in messages, agent questions, task list, skills, search of old conversations. <!-- src: user · seen: 2026-12-25 -->
- Built 2026-12-25: the clearer `:goal draft` warning (`Drafting._compare` in `draft.py`, `test_draft_warning.py`). The user's old check is tried before the draft is shown, not after `y`, so that a second `y` can't land in a wait. <!-- src: src/twinloop/draft.py, tests/test_draft_warning.py · seen: 2026-12-25 · checked: 2026-12-26 -->
- Built 2026-12-25: pictures in messages (`:image`, `pictures.py`, `test_images.py`). Not tried with the real CLI or `xclip`. Open: the vision docs refuse pictures over a stricter side limit (3,000 px is safe) once a conversation holds more than 20; twinloop doesn't count them. <!-- src: src/twinloop/pictures.py, web · seen: 2026-12-25 -->
- Drafted after that, not confirmed as added: self-update. MCP servers are built (2026-12-25), see [[mcp]]. <!-- src: user, inferred · seen: 2026-12-25 -->
- Built 2026-12-25: memory cleanup stops guessing about commits (`memory_facts.py`, `test_memory_facts.py`). Not tried with a real model yet. <!-- src: src/twinloop/memory_facts.py, tests/test_memory_facts.py · seen: 2026-12-25 -->
- Built 2026-12-25 (`look.py`, the viewer's header, `test_look.py`), after the user's UI complaints: hard to tell which agent they're looking at, which file is selected, and which text is their own or queued (all cyan or dim). <!-- src: user · seen: 2026-12-25 -->
- Email was the user's pick for messages while away (simplest); proposed: send only, through `msmtp`, so twinloop never holds a mail password. `msmtp` wasn't installed on 2026-12-25. <!-- src: user, tool · seen: 2026-12-25 -->
- Dragged files are built (2026-12-25), see [[drop]]. <!-- src: src/twinloop/drop.py · seen: 2026-12-25 -->
- The user wants the queue to go on after a failure (`queue = "skip"` under `[goal]` in the user config, read only at start) and asked for self-update while away, knowing it weakens the box. Advice given: not during this queue, because twinloop imports its own modules lazily while running, so reinstalling could crash it. <!-- src: user, src/twinloop/goal.py, src/twinloop/cli.py · seen: 2026-12-25 · checked: 2026-12-26 -->
- Installed for these goals: `chromium-browser`, `wtype`, `foot`, `zenity`, `sway`, `grim`, `qemu-system-x86_64`. `/dev/kvm` isn't in the box. <!-- src: tool · seen: 2026-12-25 -->
- The browser, GUI and tester goals are built, see [[browser]], [[screen]] and [[tester]]. The user's goal text settled it: only servers in the box, no live websites. <!-- src: user · seen: 2026-12-25 -->
- Mails are built (2026-12-25), see [[notify]]. <!-- src: src/twinloop/notify.py · seen: 2026-12-25 -->
- Agent questions are built (2026-12-25), see [[questions]]. <!-- src: src/twinloop/questions.py · seen: 2026-12-25 -->
- The task list is built (2026-12-25), see [[todo]]. <!-- src: src/twinloop/todo.py · seen: 2026-12-25 -->
- Skills are built (2026-12-25), see [[skills]]. <!-- src: src/twinloop/skills.py · seen: 2026-12-25 -->
- `@file` is built (2026-12-25), see [[mentions]]. <!-- src: src/twinloop/mentions.py · seen: 2026-12-25 -->
- `:rewind` is built (2026-12-25), see [[rewind]]. <!-- src: src/twinloop/rewind.py · seen: 2026-12-25 · checked: 2026-12-26 -->
- `:review` is built (2026-12-25), see [[review-command]]. <!-- src: src/twinloop/codereview.py · seen: 2026-12-25 -->
