# Current work

## Where it stands

- All six steps of `docs/box-design.md` are built, tested live and merged into `main`; the user runs that version since 2026-12-25. <!-- src: docs/box-design.md, user · seen: 2026-12-25 -->
- Built on 2026-12-25, for working with other people: `.twinloop.toml` `[doors]` lists what a project needs, each person's yes stays on their own computer (`project_answers.json`), and each looser rule asks by itself. Needs a reinstall by the user. <!-- src: src/twinloop/projectfile.py, src/twinloop/projectdoors.py, user · seen: 2026-12-25 -->
- Open before others use twinloop: it runs on the user's own Claude login, and Anthropic doesn't allow offering claude.ai login in products for others. Check the current terms; an API key option may be needed. <!-- src: CLAUDE.md, inferred · seen: 2026-12-25 -->
- `:allow` (`commanddoor.py`): the agent may choose only when the command runs, so: exact text, no shell, from the home folder, nothing the agent can change, the program pinned by hash. `git push` (`pushdoor.py`): only plain forms, every other form or setting asks as an ordinary command. <!-- src: src/twinloop/commanddoor.py, src/twinloop/pushdoor.py · seen: 2026-12-24 -->
- `:open` (`folderdoor.py`): the folder goes in as a read-only copy made by `Box`, not as a mount, so a secret or socket that appears later doesn't show up inside. Remembered per project until `:close`, shown at each start; the agent is told by a note in front of the next task. <!-- src: src/twinloop/folderdoor.py, src/twinloop/ui.py · seen: 2026-12-24 · checked: 2026-12-25 -->
- `:open PATH write`: work comes out with the folder's own `Box`, under the same task id; its changed files have full paths, the project's relative ones (`Workshop.whose`). <!-- src: src/twinloop/workshop.py, src/twinloop/undo.py · seen: 2026-12-24 -->
- The user said (2026-12-24) to build all steps while away: ask for nothing, keep working, and list what needs approval at the end. When nothing needs their approval, don't stop and wait for "continue". <!-- src: user · seen: 2026-12-24 -->

## Decisions about the box

- Core rule: in the box the agent does anything freely, with access to nothing except the project folder. Other folders, the internet and anything else each need a door, and everything it can reach is clearly shown (`:access`). In an ideal world no approval is needed; what must wait goes to `:waiting` and doesn't interrupt. <!-- src: user · seen: 2026-12-24 -->
- The box refuses folders where it can't work (home, `~/.config`) and says why. `--no-box` is for changing the system or dotfiles: real files, a question before each change or command, a permanent `NO BOX: real computer` label (`ui.py`). Chosen explicitly, never a fallback. <!-- src: user, docs/box-design.md, src/twinloop/ui.py · seen: 2026-12-24 · checked: 2026-12-25 -->
- Goal loop: twinloop runs the check itself in a fresh box; stop after 3 rounds without progress (a setting), with an "always continue" option; one report and one `:undo` covering commits. Known gap: the check uses packages the agent can change; the report says so. <!-- src: user, src/twinloop/goal.py · seen: 2026-12-24 -->
- System programs may be visible in the box as long as using them only affects the box. bubblewrap now; a VM possible later. <!-- src: user · seen: 2026-12-24 -->
- Tools door: twinloop adds exact, well-known program folders by itself, by place, not by judging contents; anything else on PATH is only listed, and goes in with `:tools add PATH`. <!-- src: docs/box-design.md, user · seen: 2026-12-24 -->
- Option D: the CLI and its login file stay outside; its built-in tools are off except WebFetch and WebSearch; twinloop's own tools run in the box through one in-process SDK MCP server. The CLI hides custom tools behind a tool search unless `ENABLE_TOOL_SEARCH=false`; read-only tools need `readOnlyHint=True` to run in parallel. <!-- src: src/twinloop/engines/claude_sdk.py, user, web · seen: 2026-12-24 · checked: 2026-12-25 -->

## Gotchas in the box

