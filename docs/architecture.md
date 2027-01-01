# Architecture: details

Moved out of `CLAUDE.md`, which should stay short: all of it is in every task's prompt, and from
`instructions.WARN_CHARS` on twinloop warns about its length (it never cuts it). Read the part you're about to change. The rules in `CLAUDE.md` count here too.

## Parts

- **UI**: `ui.Repl` holds the loop and commands. `inputs.py` has `PromptInput` (prompt_toolkit, for terminals) and
  `PlainInput` (pipes and tests). The viewer (Ctrl+O) runs inside `PromptInput.read()` in place of the box.
- **Other runs** (`runs.py`) report their events to a `Run`, a tab in the viewer. A side conversation (`btw.py`) has one for all its questions.
- **Shared, outside engines**: the step limit is a checkpoint, and a yes gives as many steps again.

## The input box

`PromptInput` changes prompt_toolkit's default layout:
- It passes `show_frame=True` on every `prompt_async` call, because that
  method defaults it to False.
- The status line is inserted right under the box. `bottom_toolbar` would
  pin it to the bottom of the terminal.
- Completions are listed under the box, not as a floating menu. Their text has a color of its own (`STYLE`): prompt_toolkit's is black.
- **Wrapping** (`render.py`): on a terminal twinloop breaks paragraphs and its own lines between words (`_wrapped`, `Renderer.line`),
  because a terminal breaks a line anywhere. A file or a pipe gets each as one line. A code block in a reply (`_Code`) is the
  exception: no line breaks and nothing in front, so it copies as written; its background (`look.CODE`) reaches the edge with
  "erase to the end of the line" in place of spaces.
- The input fits its text (`dont_extend_height`, `reserve_space_for_menu=0`).
- `erase_when_done` clears the box, and `Renderer.user_message()` prints your message in its place.
- Vim-style: `editing_mode=VI`, `multiline=True`. Enter never submits:
  our eager bindings override prompt_toolkit's (vi navigation Enter and
  Esc+Enter both accept by default). Ctrl+S and `:w` send. `:` in normal
  mode opens a separate command `Buffer` under the box, as tall as its lines (Enter runs it, Ctrl+J is a new line,
  because a goal ends with a line `check:`); a command
  ends the prompt with `Cmd(text)` and keeps the draft for the next prompt.
  Its list (`SlashCompleter`) offers the commands, then the words a command knows (`inputs.SUBCOMMANDS`, a table
  only for typing: add a word there when a command learns one) and model names; Enter runs what is typed, only Tab
  takes from the list.
  `PromptInput.commands_in_text = False`, so the Repl treats typed text as
  a task; `PlainInput` (True) still parses `:commands` from lines.
- Room for the command line and its list (`tail.py`, `PromptInput._before_render`): at the bottom of the screen there are no rows
  for them, and a terminal that scrolls for them can't scroll back, which left empty rows under the box. So the box moves up
  over the output instead: before a render, `_lift_wanted()` works out how many rows are missing (`Tail.below` is the
  terminal's own answer about where the box begins, counted down with every row printed since; not known means none are
  free), the box is erased, the cursor goes up by that many rows, and prompt_toolkit draws from there. When the list closes,
  the prompt ends or output comes (`print_above`), `_back()` writes the covered rows again from `Tail`, which reads everything
  that goes to the terminal (`render._Screen.write`, and the box's own echo lines through `_print`) and counts rows as the
  terminal does. Output that comes while the list is open is under it until it closes. `Tail` forgets everything at what it
  can't follow (a code that moves the cursor, a tab, another width, a wide character near the edge, the editor, Ctrl+L), and
  with too few rows known nothing moves: the list opens as it used to, with the empty rows afterwards. A line the terminal
  broke is written back unbroken, so it still copies whole. Nothing decides by what `Tail` holds. Tests: `test_tail.py`,
  `test_list_room.py`.
- The box stays in the last rows (`PromptInput._drop_wanted`): the lines above the box about what the agent is doing take
  rows, and when they go and less output takes their place, the terminal can't scroll back: empty rows stayed under the
  box. So once the box has been in the last row of the screen (`_reached`), it is drawn so many rows lower than the output
  ends (`_lifted` below 0), and the free rows are between the output and the box, where the next output goes; before
  anything is printed, and when the box closes, the cursor goes back up to where the output ended. This needs to know
  where the box is: the terminal's answer (asked once per box) minus the rows written since it was asked (`Tail.count`;
  not used if the tail forgot in between), and after each drawing the height of the box if that is more (the terminal
  scrolled). The renderer is told the row where the box begins as drawn, or it would fill rows that aren't there and
  scroll. Another height: nothing is known until the next answer, and the box isn't moved. Ctrl+L starts anew.
- `@` (`mentions.py`): `Files` lists the project with `git ls-files` (its own call: no fsmonitor, no fetching, for a folder without
  a repository an empty one elsewhere, so `.gitignore` still counts), in a daemon thread, anew at each typed `@`. Secret files go by
  `secretfiles.py`, as for the box, and names through `shown()`. `FileCompleter` opens only for an `@` the user typed (`_at`), so
  a paste never opens it. The path replaces the `@`: the CLI attaches the file of an `@path` itself, past the gate.
  `CLAUDE_CODE_DISABLE_FILE_MENTIONS` turns that off, but only with the box (`test_options_hardened_against_loosening_extras`
  fixes the environment without one).
- Ctrl+V in the box ends the prompt with `Drop(clipboard=True)`, which goes the way of every drop to `Dropping.handle()` and from there to
  `Dropping.paste()`: the only caller of `pictures.from_clipboard()`. It checks the picture (`pictures.check()`), writes it with `drop.put_in()`
  as `paste-<n>.<kind>` among the copies and puts its path into the unsent text (`PromptInput.insert()`). No question is asked. Without a
  box there is no folder for copies, so it only says that it needs the box, and the clipboard isn't read.
- **Dropped files** (`drop.py`: parsing, looking, copying; `dropping.py`: the questions and `:drop`). The paste handler calls
  `drop.parse()`, which wants the whole paste to be existing paths (over SSH also likely ones that aren't here). `on_drop` gives the mention for files in the
  project; otherwise the box closes with a `Drop`, 0.15 s later because some terminals send files one by one. Whoever reads the box
  (`Repl.loop()`, `_type_along()`) gives it to `Dropping.handle()`. `look()` opens only folders; `bring_in()` reads, and only
  `Dropping._take()` calls it, after the yes; then the copy's path goes into the unsent text (`_put_copy()`). It walks by file descriptor with `O_NOFOLLOW` and checks that the top is the same inode as when you were asked.
- Questions about a drop use `read(kind="drop")`: eager bindings swallow every key and paste, and an answer counts only after Tab. If the box has to close
  for an approval or because the task ended, `again()` puts the `Drop` back, and the next box asks again. After Tab, `composing()` is true,
  so an approval can't take over between Tab and the answer.
- Copies are in `own/dropped-<pid>-<session>`, which `Workshop.plan()` always mounts read-only at `drop.INSIDE`. So a file can come or go while the box is
  open, without ending the agent's programs. Empty that folder, never delete it: an open box would keep the old one.
- Over SSH, `Upload` makes a private folder (its path needs no quotes, because an older `scp` has a shell on the server read it). `_arrived()`
  polls it, and `PromptInput.bring()` interrupts the box only when you aren't typing. When the
  connection drops or something ends twinloop (SIGHUP, SIGTERM), `Repl.on_hangup()` deletes the folder and the copies first. Only SIGKILL or a power cut
  leaves them, until the next start (`remove_old_uploads()`): the pid is in the name.

## Telling things apart

- `look.py` has the only backgrounds: your messages, queued ones, and what is selected. Each sets text and background, so it
  works on light and dark terminals, and is reverse video with `NO_COLOR`. Nothing else may print a background
  (`render.NO_BACKGROUND` takes them out of markdown), or a reply could pass for your message. Every one also has a word or mark.
- The viewer's header (`viewer.Screen.top()`) shows a `Run`: `title`, `state` and `task`. `Run.name` stays `sub-agent 2` (the gate
  and the log use it), `Run.label` is what its tab says. A task may be a model's text: it goes through `shown()`, and in a tab
  `│ [ ]` are replaced, so it can't draw a tab. `Runs.main` is the main agent's state, set by `Repl.run_one()`.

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
  prompt_toolkit removes our Ctrl+C handler. Ctrl+C in the task box ends the prompt (`INTERRUPT`, and `Repl.on_sigint(asked=True)` exits) only if
  `has_unsent()` is false or it is the second within `EXIT_AGAIN`; the first only sets `_exit_until`, which the status line shows and
  any other key clears (`_key_done`). While a task runs it always ends the prompt: there it cancels. With plain input the signal
  itself reaches `on_sigint()`, which asks in the same way for what the Repl knows of (attached files, the queue). Ctrl+O closes the box and `read()` shows `viewer.Viewer` in its place. Output printed
  meanwhile waits in `_late`. If the read is cancelled (the task ended, a question comes), the next one opens the viewer again
  where you were, unless you left with Tab to answer. The Repl owns the queue of unread
  messages; the engine only reports `message_read`. Unread at `Done`:
  `take_queued()` runs them as the next task, or puts them back in the box
  after a cancel or error. Tests: `test_busy_input.py`, and
  `test_busy_terminal.py` (the real UI in a pseudo-terminal).
- **One app session per prompt** (`PromptInput._own_session()`, for every prompt and the viewer). Cause of a freeze: prompt_toolkit
  keeps the running app in one slot of the `AppSession` that all prompts shared, and `set_app()` puts the old value back when an app ends. If
  prompt A ends while B, opened after it, still runs, the slot is empty. Then every `get_app()` in a redraw of B builds a
  `DummyApplication` with all vi bindings: at `refresh_interval=0.1` that took 100% CPU, and keys and engine events waited. In a session of
  its own a prompt can't clear another's slot. The session is a context variable, so it counts for the task that awaits the prompt. That
  task is the caller's (`read_line()`, `_type_along()`): a further one inside `read()` would let the prompt's `KeyboardInterrupt` out into
  the event loop, and a cancel before its first step would lose the draft.
- The keyboard itself (reader and raw mode) is still one per terminal, and prompt_toolkit puts back the old one in the same way. So prompts
  must not overlap: `Repl.read_line()` waits until a prompt it cancelled (an approval out of time) has closed, which takes up to a
  second if the terminal doesn't answer where the cursor is.

## Engines

- **The swap point** is `engines/base.py::Engine`: `run(task) -> AsyncIterator[Event]`, `cancel()`, `reset()` and `close()`.
  Tasks continue one conversation until `reset()`, which the `:new` command calls. The SDK engine's client is owned by one
  background task (`_session_main`), as the SDK docs recommend, and runs send requests to it through a queue. Model
  switches call `client.set_model()`, so the context is kept.
- `claude_sdk.py` is real, `fake.py` is scripted and used in tests. `_stream.py` turns a worker that emits events into the stream.
- **Continuing** (`-c` / `--resume`): engines expose `conversation_id` and
  `resume(id)`. `session.run_task` logs `turn_end` with the conversation id.
  `transcript.py` rebuilds earlier turns from twinloop's OWN logs and never
  reads engine storage such as `~/.claude`. The SDK engine passes
  `resume=conversation_id` whenever it opens a client, so context also
  survives a CLI crash. Only `reset()` (`:new`) clears it.
- **A conversation the engine no longer has** (`Done.lost`, `Repl._engine_lost_it`). `resume(id)` can't know whether the engine still has
  the conversation, and twinloop never looks into `~/.claude`. So the first task says it: it ends with `Done("error", lost=True)` and the
  engine took nothing of it. The Claude CLI ends at its start with a result that has `startup_failure_reason: resume_target_not_found`
  and the error `No conversation found with session ID: …`; the SDK raises that as a `ResultError` when the client opens, and
  `claude_sdk.conversation_gone()` reads only those two fields (no `Error` event is sent). The fake engine has `gone`, a set of ids.
  - `Repl.run_one` doesn't show that `Done`. It calls `engine.reset()` at once, before `run_task` writes its `turn_end`: that record then has
    no conversation id, so the try belongs to no conversation and the message is in the logs' conversations once. Then a `lost` record
    (`conversation_id`, `keep`: the ids of `ui.turns`, as a `rewind` record has them) and `run_task` again with the same task,
    task-list note and door news, and the record in front: `rewind.rebuilt(turns, LOST_FILES, lost=True)`, the same text as after a rewind
    with another first sentence, and the same limits (`MOST_TEXT`, `MOST_OUTPUT`).
  - `before_next` is set as after a rewind, with a third part `True`: if the second try fails, the next task carries the record again, now with
    the failed task in it (`_earlier()`), and it is dropped once a task ended without an error. A goal's next round (`goal_round`) has its own task in the record.
  - Only once per task and only when nothing is waiting in `before_next`: a new conversation that is "lost" is an ordinary error. Nothing else
    is reset: not the task list, the dragged files, the box or the goals, unlike `new_conversation()`.
  - `load_turns()` treats `lost` like a `rewind` record with `keep`, so `-c` and `:search` show the new conversation with the earlier tasks.
    No turns in the logs: one line says so, nothing is put in front, and the task runs in the new conversation.
- **Which conversation** (`transcript.named()`): the latest `Turn.at` (the time of its `turn_end` record, or now for a task of this run) and the
  first message in one line, at most 80 characters of it. `Repl.flush_transcript()` prints it under the printed conversation (`-c`, `--resume`,
  `:search continue`), and `restart.line()` has it, because the new copy prints no conversation. The rule above the conversation keeps the id.
- **A goal in a printed conversation**: the agent's last words aren't twinloop's verdict, so `transcript._walk` keeps the log's `goal_end`
  record on the goal's `Turn` (`ended`: reached, why, rounds, tokens, in known types) and `Renderer.goal_ended()` prints it under that
  task. The full report and the list of goals aren't printed again: `:goal` has the list. Tests: `test_goal.py`.
- **Searching** (`search.py`, `:search`): `ended_tasks()` in `transcript.py` gives the finished tasks of one log, for `load_turns()` and
  the search. The first record says which project a log is about, so others aren't read, and tool output is skipped before it's parsed.
  `to_read()` makes a `Run` of a conversation, which the Repl shows in a `viewer.Screen` of its own (`PromptInput.view()`), without this
  session's tabs. `Repl.adopt()` continues one, for `:search continue` and for `-c`/`--resume`. Links in the log folder are never followed.
