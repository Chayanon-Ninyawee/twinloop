# Current work

## Where it stands

- Build order (`docs/box-design.md`): steps 1-4 are done on `main`; step 5 (the box is always on, `--no-box`, old sandbox deleted) is done on branch `box-only` (`47e72ce`, `20acdf5`, `2402793`, docs `99669a6`). Step 6 has begun there: `:open PATH` / `:close` to read another folder is committed (`90a455c`). Next: `:open PATH write`, web search, one exact allowed command on the computer, then `git push`. <!-- src: docs/box-design.md, tool · seen: 2026-12-24 -->
- Asked the user on 2026-12-24, no answer yet: may the live tests run now, and may `box-only` be merged into `main` if they pass? <!-- src: tool · seen: 2026-12-24 -->
- Tests: the full offline suite passed after step 5 (1,853 passed, 1 skipped). After `:open` most files were rerun and passed, not all: run the full suite before merging. <!-- src: tool · seen: 2026-12-24 -->
- `:open` (`folderdoor.py`): the folder goes in as a read-only copy made by `Box`, not as a mount, so a secret or socket that appears later doesn't show up inside. Remembered per project until `:close`, shown at each start; the agent is told by a note in front of the next task. <!-- src: src/twinloop/folderdoor.py, src/twinloop/ui.py · seen: 2026-12-24 -->
- Plan for `:open PATH write` (not built): bring work out with the folder's own `Box`; `:undo`, `:diff` and `:waiting` must cover the extra folders under the same task id; refuse folders on PATH or holding twinloop's own code; read and write copies kept apart. <!-- src: inferred · seen: 2026-12-24 -->
- `box-only` is merged into `main` only after the user's yes. Until then a reinstall must come from `main` (`git switch main` first). <!-- src: user · seen: 2026-12-24 -->
- Live tests (real Claude) passed on `main` for the box and goals, but haven't been run on `box-only`: `TWINLOOP_OUTSIDE=1 uv run pytest -q -m live`. <!-- src: tests/test_box_gate.py, tests/test_goal.py, tool · seen: 2026-12-24 -->
- The user said (2026-12-24) to build all steps while away: ask for nothing, keep working, and list what needs approval at the end. When nothing needs their approval, don't stop and wait for "continue". <!-- src: user · seen: 2026-12-24 -->

## Decisions about the box

- Core rule: in the box the agent does anything freely, with access to nothing except the project folder. Other folders, the internet and anything else each need a door, and everything it can reach is clearly shown (`:access`). In an ideal world no approval is needed; what must wait goes to `:waiting` and doesn't interrupt. <!-- src: user · seen: 2026-12-24 -->
- The box refuses folders where it can't work (home, `~/.config`) and says why. `--no-box` is for changing the system or dotfiles: real files, a question before each change or command, a permanent `NO BOX: real computer` label. Chosen explicitly, never a fallback. <!-- src: user, docs/box-design.md · seen: 2026-12-24 -->
- Goal loop: twinloop runs the check itself in a fresh box; stop after 3 rounds without progress (a setting), with an "always continue" option; one report and one `:undo` covering commits. Known gap: the check uses packages the agent can change; the report says so. <!-- src: user, src/twinloop/goal.py · seen: 2026-12-24 -->
- System programs may be visible in the box as long as using them only affects the box. bubblewrap now; a VM possible later. <!-- src: user · seen: 2026-12-24 -->
- Tools door: twinloop adds exact, well-known program folders by itself, by place, not by judging contents; anything else on PATH is only listed, and goes in with `:tools add PATH`. Step 6 adds one exact command allowed on the computer, lapsing when the program file changes. <!-- src: docs/box-design.md, user · seen: 2026-12-24 -->
- Option D: the CLI and its login file stay outside; its built-in tools are off except WebFetch and WebSearch; twinloop's own tools run in the box through one in-process SDK MCP server. The CLI hides custom tools behind a tool search unless `ENABLE_TOOL_SEARCH=false`; read-only tools need `readOnlyHint=True` to run in parallel. <!-- src: src/twinloop/engines/claude_sdk.py, user, web · seen: 2026-12-24 -->

