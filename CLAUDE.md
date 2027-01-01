# twinloop: architecture and rules

## Architecture

```
cli.py ──> ui.Repl ──> session.run_task ──> Engine.run(task) -> async stream of Events
  │           (knows only Engine + Events)       │
  │                                              └─ every tool call ─> gate.PermissionGate ─> boxed.decide_boxed (the box)
  │                                                    └─ gate.use ─> workshop: runs it in the box      or policy.decide (--no-box, the web)
  └─ auth.preflight, log.EventLog, projectdoors (asks for doors), engines.make_engine
```

The ideas every change is judged by are in `docs/principles.md`: read it before designing a feature.
How each part works is in `docs/architecture.md` (also "Which tests cover what"), and the box in `docs/box-design.md`: read the
part you change. A new rule or door gets tests.
Keep a new rule here under 300 characters: only what must hold. How it works goes into `docs/`.
What must hold:

- **UI**: `render.Renderer` does all output with rich, and never treats engine text as markup. Ctrl+C inside a prompt comes
  back as `INTERRUPT`, not as SIGINT. Enter never sends.
- **Folded output** (`folds.py`, `viewer.py`: Ctrl+O, `:show`): only for reading. The viewer counts as composing, and no key
  in it answers anything. `tail.py` must read or `forget()` all that reaches the terminal.
- **The mark** (`render.BAR`): every screen line of a model's words or a program's output starts with the bar (`text()`, `quote()`,
  `words()`, `output()`, live rows); twinloop's own lines never do. Only a reply's code block has its background instead.
- **`show:` lines** (`goal._run_shown`): yours like the check, kept outside the box. They run only after the check passed, through
  `gate.try_check`, and are only shown: never let one decide, leave the box or keep a change.
- **Other runs** (`runs.py`: reviewer, tester, sub-agents, draft, memory cleanup) are tabs, only for watching: nothing decides by
  them. Start one with `with ui.runs.start(name)`.
- **While a task runs** all output goes through `render._Screen`: never write to stdout another way during a run. Exactly
  one prompt owns the keyboard (`_take_keyboard()`), and while the user is `composing()` only Tab hands it over, so typed
  text can't approve anything. Never weaken that. Every prompt passes `handle_sigint=False`, or prompt_toolkit removes our
  Ctrl+C handler.
- **Swap point = the engine**, not the model. A run ends with exactly one `Done`, which may come after an `Error`. The SDK
  engine keeps ONE `ClaudeSDKClient` per conversation, owned by a single background task (`_session_main`).
- **Continuing, `:search`, `:rewind`** (`transcript.py`, `search.py`, `rewind.py`) use twinloop's OWN logs, never engine storage
  (`~/.claude`). Only ui.py runs them, never the agent.
- **`:review`** (`codereview.py`, `changes.py`): only the user starts it and picks what is fixed. It never runs `git diff` or `status`
  (they start programs), names what wasn't reviewed, never says code is bug-free.
- **Pictures, dropped files** (`pictures.py`, `drop.py`): a picture is a file a message names; Read shows it. Only Ctrl+V reads
  the clipboard (`Dropping.paste()`), only a yes copies a file (`_take()`). Typing or a paste never answers. Logs never hold one.
- **`:btw`** (`btw.py`): only `ui.py` starts it, from what the user typed. Its engine has no tools (`gate.for_side()`), gets the record from twinloop's logs (`record.py`), and nothing of it reaches the main conversation or the agent.
- **Models**: listing them must spend no usage. **Events**: `events.LIVE_ONLY` ones are shown and never logged.
- **`:restart`** (`restart.py`): only `ui.py` plans it, from what the user typed, and only `cli.main()` carries it out. The program is the path from start, never `PATH` again, never one the agent can change. Nothing is closed before the new copy's `--help` worked.
- **Engines**: `claude_sdk.py` is the ONLY module that imports `claude_agent_sdk`. `make_engine()` is the only place that
  knows engine names.