- **Rewinding** (`rewind.py`, `:rewind`): `points()` are the user's messages in `ui.turns`. Each `task` record has a `turn` id, and a
  `turn_work` record says which undo records (task ids), commands on the computer (`gate.on_computer`) and notes belong to it.
  - Conversation: `Repl.new_conversation()`, then a `rewind` log record with the turns that are kept. `rebuilt()` makes a text of them (`record.body()`), and
    `run_one` puts it in front of the next task, again if that ends in an error. Its headings carry a random mark, so that old text
    can't pass for one. `load_turns()` follows the record, so `-c` and `:search` show the kept turns too; `unsent()` is for quitting before that task.
  - Files: `take_back()` undoes the tasks' records, newest first, inside one new undo record marked `rewind`, which `:undo` and `:diff` pass
    over. It holds copies of the undone records; `bring_again()` undoes it and puts them back. `plan()` says beforehand what both would do.
  - "Changed since": undo records hold a stamp (inode, times, size) of each file before (`was`) and after the run (`after`). A file goes
    back only while its stamp is the newest run's `after`, and past a run only if its `was` is the older run's `after`.
    What twinloop puts back gets a new stamp, so `undo._same()` renames the old one in all records.
  - `rewind_undone` marks a rewind that was taken back. `refused()` is asked before the questions and again after the yes.
- **Reviewing** (`:review`): `changes.read()` gets the changes, `split()` makes parts, `codereview.look()` runs the rounds with `Subagents.ask()`,
  the way in for twinloop's own work (same gate, box and limits as the agent's sub-agents, but a longer task).
  - git only lists names and prints stored objects (`ls-tree`, `ls-files`, `cat-file`), with `box_git.QUIET` and every protocol forbidden: a missing object of a
    partial clone would start the remote's program. Your files are read without following links, and the diffs are made with `difflib`.
  - A part has at most `room_for()` bytes, counted at two bytes per token. `_pieces()` cuts a long file inside a hunk, with the right line numbers.
  - Answers count only with a mark made up for that sub-agent: `FINDING <mark> {json}` and `REVIEWED <mark>: <how many>`, then `VERDICT <mark>: ...`. No clear end:
    that part is named as not reviewed, or that finding is counted as not checked.
  - A round in which every sub-agent failed ends it. `Review` is filled in as it goes, so stopping shows what is there.
  - `:review fix` sends the findings as another model's claims; the task you see names only their places.
- **Models**: every engine has `model` (None means engine default),
  `set_model()` (applies from the next task) and `list_models()`.
  `list_models()` returns a list of `ModelInfo` and must spend no usage. The
  UI's `:model` command and the `--model` flag both go through these. Per-engine
  defaults live in `config.py`, in `[engines.<name>] model = ...`.
  Each `task` log record has `requested_model`. Each `done` event has `model`,
  the concrete model that ran.
- **Pictures** (`pictures.py`) are files like any other: no engine gets a picture with a message, `run()` and `add_message()` take only
  text, and nothing of a picture is in the Repl's memory or in a log. A message names them by their paths (in the project, or a copy at
  `drop.INSIDE`: dragged in, `:drop`, or Ctrl+V).
  - `Repl._picture_note()` finds them with `pictures.named()`: words that end like a picture and that are files (`pictures.is_file()`,
    which only looks if they are there). The first such message of a conversation goes out with `pictures.NOTE` in front (look at
    them with Read), in `run_one()` and in `send_while_running()`. `_pictures_told` is reset by `:new`, a compaction and a rewind, and when
    the message that carried the note was never read (`_noted`, `MessageUnread`, `empty_queue()`). You see your message as you wrote it.
  - Read in the box (`box_helper.read()`) takes a file for a picture by its name, and `box_helper.picture()` then goes by its bytes:
    over `MAX_IMAGE` bytes or `MAX_SIDE` pixels, damaged, cut off or of another kind is an error with the reason, and nothing is sent to
    the model. A picture the service refuses would come along in every later request of the conversation. `pictures.check()` is the same
    function, for the clipboard. With `--no-box` the engine's own Read shows pictures, and twinloop checks nothing.
  - `:image` is in `ui.GONE`, which says what to use now.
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
  `ev.approve()` or `ev.deny()`, and `question` with `ev.answer(Reply(...))`, which can't approve anything (`questions.py`).

## The openai engine (`engines/openai.py`, `--engine openai`)

    cli.amain -> engines.at_start(): Settings.parse([engines.openai] of YOUR config), why_not_start(), the line for the start
    run(task) -> _work(): messages + the task -> _ask(): POST <base_url>/chat/completions (a stream) -> _Reply
              -> for each tool call: gate.check() -> gate.use() -> gate.finished() -> the answer as a `tool` message -> _ask() again

- **Its own agent loop**, written after "Adding an engine": the model's reply is read as a stream (`TextDelta` for each piece, then one
  `Text`), its tool calls run one after the other, and the results go back until a reply has no call. It has no tools of its own. What it
  offers is `gate.specs()`, and a call runs only with `gate.use()`, after `gate.check()` allowed it. A name that isn't offered and
  arguments that are no JSON object never reach the gate: the model is told, and `MOST_UNUSABLE` of them in a row end the task. So there
  are no web tools (those are the Claude CLI's), and without a box there is nothing to run: `why_not_start()` refuses `--no-box`. A side
  question's gate (`for_side()`) has no box and no tools, and works.
- **Settings** (`Settings`, `[engines.openai]`): `model`, `base_url`, `key_env`. Read by `cli.amain` from the user config only, through
  `engines.at_start()`, which every engine name passes (it returns nothing for the others). `projectfile.py` reads only `permissions` and
  `doors` of a project's file, so an `[engines]` table there is never looked at. A wrong value stops the start, and no message repeats a
  value that could be a key (`key_env`, an unknown setting, an address with a password). `http://` only for a host that is this computer
  by its form (`is_this_computer()`: nothing is looked up).
- **The key** is read in `_exchange()` alone, into a local name, for the `Authorization` header of the request being sent. `Settings`
  holds the variable's name. `has_key()` only asks whether it is set, for the start line and for the refusal without a key (allowed for
  an address on this computer). Every piece that comes back (an error's body, each line of a stream, the headers) has the key's value
  taken out in the same function, before the engine sees it. A key the provider cut in two between pieces isn't found. The box never has
  it: commands there start with an environment of twinloop's own (`sandbox.KEEP_ENV`). A command you approve for your computer
  (`TWINLOOP_OUTSIDE=1`) runs with your environment, as with every engine.
- **Requests** use the standard library (`http.client` in a thread, `_talk()` hands the pieces to the event loop), so there is no new
  package. Redirects are not followed. `cancel()` sets a flag, calls `gate.deny_pending()` and cancels what the task waits for (`_wait()`):
  the request, whose connection `_hang_up()` shuts, or the running tool. The calls of that reply that are left aren't looked at, and each
  still gets an answer in the conversation (`NOT_RUN_STOPPED`), since a provider refuses a conversation with a call that has none.
- **The conversation** is `_messages`, in this engine's memory only, and the system prompt (`gate.system_prompt()`, with `PREFACE` and
  `NO_WEB` for the main agent) is put in front at every request. `reset()` empties it. `resume(id)` for any other id than its own can only
  mark it as gone: the next task ends with `Done("error", lost=True)` and the Repl goes on from twinloop's logs, as above. So `-c`,
  `--resume`, `:restart` and `:search continue` always give the model the record (`record.py`, with its size limits), never the old messages.
- **Tokens**: after each request one `Usage` with the task's running totals, from the provider's `usage` (`stream_options.include_usage`).
  `prompt_tokens_details.cached_tokens` counts as read from the cache. Without numbers no `Usage` is sent, and the first `Done` after that
  says so in its `detail`, once for an engine (`NO_COUNTS`). `context_window` is known only if the provider's list of models tells it
  (`WINDOW_FIELDS`: `context_length` at OpenRouter, `context_window` at Groq, as far as known, both untried); it is asked once for an address (`_WINDOWS`).
- **Compaction** (found out 2026-12-30). `compaction.py` goes by the last `Usage`: `context_tokens` against `compact_at_tokens` (200,000),
  or against `compact_at` of the window if that is known. So for a model that takes fewer than 200,000 tokens at a provider that names no
  size, twinloop's compaction between tasks never starts by itself, unless the user lowers `[context] compact_at_tokens`. With a provider
  that sends no token counts it never starts either. When it runs, `compact()` sends the conversation with `SUMMARIZE` and no tools (a tool
  call in that reply is not looked at) and replaces `_messages` by twinloop's request and the model's summary; if it fails, nothing changes.
  The Claude CLI's own compaction in the middle of a task (`compact_window`) has no counterpart here: the engine never shortens a
  conversation by itself. One that no longer fits ends the task with an error that says so (`context_length_exceeded`, a 413, or a reply
  with `finish_reason: length`), and the messages stay.
- **Errors** (`refusal()`, `ProviderError`): one `Error`, then `Done("error")`; nothing is tried again inside a task. `Done.limit` is set only
  for the status 429, with `resets_at` from a numeric `Retry-After` header, so a goal waits as it does for Claude's limit. No text is read
  for it. `temporary` is for 408, 5xx and a failed connection. "No tool calls" goes by the error's `param`, or by its words when a request
  with tools got a 400, 404, 422 or 501. That is a guess, and it changes only the message.
- **Pictures** a tool answers with (`Answer.image`) follow the tool's message as a user message with an `image_url` part. A 400 for a
  conversation with pictures is tried once more with `NO_PICTURE` in their place; if that works they stay out, and later ones too.
- **Not tried with a real provider**: the box has no network. All of it was run against the scripted server in `tests/test_openai_engine.py`.

## The usage limit (`Done.limit`, `goal.py`)

- **What says so.** `Done.limit` and `Done.resets_at` (seconds since 1970) are the engine's. The SDK engine sets them in `_done_for()` from the SDK's own
  fields only: `hit_limit()` wants a failed result whose reply failed on `rate_limit` (`AssistantMessage.error`), or a 429 while the CLI's latest
  `RateLimitEvent` says `rejected`; `limit_reset()` takes `resets_at` of that event. The CLI reports changes only, so the latest `RateLimitInfo` is kept
  between runs. No text is read for either, also not the error text. `goal.py` and the UI only read the two fields.
- **The wait.** `GoalLoop._limit()` is called where a run ended at the limit: in `_work()` (the agent; the round goes on with `cut_off_prompt(limit=True)`)
  and in `_clear_answer()` (reviewer and tester, whose `Review`/`Test` carry both fields; it comes before "once more" and before the retries for a failed
  service, so it uses up neither). `_limit_plan()` decides: until `resets_at + LIMIT_MARGIN` if that is still ahead, else the next of `LIMIT_TRIES`; never
  past `limit_wait_hours` in all (`_limit_waited`), and a reset known to come later stops the goal at once (`LIMIT_LATE`; with 0 hours `LIMIT_HIT`).
  It sleeps in `ui.busy()`, so Ctrl+C works and nothing runs: no model is asked whether the limit is over.
- **Sub-agents.** `Subagents.on_limit` is set by the goal while it runs (`_sub_limit`). `_work()` there tries a sub-agent again when it returns True. All
  sub-agents share one wait (`_sub_wait`), which the goal cancels when it ends. Without a goal there is no hook, and the answer says the limit was hit.
- **Shown.** `GoalLoop.waits` is in the status line, `Renderer.done()` adds the line for an ordinary task, `Mailer.limit()` sends the event `limit` (a time
  made by `events.reset_time()`, or "see twinloop"). The log gets `goal_limit_wait`.
- **Clocks.** `goal.now`, `goal.sleep` and `goal.clock` are names of the module, so `test_limit_wait.py` turns them.

## Mails (`notify.py`, `:notify`)

- `NotifyConfig` is `[notify]` of the user config, read by `cli.py` only. `Repl.mail` is a `Mailer`, off unless `cli.py` sets one. `GoalLoop._report()`,
  `goalqueue.Run.run()` and `Repl.ask()` report events. None of these calls waits or raises: `add()` starts one background task, which
  gathers for `GATHER` seconds and sends one mail at a time. `Repl.close_mail()` sends the rest when twinloop ends.