## Gotchas in the box

- Outside code touches `box/tree` only while the box is shut (`Workshop.shut`); nothing on the host may ever run git in `tree/` or the box's `git/`. `wall.make_points()` runs before each opening, because bwrap follows planted links to mount points. Moving branches needs `box_git.QUIET`, or the user's hooks run. <!-- src: src/twinloop/workshop.py, src/twinloop/wall.py, src/twinloop/box_git.py · seen: 2026-12-24 -->
- `installs.plan` runs while the box is open, so it opens files with `O_NOFOLLOW|O_NONBLOCK`. <!-- src: src/twinloop/installs.py · seen: 2026-12-24 -->
- Homebrew names settings folders by version (`etc/openssl@4`): `tooldoor._openssl` takes any version, and only the config and certificates, never `private/`. <!-- src: src/twinloop/tooldoor.py · seen: 2026-12-24 -->
- To test our SDK tool server as the CLI calls it, use `claude_agent_sdk._internal.sdk_mcp_bridge.SdkMcpBridge` with raw JSON-RPC; the installed `mcp` has no `request_handlers`. <!-- src: tests/test_box_gate.py · seen: 2026-12-24 -->
- The bundled CLI (2.1.355) loads neither `bunfig.toml` nor `.env` from its folder. Check again with a much newer CLI. <!-- src: tool · seen: 2026-12-23 -->
- Limits: tags, stashes, new submodules, rewritten history and empty folders don't come in or out as such; memory, processes and disk are limited by polling twice a second (can overshoot briefly). Full list in `docs/box-design.md`. <!-- src: docs/box-design.md · seen: 2026-12-24 -->
- With `--no-box` on the home folder, everything under dot files and folders counts as private (`secretfiles.in_private_place`): history, cookies and tokens were readable without asking before that. <!-- src: src/twinloop/secretfiles.py, tests/test_no_box_home.py · seen: 2026-12-24 -->

## Decisions about approvals

- Safety first: don't follow a request blindly, check how it could be bypassed; too many questions make the user approve without reading, which is dangerous. Each feature gets attack tests and a break-in round. <!-- src: user · seen: 2026-12-24 -->
- An approval must help the user check the code (they once approved a live run without reading it): `review.py`, `v`, only changes not seen before; a yes is void if the code changed while reading. <!-- src: user, src/twinloop/review.py, src/twinloop/gate.py · seen: 2026-12-24 -->
- Ask whenever something needs asking; never force a cap. Web search asks each time (`a` allows the session). After 3 prompts in a task the next is sent back once, then asks. <!-- src: user, src/twinloop/gate.py · seen: 2026-12-23 -->
- The model never judges by itself whether a page is safe; a tricked agent could leak code through a URL. `web = "allow"` is the opt-out. <!-- src: src/twinloop/rules.py, src/twinloop/policy.py · seen: 2026-12-24 -->
- "Allow for session" of a command on the computer lapses when code it could run changes (`gate._lapsed`). <!-- src: src/twinloop/gate.py · seen: 2026-12-24 -->
- Typed text must never answer an approval: while the user is typing, only Tab hands over, and keys in the first 0.3 s after typing are ignored. <!-- src: src/twinloop/ui.py, src/twinloop/inputs.py · seen: 2026-12-24 -->
- `:away` only turns "ask" into "deny" and lists what was missed; coming back approves nothing. `:approvals` only reads twinloop's logs. <!-- src: src/twinloop/gate.py, src/twinloop/approvals.py, user · seen: 2026-12-24 -->
- `.twinloop/memory` is in git, but `log.md` is git-ignored (it quotes the user's messages). Memory outside the project stays possible with `[memory] project = "outside"`. <!-- src: .gitignore, src/twinloop/memory.py, user · seen: 2026-12-24 -->
