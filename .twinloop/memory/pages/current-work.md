# Current work

- Approved by the user, in this order: (1) prompt fixes: DONE (78a5e3d); (2) trusted sites (`t` in the prompt, `:sites`): DONE (b3fc792); (3) package installs in the sandbox: NOT started, begins when the user says "continue". Nothing is pushed. 1108 offline and 5 live tests passed. <!-- src: user, tool · seen: 2026-12-23 -->
- Left for the user: reinstall (`uv tool install --force --from . twinloop`), restart and try this version. <!-- src: tool · seen: 2026-12-23 -->
- Plan for (3), untested: download with network limited to package registries but run no package code, then install scripts offline; hide `.env` files; packages go to a sandbox-only copy of `.venv`/`node_modules`; installs on the system always ask; needs its own attack tests. `uv add`/`uv sync` aren't recognised as installs yet. <!-- src: src/twinloop/risk.py, inferred · seen: 2026-12-23 -->
- Decision: ask whenever something needs asking, never force a cap. Web search asks each time (`a` allows the session); after 3 prompts in a task the next is sent back once, then asks. <!-- src: user · seen: 2026-12-23 -->
- Decision: `git mv`/`git rm` never run outside the sandbox unasked (renaming `notes.md` to `conftest.py` would dodge the planted-code warning); the agent is told to use plain `mv`/`rm`. <!-- src: src/twinloop/gate.py, src/twinloop/risk.py · seen: 2026-12-23 -->
- Decision: "allow for session" of a command that runs outside the sandbox lapses when code it could run changes. Before, that was a hole. <!-- src: src/twinloop/gate.py · seen: 2026-12-23 -->
- Decision: `.twinloop/memory` is in git without `log.md` (it quotes the user's messages). Memory outside the project stays possible with `[memory] project = "outside"`. <!-- src: user · seen: 2026-12-23 -->
- Decision: the model never judges by itself whether a page is safe; a tricked agent could leak code through a URL. `web = "allow"` is the opt-out. <!-- src: src/twinloop/rules.py, src/twinloop/policy.py · seen: 2026-12-23 -->
- Decision: typed text must never answer an approval. While the user is typing, only Tab hands over the keyboard; keys in the first 0.3 s are ignored (the user was told and hasn't commented). <!-- src: src/twinloop/ui.py, src/twinloop/inputs.py · seen: 2026-12-23 -->
- Idea, not built: an `:approvals` command listing what was approved and why it asked. <!-- src: inferred · seen: 2026-12-23 -->