- What gets in: `reason()` knows the sentences with which goal.py says why a goal stopped, and cuts what follows a `": "` (the agent's words, an error, a file name). An
  unknown one becomes "see twinloop", so a new sentence in goal.py needs a place in `REASONS`. The project's name and the goal go through `shown()`: no line breaks.
  The address is the program's last word, checked to be one plain address, so no header could add a recipient (never use `-t`).
- `program()` is looked at before each mail: not in the project or a folder open for writing, also by link, and no option that leads there
  (`commanddoor`'s checks). `deliver()` starts it in a session of its own, from `/`, with its output thrown away: a mail program's debug output can hold a password.
- `Waiting` is one approval: its timer starts when it's shown, anew at each `v`, and an answer takes back a mail that isn't out yet.
- A failure is one line (`Repl.mail_failed()`), kept for later while a question is on the screen.

## Skills: the hint after a task, and the diff in `:skill new`

The rest is in `docs/box-design.md`, "Skills".

- **The hint.** `Skills.run` notes each loaded skill in `in_task`. When `run_one` starts a `"task"`, it takes that list (`take_loaded()`), and `_door_news()` puts
  `skills.hint(names)` in front of the message, with the other news: the skills loaded in the task before, once, with no turn of its own. A goal's first round is a
  `"task"` with `ui.goal` set: the list is taken and dropped there, the `"goal_round"`s don't take it, so the first message after the goal names all that the goal
  loaded. `new_conversation()` empties it; a compaction or checkpoint leaves it for the next message. The hint is only words: it asks for a new version if an instruction
  was wrong, out of date or missing, and keeps the limit of one proposal for a task. A proposal goes the same way as any other.
- **The diff.** `_look_at_proposals()` asks `Skills.named(name)` for the skill the agent loads under that name (the one `find()` lets win; if none is usable, the first
  whose files can be read, and the line says it isn't used) and shows `Proposal.against()` before the whole text: lines and files added and removed (`compare()`, which
  also draws the diff for `:trust`). Other skills with the name are named with their folder, and that the diff isn't against them. All of it is in the rows that must be
  read to the end before there is a `y`, and `save()` is unchanged.

## Skills: hints from commands that come again (`skill_hints.py`, `:skill suggest`)

Without a model, and only from twinloop's own logs.

- **Reading.** `found(log_dir, project)` reads the newest log files (`MAX_FILES`, `MAX_BYTES`; `transcript._log_files`, so no links) whose first record is the
  `start` of this project, as `approvals.py` does. Counted are `tool_request` events named `Bash` after a `task` or `goal_round` record, without those whose
  `decision` says denied. Any other record that starts a run (it has `requested_model`: reviewer, tester, draft, cleanup, checkpoint) ends the counting until the
  next task. A goal's rounds are one task. Lines that can't be parsed are skipped.
- **Comparing.** `shape(command)` masks quoted text, splits at `&&`, `|`, `;` and keeps the program (its base name), plain words (subcommands) and option names;
  paths, numbers, hashes, values of options and of `NAME=` become `…` or `N`. The same shape twice in a row is one step. Every run of 2 to `MAX_STEPS` steps of
  a task is noted with the task's id in a set, so repeats in one task count once. A sequence counts from `MIN_TASKS` (3) tasks on, if at least two of its steps
  do more than look around or change text (`cores()`; `PLAIN`: `ls`, `cat`, `grep`, `sed`, `find` ...; `PLAIN_TWO`: `git status`, `git diff`, `git log` ...). A part of a longer sequence seen as often is dropped; at most `MAX_FOUND` are kept.
- **No hint** (`judged()`, which fills `Sequence.why`): a usable skill's text names every step (`covers()`: `cores()` of its lines and of text in backticks, a guess
  that can only keep a hint back), or `kept()` has your answer for it or for a sequence it is part of. `answered()` writes that list
  (`state_home()/skill-hints.json`, by project); only `ui.py` calls it, from `_proposal_answered()` after `y` or `n` in `:skill new`, for the sequence the
  proposal's task was hinted about (`Repl._proposed_for`, in memory) and those the proposal's text covers. A saved one counts only while a usable skill has that name.
- **The hint.** `run_one` asks `_sequence_hint()` only for a `"task"` without a goal, in the box, with skills, and when `gate.preview(Skill)` isn't a deny; it takes
  the first sequence without a `why` that wasn't hinted since twinloop started. `_door_news()` puts `for_the_agent()` with the other news. So the reviewer, tester,
  sub-agents and drafts, which have their own engines, never get it. It is text: nothing in `gate.py`, `policy.py` or `boxed.py` knows of it. The logs are read once
  for each start of twinloop; any error means no hint, and the task goes on.
- **`:skill suggest`** (`show_suggestions()`) reads again and prints each sequence, its tasks and its `why`. It starts no task and writes nothing.
- **Log text is data.** Commands are cut to `MAX_SHOWN` characters and `MAX_STEPS` for a sequence and go through `policy_paths.shown()`, on one line, before the
  agent or the screen gets them.

## Where the tokens and the time went (`usage.py`, `:usage`)

Without a model, only from twinloop's own logs, and it writes nothing.

- **Reading.** `read(log_dir, project, conversation)` reads every log file (`transcript._log_files`, so no links) whose first record is the `start` of this
  project, as `approvals.py` does, oldest first. Events other than `usage` aren't parsed (most of a log is tool output); lines that can't be parsed and numbers
  that are none (`_int()`) are skipped. `Repl.cmd_usage` runs it in a thread, since logs can be big, and is the only caller; it is one of the commands that work
  while a task runs (`_busy_command`).
- **Runs.** Every record with `requested_model` starts a run (`task`, `goal_round`, `goal_review`, `goal_test`, `goal_draft`, `compact`, `checkpoint`,
  `memory_lint`), and a `subagent` or `btw` record whose `data` has it starts that sub-agent's or side question's. A `usage` event is the run's total so far (`events.Usage`, `new`: without
  cached tokens that were only read), so only what it adds is counted, for the day of the run's start and for the latest task (not a draft or memory cleanup).
- **Days.** Tasks are `task` records outside a goal, with the time from there to their `turn_end`; goals are `goal` records, with the time to their `goal_end`.
  Both count for the day they began, in your time zone. No `usage` event that day: tokens "not recorded".
- **This conversation.** The tasks whose ids are `Turn.id` of `Repl.turns` (an old log without ids: the place in its file, as `transcript._walk` does), with
  all that ran until the next task, and the goals that began with one of them.
- **Goals.** First line, `why` and `rounds` and `tokens` from `goal_end`, minutes from the two `ts`. Who used the tokens is `goal_end["split"]`, which
  `GoalLoop` counts as it counts for your limits (`split`, `_who`; `_run_over()` books a finished run, `add_tokens()` the sub-agents' and, under `btw`, your side questions'), so its parts add up to
  `tokens`. The draft: `Drafting.tokens` goes through `_new_goal()` to `goalqueue.put()`, which logs it as `queue_add["draft"]` (0: you typed the goal), and
  `goal["id"]` names that place in the list; a continued goal (`again`) has draft 0. These three fields exist since `:usage`: without them the split or the
  draft is `None`, shown as "not recorded", never derived from other records and never 0. A goal without `goal_end` has no numbers at all.
- **Log text is data.** A goal's first line and its `why` are cut (`MAX_LINE`, `MAX_WHY`) and go through `policy_paths.shown()`, on one line. Text inside a
  record can't pass for a record: JSON escapes its quotes and line ends.

## A side question (`btw.py`, `:btw`)

    you: :btw <question> -> btw.ask() -> prompt(): the record, or what was added to it, and the question
         -> an engine of its own without tools -> show(): the answer with a bar, and its Run (a tab)

- **Next to the task.** `Repl._busy_command` calls `btw.ask()` while a task, a goal or a step of twinloop's own runs: it starts `_answer()` as
  a task of its own on the event loop and returns. Between two tasks `Repl.cmd_btw` does the same and then waits in `busy()` (the box
  stays open; Ctrl+C cancels `btw.wait()`, which stops that question and keeps the side conversation). Nothing of the main run is touched:
  another engine (`Repl.btw_engine`, made by the CLI), another gate, no `add_message()`, no word in `tell_next` or a task. The answer is
  printed through the same `Renderer` as everything else (so it goes above the box), once no question of twinloop's is on the screen
  (`Repl._answering`).