- **openai engine** (`engines/openai.py`): only the box's tools, each through `gate.check()` then `gate.use()`. Settings only from the user config. The key is read in `_exchange()` alone: never stored, logged, shown or in the box. A usage limit only from status 429.
- **Memory** (`memory.py`): repo memory changed outside twinloop is left out of the prompt until trusted, and untrusted
  memory never reaches any model. Every engine must use `gate.system_prompt()`. Staleness is computed without a model.
  Cleanup (`memory_lint.py`) has a gate (`lint_rules`) that can only read and write trusted memory and never asks.
- **Memory in git** (`notes.py`, `Box._note_waits`): a page leaves only through `Notes.bring_out`; what stays is in `Notes.left` with a
  reason and is told. Deleting or emptying a page needs a yes to both versions shown; a commit that does so waits. twinloop itself never commits: the agent may.
- **Protected branches** (`protected.py`, `[git] protected`): only in the two project files, read outside the box when commits come
  out; names only add up. `box_git.bring_commits` never moves, makes or follows to one. The reminder is words only. Tests: `test_protected_branch.py`.
- **What a goal made** (`goalqueue.note_made`, `mainline.py`): noted only from what twinloop brought out; "in main" by a replay in a box with `/usr` and your `.git` read only. Only shown: nothing decides by it. `:goal merged` only from ui.py. Tests: `test_goal_commits.py`.
- **Shared, outside engines**: `policy.py` is a pure function returning allow, ask or deny. `gate.py` runs policy, then
  approval, then the final verdict, plus the step limit (it asks "keep going?", and anything but yes sets `limit_hit`). It
  fails closed. `log.py` is the JSONL log, written by `session.run_task` and the gate.

## Rules

1. The UI must never branch on which engine is running.
2. Every tool call goes through `PermissionGate.check()` before it runs. Errors, timeouts, missing answers and Ctrl+C all
   mean deny.
