# Architecture: details

Moved out of `CLAUDE.md`, which has to stay short enough to reach the agent whole
(`instructions.MAX_CHARS`). Read the part you're about to change. The rules in `CLAUDE.md` count here too.

## The input box

`PromptInput` changes prompt_toolkit's default layout:
- It passes `show_frame=True` on every `prompt_async` call, because that
  method defaults it to False.
- The status line is inserted right under the box. `bottom_toolbar` would
  pin it to the bottom of the terminal.
- Completions are listed under the box, not as a floating menu.
- The input fits its text (`dont_extend_height`, `reserve_space_for_menu=0`).
- `erase_when_done` clears the box, and a compact `❯ task` echo replaces it.
- Vim-style: `editing_mode=VI`, `multiline=True`. Enter never submits:
  our eager bindings override prompt_toolkit's (vi navigation Enter and
  Esc+Enter both accept by default). Ctrl+S and `:w` send. `:` in normal
  mode opens a separate one-line command `Buffer` under the box; a command
  ends the prompt with `Cmd(text)` and keeps the draft for the next prompt.
  `PromptInput.commands_in_text = False`, so the Repl treats typed text as
  a task; `PlainInput` (True) still parses `:commands` from lines.

## While a task runs

- **While a task runs** the task box stays open (`read(kind="busy")`, only for
  inputs with `busy_box = True`): `Repl._type_along()` reads it next to the
  event loop. Live progress is `Renderer.live_rows()`, drawn by the box;
  without a box, rich `Live` draws the same rows. All output goes through
  `render._Screen`, which prints above an open box (`print_above`): never
  write to stdout another way during a run. The latest tool calls are held in
  `Renderer._held` (drawn by `live_rows()`) so repeats become one line with a
  count: every method that prints calls `flush()` first. An approval first calls
  `_take_keyboard()`: exactly one prompt owns the keyboard, and while the user
  is `composing()` only Tab hands it over, so typed text can't approve
  anything. Never weaken that. Every prompt passes `handle_sigint=False`, or
  prompt_toolkit removes our Ctrl+C handler. Ctrl+O closes the box and `read()` shows `viewer.Viewer` in its place. Output printed
  meanwhile waits in `_late`. If the read is cancelled (the task ended, a question comes), the next one opens the viewer again
  where you were, unless you left with Tab to answer. The Repl owns the queue of unread
  messages; the engine only reports `message_read`. Unread at `Done`:
  `take_queued()` runs them as the next task, or puts them back in the box
  after a cancel or error. Tests: `test_busy_input.py`, and
  `test_busy_terminal.py` (the real UI in a pseudo-terminal).

## Engines

- **Continuing** (`-c` / `--resume`): engines expose `conversation_id` and
  `resume(id)`. `session.run_task` logs `turn_end` with the conversation id.
  `transcript.py` rebuilds earlier turns from twinloop's OWN logs and never
  reads engine storage such as `~/.claude`. The SDK engine passes
  `resume=conversation_id` whenever it opens a client, so context also
  survives a CLI crash. Only `reset()` (`:new`) clears it.
- **Models**: every engine has `model` (None means engine default),
  `set_model()` (applies from the next task) and `list_models()`.
  `list_models()` returns a list of `ModelInfo` and must spend no usage. The
  UI's `:model` command and the `--model` flag both go through these. Per-engine
  defaults live in `config.py`, in `[engines.<name>] model = ...`.
  Each `task` log record has `requested_model`. Each `done` event has `model`,
  the concrete model that ran.
- **Events** (`events.py`): `text`, `tool_request`, `tool_result`,
  `approval_needed`, `usage`, `done`, `error`, plus `text_delta` (reply text
  as it is generated, display only: not logged, not in transcripts; the full
  `text` always follows) and `thinking_delta` (the same for thinking;
  `events.LIVE_ONLY`), and `message_read` (the model has a message sent with
  `Engine.add_message()` during the run; it must come before the reply to it).
  The CLI may confirm that only on the result, so the SDK engine reports it at
  the first `message_start` after the tool step, and sends `message_unread`
  before `Done` if the confirmation never came (the UI queues it again). The SDK engine sends such messages
  only at a tool step, with a uuid, and reads until a result covers them; if
  one may still be pending when the task ends (cancel, error), it closes the
  client so the CLI can't start a turn on its own. `usage` carries running token
  totals for the task plus context size/limit; engines that can't count
  tokens simply never send it. The SDK engine counts each API message once
  (by message id) and asks `get_context_usage()` once per model for the
  window size (token counting is not billed). The UI answers `approval_needed` with
  `ev.approve()` or `ev.deny()`.

## Adding an engine

- **Later, not built**: an own agent loop on the Claude API, and local-model
  adapters. The UI, policy and log must not change. To add one:
  1. Create `engines/<name>.py` implementing the Engine protocol. Use
     `engines/_stream.stream()` for the event stream.
  2. The engine executes its own tools. Call `await gate.check(id, tool,
     input, emit)` before EVERY tool runs, and run the tool only if the
     result is allowed. Call `gate.finished(id)` right after it ran or
     failed (it completes the undo record). Stop on `gate.limit_hit`.
     With the box, offer the tools in `gate.specs()` and run them only with
     `gate.use()`. Sub-agents come with that: they are runs of your engine with
     another gate (`box-design.md`, "Sub-agents"). `cancel()` must call `gate.deny_pending()`.
     Send `Usage` while the task runs, not only at the end: token limits go by it.
  3. Implement `add_message(id, text)` (give it to the model with the next
     tool results, then emit `MessageRead`; forget it at `Done`).
     Implement `compact(instructions)` (summarize the history, run no
     tools, end with one Done; `compaction.py` decides when).
     Implement `model`, `set_model()` and `list_models()`. Listing must not
     spend usage. Keep the conversation history across `run()` calls, and
     clear it in `reset()`. Release resources in `close()`.
  4. Register the engine in `make_engine()` and `ENGINES`. Users set its
     model with `[engines.<name>] model = ...`.
  5. Add a factory with a scripted backend to
     `tests/test_engine_contract.py::ENGINE_FACTORIES`, and make the contract
     pass.
  6. Auth: the Claude API needs an API key with pay-per-use billing. Never use
     subscription or OAuth tokens. The no-API-key preflight in `auth.py` is
     only for the `claude` engine.