- **The record.** `record.py` holds what `:rewind` built before (`rewind.rebuilt()` now calls `record.body()`): the turns of `Repl.turns`
  as text, with the limits `MOST_TEXT` and `MOST_OUTPUT`, old outputs left out first and the user's messages last, and a random mark in
  every heading. `Repl.turns` is what twinloop logged (the running task's turn is in it, with its events so far), so nothing comes from an
  engine's storage. For the side conversation the speakers are renamed (`btw.WHO`: "the main agent", not "you"), and `state()` adds one
  sentence on whether the agent is working. `Side.seen` notes how many events of each turn the side conversation was told of; the next
  question gets only the rest (`record.body(seen=)`, `parts(turn, start)`), or the sentence that nothing was added. `seen` moves only when
  an answer came, so after a failed question the next one tells it again.
- **One side conversation.** `Repl.side` is a `btw.Side`: the engine (its own conversation holds the earlier questions and answers),
  `seen`, its `Run`, and the task that answers (`work`). `refused()`: a question while `work` runs. `:btw new` and
  `Repl.new_conversation()` (so `:new`, `:search continue`, `:rewind` and its undo) call `btw.end()`, which cancels `work` and closes the
  engine; `cli.amain` does it at the end (`Repl.end_side`). It is never resumed: `session.run_task(kind="btw")` writes no `turn_end`.
- **No tools.** `gate.for_side()` makes a gate without a box, with `no_tools`: `offers()` is false for everything, `specs()` is empty,
  `_judge()` denies every call and `_check()` returns that before the step limit could ask "keep going?". Its prompt is `SIDE_GUIDANCE`
  alone: no memory notes, no project instructions. The Claude engine passes `no_tools` to `harden()`: `tools=[]`, no MCP server (with and
  without a box), no notes of Claude Code's, and the hook still refuses whatever is called. Sub-agents can't serve: `Subagents` shuts the
  agent's box while they run.
- **The model.** Before each question `set_model(Repl.btw_model or the main engine's model)`: `[btw] model` (`limits.BtwConfig`, user
  config only), else what `:model` set.
- **The log.** `btw.SideLog` writes every record as type `btw` (`{"run", "what", "data"}`, like a sub-agent's): the question (`what: "btw"`,
  with `requested_model` and what the user typed, not the record), its events, the gate's decisions, and `over` when the side conversation
  ends. `transcript.py` and `approvals.py` read other types, so `-c`, `:search`, `:rewind` and `:approvals` never see it.
- **Tokens.** `_answer()` hands the new tokens of each `Usage` to `Repl.side_tokens()`, which adds them to a running goal
  (`GoalLoop.add_tokens(n, "btw")`: its limit, and `split["btw"]`, a key that exists only if there were some). `usage.py` counts `btw`
  records as it counts a sub-agent's, for the day and for the latest task, and shows a goal's "side questions" when its split has them.
- **Only the user.** `btw.ask()` is called from `ui.py` alone, with what was typed (`test_run.py::test_the_agent_has_no_way_to_call_it`,
  `test_btw.py::test_the_agent_cant_start_it`). No tool, gate or prompt names it.

## Restarting (`restart.py`, `:restart`)

For after a reinstall: twinloop ends as `:exit` ends it, and the new copy takes this process's place in the same conversation. Nothing is installed.

- **At start.** `cli.main()` calls `restart.at_start(sys.argv[0])` first: `PROGRAM` is the full path twinloop was started as (a bare name is looked up in
  `PATH` this once), `ENV` the environment then (`amain` changes `PATH` later). `amain` gives the `Repl` its options as words (`restart.options(args)`:
  the project as a full path, and what you set; never the task, `-c` or `--resume`).
- **The plan.** `Repl.command` calls `restart.command(ui, arg)`, the only way in. It refuses (`refused()`) while an approval or a question of the agent
  waits (`Repl._asked`, set around `ask()` and `question()`; `_answering` for twinloop's own), while a goal, the goals or a task run, and while something
  for your next message would be lost: text in the box (`PromptInput.draft()`), queued messages, dragged files, the output of `:run!`.
  `_busy_command` says the same reason while a task runs. Then the program: `why_not_program()` refuses a path in the project or in a folder opened to
  change (`folders()`, also through a link), and whatever `commanddoor._why_not_program` refuses (another owner, a folder others can write, a script
  started by the agent's program). Then `_try()` runs `<program> --help` with `ENV`: only if that ends with 0 within `TRY_SECONDS` is there a `Plan`
  (program, options, environment with `TWINLOOP_RESTARTED=1`, the folders). Until then nothing is closed, so a copy that can't start leaves this one as it was.
- **Which conversation.** `--resume=<engine.conversation_id>`. Nothing said yet: no option, a new one as before. After a `:rewind` with no message since,
  the conversation has no id: `--continue`, but only if `Repl.rewound_here()` says `-c` would find exactly this rewind (`rewind.unsent`), else it's refused.
- **Carrying it out.** `command()` returns True, `Repl.command` returns False, and the loop ends as after `:exit`: `amain`'s `finally` sends the mails,
  shuts the box and closes the log. Then `cli.main()` calls `restart.go()`, which looks at the program once more and calls `os.execve`: same process id,
  same terminal. If it comes back (the program changed hands, or `execve` failed), `main()` says why, puts `ENV` back (`as_at_start()`) and runs `amain`
  again with the plan's options: the old copy goes on in the conversation. Without a plan `go()` does nothing, which is why the agent can't use it.
- **The new copy.** `at_start()` takes `TWINLOOP_RESTARTED` out of the environment (`CAME_BACK`). `amain` then sets `Repl.restarted` (`restart.line()`) and
  drops the pending transcript: `loop()` prints one line in place of the conversation, which is on the screen already. An older copy without this ignores the mark.
- **What stays** is what is on disk, as after `:exit`: the stopped goal (`goal.json`), the list (`queue.json`), the box's files and what waits in them.
  `:model`, `:away` and dragged files don't. With `--no-box` it's the same, without those.

## Rules in full

`CLAUDE.md` has room only for what must hold. These are the full texts of rules that are shorter there, as they stood before they were shortened; the short
form in `CLAUDE.md` still binds, and nothing here loosens it.

- Checking code before a yes: `review.worth_checking()` picks the changed lines that could do harm. It's a reading aid by
  pattern: never let it allow anything or lower a risk, never use a model or the agent's words, and always say it can
  miss things. `undo.load_seen()` leaves out changes the user was shown before an earlier yes, across restarts. `v` gives
  more time (`gate.MAX_READING`; the engine's own limit must be longer). A yes is void if code the command could run
  changed after it was shown (`gate._changed_meanwhile`).

- Several web requests at once (`w`): for a WebFetch or WebSearch that isn't high risk and can't carry data
  (`gate._may_carry_data`: also an address `sites.host_of` doesn't take or with an `xn--` label, which needs the question that names its host), the gate offers the other such requests that wait (`ApprovalNeeded.others()`, from `gate._web`). The UI
  waits `ui.TOGETHER_WAIT`, lists each in full (`ui._web_line`), and `w` calls `approve_with(ids)` with exactly the listed ids:
  `gate._allow_together` answers those that still wait with a plain yes, once each, never for the session, and they count as one
  question for the nudge. Nothing is sent before the answer. Tests: `test_fewer_prompts.py`.
- Approval fatigue: the gate attaches `risk.assess()` (twinloop's own analysis, never the agent's description) to
  `ApprovalNeeded`; high risk is never remembered for the session, and an analysis error counts as high. Answers are
  single keys, with no delays or typed words. A Bash command that would
  ask and is `risk.too_long()` (several lines, > 4 chained, or nested: `risk.nested_commands()`) is denied with
  `gate.SPLIT_MESSAGE` without asking (`long_commands = "split"`, the default). `s` answers with `Answer(sandbox=True)`,
  and the gate returns a box result. Tests: `test_risk.py`; add a case for every new risk pattern. `shelldata.mask()`
  hides words that are certainly plain text (sed scripts, grep patterns, awk programs) from the path checks. It must
  prove a word harmless; anything unclear stays visible. Access grants (`risk.ACCESS_PATHS` / `ACCESS_COMMANDS`: SSH keys
  and config, sudoers, accounts, firewall, tunnels, remote desktop) are always high + host, named first; never weaken
  that.

- Planted code: the gate passes `undo.changed_since()` to `risk.assess(recent=...)` so approvals warn about it, and adds
  `ApprovalNeeded.changes` (summaries) and `_diff` (for `v`, never logged). `githooks.commit_runs_code()` decides if a
  commit counts; any doubt means it does. Shell parsing for nesting lives in `shellscan.py` (quote-aware); add a case to
  `test_risk.py` for every new wrapper or nesting form.

- Auth: twinloop has no sign-in. The unmodified `claude` CLI signs in, with a key or token in the environment or with the login it saved;
  `auth.preflight()` only looks at which variables are there (never a value), `auth.notice()` is the line for the start, and
  `[auth] env = "stop"` in the user config (`config.Config.on_env`) refuses to run with one. Never block the API key by default: it is
  the way Anthropic names for Agent SDK tools, and a product may not restrict a sign-in method of the CLI. Anthropic forbids third
  parties to offer claude.ai login or subscription limits in their products (Agent SDK overview, Legal and compliance; read
  2026-12-29), so the user docs name the API key as the way in and promise nothing about a subscription login. Never add a
  sign-in flow, and never read, store or pass a credential.
  What changes who signs in or where requests go is named at start by the form of its name (`auth.kind()`: a key, another address,
  another provider), because the CLI gets new variables with every version; `env = "stop"` stops for all of them.
  A named sign-in (`[auth.<name>]`, `auth.SignIn`, read only by `config.py` from the user config) sets such variables for the CLI
  for the projects it names (`auth.pick()`: the nearest folder, else the default, else none). `why_not_settable()` refuses
  everything that looks like a secret and everything but the CLI's routing variables. They reach the CLI through
  `make_engine(cli_env=)` and `harden()`, under twinloop's own variables. Never read `[auth]` from a project's file: whoever can
  change a repository could send the user's code elsewhere.

## A file both of you changed, and `[box]`

- `Box.bring_out()` never overwrites a file you changed since box and project last agreed (`base`): it is named in `Brought.conflicts`, and if both sides can
  be read also in `Brought.both`, as a `Held` with the agent's entry and yours. `Repl._answer_held()` (`:waiting`) shows `Box.diff()` (yours to the agent's) for
  each and asks. `y` sends `Over(theirs, yours)` as the approval: `bring_out()` takes the agent's version only if both entries are still those, with a backup
  for `:undo`; a plain entry (the yes for a held file) never does. `n` is `Box.discard()`: the box gets your version. Something that can't be read on your
  side, or a file you saved during the bring-out, stays a plain conflict.
- `Repl.fill_box()` tells the agent once for each such file (`_both_news`, sent by `_door_news()`): words only.
- What waits, for you to see: `Box._sort()` decides what is held, for `bring_out()` and for `Box.waits()`, which moves and notes nothing
  (`gate.waits()`, while the box is shut). `Repl.look_for_waiting()` uses it once at start; after that `_still_held`, `_still_both` and
  `_still_commits` come from each `empty_box()`. They feed the line before a task and the count in `toolbar()`, and decide nothing.
- `Held.batch` marks files held only for being among more than `max_deletes` deleted or emptied ones. `Repl._answer_many()` asks about
  those together; the yes still carries each file's entry, so `bring_out()` checks each. A file held for any other reason is never in it.
- `box_git.HOLDS` is the reason of a commit that holds a held file. After a no to that file `Repl._commits_without()` says the commit
  is stuck, and `_no_news` tells the agent once (`_door_news()`): words only.
- `openbox.BoxConfig` is `[box]` in the user config, parsed by `cli.amain` before the gate is made: `max_deletes` goes to every `Box` the gate makes
  (`gate._make_box`), the others become `openbox.Limits` for the `Workshop`. Nothing reads these from a project file.

## Protected branches (`protected.py`, `[git] protected`)

- The setting is a list of branch names under `[git]`, in `.twinloop.toml` and `.twinloop.local.toml`: a project's setting, since a
  branch belongs to one repository. The user config refuses `[git]` at start and in `:config` (`protected.not_for_all()`). `protected.parse()`
  reads one file's list (None: it doesn't say), `protected.Reader.now()` reads both and adds the names up into a `Protected`: `names`,
  `decided` (the line stands somewhere, also as `[]`), `where` and `errors`. No file can take a name of another away. A file that can't be
  read keeps what it last said in this run; a mistake in a project file makes
  `projectfile.parsed()` report the file as broken. The shared file's names are in `ProjectFile.stricter`, so the start names them; they
  are no `Want` and ask nothing.
- **Where it holds.** The gate makes a `Reader` for the project's two files. `gate._make_box()` hands `Reader.now` to each `Box` (a folder
  opened to change gets `Reader.elsewhere()`: its own two files). `Box._bring_repo()` calls it when commits come out, so it reads your real files, outside the box, at that moment, and passes
  `Protected.holds` to `box_git.bring_commits()`. There a branch whose name is protected is skipped before anything is packed, with
  `box_git.PROTECTED` as the reason in `waiting`: not moved and not made. A branch of yours that is a symbolic ref to a protected one is
  held too (`_leads_to`), and your HEAD is never moved to a protected branch. `holds()` compares names without case. If the reader fails,
  `Box._protected()` treats every branch as protected: doubt means no.
- **What is told.** The waiting line is shown after the task and in `:waiting` like every commit that waits, and reaches the agent
  through `_commit_news`. `gate.system_prompt()` adds `protected.prompt_section()` for the main agent and notes the names in
  `gate.protected_told`; `Repl._branch_news()` (part of `_door_news()`) sends `protected.news()` when the names differ from those. Words only.
- **The push question.** `gate._plan_push()` passes `holds` to `pushdoor.plan()`, which adds a line to `Push.about` and a high note when
  the branch pushed is protected. The push itself is as before. For every other command that asks, the gate adds a medium note when
  `protected.named_in()` finds a git command that names a protected branch: a reading aid that can miss, and never a decision.
- **`:access`.** `abilities.doors()` gets the names from `access.screen()`: a line under "Never" for the commits, and a push line whose
  place `gate.preview()` decides from a push to each name.
- **The reminder.** `protected.reminder()` gives the note for the agent while `decided` is false, your HEAD is on `default_branch()`
  (what `refs/remotes/<remote>/HEAD` names, else `main` or `master`) and `signs()` finds something: a workflow that names `pull_request`
  (or `merge_request` in `.gitlab-ci.yml`), release-please files, or other branches under `refs/remotes`. All of it is read as small text
  files, never through a link, and no program is started. `_branch_news()` adds it to every task. It asks nothing and changes nothing:
  the agent says it, and only a line in a file ends it.
- **Limits.** It holds for commits that come out of the box. With `--no-box`, and for a command on your computer (`TWINLOOP_OUTSIDE=1
  git merge ...`), the question you get is the protection. The reminder is not given when you are on another branch and the agent
  changes to the main one by itself.

## Settings in files (`configfile.py`, `:config`)

- What is open for a project is what its two files ask for and you said yes to: `.twinloop.toml` (shared) and `.twinloop.local.toml` (yours;
  the only one that may hold `images`, `kvm`, `without_tools`, a folder by path and a tool by path, because those name places on your computer).
  `projectfile.py` turns them into `Want`s, and `projectdoors.Doors` opens and closes through the door modules. The door stores in
  twinloop's state stay: they hold what a yes opened (where a named folder is, the pin of a command's program).
- Two ways to a yes, and no third. At start `projectdoors.Asker` asks for each `Want` without an answer. After `:config`, `projectdoors.edited()`
  takes a `Want.key` that is in the file now and wasn't before the editor opened as yours (`Yours`): `Repl.cmd_config` reads the keys, hands the
  editor a copy in a private folder (started in the home folder, so it loads nothing from the project), parses what comes back, writes it with
  `configfile.write` (never through a link) and only then calls `edited()`. A line that was there before, whoever wrote it, still asks at start.
- A text that doesn't parse is never written. `:config` waits while a task runs, like every command that changes something.
- `configfile.add()` (tomlkit, so comments stay) writes one entry: for `t` at a web page (`Repl._site_to_config`, with the answer recorded so
  the next start doesn't ask), for `t` at a command (below) and for `projectdoors.move()`.
- `t` at a command on your computer. The gate puts the line on the question (`ApprovalNeeded.line`, from `commanddoor.line_for`; none for a
  push, changed files or high risk), and can do no more: the event has no method that writes it. `Repl.ask` offers `t` only with a line;
  `Repl._confirm_line` shows the line and the file and reads one more key in the approval prompt, where only `y` counts. Then, if the
  question is still open, `Repl._line_to_config` calls `projectdoors.command_key()` (only `ui.py` may: `test_run.py`), which checks
  `line_for` again, writes the entry with `configfile.add`, pins the program with `commanddoor.allow` and records the yes under the same
  `Want.key` the file gives at start, so it counts exactly like a line written with `:config`. Only then is the question answered with a
  plain yes. A failure anywhere allows the command once and nothing more.
- `projectdoors.move()` runs once per project (`projectfile.moved`, in `config_moved.json`), from `cli.py` before `Doors.run()`: what was opened
  by command before this design is written into the local file with a yes each, and tools twinloop found that you took out become
  `without_tools`. It opens and closes nothing. After it, tools added "everywhere" and the old list of sites for all projects no longer count here.
- A command whose pinned program changed asks again at start (`projectdoors._command_again`); until then it's an ordinary command.
- `:config user` edits the user config in place; it's parsed to name a mistake, and applies from the next start.
- The old commands are in `ui.GONE` and only say where the line goes.

## Which names are secret (`secretfiles.py`, `secret_files`, `not_secret`)

- `is_secret_name()` is the one place that judges a name, and everything asks it: the box (`box.py`, also `:review` through
  `Box.hides` and what waits through `_why_held`), `@` (`mentions.py`), dropped files (`drop.Hidden`), opened folders and programs
  (`tooldoor.py`), skills, pushes and the risk notes, and `policy.py` with `--no-box`. Most of those have no rules at hand, so the
  two settings aren't passed along: `secretfiles.use()` sets them for the whole program (`_more`, `_less`), and
  `PermissionGate.rules` is a property whose setter calls it. So they follow every place that sets the gate's rules (the start,
  `:config`), and a gate made from another (`_for_reading` for sub-agents and reviewers, `for_notes`) carries the same lists.
  A test that sets them must take them back (`secretfiles.use()`), as `test_secret_names.py` does for each test.
- Order in `is_secret_name()`: your `secret_files` (secret, whatever else says), then templates and your `not_secret` (not
  secret), then `NAMES` and `SUFFIXES`. Entries are `fnmatch` patterns on the file name in small letters; `parse_rules` refuses a `/`.
- `Rules.merged` adds both lists up. In a project file (`projectfile._split`) `secret_files` is in the strict part and shown as
  "stricter"; each name of `not_secret` that isn't yours already is a `Want` of the kind `not_secret` (`RULE_KINDS`), asked and
  remembered like a looser setting, and `with_yes` adds only the names you said yes to.
- `why_not_search` and `_cannot_match` let a search of a "safe" file type through only while `secret_files` is empty: a name
  of yours can end in `.py`.
- In git: `hidden_files()` leaves out what `git ls-files` knows, so those files are in the box. `in_git()` is the other half of
  the same walk; `Box.in_git()` takes off what `secrets = "show"` and your deny rules for reading settle. `access.secrets_in_git`
  makes the line (`in_git_line`, `SHOWN` names and a count) for the project and each opened folder; `cli.amain` prints it after
  the box is filled, and `access.sections` lists every name.

## Limits that are settings (`limits.py`)

- `limits.numbers()` checks one table of the user config against `Number(name, default, low, high, whole)` and makes the one
  message for a wrong value: file, `[table] name = what was written`, what is allowed, the default. `UndoConfig` (`undo.py`),
  `DropConfig` (`drop.py`), `SearchConfig` (`limits.py`) and the two new fields of `SubagentConfig` go through it.
- Where the value lives: `undo.py` and `drop.py` are called from many places without any config at hand, so their module names
  (`undo.KEEP_DAYS`, `MAX_RUNS`, `MAX_BACKUP_BYTES`, `PROJECT_CAP`; `drop.MAX_FILES`, `MAX_SIZE`) are the values in use and
  `use(cfg)` sets them, once, in `cli.amain` (`limits.load(own, ...).use()`) before the gate is made. Messages read the same
  names (`undo.limits_text()`, `limits.gib()`), so they show what counts. A test that calls `use()` puts the old values back.
- `[search]`: only `ui.py` may import `search.py` (`test_search.py::test_the_agent_has_no_access`), so `SearchConfig` is in
  `limits.py`, the CLI hands it to the Repl (`search_limits`) and `cmd_search` calls `search.use()` before each search.
- `[subagents]`: `minutes` and `answer_chars` are fields of `SubagentConfig` and read from `self.cfg`, like its other limits.
- `[skills]`: `SkillsConfig` (`limits.py`; `hints`, a switch, checked there, and `hint_after_tasks` through `numbers()`). The CLI hands it
  to the Repl (`skill_config`), which is the only reader: with `hints` off `run_one` keeps no loaded skills for `skills.hint` and
  `_sequence_hint()` returns nothing (and marks no sequence as hinted); `hint_after_tasks` goes to `skill_hints.found(..., tasks)`, whose
  default is still `MIN_TASKS`. `show_suggestions()` lists the same either way and says that hints are off.
- `[btw]`: `BtwConfig` (`limits.py`; `model`, a name). The CLI uses it for the side engine and hands it to the Repl (`btw_model`), which sets
  the model before each side question.
- Only `config_path()` is read for these. A project file with such a table changes nothing and stops nothing: `projectfile.py`
  reads `[permissions]` and `[doors]` only. `:config user` checks them when you close the file (`Repl._user_rules`); they count
  from the next start.

## Rule names, and the file of a rule (`rules.py`)

A rule for a tool nobody knows never matches, so `deny = ["Bsh(git push*)"]` or `bash(...)` would look like a rule and do nothing.

- `rules.known_tool()` decides, exactly and with capitals: a name in `KNOWN_TOOLS` (`OWN_TOOLS`: the box tools and Browser, Screen, VM,
  Question, Todo, Skill, Subagents; `ENGINE_TOOLS`: what the SDK engine offers, and MultiEdit), or the form of an MCP name (`MCP_FORM`:
  `mcp`, `mcp_<server>`, `mcp_<server>_<tool>`, the server as `mcpdoor.NAME` takes it). The lists are written out in `rules.py`, which
  imports none of those modules; `test_rule_names.py` compares them with where the tools are made, so a new tool fails there until it's added.
- An MCP name is judged by its form only, never by which servers are set up: those differ by project and by person, and a shared file
  can hold a rule for a server only some have. A name of ours never begins with `mcp`, so the two can't be mixed up.
- `parse_rules()` raises `UnknownTool` (a `RulesError`) with the rule, its list, the file, a guess (the same name in another case, else
  the closest) and all known names. Every reader of rules goes through it: the user config at start and in `:config user`, and both project files.
- A project file with another mistake is left out with a warning (`ProjectFile.error`). With this one it has `stops` too, and
  `projectdoors.rules_for()` raises instead: leaving the file out would hide that the rule does nothing. `cli.amain` prints it
  (cleaned: the rule is text from a file others write) and ends with 2, before the box is filled. In `:config` such a file isn't saved, like any broken one.
- Each `Rule` carries `source`, the file it was read from. It isn't compared (two rules that read the same are equal) and decides nothing.
  `rules.rule_files()` gives (kind, rule, file) for the rules that count now: `:access` shows them in the box (`access.rules_from`) and
  without it (`rules.overview`). An `allow` rule of a project file is there only after your yes, with that file.

## Memory

- Plain .md files in `<project>/.twinloop/memory` (or outside, from `[memory]` in the user config only) and the user scope.
- `Store` snapshots memory around each task (`:memory undo`, log.md) and tracks a digest: that's how a change from outside
  twinloop is noticed.
- The system prompt is BOX_GUIDANCE (AGENT_GUIDANCE without a box) and `gate.prompt_sections`, such as the memory indexes.
- How the agent writes to you (`gate.WRITING`): the end of the prompt of every agent whose words you read (the main one with and
  without the box, a side question, a goal's draft; not the reviewer, the tester or a sub-agent). It describes the reader, who saw
  none of the work, and puts being understood before being short: whole sentences, one thought in each, no names from the work
  unless they are needed, the result first. It holds no example sentences, because a model repeats those. A goal's conclusion
  (`goal.CONCLUDE`) asks for the same. Tests: `test_fewer_prompts.py`.
- What twinloop tells the agent is written the way the agent should write to you, because a model takes over the style of what it
  reads. That is the system prompts in `gate.py`, what is sent back or refused there, what a goal says (`goal.py`), the memory
  guidance and the descriptions of twinloop's own tools. Each sentence holds one thought and is a whole sentence. The reason
  stands next to its rule. A long text has short headings, and a tool with many actions has one line for each action.
  `tests/test_plain_instructions.py` holds, for each text, the list of what it must say, and refuses a sentence with more than 35
  words, more than two colons or semicolons, or more than one pair of brackets. A message for a call that isn't done has a name
  in `gate.py` (`NO_BOX`, `NOT_ASKED` ...), so that the test sees it. Only labels stay written in place, such as "denied by user
  (...)" and "policy error: ...": the log holds them, `:approvals` shows them, and `approvals._answer` reads them by their first
  words, also in old logs.
- Staleness: source fingerprints, ageing, and notes that read like instructions.
- `memory_lint.py` runs cleanup only when `reasons()` finds work, with a throwaway engine.
  It shares the agent's box, so tasks, `:compact`, `:memory` and `:review` wait for it in `Repl._wait_lint()`: through `busy()`,
  so the box stays open and Ctrl+C stops the cleanup (it starts again later), never what was asked for.
- `memory_facts.py`: the cleanup can't run git, so `look_up()` asks `git cat-file` (through `box_git`) about each commit hash in
  trusted notes: exists, missing or unknown. "Missing" needs certainty; any doubt is unknown. The answers go into the
  cleanup's prompt, and `Facts.refuse` (the cleanup gate's `notes_check`) denies edits that claim more. It compares with the
  notes as the cleanup found them, so what they already said may stay. It only turns a yes into a no.
- Compaction: `compaction.py` and `Engine.compact()`; the Repl adds the memory checkpoint and the pins.
- A cleanup pass has `lint_steps` tool calls (`[memory]`, user config; 120). Out of them is not a failure: `memory_lint.run` returns how it ended,
  what it wrote is kept (`after_task`), `Repl._lint_stopped` says so with the notes left, and the pass starts again after the next task only if
  it changed something, `ui.LINT_ROUNDS` times at most in one run. The prompt tells it its steps and to write a page with one Write. One cleanup
  at a time: it works in the agent's box on one copy of the notes, and `index.md` and merges span pages.

## Memory pages that are in git

A project can commit `.twinloop/memory` (this one does). Then a page has two ways out of the box, and until 2026-12-30 they knew
nothing of each other.

**The file** (`notes.py`). `.twinloop` is never in the box's copy of the project (`box.NEVER_IN_TREE`). The box gets a copy of each
trusted memory folder instead, mounted at the folder's own path (`Workshop.plan`); `Notes.base` holds what the copy began with.
`Notes.bring_out()` runs while the box is shut, before each refresh and after each task. For every page that differs from `base`:

| The page | What happens | `Left.kind` |
|---|---|---|
| is the same as yours by now | nothing: both agree | |
| isn't `log.md` or a link, you didn't change it, and it passes `memory.write_problem` | written to your folder (`safe_write`) | |
| fails `write_problem` (16 KiB a page, 256 KiB a folder, looks like a key, a hidden name) | yours stays; the agent's version stays in the box | `fix` |
| was changed by you too, or is gone on your side | yours stays; the agent's version stays in the box | `yours` |
| was deleted or emptied by the agent, and you have it | yours stays until your yes | `gone` |
| is `log.md`, a link, in a folder that isn't trusted now, or memory updates are off | yours stays; the next refresh gives the box your version | `no` |
| is one of all pages, gone at once (`notes.EMPTY`) | nothing is deleted; one line; the next refresh gives the box your pages | `no` |

- `Notes.left` is what didn't come out, as of the last `bring_out()`, each with a one-line reason. The kinds in `notes.WAITS` are
  kept in `left.json` next to the copies (it moves with work that is set aside, `aside.PARTS`), and `Notes.refresh()` puts the
  agent's version of those pages back into the new copy, with the old `base`. So the page keeps waiting over a refresh and a
  restart, and the box's git doesn't see the agent's own commit undone. It ends when the page comes out, when both sides are
  the same, when you say no (`Notes.drop`: the box gets yours), or when your folder is gone or not trusted (nothing to wait next to).
- A yes (`Notes.say_yes`) holds both versions as `Notes.diff()` showed them. `bring_out()` uses it once, only if both are still
  those, and it only replaces "you changed it too" and "deleted or emptied": `write_problem`, links and `log.md` are checked as always.
- **The commit** (`box_git.py`). For git in the box the mounted copy is the page, so `git commit` there holds the agent's version.
  A commit with a changed page still moves your branch (`Box._is_note`): holding all commits of a task back for a note would cost
  more than it saves. Two cases wait (`Box._note_waits`, asked by `box_git._waiting_file`): a commit that deletes or empties a page
  you still have (`box_git.GONE`; it comes out after your yes to the page, as a commit with a held file does), and a commit that
  changes a page while the notes weren't in the box (`NOT_THERE`). Untrusted notes are never given to the box, so its git calls
  every page deleted, and `git commit -a` there would delete them all. The agent is told so once (`Repl._door_news`): words only.
- **When the two disagree** you are told, one line a page (`gate._notes_apart`, after every `empty_box()`). Before the commits move,
  `box_git.pages_in_commits()` reads the agent's newest commit (the branch its `HEAD` is on), the pages its new commits change,
  and every page in that commit. `Box.notes_apart()` compares those blobs with your files. Reported are only pages the new commits
  change, and pages in `Notes.left` whose version in the box an earlier commit holds: a page you changed and didn't commit is
  your business. The reason is the one from `Notes.left`; or that the agent changed the page again after its commit, which is an
  uncommitted change in your project. `gate.notes_refused` and `gate.notes_apart` are text: nothing decides by them.
- **A page over a size limit** that is committed: your branch gets the commit, your file stays (the checks are the only way
  out), and the line says both. git shows the page as changed until the agent shortens it or you take either version.
- **You changed the page meanwhile**: yours stays. `:waiting` shows the difference and asks, like a file both changed (`box.Over`).
- **The branch changes outside while the box is open**: your git rewrites or removes the pages, so they count as changed by you
  and stay. The agent's commits move the branch it worked on. `Box._bring_repo` used to note your new branch as "where you were"
  although the box hadn't followed, so the next `bring_commits()` took the box's branch for one the agent had changed to and
  moved your `HEAD` back without touching a file. Now that note stays as it was, and when nothing of the agent's is left
  behind the next refresh takes your git in again (`yours=""`), with your branch.
- **Where you see it** (`ui.py`): `_show_refused_notes()` after each bring-out, at most `NOTES_SHOWN` lines; `_answer_notes()` in
  `:waiting`, where a `fix` page has no yes; `Repl.waits` counts the pages; `_notes_news` tells the agent once per page and reason.
  A yes there runs between `Store.before_task()` and `_memory_after()`, so `:memory undo` has it and trust is kept.
- **The cleanup** (`Repl._after_cleanup`): `memory.tracked_pages()` asks git's index which of the pages it changed are tracked,
  and one line names them as uncommitted changes. Pages of the cleanup that didn't come out are named too. Nothing is committed.

What was lost before, and is reproduced in `tests/test_memory_in_git.py`: (1) a page over the limit, or one you changed too, stayed
yours on disk while your branch got the agent's version; the next refresh replaced the box's copy with yours, so the agent's
next `git commit -a` removed its own bullets. (2) After a branch change outside, the notes were no longer trusted, the next box
had only the empty mount point, and its git showed every page as deleted. Also found: a deleted page was deleted in your folder
without a question, so `git checkout` of an older branch in the box deleted every page of the project.

## Starting a goal: it asks first (`draft.py`, `questions.py`, `goalqueue.will`)

Principle 1 (`docs/principles.md`): only the user knows what they want and what isn't written down, so twinloop asks for that before the
building starts, when an answer costs nothing.

**What there was before (found 2027-01-01).**

- `:goal <text>` (`Repl.cmd_goal`) needed a line `check:`. Without one it refused (`goalqueue.NO_CHECK`), put the text back and named
  `:goal draft`. With one, `goalqueue.its_own()` read it, and `_new_goal()` started it or let it wait (`goalqueue.put`).
- `:goal draft <idea>` (`Repl._draft_goal`, `draft.Drafting`) was a second command. An engine with `gate.for_draft` (it only reads) wrote
  a goal as JSON: requirements, a check, files to freeze, and `questions` as plain strings, at most 5, with the advice "usually none". The
  questions were only printed under the draft. To answer, the user pressed `a` and typed one free text for all of them.
- In a task the `Question` tool (`questions.py`) asked one question with 2 to 4 choices and waited. Away, during a goal, or with no answer in
  time, nobody was asked: the agent was told to decide, and the question went on `Questions.unanswered`.
- `Repl._show_unanswered` printed that list after the task or goal: the question, its choices, why nobody answered. It had no numbers, and
  it didn't show what the agent chose, because nothing recorded that. A decision the agent made without calling the tool was in no list.

**How it works now.**

- **One command.** `cmd_goal` reads the text with `goalqueue.split()`. A `check:` line: as before, and `goalqueue.will()` says in one line
  that it is taken as written. No `check:` line: `Repl._ask_first()`, which is the old drafting. The word `draft` is no command: it warns
  where it went and puts `:goal <the rest>` back into the command line. Several goals in one command each need their own check, and so
  does a goal sent while something runs, because the asking needs the keyboard and a moment when nothing runs.
- **The line under the command line** (`inputs.goal_hint`, in `PromptInput._status`) is `goalqueue.will(text, short=True)` for what is typed
  so far: asks first, as written with the check it found, how many goals, or what is missing. It reads the text with the same functions
  as `cmd_goal` (`blocks`, `split`), and nothing starts or is decided by it. The important words come first, because the line is cut when
  the screen is narrow (for several complete goals in a command longer than its window, "line n of m · k goals" stays instead: there the place matters more), and `GOAL_COMMAND` leaves out the hint for Tab to make room. The box for tasks shows none: text there is a task.
- **The questions** come in the draft's JSON, `questions: [{question, choices}]`, checked by `questions.problem()` like a call of the tool
  (2 to 4 choices, plain text). They are not a tool, so the drafting engine keeps having none that could wait for a person.
  `Drafting._questions()` asks them one by one with `render.question()` and `Repl.read_answer()`: one digit picks, other text is the
  user's own answer, Enter alone leaves it to the agent, Ctrl+C or the end of input throws the draft away. Before the first one,
  `ui.when_free()` keeps the box open while the user types, so only Tab leads to a question, as in a task.
- **Rounds.** `answers_prompt()` sends the answers back, and the next draft may hold new questions (`FORM` says: only if an answer opened
  one). `Drafting.asked` counts them for the whole goal against `GoalConfig.max_questions` (`[goal]` in the user config, 20; 0 asks
  nothing). At the limit twinloop says so, and one more turn tells the engine to decide the rest (`NO_MORE`). `_asked_of` remembers which
  draft's questions were asked, so a failed reply never asks the same ones twice.
- **An answer approves nothing.** It is a string in the next prompt of an engine that can only read. The goal is saved and started only by
  the `y` to the whole draft, which shows the requirements, the check and "you answered" with each question and answer.
- **Later decisions.** `Question` has two more inputs, `chose` and `why`. With them the call asks nobody: `Questions._note()` records a
  `Decided` (question, choices, what was chosen, why, and `asked`: the reason nobody answered, or empty for "without asking"). A note
  for a question that nobody answered joins that entry (`_same()`). The tool's text (`ABOUT`) says when: whenever it chose something the
  user might have chosen differently. The list is the agent's own account, so it can miss things, and the manual says so.
- **The list** (`Repl._show_decided`): numbered, every word of the agent behind a bar (`render.words`), at most `MOST_DECISIONS`. It is
  printed with `render` only: no prompt, no key. `questions.listed()` builds the same list as data (`FOR_AGENT` before it), kept in
  `Repl._decisions_next` and put before the user's next message by `run_one`, once, for a task or a goal round. While the user is away the
  list waits for `:away off`. `:new` drops it.
- **A plain task** keeps the `Question` tool as it was. `gate.BOX_GUIDANCE` ("When a task gets big") tells the agent to say when a goal would
  serve better and to name `:goal`. It is a sentence in a reply: no tool starts a goal.

## Whose words are on the screen, and the result of a goal (`render.py`, `goal._report`)

**What was printed at the end, before this was built** (found by reading `goal._report`, `ui.py` and `render.py`):

| At the end of | The lines | Whose words |
|---|---|---|
| a task | `✓ completed  <model> · tokens` (`render.done`) | twinloop's |
| a task | what came out of the box and what was held back: `changed: …`, `commits: …`, what waits (`Repl.show_changes`, `empty_box`) | twinloop's, with file names the agent chose |
| a task | the open steps of the task list, doors used, the list of decisions | twinloop's lines, the agent's words behind a bar (`render.words`) |
| a goal | `✓ goal reached: the check passed · rounds · time · tokens`, or `■ goal not reached: <why>` | twinloop's. `<why>` can end with the agent's `STOP:` sentence, on one line |
| a goal | `check: <command>`, and its output **only when it failed** | yours, and the program's |
| a goal | the reviewer's summary, what the tester says it tried, its problems | a model's, behind a bar (`render.quote`) |
| a goal | pictures of the tester, `N files changed`, tests the agent touched, frozen files put back | twinloop's |
| a goal | `the agent's own conclusion:` | a model's, behind a bar (`render.quote`) |

**Where a model's words carried no mark.** The agent's reply (`render.text`), its running reply and its thinking in the live rows, a
reply printed again by `transcript()`, the draft of a goal shown before the yes (`draft._show`: goal and requirements), memory notes in
`:memory` and `:forget`, and the summary of the memory cleanup. A reply with the lines "✓ goal reached: the check passed" and
"12 files changed" looked like twinloop's own, apart from the colour. Tool output stood behind `⎿` on its first row only.

**The mark now** (`render.BAR`, `│ `): every screen line of a model's words carries it, and so does every line a program printed.
twinloop's own lines never start with it. So a line without it is twinloop's.

- **The reply** (`render.text`) is drawn by `_Marked`: the markdown is laid out for the width less the bar, and the bar goes before every
  row, also an empty one and one the layout broke. On a terminal twinloop breaks the lines itself, so no row is left to the terminal
  to wrap without a bar. Control characters were made visible before (`clean()`), so nothing in a reply can move the cursor back over the bar.
- **A code block** of a reply is the one exception, because you copy it: nothing stands in front of its lines, and long lines are left to
  the terminal to wrap, so a selection is the code as written. Its mark is its background (`look.CODE`, to the end of the row), which
  nothing of twinloop's has. `_Code` yields `CODE_ROW` before each such row, and `_Marked` leaves the bar out only for a row that
  starts with it and only where a background is drawn (`has_backgrounds`). Without colours, in a pipe or a file, and for code inside a
  list or a quote, code rows get the bar like all others.
- **Live rows** (`live_rows`): each row of the thinking and of the running reply starts with the piece `("detail", BAR)`.
- **Program output** (`_result_rows`, `output()`): every row behind `  │ `, a failed call's first row behind `✗ │ `, wrapped rows too
  (`_row`). twinloop's own line about an output (`  ⎿ … 97 earlier lines · :show`) has no bar. A tool call that doesn't fit one row goes
  on behind the bar (`_call_rows`): the rest of a command is the agent's text.
- **In reports** `quote()` (markdown, short) and `words()` (plain, all of it) draw the same bar, indented. The reviewer, the tester and
  sub-agents are tabs of the viewer, where every row of what they say, think and run is drawn behind `  │ ` (`viewer.Viewer.text`).
- **What has no bar although the agent chose it**: a name or a command inside one of twinloop's own sentences (`changed: a.py`,
  `⏺ Bash  ls`, `■ goal not reached: the agent needs you: …`, a fold's title). These go through `shown()`: one line, and it starts
  with twinloop's words. The frame of an approval box is drawn with `│` as well, as a closed box with a title.

**The result of a goal** (`goal._report`). The agent's conclusion stays, and real output stands beside it:

- **The check's output** is printed also when it passed: its last `CHECK_LINES` rows, the rest folded (`render.output`).
- **`show:` lines.** `goalqueue.split_all()` reads them beside `check:` and `freeze:`, several and in order, at most `MOST_SHOWN`;
  `usable_show()` refuses one that can't run in the box (`gate.why_not_check`, `TWINLOOP_OUTSIDE=`). They are kept with the goal
  (`Item.show`, `Saved.show`), beside the box, where the agent sees nothing: it can't add, change or remove one. A draft may propose
  them (`Draft.show`), and `_show()` prints them before the yes. `first_prompt` tells the agent which commands will run.
  Once the last check passed, `GoalLoop._run_shown()` runs each through `gate.try_check(..., kind="goal_show")`: a fresh box over the
  work, the agent's rights, no network, the check's time limit, and everything it writes thrown away. `_report_shown()` prints the
  command, its exit code and the output, folded. A failed one is said to have failed and changes nothing: the goal was reached by the
  check. A goal that isn't reached runs none. A plain task has none.
- **The tester.** `gate.use()` keeps a record of every call of a testing gate (`gate.ran`: tool, input, output, failed; at most
  `MAX_RAN` calls of `MAX_RAN_TEXT` characters, and a cut says so). `tester.run` puts it into `Test.ran`, and `_report_ran()` prints the
  first `RAN_SHOWN` commands and app steps with the end of their output, the rest as one fold, and counts the reads. None of it comes
  from the tester's words, which stand above it behind the bar.
- Nothing of this decides. Only exit code 0 of the check reaches a goal; the reviewer and the tester can only hold work back.

## What a goal made, and whether it is in main (`goalqueue.note_made`, `mainline.py`)

- **The note.** `Box._bring_repo()` calls `box_git.came_out()` after commits came out of the project's repository: for each branch
  twinloop moved, the commits that are new there (`rev-list` with your git and `QUIET`, leaving out what your other branches and your
  remotes had before; a commit two moved branches got counts for the one that has fewer), and the commits that waited. It reaches
  `gate.came_out` in `gate.empty_box()`. `Repl.empty_box()` hands it to `goalqueue.note_made()` with the goal's id: `kept` for a goal
  that stopped, else `Repl.made_by`, which `GoalLoop._report()` and `:goal out` set around the emptying. Without an id nothing is
  written, so a plain task is not noted. `Item.made` holds `{branch, old, new, commits, at}`; `branches.json` next to `queue.json`
  holds for each branch whether twinloop made it (no tip before, in a goal) and the tips it set (`MOST_TIPS`). Both lie next to the
  box, where no tool reaches. A commit that waited (`Item.waits`) is noted with its goal when a later task brings it out.
- **The base.** `[git] base` is read by `protected.Reader.base()` from the two project files, the local one first; `protected.base_of()`
  checks one value, and `not_for_all()` refuses it in the user config with the rest of `[git]`. `projectfile.parsed()` puts the shared
  file's value into `ProjectFile.stricter`, so the start names it: no `Want`. `mainline.base()` turns it into a commit by reading ref
  files as text (loose, then packed, never through a link): the named branch, else what `refs/remotes/origin/HEAD` names, else
  `origin/main` or `master`, else another remote's, else your own `main` or `master`. `fetched` is the time of `FETCH_HEAD`.
- **The replay** (`mainline.where()`). One `bwrap` with `wall.args`: `/usr`, your repository's `.git` folder read only, and an empty
  tmpfs `/twinloop-replay` that is git's object directory, with yours as an alternate. No network, no project files, no home. The
  script `REPLAY` runs `git merge-tree --write-tree --merge-base=<parent>` and `commit-tree` with `box_git.QUIET` as environment
  settings, so no hook, filter or fsmonitor of yours runs and nothing is written to your repository. For each chain (one branch, its goals in
  the order they came out) it first replays the whole segment of a goal at once: an empty result is `in main` (this finds a squash).
  Else commit by commit: empty ones are inside, the others are kept on the replayed tip for what follows. All empty: `in main`;
  none: `not merged`; some: `part`; a conflict: `can't tell`; a missing commit: `gone`. At most `MOST` commits and `SECONDS` seconds.
- **The list.** `goalqueue.look()` (from `Repl._show_goals`, in a thread) builds the chains and keeps the answer in `Item.where` under a
  key made of the base's commit and the goal's commits, so it runs again only when one of them changed. `_made_lines()` prints one
  line per branch. An error of the replay is shown as "twinloop can't tell: ..."; nothing is guessed. `said_merged()` (`:goal merged
  <n>`, only from `cmd_goal`) sets `Item.merged`, and again clears it. `put()` keeps finished goals for which `unmerged()` holds.
- **Limits.** What twinloop brought out is all it knows: a commit you made on the branch yourself is not the goal's. A merge
  commit inside a goal's commits is replayed as its change against its first parent. The repository of a folder opened to change
  and nested repositories are not noted.

## One branch per topic (`topics.py`)

- **What the agent is told.** `GoalLoop._rounds()` calls `topics.told(ui, id)` in a thread before the first message of a goal from the
  list, and `goal.first_prompt(..., topics=)` puts the text at its end. A goal that goes on after a stop is not told again.
  `topics.before()` runs `goalqueue.look()`, so "in main" is current, and takes every other goal for which `goalqueue.unmerged()` holds.
  For each of its branches that still exists, isn't protected and isn't `in main` it gives `Before(n, goal, branch, files)`.
  `mainline.files()` lists the files: `git diff-tree --name-only -z` of each commit against its first parent, in the replay's box
  (`mainline._argv` with the script `FILES`), so no hook runs and nothing is written. Without `bwrap` the text says that the files
  couldn't be listed. A project that is no git repository is told nothing.
- **The text** (`topics.text()`, constants in `topics.py`, held by `test_plain_instructions.py`). It names the goals (`MOST_BEFORE`,
  `MOST_FILES`, the first line cut at `LINE`, every name through `shown()`), the base from `mainline.base()` (a remote's branch "as of the
  user's last fetch", the user's own main branch, or "the commit you find" when there is none), and the rule: continue on that branch,
  or a new branch from the base. The user's words in the goal's text win, and then nothing is chosen. Else the agent chooses, in doubt
  continues, and notes it with the `Question` tool's `chose` and `why` (`questions.Questions._note`), which `Repl._show_decided()` prints.
  Without that tool (`gate.questions is None`) the text asks for the choice in the conclusion.
- **twinloop reads no words.** Neither the goal's text nor the agent's reply is parsed for "continues". The record `goal_topics` in
  the log holds what was told: the base and each goal's number and branch.
- **What `:goal` shows.** `topics.relation(items, item)` reads only `Item.made`: for each branch of the goal, the goal whose entry on
  the same branch has the latest `at` before this goal's first one there (at the same `at`, the one before it in the list). Its
  number in the list, or 0. `relation_line()` makes "continues N" or "on its own", with the branch names when they differ, and
  `goalqueue.show()` prints it above the branch lines.
- **What it doesn't do.** Nothing in `topics.py` moves a ref, starts a program, asks or approves. Which branch commits come out on is
  still decided by `box_git.bring_commits()` alone, so a protected branch is never moved or made.
- **Limits.** A goal that starts a new branch on top of an earlier goal's branch counts as on its own: only the same branch is a
  continuation. Whether a goal on its own really started at the base isn't checked. The agent can ignore the text: then `:goal` still
  shows what it did.

## Catching up (`catchup.py`, `[git] catch_up`, `:goal catch up`)

- **When.** `goalqueue.Run._goals()` calls `catchup.run(ui, agent=True)` before the first goal of a run, `Repl.run_one()` calls it
  before a plain task (without the agent's part), and `cmd_goal` for `:goal catch up` (`asked=True`). It does nothing while a goal is
  kept with work in the box (`_saved_goal`) or while `gate.left_over()` has anything, so never in the middle of a goal. It never
  fetches: the base is `mainline.base()`, and `goalqueue.look()` runs first, so "in main" is current.
- **Which branches** (`catchup.jobs`). Every branch with an entry in `Item.made` of a goal that isn't merged by your word and that
  twinloop didn't find in the base. The check is that of the last passed goal on it, with its frozen files.
- **The replay** (`catchup.rebuilt`, script `REBUILD`). The same `bwrap` as `mainline.where()`, with one difference: the object folder
  is a folder next to the box (`<box.dir>/catchup/<time>`, `mainline._argv(scratch=)`), so the result outlives the sandbox and is
  thrown away after the pass. All commits `base..tip` are replayed with `merge-tree` and `commit-tree`, with message, author,
  committer and dates kept, so the same input gives the same commits. First the whole range and each goal's run at once (a squash),
  then one by one: an empty one is left out (`E`), a made one is `L old new`, a conflict is `C`, a merge is `M`, a missing one `G`.
  Commits of a goal you called merged are skipped.
- **The check** (`Pass._check`). `catchup.checkout()` writes the rebuilt tree into the scratch folder, in the sandbox.
  `gate.check_rebuilt()` runs `Workshop.check_on(tree, command, seconds)`: `run_check()` on a copy of the `Box` whose tree is that
  folder, without git and without the agent's box. Only exit code 0 goes on.
- **The door** (`catchup.out`, through `gate.rebuilt_out` and `Box.replace_branch`, under the box's lock). The objects come in like
  every commit (`pack-objects` from the scratch objects, `index-pack --strict`, `QUIET`). `why_not_replaced()` gives the reason the
  branch must stay: `branches.json` doesn't say twinloop made it, its tip isn't the last tip noted there, it is protected or the
  base or a symbolic ref, a ref under `refs/remotes/*/<branch>` is not one of the noted tips, another worktree or a rebase uses it,
  you have uncommitted changes while on it, or replacing would place a file that needs your yes or change a submodule. Without a
  reason the branch is set with `update-ref <new> <old>`, or with `reset --keep` when you are on it, so your files follow. With
  one, the work becomes `refs/heads/<branch>-2` (`fresh_name`, never a protected or a taken name). An error on the way counts as
  doubt. The `undo.Backup` with `meta["git"]` (`catch_up`, the old and new tips, the notes as they were) is written before the
  ref moves. `undo_commits()` sets the branch back, and `catchup.unnote()` the notes.
- **The one exception.** This is the only place where a branch of yours moves other than forward. `box_git.bring_commits()` is
  unchanged: what the agent commits in the box still only moves branches forward.
- **The agent's part** (`Pass._to_agent`, `_take`). The task text is `catchup.task_text()` (held by `test_plain_instructions.py`).
  The agent builds `catch-up/<branch>` in the box. twinloop reads that branch from the box's objects and refuses it unless it
  stands on the base, holds no merge and none of the old commits, has a commit that is not empty with the same message for
  every commit the replay did not find in the base, in order, and has the frozen files as the base or the old branch has them.
  Then the same check and the same door. `gate.box_shut()` keeps the task's work from coming out by the usual way, and
  `gate.drop_box()` empties the box afterwards (`Pass.new_box`). After a refusal the goal is worked again (`again.py`, below).
  Where that isn't possible, the refusal stops the goals once (`Pass.stop`) and is noted, so it isn't tried again for the same
  base and tip until `:goal catch up`.
- **The notes** (`catchup.note_rebuilt`). Each `Item.made` entry of the branch gets the new commits and, after a new name, the new
  branch. An entry whose commits the replay found in the base gets `"in": <base>`, which `goalqueue.look()` reads as `in main`
  from then on. `branches.json` gets the new tip, `moved` for an old branch whose work has a new name, and `left` after `:undo`.
  `catchup.json` holds for each branch the base, the tip, the setting and what the last look found, so a look is not repeated and
  `:goal` can say "behind main, still fits" (`catchup.said`, `old_branches`).
- **The setting.** `protected.Reader.catch_up()` reads `[git] catch_up` like `base`: the local file first, `"always"` without a line.
  `projectfile.parsed()` shows it at the start, so it is no `Want`.
- **Limits.** The check runs on the tracked files of the rebuilt commit, without what your project ignores. `"needed"` calls a
  branch fitting when every commit replays, and runs no check for that. A branch without a finished goal that has a check is
  left alone. A merge commit on the branch always goes to the agent. Nested repositories and folders opened to change are not
  caught up.

## A goal worked again (`again.py`, `[goal] on_conflict`)

- **When.** `catchup.Pass._to_agent()` gave the branch to the agent and `_take()` refused its rebuild (or the agent ended with
  an error). With `on_conflict = "redo"` (`goal.GoalConfig`, the default) `again.goal()` then names the goal: the owner of the
  commit that didn't replay (`catchup._owner`), or, when all replayed and the check failed, the goal whose check that was
  (`Job.last`). No goal is named for a commit that is gone or no goal's, or a goal that never passed: then the branch is noted
  `STUCK` as before. The same after Ctrl+C.
- **The setting.** `"stop"`: `_to_agent()` returns before any task when a commit doesn't replay (`Rebuilt.stuck`), notes the
  branch and sets `Pass.stop`, so the goals don't go on. A check that fails after a clean replay still goes to the agent, but
  no goal is worked again. `Pass.on_conflict` is read from `ui.goal_config`, which `cli.py` fills from the user config alone.
  `[goal]` and `[git] on_conflict` in a project file are not read.
- **The goal** (`again.work`). A `goal.GoalLoop` with the item's text, check, `also` and `show`, and `loop.again` set to an
  `again.Again`. It has no `queued` id, so the list is not touched by the loop, no topics are told and the together test
  doesn't run. Four places in `goal.py` ask `self.again`: the first prompt gets `Again.told` (`again.text()`, held by
  `test_plain_instructions.py`) in place of the topics, `_run_check()` is `Again.checked()`, `_save()` writes no `goal.json`
  (nothing of it stays in the box), and `_report()` calls `Again.out()` instead of emptying the box.
- **The version from before.** It is the branch in your repository. The box's git is a copy of it, so `git show <commit>` works
  there, and the text names the goal's commits. twinloop writes nothing into the box for it.
- **The check of a round** (`Again.checked`, under `gate.box_shut()`). The branch `again/<branch>` is read from the box's git
  like `catch-up/<branch>` in `_take()`: it must stand on the base, hold no merge and none of the old commits, and have the
  frozen files as the base or the old tip has them (`catchup.info(frozen=)`). The commits of other work on the branch
  (`before`, `after`) must be there by message, at the start and at the end, and between them at least one commit that is not
  empty. Then `catchup.checkout()` and `gate._check_rebuilt(kind="again")` run the goal's check on the committed tree, and the
  check of the later work (`Job.check`) if there is later work and it is another command. Anything wrong comes back as a
  `Checked` without an exit code (`again.NOT_RUN`), so the loop counts it like a failed check. The frozen files are not put
  back in the box for this loop (`frozen=[]`): "yours" there would be the branch you are on.
- **The way out** (`Again.out`). Only if the box's branch is still at the commit that passed: `Pass._out(shut=True)`, so
  `catchup.out()`, `why_not_replaced()`, the `undo.Backup` and `note_rebuilt()` are those of every catching up. The goal's
  new commits go in as `extra`, the matched ones as `made`. `Item.again` (`again.note`) keeps the state, the reason, the base
  and the old tip. `before_notes()` and `unnote()` carry it, so `:undo` takes it back too. `Pass.new_box()` empties the box
  before the return, passed or not.
- **When it doesn't pass.** `Item.again` gets `failed` with the loop's reason, the branch is `STUCK` in `catchup.json` (not
  tried again for the same base and tip until `:goal catch up`), and `Pass.stop` carries the sentence that `Run._goals()`
  returns. `note_rebuilt()` clears a `failed` note once the branch is rebuilt.
- **What is shown.** `again.said()` gives the line under the goal in `goalqueue.show()`, and `GoalLoop._report()` prints
  `Again.named`. The log has `goal_again` and `goal_again_end`, and the check records carry `"again": true`.
- **Limits.** One goal is worked again in one pass of a branch: later goals on it are brought over by the same agent as
  commits, not opened as goals. Work the agent didn't commit is lost with the box. A redo that is interrupted by the end of
  twinloop leaves its work in the box like an interrupted task, without a note.

## The together branch (`together.py`, `[git] together`)

- **What.** When the unmerged goals are on more than one branch, `refs/heads/twinloop/together` is the base plus all of them, and
  it only ever holds a version on which every unmerged goal's check passed.
- **When.** `GoalLoop._rounds()` calls `_together()` after the goal's own check passed and before `_passed()`, which holds the
  reviewer and the tester. `together.refresh()` runs after `catchup.run()` at its three places: before a goal, before a plain
  task, and for `:goal catch up` (`asked=True`).
- **Which branches** (`together.parts`). Those of `catchup.jobs()`, without the base branch itself. In a goal also the branches
  whose commits wait in the box (`together.pending`: the box's refs against yours and against `git_seen`, without protected
  ones and `catch-up/...`). They are ordered by when the last unmerged goal on each finished, and the waiting ones come last.
- **The build** (`together.built`). For each branch `catchup.listed(base, tip)` and `catchup.rebuilt()` on the tip so far, in the
  sandbox of `mainline._argv` with a scratch object folder `<box.dir>/together/<time>`. In a goal the box's objects are mounted
  read only (`more`). A commit that changes nothing is left out, so a branch stacked on another adds only its own. If fewer
  than two branches add a commit, there is nothing to test (`NONE`).
- **The test** (`together._tested`). `catchup.checkout()` writes the tree, and `gate._check_rebuilt(kind="together")` runs
  `Workshop.check_on()` for each command of `together.checks()`: the checks of the passed unmerged goals on these branches in
  the order they finished, then the finishing goal's own, each distinct command once. It stops at the first that is not exit 0.
- **What comes of it.** `PASSED`: the goal goes on, and the scratch folder is kept. `FAILED` (an exit code) or `CLASH` on a branch
  of the finishing goal: `_rounds()` takes the failure path of a failed check with `together.told()` as the text (held by
  `test_plain_instructions.py`), so `Progress`, `rounds`, `max_rounds` and the limits count as ever. `HELD` (a check without an
  exit code, an exception, a merge or a gone commit, a clash between older branches, no check at all): `_together()` returns the
  reason and the goal stops like a failed one. `together.for_goal()` runs under `ui.busy`, so Ctrl+C stops it.
- **The door** (`together.out`, through `gate.together_out` and `Box.together_branch`, under the box's lock). In a goal it opens
  only in `_report()`, after `empty_box()` brought the goal's own commits out, and only if each branch is at the commit the
  version was built from (`together.bring`). The branch is made if there is none. It is replaced if it is at one of the tips in
  `together.json` and `catchup.why_not_replaced()` finds nothing. Else it is left alone, with no new name. Protection, a tip that
  isn't twinloop's and uncommitted changes are checked before any object comes in (`catchup.take_in`). The `undo.Backup` is
  written first, within the goal's own undo step, or a step of its own in `refresh()`.
- **The notes.** `together.json` next to the box: `tips` and `last` (a key over base, branches with tips and checks, the state, the
  reason, the checks that ran). `refresh()` does nothing while the key is the same, so a goal's version is not tested again after
  it came out. `together.said()` makes the lines for `:goal` from it and from the branches as they are now.
- **The setting.** `protected.Reader.together()` reads `[git] together` like `catch_up`: the local file first, `true` without a
  line. `projectfile.parsed()` shows it at the start, so it is no `Want`.
- **Limits.** The version holds committed work only, and the checks see tracked files only, as in catching up. The agent's own
  commit on `twinloop/together` in the box would come out like any commit, and the branch would then count as changed and be left
  alone. Outside a goal a failure is only noted. Nested repositories are not part of it.

## Several goals in one command (`goalqueue.blocks`, `Repl._new_goals`)

- **Reading.** `goalqueue.blocks()` cuts what follows `:goal` at every further line that starts with `:goal` (the whole word, at the start of
  the line). More than one part: `several()` reads each with `its_own()`, as a goal typed alone, and refuses all of them if one can't be
  worked on or starts with a word of `ONLY_ALONE` (`continue`, `drop` ...). No more than `MOST_AT_ONCE`.
- **The yes.** `show_several()` prints what was read. Between tasks `Repl._new_goals` asks once with an approval prompt (`y`, else none), because
  the first goal would start at once. While a task runs it asks nothing, since no key of the box you type in may answer: they only wait.
  `put_several()` is `put()` for each, with one line for all. Only ui.py calls these, with what you typed.
- **Refused text** goes back with `PromptInput.put_back_command()`: the next prompt opens the command line with it.
- **The command line** (`inputs.py`): its window is as high as `_cmd_rows()` allows (the screen less `CMD_LEAVES` rows, at least `CMD_ROWS` where
  the screen has them) and scrolls with the cursor. `_cmd_place()` gives the status line "line n of m · k goals"; `goal_starts()` and
  `CommandLexer` count and colour goals with the same pattern as `blocks()`. A paste there is normalised like one into the box, and one
  that starts with `:` replaces a lone `:`. `_echo_cmd()` prints one line for several goals, since the list follows.

## Which tests cover what

Tests that `CLAUDE.md` names itself aren't repeated here.

The offline suite runs up to 12 tests at once (`pytest-xdist`; `tests/conftest.py` decides how many), so a test must not mind others beside it:

- Programs: count them with `helpers.running()`, which leaves out what other workers started. A look through all of `/proc` sees theirs.
- Names that all share (a port, a socket in `/tmp`, an X display): let the system choose, or put the process id in.
- A program that ended can still be listed as a zombie on a busy computer. Look at its state, not only at whether `/proc/<pid>` is there.

A test that fails now and then in a full run and passes alone is found with load, not with more full runs: start 60 busy loops
(`for i in $(seq 60); do (timeout 240 python3 -c "while True: pass" &); done`) and run its file several times at once
(`pytest -n 12 --keep-duplicates tests/test_x.py tests/test_x.py tests/test_x.py`). The causes found that way on 2026-12-30, each made to fail first:

- **Keys typed between two input boxes** (`test_command_key.py::test_in_the_input_box_one_key_and_then_one_more`, and the tests of
  `test_busy_terminal.py` and `test_list_room.py` that type after a task). After "✓ completed" there is a moment without a box: the terminal
  itself shows the keys (`^[:q`) and Enter becomes a new line, so the command never runs. Wait with `t.box()` (`Term` in
  `test_busy_terminal.py`), which waits for the box under the nth "completed", not with `t.until("completed"); t.pump(0.5)`.
- **A scripted task with fixed times** (`test_list_room.py::test_output_that_comes_while_the_list_is_open`,
  `test_busy_terminal.py::test_progress_box_and_queued_message`). The task was over before a slow test looked. The fake engine's `WaitFor(path)`
  makes the task wait for the test (`t.go_on(n)`); for a state of the screen use `t.when()` and `t.quiet()`, never an assert right after `until()`.
- **Two readings of the clock** (`test_browser.py::test_only_a_picture_is_saved_and_not_too_many`): a fault in twinloop. A screenshot's name
  took the second and the nanoseconds from two readings, so the newest sorted as the oldest when the second turned, and was deleted.
- **The Screen tool told half** (`test_screen.py::test_a_window_shown_again_still_works`, the form, click and clipboard tests): faults in
  twinloop. "window gone" came without the program's end (`box_screen.closing` waits for it), a window that closed between two actions was
  never told (`Screen.last`), and right after sway died the answer was "the screen doesn't answer" (`Broken`, `Screen.ended`). In the tests,
  `closed()` takes the tool's own answer that tells the closing, and `drawn()` waits for a new window to be drawn.
- **Programs of another worker's closing box** (`test_screen.py::test_it_ends_with_the_box_and_leaves_nothing`): they have no parent for a
  moment, and `helpers.running()` counted them for every worker. It now reads from `/proc/<pid>/mountinfo` whose they are.
- **A fixed sleep for a program to start** (`test_ui.py::test_real_sigint_cancels_run_then_exits`): Ctrl+C came while Python still imported.
  It reads the output and waits for the approval.

Check such a fix by switching off what the test now waits for: it has to fail under load. The memory page `build-and-test` holds the same
causes. Memory pages changed during a goal come out of the box only when the goal ends, so until then a fresh copy shows the page from before.

| Part | Tests |
|---|---|
| Folded output, the Ctrl+O viewer | `test_folds.py`, `test_busy_terminal.py` |
| Your messages, the viewer's header, the selection | `test_look.py` (colors and attributes of the drawn cells) |
| Earlier conversations (`:search`) | `test_search.py` |
| Going back to a message (`:rewind`) | `test_rewind.py` |
| Continuing a conversation the engine no longer has: `-c`, `--resume`, `:search continue`, a restart, `:goal continue`; the record and its limits, the message once, nothing in the logs, what the Claude CLI reports; the line at start that names a conversation | `test_continue_lost.py` |
| Bugs in your changes (`:review`) | `test_review_command.py` |
| Other runs (tabs) | `test_runs.py` |
| Typing while a task runs | `test_busy_input.py`, `test_busy_terminal.py` |
| Ctrl+C at the prompt (an empty box exits at once; text, attached files or a message that came back: the first press only says how to exit, the second exits, another key or 3 seconds start over; Ctrl+D, `:q`, `:q!`, the command line and a running task as before; plain input) | `test_ctrl_c.py` |
| Room for the command line and its list at the bottom of the screen; the box stays in the last rows | `test_tail.py`, `test_list_room.py` |
| `@` in the input box | `test_mentions.py` |
| Pictures as files: from the project, from elsewhere and from the clipboard (Ctrl+V), several named in one message, the note to the agent, Read on a good one and on those the model can't take, `:image` typed now, `--no-box` | `test_picture_files.py` |
| Files dragged into the input box, `:drop`, uploads over SSH | `test_drop.py` (`scp` itself isn't run) |
| Reading with git | `test_git_reading.py` |
| The home folder with `--no-box` | `test_no_box_home.py` |
| Web and trusted sites | `test_sites.py` |
| Installs | `test_installs.py`, with a fake registry (`-m live`: the real ones) |
| Installs: fresh packages for a check | `test_fresh_packages.py` |
| Undo | `test_edit_undo.py`, `test_box.py`, `test_old_attacks.py` |
| The break-out hunt of 2027-01-01 (the agent attacks the box and the gate, area by area; every way that worked is a test that failed before it was closed): emptying files with whitespace, `:config` on a broken settings file, a `file://` or unknown-scheme push URL, a pipe in the box git refs, a symlinked refs folder (both in `branches()` and in the git mark), a non-numeric timeout; and stopped attempts across all seven areas. The attempts are listed in `docs/box-design.md`, "Break-out hunt of 2027-01-01" | `test_break_out.py` |
| Old `/tmp` folders of the box (`sandbox.clean_tmp`) | `test_tmp_cleanup.py` |
| Memory, and its exception in the rules | `test_memory.py` |
| Commits that notes name: the lookup, and cleanup edits that are refused | `test_memory_facts.py` |
| Memory pages that are in git: the file and the commit say the same or you are told which page differs and why (over the size limit, changed by you too, a branch changed outside, changed again after the commit); a refused page stays in the box, also over a restart, and is named after the task and in `:waiting`; nothing is deleted or emptied without your yes, an empty memory folder in the box deletes nothing, and a commit that deletes pages waits; a yes is only for the two versions shown and never passes `write_problem`; a cleanup names the pages in git it changed and commits nothing | `test_memory_in_git.py` |
| Checking code before a yes | `test_review.py` |
| Protected names that are links | `test_break_in.py` |
| `:access` | `test_abilities.py` |
| Commands on your computer without asking (`commands` in the settings) | `test_command_door.py` |
| `[approvals]` in the user config (questions before one goes back, chained commands, reading time), and the settings line a question names for a command that could be allowed | `test_approvals_config.py` |
| `t` and then `y` at a command on your computer write its `commands` line (what is written and where, nothing without `y`, no `t` for what can't be allowed, a line from elsewhere still asks), and `notify_seconds` under `[approvals]` | `test_command_key.py` |
| `:run`, and `:run!` (its output for the agent: only when you say so, once, as data, start and end of a long one) | `test_run.py` |
| `git push` | `test_push_door.py` |
| Folders to read (`folders`) | `test_folderdoor.py` |
| Folders to change (`access = "write"`) | `test_folder_write.py` |
| `:config`: what you wrote counts and nothing else, a broken file, links, the user config, images and KVM only in your own file, `t` writes the site, the one-time move, the old commands | `test_config.py` (`tests/config_help.py` writes a file as you would) |
| `secret_files` and `not_secret`: an added name is kept out and a removed one goes in, names and patterns, what a project file may add and what it asks for, each place the list holds (the box, `@`, dropped files, `:review`, sub-agents, reading and searching with `--no-box`), the line at start with one, many and no secret-looking file in git, and `:access` | `test_secret_names.py` |
| Limits as settings in the user config (`limits.py`): `[undo]` keep_days, keep_runs, run_gib, project_gib; `[drop]` max_files, max_gib; `[subagents]` minutes, answer_chars; `[search]` results, lines, line_chars. For each: the default, a changed value at work and read at start, a wrong value (the message, the stop at start), and that neither project file sets it | `test_limit_settings.py` |
| Rules for a tool twinloop doesn't know (a misspelt name, the wrong case, each kind of known name, MCP names by form, the message, the stop at start for each of the three files), and the file of each rule in `:access` | `test_rule_names.py` |
| Repositories inside the project | `test_box_repos.py` |
| Protected branches (`[git] protected`): the setting in each of the two project files and their sum, the user config that refuses it, a project file that can't remove a name, a commit that stays in the box, a branch never made or followed to, the attacks (the project file changed in the box, a rename, a branch made anew, symbolic refs on both sides, a link among the refs, a packed ref, upper and lower case, slash tricks), what `:waiting` and the agent are told, the push question, `:access`, and the reminder (each sign, none, another branch, every task, silent once a line is written) | `test_protected_branch.py` |
| `[box]` in the user config (deleted files that wait, memory, processes, disk), and a file both of you changed: the choice in `:waiting` | `test_box_limits.py` |
| What waits is said again before the next task and at start (`gate.waits()`, only a look), the count in the status line, one answer for many deleted files, `v` in `:waiting`, waiting commits and a no to a file they hold, a held file that is secret by name once it is yours | `test_waiting_reminder.py` |
| Goals and the reviewer | `test_goal.py`, `test_goal_limits.py`, `test_reviewer.py` |
| The tester | `test_tester.py` (also with the real Chromium and a real QEMU; fails without them) |
| Goal drafts | `test_goal_draft.py` |
| One way to start a goal, and it asks first: questions with choices, an own answer, a second round, none, `max_questions`, a goal with a check as written, several pasted, the line under the command line and the whole flow in a real terminal, `:goal draft` gone, an answer approves nothing, the numbered list of decisions (noted without a question, after an unanswered one), that it waits for nothing, the list reaching the agent with the next message, the sentence about `:goal` in the instructions | `test_ask_first.py` |
| The mark on a model's words (a reply that imitates twinloop's lines, the running reply and thinking, a copied code block, twinloop's own lines without it, once in a real terminal), the passed check's output, `show:` lines (real output, a failed one, one that changes the project or reaches outside, the building agent can't change them, a draft's), the tester's commands with their output, long output folded | `test_result.py` |
| A goal waits for the usage limit (agent, reviewer, tester, sub-agents; the setting, Ctrl+C, the mail, what the SDK engine reads) | `test_limit_wait.py` |
| The list of goals (`:goal` starts or waits, `continue`, `aside`, `move`, `remove`; `:queue` is gone) | `test_goal_queue.py` |
| What a goal made and where it is: the note for commits on one branch and on two, none, a plain task, a branch twinloop made and one of yours, every tip, a commit that waited, a damaged note; `[git] base` in each file, yours winning, wrong values, the user config refusing it, origin's main branch, no remote, read as text; the replay after a rebase and a squash, not merged, a part, changed work, gone commits, no hook and nothing changed; what `:goal` shows, `:goal merged`, that the agent can do neither | `test_goal_commits.py` |
| One branch per topic: what the agent is told at a goal's start (the unmerged goals before it with first line, branch and files, none for a first goal, merged ones and gone branches left out, many files, hostile names, nothing changed in your repository), a goal that continues, a goal on its own, two branches, your words in the goal's text, that the list goes by the branch and never by words, the note on the list of decisions, a base on another remote, a project without a remote or without a main branch, no repository, protected branches | `test_goal_topics.py` |
| Catching up: a base that did not move, someone else's work in it, a part or all merged, a squash, two branches, a rebuild without a model and its check, a conflict and a failed check that go to the agent, a branch replaced and `:undo` of it, each reason for a new name, the note on the forced push, `catch_up` with both values, a wrong one and the own file winning, `:goal catch up`, a goal that runs during the merge, the notes after a rebuild, what `:goal` shows, no hook of yours, and the attacks (work called merged that isn't, a rebuild without a commit or with empty ones, onto a protected branch, a branch named like yours, a branch you or someone else added to) | `test_catching_up.py` |
| A goal worked again: a conflict the agent resolves (nothing is worked again), a goal that is worked again and passes, the version from before readable in the box, before a goal, the check on committed files only, a failed check after a clean replay, other goals' commits around it, one that doesn't pass (the list stops, the branch, files and notes as before), trying again, no progress, the reviewer's no, each version that is not what it must be, a branch you committed on meanwhile, `:undo`, `on_conflict` with both values, a wrong one and a project file that tries, what `:goal` and the report show | `test_goal_again.py` |
| The together branch: two branches that pass together and the branch that comes out, no model and before the reviewer, two that fail together and the agent's round, a failure counted like a failed check, two that don't replay and the goal that moves, one branch only, an old branch named, the checks of two goals each once, the first failure stops it, the order, nothing else leaving the throwaway box, a goal whose own check failed, a timeout and an error, after catching up and `:undo`, after you merged it (also as one commit), a branch you committed on or made, a protected name, `together` with both values, a wrong one and the own file winning, what `:goal` shows | `test_goals_together.py` |
| Several goals in one command, and the command line that holds them | `test_goals_at_once.py` |
| Mails, `:notify` | `test_notify.py` (with a fake mail program) |
| Sub-agents | `test_subagents.py` |
| Questions of the agent | `test_questions.py` |
| The agent's task list, `:todo` | `test_todo.py` |
| Skills, `:skill`: the format, trust, no rights, proposals, the hint after a task, the diff in `:skill new` | `test_skills.py` |
| `:usage`: a goal's numbers and who used its tokens (also from a real goal with a reviewer, a tester, sub-agents and a draft), days, this conversation, another project's logs, old logs without the new records, hostile log text, damaged lines, that it only reads twinloop's logs and writes nothing | `test_usage.py` |
| Signing in: a key, another address or provider in the environment is used and named at start without its value, `[auth] env = "stop"` stops, named sign-ins (`[auth.<name>]`: what they may set, which one counts, never from a project's file, under twinloop's own variables) | `test_auth.py`, `test_ui.py`, `test_claude_sdk_engine.py` |
| Releases from CI (`scripts/release.py`, `scripts/ci-release.sh`, the CI files of GitHub, Forgejo and GitLab, `release-please-config.json`): on GitHub release-please before the build and one version in three files, the tag and the version, the list of changes, what each forge is sent (a stand-in server), a second run, a dry run, the token in no output | `test_release.py` |
| The tests a pull request runs on GitHub (`.github/workflows/test.yml`, `scripts/ci-test.sh`, `tests/ci-files.txt`): every test file is in the list, to run or left out with a reason; the script runs the files that need nothing and takes no way to pick or skip tests; the workflow has no secret and only reads | `tests/test_ci_tests.py` |
| `:btw`: a question during a task that goes on undisturbed (also when the task ends first, and with Ctrl+C), the record it gets and its size limits, three questions in one side conversation, `:btw new`, no tools (the gate, the Claude engine's options, a scripted CLI that tries), nothing in the main conversation or its log records, the refusal, what ends it, the tab, the model and `[btw]`, the tokens in `:usage` and toward a goal's limit | `test_btw.py` |
| `:restart`: each refusal (a real task, a real approval), the exact program, options and environment (execve is replaced), a program the agent can change or that changed hands, a copy that can't start, the conversation through `cli.amain` with and without a box, after a rewind, the box and the goals on disk | `test_restart.py` |
| `[skills]` in the user config: `hints` (both hints with the switch on and off, skills still listed and loaded), `hint_after_tasks` (what is found and hinted), `:skill suggest` with hints off, a wrong value (the message, the stop at start, `:config user`), and that neither project file sets them | `test_skill_settings.py` |
| Hints from commands that come again, `:skill suggest`: 3 tasks, one project, the comparison, one hint, covered or refused, hostile log text, no rights, only twinloop's logs | `test_skill_hints.py` |
| The browser | `test_browser.py` (the real Chromium; fails without it) |
| The screen | `test_screen.py` (a real sway, Xwayland, foot and zenity; fails without them) |
| Virtual machines, their images and KVM | `test_vm.py` (a real QEMU with a tiny system from `tests/tiny_vm`, made with gcc; fails without them) |
| MCP servers in the box, `:mcp`, what a project asks for | `test_mcp.py` (a small server made by the test, run with `python3`) |
| Plain text in commands (`shelldata.mask()`) | `test_shelldata.py` |
| The openai engine: a task with text and tool calls through the gate, a denied call, calls that can't run, cancel (a reply, an approval, a command in the box), streaming and the tokens (also none), three tasks in one conversation, a lost one and `-c`, compaction and a conversation that no longer fits, the settings with their defaults and wrong values, a project file that sets them, the key (no log, no event, not in the box, a provider that says it back), `--no-box`, each error of the provider, the limit never from text, `:model`, a side question, the reviewer and sub-agents | `test_openai_engine.py` (a scripted server on this computer, made by the test; no network) |

## Adding an engine

- **Built this way**: `engines/openai.py`, for providers with an OpenAI-compatible chat API and local models. **Later, not built**: an
  own agent loop on the Claude API. The UI, policy and log must not change. To add one:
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
     A picture is a file the task names: an engine gets only text, and its Read tool shows the picture to the model.
  4. Register the engine in `make_engine()` and `ENGINES`. Users set its
     model with `[engines.<name>] model = ...`. What must be looked at before anything starts (its settings, a refusal,
     a line that says where your code goes) belongs in `engines.at_start()`.
  5. Add a factory with a scripted backend to
     `tests/test_engine_contract.py::ENGINE_FACTORIES`, and make the contract
     pass.
  6. Auth: the Claude API needs an API key with pay-per-use billing. Never use
     subscription or OAuth tokens. The preflight in `auth.py` is
     only for the `claude` engine.