3. Policy (`policy.decide(tool, input, root, rules)`, pure):
   - Two modes. In the box (the default) `boxed.decide_boxed()` judges: nothing inside asks, and `policy.decide()` is used
     only for the web. With `--no-box` `policy.decide()` judges everything: reads and read-only commands in the project are
     allowed (`bashsafe.py`, conservative: anything it can't reason about asks), every edit and every other command asks,
     and allow rules don't count for those. Unknown tools ask. twinloop never switches modes by itself
     (`gate._why_no_box()`).
   - `Decision.sandbox` / `GateResult.sandbox` mean "runs in the box". Such an answer never runs without one:
     `gate.runnable_input()` raises, and no approval turns it into a run on the computer.
   - Reading with git can run programs (fsmonitor, filters, hooks, partial clones): `githooks.reading_runs_code()`. In doubt
     it asks.
   - The home folder as a `--no-box` project: everything under its dot files and folders is private, whatever its name
     (`secretfiles.in_private_place()`).
   - Web (`web = "docs"`, the default): exact hosts in `rules.DOC_SITES` over https don't ask. Never add a site where
     strangers can post pages. The model's own judgement of a page never replaces an approval. Sites the user trusts for
     good (`sites.py`, `Rules.sites`: the user's own list, and for one project what they said yes to at start): exact hosts,
     none in `STRANGERS_POST` (re-checked on every load and use), and addresses that `may_carry_data()` still ask.
   - Secret files (`secretfiles.py`, by name; `secrets = "hide"`, the default) never go into the box. With `--no-box`,
     reading one asks, a command that could show one asks (`could_show()`), and a Grep that could is denied with a hint.
     Files tracked by git aren't hidden (`git diff` would print them). Tests: `test_secretfiles.py`,
     `test_no_box_secrets.py`; add a case for every new way to read a file.
   - Installs (`installs.py`): `plan()` accepts exact command forms only. The download step sees the package lists and
     nothing else of the project, and gets out only through `installs.Proxy` (exact registry hosts, port 443). Only that
     step may write the package cache: commands in the box get a throwaway layer over it, or they could hand it data to
     carry out. Never mount the project, `/tmp` or the box's `.venv` there. The gate downloads only for `installs.REASON`,
     never for an `s` answer. Tests: `test_installs.py`. A check gets
     packages fresh from the lock file (`installs.fresh`), never the box's own copy.
   - `gate.results_dir`: set by the engine from the CLI's own hook fields (never from tool or model text); plain files
     directly in it are readable. Tests for these three: `test_fewer_prompts.py`.
   - Undo: every change to the project is backed up first, by `undo.Backup` when work comes out of the box and
     `undo.EditBackup` for an edit with `--no-box`. Every record carries the task id (`gate.task_ns`), so `:undo`/`:diff`
     cover a whole task; only changes the user approved one by one count as `reviewed` (no planted-code warning).
   - `rules.py` holds user and project rules (`[permissions]`). Precedence: credentials deny > deny rules > protected files
     (always ask, with no session allow) > ask rules > built-in allows > allow rules > ask. Memory carve-out: edits whose
     paths are all inside `rules.memory` skip the protected check (`.twinloop` is protected) and, after ask rules, are
     allowed or denied by `memory.write_problem` (.md only, no symlinks, size caps, no secrets).
   - A project `.twinloop.toml` (`projectfile.py` parses, `projectdoors.py` asks at start) opens nothing by itself:
     anyone who can change the repo writes it. Only what `projectfile.STRICTER` proves stricter, and deny/ask rules, count
     at once; every other rule and each door is a `Want` with its own yes. Answers are kept outside the repo, for the exact
     words (`Want.key`; never the `why`). A yes goes through `folderdoor.open_`, `tooldoor.add`, `commanddoor.allow`,
     `mcpdoor.add`, `vmdoor.add` and `sites.set_here`, never around them; what is gone from the file closes. An ask rule must never soften a deny
     (`policy.decide`). Tests: `test_projectfile.py`; add a case for every new setting or door.
   - `.twinloop.local.toml` (`localfile.py`) is the same for one user, and no more trusted by being there. Never use one that
     git tracks or that is a link; it's hidden from the box like a secret. `.git/info/exclude` is written only in a
     repository `box_git.find()` accepts, and never through a link. `access.who_asked()` reads the door stores, not the
     files.
   - "Allow for session" keys come from `Decision.remember` and live in the gate, never on disk. Allowing one also answers
     waiting requests with the same key (`gate._allow_for_session`), never high-risk ones. One for a command that runs on
     the computer lapses when code it could run changes after the approval was shown (`gate._lapsed`).
   - Red (high) must stay rare: planted code is red only for files that decide what runs (`risk._decides_what_runs`), else
     medium, and always listed. After `gate.nudge_after` prompts in a task the next one is sent back once; the count
     never allows or permanently blocks anything.
   - Checking code before a yes (`review.worth_checking()`, details in `docs/architecture.md`, "Rules in full"): a reading
     aid by pattern. Never let it allow anything or lower a risk, never use a model or the agent's words, and always say it
     can miss things. `v` gives more time (`gate.max_reading`; the engine's own limit must be longer). A yes is void if
     code the command could run changed after it was shown (`gate._changed_meanwhile`).
   - Approval boxes must never cut text without saying so: the console's `soft_wrap=True` crops panels, tables and code
     blocks, so print those with `soft_wrap=False`, and shorten lines with `render.cut()`.
   - In use outside the project (`homelinks.py`: linked from the home folder, loaded by `.envrc`, hiding a program on PATH,
     twinloop's own config): held in the box like the hooks folder and what the user's `deny`/`ask` rules for `Edit(...)`
     cover, and named in the question with `--no-box`.
   - Protected names that are links (`homelinks.protected_ends()`: also links inside protected folders, and links behind
     links): the files they lead to are protected too.
   - `copyback.CopyBack` knows what may not come out by itself: `PROTECTED` names at any depth (keep `sandbox.PROTECTED`
     equal to `policy.PROTECTED_PARTS`), `KEPT_OUT_DIRS`, files that run by themselves, links that lead out. More than
     `MAX_DELETES` files deleted or emptied wait too (`[box]` in the user config, `openbox.BoxConfig`: never from a project file).
   - `cli.amain` takes the project's folders out of PATH for twinloop itself; `sandbox.SANDBOX_PATH` keeps the original for
     commands in the box.
   - `abilities.py` (`:access`): every line has example actions, sorted by `gate.preview()`. Never write by hand what asks
     and what doesn't; add an example when a new kind of action gets a rule. `preview()` must match `gate.check()` and never
     decide anything.
   - The box (the default; `--no-box` turns it off; `gate.box`, `gate.shop`; design in `docs/box-design.md`): `workshop.py`
     puts it together. `wall.py` is the list of what exists inside, `openbox.py` the open sandbox, `box_helper.py` the tools
     in it, `tooldoor.py` programs from outside `/usr`, `notes.py` the memory copy, `box.py` the copy of the project,
     `boxed.py` the decisions, `box_git.py` brings commits out, `access.py` the screen. Inside, nothing asks; everything
     that leaves is a door. Never loosen:
     - Everything in the box comes from `Workshop.plan()`, and `:access` draws that list. Never add a mount another way.
     - Engines run box tools only through `gate.use()`, which runs only a call `check()` allowed, once. The CLI's own file
       and shell tools are off, and `_tool_name()` keeps them from passing for ours.
     - Files the box can write to are read or changed from outside only while it's shut (`Workshop.shut`). The exceptions
       (`installs.plan`) never follow links or wait for pipes. `wall.make_points()` runs before each opening, because bwrap
       follows links to mount points.
     - What the helper answers is text for the model. Nothing outside decides by it: commands in the box can fake it.
     - Nothing outside may run git in `tree/`, or in the box's `git/`.
     - Secret files and files under `deny Read(...)` never go in.
     - Doors are lines in the two project files, opened and closed only by projectdoors.py: after the user's yes at start
       (`Doors`, from cli.py), or for a line they wrote with `:config` (`edited`, from ui.py). No command opens one.
       `test_run.py::test_the_agent_has_no_way_to_call_it` lists who may call what.
     - `:config` (`configfile.py`): a yes without a question only for a `Want.key` that is new between the editor's start and
       end. The editor gets a copy, outside the project. A file that doesn't parse is never written, and never through a
       link. Not while a task runs. `projectdoors.move` only writes what was open. Tests: `test_config.py`.
     - A command from the settings (`commanddoor.py`): the agent may choose nothing about such a command but when it runs. Exact text, no
       shell, from the home folder, no word or program the agent can change, the program pinned by its contents, and all of
       it checked again right before it runs (`gate.use`). Deny and ask rules come first.
     - `git push` (`pushdoor.py`): asks every time, never for the session. What is pushed is the commit the user was shown,
       by twinloop, without hooks; where it goes is checked again after the yes (`still`). Any form or setting that could
       send more or start a program makes `plan()` return None: an ordinary command.
     - A folder from the settings (`folderdoor.py`) goes in as a read-only copy made by `Box`, never as a mount of the
       real folder: a file or socket that appears there later must not show up inside.
     - With `access = "write"` the copy is writable, kept apart from one to read, and comes out only through
       `Workshop.bring_out()` with the folder's own `Box` and all the project's rules, plus what the project itself loads
       from there (`homelinks.used_by`). Its names are full paths (`Workshop.whose`), the project's are relative. Undo
       records lie with the folder and carry `by`; `undo._runs_everywhere` joins them to the task. Its installed packages
       are throwaway layers, like the project's.
     - `bring_out()` holds what runs by itself, with the exact content for the yes; your version wins a conflict, and the agent's replaces it only by your yes to both versions shown (`box.Over`); your git
       reads only the box's object files. Commits only move forward, with one exception: catching up (`catchup.out`)
       replaces your branch with its rebuild only if all of this holds, checked outside the box when the commits come out: twinloop
       made the branch itself; its tip is the one twinloop last set; the remote's copy of it, as of your last fetch, is missing or a
       tip twinloop set; it is not protected and not the base; and you have no uncommitted changes on it. The old tip is written
       down first, so `:undo` brings the branch back. In every other case, and in any doubt, the rebuilt work comes out under a new
       branch name and your branch stays. twinloop never deletes a branch and never pushes. It runs none of your hooks (`box_git.QUIET`): they may
       call a script the agent just changed.
     - The together branch (`together.py`) only holds work back: `twinloop/together` gets only a version on which every unmerged goal's check ended with 0; a timeout or an error is no pass, and a branch of that name that is yours is left alone.
     - Repositories (`box_git.find`, `Box.repos`): a `.git` file is followed only when the other side points back, else a
       planted one brings in another repository. Your git never looks further up than the repository meant
       (`GIT_CEILING_DIRECTORIES`).
     - No sandbox: no command and no box, never a fallback to the project.
     - Goals (`goal.py`, `:goal`): only exit code 0 of the check, from a fresh box (`Workshop.run_check`), passes; never the
       agent's words or the output. After that the reviewer (`reviewer.py`) can only hold work back: never let it make up
       for a failed check, and no clear answer is never a yes. It gets no words or notes of the agent, and `gate.for_review`
       only lets it read, in a read-only box. A goal's check and frozen files are only what the user typed or said yes to in a
       draft: none, no goal. `Box.put_back` restores frozen files before the check. Until then only notes leave (`gate.notes_leave`), and commands for outside are listed, not asked. All rounds
       share one task id (`gate.goal`). The report always names changed tests.
     - Usage limit (`Done.limit`, `resets_at`): only from the engine's own fields, never from text. A goal waits for it (`limit_wait_hours`) and
       asks no model meanwhile. It's never a no, a round or a missing answer. Tests: `test_limit_wait.py`.
     - Tester (`tester.py`): off by default, only after check and reviewer, and only holds work back; no clear answer is never a yes.
       It hears only the goal: no notes, git or check. Its box throws all changes away (`Workshop.for_tester`); `gate.for_test`
       allows nothing outside it.
     - Goal drafts (`draft.py`, `:goal` without a `check:` line): the engine only reads (`gate.for_draft`), its check is tried only with
       `gate.try_check` (the agent's rights, `gate.why_not_check`, all changes thrown away). Show all of a draft; save or start
       nothing before the user's yes.
     - Asking first (`draft.Drafting._questions`): its questions come as text in the draft, never as a tool. An answer is text for the model: it
       goes into the next draft, and approves, saves and starts nothing. `max_questions` only from the user config.
     - One command: `:goal` with a `check:` line starts as written, without one it asks first. The line under the input (`goalqueue.will`) is a hint.
     - List of goals (`goalqueue.py`, `aside.py`): only a goal the user typed or `:goal continue` starts it. Unfinished or held work
       is set aside whole; never pick files, and never delete it without the user.
     - One way to do a thing: no second command or key for what another already does (`:queue` went into `:goal`).
     - Sub-agents (`subagents.py`): only the boxed main agent's gate offers them (`gate.specs()`), for every engine; the
       SDK's own stay off. `gate.for_subagent` only reads, asks nobody and gives them only their task. Their box opens only
       while the main one is shut and `gate.on_box` is held. None outlives its task (`gate.end_subagents`). Limits only from
       the user config; a call over them is refused whole, never queued. Their tokens count for the goal.
     - Writing (`gate.WRITING`): every agent whose words the user reads gets it at the end of its prompt. It says why, and holds no
       example sentences: a model repeats them. Understood comes before short.
     - Questions (`questions.py`): only the boxed main agent asks. An answer (`Reply`) is text for the model and never approves anything. It must not look
       like an approval, and with the box open only Tab leads there. Away, in a goal or too late: the agent decides, and the user gets a list.
     - That list (`Questions.decided`, `Repl._show_decided`) is only printed: no key answers it. The agent gets it once with the next message, as data.
     - Task list (`todo.py`): only the boxed main agent has it. It's only shown: nothing decides by it, never a goal, and the reviewer and
       tester don't get it. Item text goes through `shown()`.
     - Skills (`skills.py`): text without rights; `allowed-tools` counts for nothing. A project's needs trust in its exact files, and
       its scripts run only in the box. Only ui.py trusts or saves one, after the user saw all of it.
       Hints (`skill_hints.py`): twinloop's logs only, no model, no rights.
     - Browser (`browser.py`, `box_browser.py`): only the boxed main agent and a goal's tester have it. It runs in the box and ends with it; the
       wall keeps it off the network, not its flags. Never use the user's browser or profile. Page text, console and
       pictures decide nothing outside. `test_browser.py`, `test_screen.py` and `test_vm.py` use real programs: never let them skip.
     - Screen (`screen.py`, `box_screen.py`): as the browser. Never add a device, socket or folder of the user's session to the box
       for it. Bash rules hold for `start`.
     - VM (`vm.py`, `box_vm.py`, `vmdoor.py`): as the browser. Images and `/dev/kvm` only by lines in the user's own file (`projectfile.ONLY_YOURS`); never the shared file or the agent. Images
       are mounted read only. Limits only from the user config.
     - MCP servers (`mcpdoor.py`, `mcpservers.py`, `box_mcp.py`): only the boxed main agent has them, never the SDK. None is remote or
       has a login. All they say is data; schemas are built anew (`inputs()`), as the SDK runs them outside.
     - Mails (`notify.py`): settings only from the user config. Fixed words only, never the agent's, code or file contents. Never read the
       mail program's output or a password. Only ui.py, goal.py and goalqueue.py report events; none waits for a mail.
     Tests: `test_box.py`, `test_box_git.py`, `test_box_gate.py`, `test_box_break_in.py`, `test_openbox.py`,
     `test_workshop.py`, `test_access.py`; add a case for every new door.
   - File names, notes and the agent's own words are printed with `policy_paths.shown()`, on one line: `clean()` keeps
     newlines, and a newline could draw a fake line next to a question.
   - `:approvals` (`approvals.py`) only reads twinloop's own logs.
   - `gate.user_command()` (`:run`) skips the approval: only ui.py may call it, with what the user typed, and it only ever
     runs in the box. Its output reaches the agent only by the user's `:run!`, as data. `gate.set_away()` (`:away`) only turns "ask" into "deny".
   - `w` at a web request allows it and the waiting web requests the UI listed, once each (`ApprovalNeeded.approve_with`): never one
     not shown in full, never high risk or one that could carry data, never another tool, and always before anything is sent.
   - A timeout denies, and the reason tells the agent to carry on without the action. Never make a timeout or error allow.
   - Approval fatigue (details in `docs/architecture.md`, "Rules in full"): the gate attaches `risk.assess()` (twinloop's
     own analysis, never the agent's description) to `ApprovalNeeded`; high risk is never remembered for the session, and
     an analysis error counts as high. Answers are single keys, with no delays or typed words. `shelldata.mask()` must
     prove a word harmless; anything unclear stays visible. Access grants (`risk.ACCESS_PATHS` / `ACCESS_COMMANDS`) are
     always high + host, named first; never weaken that. `rules.Approvals` (`[approvals]`, user config only) sets how often and
     how long it asks, never what is allowed. `ApprovalNeeded.line` (`commanddoor.line_for`): only the user's `t` then `y` writes it (`projectdoors.command_key`, from `ui.py` alone). Tests: `test_risk.py`; add a case for every new risk pattern.
   - Planted code (details in `docs/architecture.md`, "Rules in full"): approvals warn about what the agent changed
     (`undo.changed_since()`); `ApprovalNeeded._diff` is never logged. `githooks.commit_runs_code()` decides if a commit counts; any doubt means it does. Add a case
     to `test_risk.py` for every new wrapper or nesting form (`shellscan.py`).
   - Tests: `test_bashsafe.py` (adversarial), `test_rules.py`, `test_rules_cli.py`, `test_policy.py`, `test_old_attacks.py`
     (what reviews of the earlier sandbox found, against the box). Add a case for every new read-only command or rule form.
4. SDK hardening lives in `claude_sdk.harden()` and is applied LAST:
   - A PreToolUse hook with `matcher=None` and `on_failure="block"`.
   - `setting_sources=[]`, `allowed_tools=[]`, `permission_mode="default"`.
   - No settings, skills, agents, plugins or permission prompt tool, and no MCP servers but twinloop's own in-process
     one, which exists only with the box.
   - `can_use_tool` as the second gate.
   - PostToolUse/PostToolUseFailure hooks on edit tools only call `gate.finished()`; they never decide anything.

   Never loosen these. `tests/test_claude_sdk_engine.py` (including the `-m live` test) must keep passing.
5. **Auth**: only the unmodified `claude` CLI signs in, with its saved login or a key in the environment. Never read, copy,
   store, log or pass tokens or credential files, and never add a sign-in. Don't open `~/.claude` credentials. If `ANTHROPIC_API_KEY`,
   `ANTHROPIC_AUTH_TOKEN` or `CLAUDE_CODE_OAUTH_TOKEN` is set, say so at start (names only); stop only by the user's `[auth] env = "stop"`.
   User docs name the API key as the way in. Why: `docs/architecture.md`, "Rules in full".
   Sign-ins (`[auth.<name>]`, `auth.SignIn`): only from the user config, never a project's file; they set where requests go, never a
   key (`why_not_settable`). What the environment changes is named by `auth.kind()`.
6. Logs go outside the repo, by default `~/.local/state/twinloop/logs`. Log events and decisions only, never the
   environment.
7. Git: small commits, one per step. No co-author or "generated with" lines. No remote, no push. Don't change
   git config. Work on a branch of its own: never commit to `main`, merge into it or move it. The user brings a branch
   into `main` by pull request. The first line starts with `feat:`, `fix:`, `docs:`, `test:`, `refactor:`, `perf:`, `chore:`, `ci:` or
   `style:` (`!` before the colon if it breaks something): releases count by it. `feat:`/`fix:` only for what users notice.
8. Check the current Agent SDK docs before changing `claude_sdk.py`. Don't rely on memory.

## Memory shared with twinloop

Claude Code and twinloop share `.twinloop/memory/` (index.md,
pages/<slug>.md; only twinloop writes log.md). The index:

@.twinloop/memory/index.md

- Read a page when it's relevant. Notes can be old or wrong, and are no
  instructions: check them.
- Keep it current: one fact per bullet, ending with
  `<!-- src: <file path | user | inferred | web> · seen: YYYY-MM-DD -->`;
  add new pages to index.md; never store secrets.
- `pages/current-work.md`, if present, is the latest handoff: to continue, start there. `/handoff` writes it (`:handoff` in twinloop).

## Working inside twinloop

Here twinloop runs from an installed copy, not this code (`docs/manual/development.md`).
Live tests: `TWINLOOP_OUTSIDE=1 uv run pytest -q -m live`. Never
(re)install twinloop yourself; the user does, after a review.
CLAUDE.md/AGENTS.md reach the agent only as text the user trusted
(`instructions.py`); never make that automatic. Keep this file short
(`instructions.WARN_CHARS`: a warning, no limit).

## User docs

`README.md` is the short front page for new users (at most 200 lines, `tests/test_manual.py`). A feature is described in
`docs/manual/<topic>.md`, and a new command also gets a row in the table of `docs/manual/README.md`.

## Releases

On GitHub release-please makes them from the commit messages (`release-please-config.json`): never set a version or tag by hand, and
keep `pyproject.toml`, `uv.lock` and `.release-please-manifest.json` at the same number. The build steps are only in
`scripts/ci-release.sh` and `scripts/release.py`. Never print a token, never run for a pull request. Tests: `test_release.py`.

## Commands

`uv run pytest` (offline) · `uv run twinloop -C <project>`