- Outside code touches `box/tree` only while the box is shut (`Workshop.shut`); nothing on the host may ever run git in `tree/` or the box's `git/`. `wall.make_points()` runs before each opening, because bwrap follows planted links to mount points. Moving branches needs `box_git.QUIET`, or the user's hooks run. <!-- src: src/twinloop/workshop.py, src/twinloop/wall.py, src/twinloop/box_git.py · seen: 2026-12-24 · checked: 2026-12-25 -->
- `installs.plan` runs while the box is open, so it opens files with `O_NOFOLLOW|O_NONBLOCK`. <!-- src: src/twinloop/installs.py · seen: 2026-12-24 -->
- Homebrew names settings folders by version (`etc/openssl@4`): `tooldoor._openssl` takes any version, and only the config and certificates, never `private/`. <!-- src: src/twinloop/tooldoor.py · seen: 2026-12-24 -->
- To test our SDK tool server as the CLI calls it, use `claude_agent_sdk._internal.sdk_mcp_bridge.SdkMcpBridge` with raw JSON-RPC; the installed `mcp` has no `request_handlers`. <!-- src: tests/test_box_gate.py · seen: 2026-12-24 · checked: 2026-12-25 -->
- The bundled CLI (2.1.355) loads neither `bunfig.toml` nor `.env` from its folder. Check again with a much newer CLI. <!-- src: tool · seen: 2026-12-23 -->
- Limits: tags, stashes, new submodules, rewritten history and empty folders don't come in or out as such; memory, processes and disk are limited by polling twice a second (can overshoot briefly). Listed in `README.md` (tags, stashes, submodules) and `docs/box-design.md` (empty folders); rewritten history is refused in `box_git.py`. <!-- src: README.md, docs/box-design.md, src/twinloop/box_git.py · seen: 2026-12-24 · checked: 2026-12-25 -->
- With `--no-box` on the home folder, everything under dot files and folders counts as private (`secretfiles.in_private_place`): history, cookies and tokens were readable without asking before that. <!-- src: src/twinloop/secretfiles.py, tests/test_no_box_home.py · seen: 2026-12-24 · checked: 2026-12-25 -->

## Decisions about approvals

- Safety first: don't follow a request blindly, check how it could be bypassed; too many questions make the user approve without reading, which is dangerous. Each feature gets attack tests and a break-in round. <!-- src: user · seen: 2026-12-24 -->
- An approval must help the user check the code (they once approved a live run without reading it): `review.py`, `v`, only changes not seen before; a yes is void if the code changed while reading. <!-- src: user, src/twinloop/review.py, src/twinloop/gate.py · seen: 2026-12-24 · checked: 2026-12-25 -->
- Ask whenever something needs asking; never force a cap. Web search asks each time (`a` allows ordinary searches for the session, not long or key-like text). After 3 prompts in a task the next is sent back once, then asks. <!-- src: user, src/twinloop/gate.py, src/twinloop/sites.py · seen: 2026-12-24 -->
- The model never judges by itself whether a page is safe; a tricked agent could leak code through a URL. `web = "allow"` is the opt-out. <!-- src: src/twinloop/rules.py, src/twinloop/policy.py · seen: 2026-12-24 · checked: 2026-12-25 -->
- "Allow for session" of a command on the computer lapses when code it could run changes (`gate._lapsed`). <!-- src: src/twinloop/gate.py · seen: 2026-12-24 · checked: 2026-12-25 -->
- Typed text must never answer an approval: while the user is typing, only Tab hands over, and keys in the first 0.3 s after typing are ignored. <!-- src: src/twinloop/ui.py, src/twinloop/inputs.py · seen: 2026-12-24 · checked: 2026-12-25 -->
- `:away` only turns "ask" into "deny" and lists what was missed; coming back approves nothing. `:approvals` only reads twinloop's logs. <!-- src: src/twinloop/gate.py, src/twinloop/approvals.py, user · seen: 2026-12-24 · checked: 2026-12-25 -->
- `.twinloop/memory` is in git, but `log.md` is git-ignored (it quotes the user's messages). Memory outside the project stays possible with `[memory] project = "outside"`. <!-- src: .gitignore, src/twinloop/memory.py, user · seen: 2026-12-24 · checked: 2026-12-25 -->
