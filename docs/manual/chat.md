# The chat: typing, messages, files, undo

How you type and send, what you see while a task runs, files in messages, side questions, the task list, models and undo. Part of the [twinloop manual](README.md).

## Typing (vim-style)

The input box works like vim, and Enter never sends, so a stray Enter can't
fire off a half-written task.

| Mode | Keys |
|---|---|
| **INSERT** (where you start) | Type normally. Enter = new line. **Ctrl+S sends.** Esc = normal mode. |
| **NORMAL** | vim motions and edits (`h j k l w b 0 $ dd x u p` ...). `i`/`a`/`o` back to typing. Enter just moves down. `:` opens the command line. |
| **Command line** | Shown on its own line under the box. `:w` sends, `:q` quits, `:restart` starts twinloop again in this conversation, `:model`, `:new`, `:diff`, `:review`, `:undo`, `:rewind`, `:access`, `:help`. Enter runs it, **Ctrl+J makes a new line** (a goal ends with a line `check:`), and a paste keeps its lines. Tab completes, Esc cancels. |

The status line shows the current mode. Running a command keeps your
unsent text, so `:model sonnet` in the middle of writing a task is fine.
Typed text is always a task, even if it starts with `:`. Commands only come
from the command line.

Up-arrow history is saved to `~/.local/state/twinloop/history` (commands
to `command-history` next to it). Ctrl+D at the prompt exits, and so does Ctrl+C,
which asks for a second press when something in the box isn't sent yet (see [While a task runs](#while-a-task-runs)).
Approvals are single keys ([Answering approvals](approvals.md#answering-approvals)) and aren't saved to history. When
stdin is a pipe or a file, twinloop reads plain lines instead, and there a
line starting with `:` is a command.

## Mentioning files (`@`)

Type `@` at the start of a word, and the project's files and folders are listed under the box, best matches first. Keep typing to
filter: a part of the name or path, or only some letters of it in the right order (`@srcinp` finds `src/inputs.py`).

| Key | What it does |
|---|---|
| Tab or `↓`, Shift+Tab or `↑` | Choose an entry. Its path takes the place of what you typed. |
| Enter | Closes the list if you chose something. If you didn't, it's a new line as always. It never sends. |
| Space, or just typing on | Ignores the list. After a folder, typing on filters what is in it. |

- **Only the path goes into your message**, without the `@`. twinloop doesn't read the file: the agent does, with its normal
  tools and rules. In the box, Claude Code's own habit of attaching an `@path` you typed by hand is off too. With `--no-box`
  it isn't: a file you write as `@path` without choosing it from the list can be attached without asking you.
- Files that `.gitignore` covers aren't offered, also when the project isn't a git repository. Nor are packages (`node_modules`,
  `.venv` ...), empty folders, and secret files hidden from the agent (`.env`, `*.pem` ...).
- A name with spaces goes in quotes: `"my file.txt"`. To type the space while filtering, start with a quote: `@"my f`.
  Characters in a name that can't be printed are shown as codes such as `\x0a`, in the message too.
- An email address or pasted code (`@dataclass`) doesn't open the list. Tab after it does.
- The list is made anew at each `@`, in the background. If that takes over 20 seconds, the status line says there are too many files.
- While an approval waits, Tab goes to the approval; use the arrows for the list.

## Dragging files in (`:drop`)

Drag files or folders from your file manager into the input box. Your terminal pastes their paths, and twinloop takes a paste for a drop only
if all of it is paths that exist. Any other text stays text, also with a path in it.

- **From the project:** the path goes into your message, as with `@`. Nothing is asked or read.
- **From elsewhere:** you see the name, the size and the number of files, and are asked if the agent may read a copy. twinloop reads
  nothing before your yes, only names and sizes. The copy is read-only in the box, at `/run/twinloop/dropped`, and is deleted with
  `:new` or when twinloop ends. The original never changes. The copy's path goes into your message, where the cursor is: that is how you
  refer to it.
- **Left out, and named:** files that may hold passwords (`.env`, `*.pem` ...), what your rules don't let the agent read, links, git data and
  installed packages in a folder. If you drop a link itself, twinloop says where it leads and doesn't follow it.
- **Not possible:** your home folder, `~/.config`, `~/.ssh` and the like, a folder that contains the project, and more than 20,000 files or 2 GiB
  (`max_files` and `max_gib`, below; the message names the values in use).
- **Answering:** press Tab, then the key (`y`, `n`). Without Tab no key counts, so what you type or paste can't answer. `t` keeps the path as plain text.
- With `--no-box` there is no copy: the path goes into your message, and reading the file asks you.
- `:drop <file or folder>` does the same as dragging it in. `:drop` lists the copies, and `:drop remove [n|all]` takes one away, or all.

**Pictures** are files like any other, and your message names them by their paths. So "make the UI in `a.png` like
`/run/twinloop/dropped/paste-1.png`" works with two pictures, or with ten.

- **From the project or from elsewhere:** as above. A picture in the project is only its path; for one from elsewhere you're asked,
  and the path of the copy goes into your message. You can also just type the path of a picture in the project.
- **From the clipboard:** Ctrl+V while you type saves the picture as a file among the copies (`paste-1.png`, `paste-2.jpg` ...) and puts
  its path at the cursor. Nothing is asked, because you pressed the key. `:drop` lists it and `:drop remove` takes it away. It needs
  `wl-paste` (package `wl-clipboard`) on Wayland or `xclip` on X11. Ctrl+V takes pictures only: text is pasted as your terminal does it
  (often Ctrl+Shift+V). Over SSH the clipboard stays on your own computer: drag the file in instead.
- **The agent looks at them with Read.** The first message of a conversation that names a picture goes to the agent with one line in
  front: it names pictures, and the agent should look at them before it answers. A word counts as a picture when it ends in `.png`,
  `.jpg`, `.jpeg`, `.gif` or `.webp` and is a file in the project or one of the copies; twinloop opens nothing for that.
- **Read refuses what the model can't take**, and tells the agent why: more than 3.5 MB or 8000 pixels a side, damaged or cut off, or
  not PNG, JPEG, GIF (the model sees only the first frame) or WebP. It goes by what is in the file, not by its name.
- **A goal's text names paths like any message.** A goal that waits starts a new conversation without the copies, so put pictures it
  needs into the project.
- **With `--no-box`** there are no copies, so Ctrl+V only says that it needs the box: save the picture as a file in the project and
  name it. Pictures in the project work as with the box, and the agent's Read of a file outside the project asks you.
- twinloop reads the clipboard only when you press Ctrl+V. The agent can't make it do that. A log holds the names of copies and
  their sizes, never a picture.
- `:image` is gone: typing it says what to use now.

```toml
[drop]                      # ~/.config/twinloop/config.toml only: a project file can't change these
max_files = 20000           # files in one drop, 1 to 1,000,000
max_gib = 2                 # the size of one drop, in GiB, 0.01 to 1,024
```

A wrong value (not a number, below or above what is allowed) stops twinloop at the start and says which line and what is allowed. The limits for a picture are the model's and stay fixed.

A line above the box shows which copies go with your next message.

| Command | What it does |
|---|---|
| `:drop` | Lists what the agent can read, or shows the upload that is waited for. |
| `:drop <file or folder>` | The same as dragging it in, if your terminal can't do that. |
| `:drop remove [n\|all]` | Takes a copy out of the box again. What the agent already read stays in the conversation. |
| `:drop stop` | Stops waiting for an upload, and deletes its folder. |

Goals that wait can't use dropped files, because each starts a new conversation.

**Over SSH** a file you drop is normally on your own computer, and twinloop on the server can't reach it. twinloop says so and asks. If the path
exists on the server too, it asks which one you mean. For your own files:

1. It names the server and asks if you want to upload them there. After a no, nothing happens.
2. After a yes, it shows an `scp` command. Run it on your own computer, in a new terminal. Its target is a new, empty folder that only you can use.
   The command has the address your SSH connection uses. If you reach the server by another name or through another computer, change that part.
3. twinloop sees when the files are there, lists them, and asks if the agent may read a copy. `w` waits for more.
4. The folder is deleted when the agent has its copy, when you say no, with `:new`, and when twinloop ends, also if your SSH connection
   drops or you close the terminal. If twinloop is killed hard (`kill -9`, a power cut), its next start deletes it. In `tmux` or `screen` twinloop
   goes on without you, and so the folder stays until you come back.

`scp` follows links: what a link in your folder points to is uploaded as a normal file, and twinloop can't tell. So look at the list before you say yes.
Files that may hold passwords are uploaded too, but the agent doesn't get them. Paths of a Windows computer (`C:\...`) aren't recognized.

## While a task runs

Above the box you see the last lines of the model's thinking in small grey
text (if the model shows it), then a live line with what's running, elapsed
time, tokens sent and received, and how full the context is. Replies appear as
they're written. Thinking is only shown, never logged. The finish line shows
the task's totals, and the status line under the box shows context use.

**Your own messages** are blocks as wide as the screen, with a background and the label `you`. Nothing else twinloop prints has a
background, so a reply can't look like one. It's the same when you continue an old conversation. With `NO_COLOR` set, blocks and
selections are in reverse video, and words and marks (`you`, `queued`, `✗`, `>`) always say the same as the colors.

The box stays open, so you can type to the agent without stopping it:

- **Ctrl+S (or `:w`) queues a message.** It waits as a dimmer block, `you ↳ queued: ...`
  (`queued 1 of 2` if there are several), shown in full, until the agent reads
  it, normally together with the next tool results. Then it moves up into the
  conversation as a normal message of yours, above the reply to it.
- If the task finishes first, your queued messages become the next task. If
  you cancel it or it fails, they go back into the box instead.
- `:help`, `:access`, `:model` (from the next task), `:diff`, `:away`,
  `:approvals`, `:usage`, `:drop`, `:todo`, `:notify` and `:btw` (a side question, below) work meanwhile, and so do dragging files in and Ctrl+V.
  `:q!` cancels the task and quits. Other commands wait until it's done.

The same action several times in a row is one line with a count, such as
`⏺ Edit  README.md  ×6`. Repeated commands are only counted together if their
output is the same too, and an action that failed is never hidden in a count.
`:diff` shows what each edit changed.

**Long output is folded.** A command shows its last lines, a file the agent read or a search only how long it is, and an error shows more.
Ctrl+O (or `:show`) opens the long outputs of this session on their own screen, also while a task runs: Enter unfolds
or folds one, `n` and `p` go to the next and previous one, `q` goes back. twinloop keeps the latest 200 (fewer if they're
very long), and the middle of an output over a million characters is left out. `:show 2` prints the second latest here instead.

The top of that screen always says where you are, also while you scroll:

```
 main │[⠸ 2: compare the parsers]│ ✓ 1: look for TODO comments     the tabs; [ ] is the one you're in
 ⠸ sub-agent 2 · running · 12 steps · 1m20s · compare the parsers  which agent, how it is, and its task
 3 of 17 · Read  src/parse/lexer.py                                the selected output, with its full title
```

An agent is `running`, `done`, `stopped` or `failed` (with the reason). The selected line has a bar as wide as the screen and a `>` at the left.

**Sub-agents, a goal's reviewer, tester and draft, memory cleanup and your side questions (`:btw`) have tabs there.** They run beside the main conversation, and while one works, a line under
the box shows its steps and time. Ctrl+O then opens its tab, which follows what it reads, thinks and says; `←` and `→` switch tabs.
It's only for watching: what you type still goes to the main agent. twinloop keeps the latest 10 runs, and never drops one that still works.

If an approval comes meanwhile, that screen says so; only Tab goes to it.

- **Typing never answers an approval.** If one comes while there's text in the
  box or you've just pressed a key, the box says so and Tab hands over the
  keyboard. Your text is still there afterwards.

Ctrl+C during a task cancels it. A second Ctrl+C force-quits.

Ctrl+C at the prompt exits at once only when nothing would be lost: the box is empty and nothing is attached.

- **With something unsent, the first Ctrl+C only says how to exit.** That is text in the box, attached files, files you
  dragged in and weren't asked about yet, or a message that waited for the agent and came back into the box. The line under the box
  then reads `not sent yet · Ctrl+C again exits without it · any other key goes on`.
- **A second Ctrl+C within 3 seconds exits**, as before: nothing is sent, and unsent text isn't saved anywhere.
- **Any other key starts over**, and does what it always does. After 3 seconds the line goes away, and the next Ctrl+C is the first again.
- So a second Ctrl+C that comes a moment after a cancelled task has ended no longer ends twinloop with your message in the box.
  With an empty box it still does.
- **Unchanged:** Ctrl+D exits with an empty box and doesn't with text in it, `:q` and `:q!` exit without asking, and Ctrl+C on
  the command line only closes it.
- **Plain input (a pipe or a file):** the text of a line doesn't count there, since twinloop gets a line only after Enter. Attached
  files count: the first Ctrl+C prints the same line, a second within 3 seconds exits, and a line you enter starts over.

## Signing in

twinloop never signs in, and never reads, stores or passes a key or token. The unmodified `claude` CLI does it, and
twinloop says at start what the CLI will use.

### What the start tells you

twinloop looks at the names of the variables in your environment, never at a value, and prints one line for each kind
it finds:

```
twinloop: ANTHROPIC_API_KEY is set: the claude CLI signs in with it, not with the login it saved. An API key is billed for each use.
twinloop: ANTHROPIC_BASE_URL is set: the claude CLI sends its requests to another address than Anthropic's.
twinloop: CLAUDE_CODE_USE_BEDROCK is set: the claude CLI uses another provider, billed there.
```

| Kind | Variables |
|---|---|
| A key or token | `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `CLAUDE_CODE_OAUTH_TOKEN`, every `ANTHROPIC_…_API_KEY` and `ANTHROPIC_…_AUTH_TOKEN`, `AWS_BEARER_TOKEN_BEDROCK`, `ANTHROPIC_PROFILE`, `ANTHROPIC_CUSTOM_HEADERS` |
| Another address | every `ANTHROPIC_…_BASE_URL`, `ANTHROPIC_FOUNDRY_RESOURCE` |
| Another provider | every `CLAUDE_CODE_USE_…` (Bedrock, Vertex, Foundry, …) and `CLAUDE_CODE_SKIP_…_AUTH` |

- **It goes by the form of the name**, so a variable of a later CLI version is named too.
- **With none of them** nothing is printed, and the CLI uses the login it saved. Whether a Claude subscription may be
  used this way is a matter between you and Anthropic ([their page](https://code.claude.com/docs/en/legal-and-compliance)).
- **Not named:** `HTTPS_PROXY`, the AWS and Google logins of their own tools, and what a company's managed settings
  for the CLI set. twinloop starts the CLI without your and the project's Claude Code settings files.
- **Other providers are passed on, not tested**: what the [CLI supports](https://code.claude.com/docs/en/env-vars)
  should work, and twinloop has only been used with Anthropic's own service.

### Stopping instead

To make sure a forgotten key is never billed, and nothing goes to another address, write this into your config
(`:config`, your own file). twinloop then stops at start when one of the variables above is in the environment:

```toml
[auth]
env = "stop"
```

### A sign-in for some projects

What isn't a secret can stand in your config instead of your shell's profile, under a name:

```toml
[auth.work]
set = { CLAUDE_CODE_USE_BEDROCK = "1", AWS_REGION = "us-east-1" }
projects = ["~/git/work"]            # for projects in this folder

[auth.gateway]
set = { ANTHROPIC_BASE_URL = "https://gateway.example" }
default = true                       # for every other project
```

```
twinloop: sign-in "work" from your config sets for the claude CLI: CLAUDE_CODE_USE_BEDROCK, AWS_REGION
```

- **Which one counts:** the one whose folder is nearest around the project, else the one with `default = true`, else
  none, and the CLI runs as it is. Two that name the same folder stop the start.
- **What `set` can hold:** the CLI's variables for where requests go: `ANTHROPIC_…`, `CLAUDE_CODE_USE_…`,
  `CLAUDE_CODE_SKIP_…`, `VERTEX_REGION_…`, `AWS_REGION`, `AWS_DEFAULT_REGION`, `AWS_PROFILE`, `CLOUD_ML_REGION`.
- **Never a key.** A name with `KEY`, `TOKEN`, `SECRET`, `PASSWORD`, `HEADERS` or `CERT` in it is refused, and so is an
  address with a password in it: keys stay in your environment. The model isn't set here either
  (`[engines.claude] model`).
- **It wins over the environment** for the variables it sets, and those aren't named a second time.
- **Only your own config.** A sign-in in a project's `.twinloop.toml` or `.twinloop.local.toml` does nothing: whoever
  can change a repository could send your code elsewhere.
- **`env = "stop"` is about the environment**, not about a sign-in you wrote yourself.

### In the box

Commands in the box never see any of these variables: the box starts with an empty environment. With `--no-box` a
command you approve runs with your environment, the key included.

## Other providers (`--engine openai`)

twinloop can run without the `claude` CLI, on any provider that offers the chat API OpenAI documents
(`/chat/completions`): OpenAI itself, a gateway such as OpenRouter, or a model on your own computer behind Ollama,
llama.cpp or LM Studio. The box, the approvals, undo, goals and all of twinloop's own tools work as with Claude.

```sh
export OPENAI_API_KEY=...
twinloop --engine openai --model <name> -C ~/code/myproject
```

Or for every start, in your config (`:config user`):

```toml
engine = "openai"

[engines.openai]
model = "qwen3-coder"                     # needed: here or with --model
base_url = "http://localhost:11434/v1"    # default: https://api.openai.com/v1
key_env = "OPENAI_API_KEY"                # the NAME of the variable that holds the key (this is the default)
```

```
twinloop: the openai engine sends its requests, with your code in them, to localhost, without a key (OPENAI_API_KEY is not set)
```

- **Which providers were tried: none yet.** The engine was built and tested against a small stand-in server that
  speaks the API as OpenAI documents it. OpenAI, OpenRouter, Ollama and every other provider are untried, so expect
  rough edges, and a model needs to handle tool calls well to be of use.
- **The key stays in your environment.** `key_env` is the name of a variable, never the key. twinloop reads the value
  only to put it into a request, and keeps it nowhere: not in a file, a log or the box. A key written into the config
  is refused at start. If the provider repeats your key in an answer, it is taken out before it is shown or logged.
  Commands in the box never see it. A command you approve for your own computer runs with your environment, as always.
- **Without a key** it starts only when `base_url` is on this computer (`localhost`, `127.0.0.1`, `::1`): a local model.
- **`http://` only for this computer.** Any other host needs `https://`, and an address with a user, a password or a
  `?` part is refused. Redirects are not followed.
- **Only your own config.** `[engines.openai]` in a project's `.twinloop.toml` or `.twinloop.local.toml` does nothing:
  whoever can change a repository could send your code elsewhere.
- **Only with the box.** With `--no-box` it stops at start: this engine has no file and shell tools of its own, only
  the box's. `:btw` works, since a side question has no tools.
- **No web tools.** Fetching a page and searching the web are tools of the `claude` CLI, so they are missing here.
- **The Claude sign-in doesn't come into it**: no `claude` CLI is needed, `[auth] env` and the named sign-ins
  (`[auth.<name>]`) are for the Claude engine only.
- **Models:** `:model` lists what the provider's `/models` answers, which costs nothing, and `:model <name>` switches.
  A provider without such a list shows `(could not list models)`, and a name you type is used as it is. The memory
  cleanup uses a model with `haiku` in its name if the list has one: set `[memory] lint_model` to choose yourself.
- **Tokens:** the counts are the provider's own, so token limits and `:usage` work. A provider that sends none is
  named once, at the end of the first task, and then nothing is counted: twinloop makes up no numbers.
- **Pictures** that a tool shows (Read on a picture, a screenshot) go to the model as pictures. If the provider refuses
  such a request, twinloop sends it once more with a sentence in place of each picture, and tells the model so.

### Conversations with this engine

The conversation is kept in twinloop's memory while it runs, and at the provider not at all.

- **The next task continues it**, and `:new` and `:rewind` work as always.
- **After a new start** (`-c`, `--resume`, `:restart`, `:search continue`) the conversation is rebuilt from twinloop's
  own logs: the model gets a record of the earlier tasks with your message, cut to a size limit, as described under
  [a conversation the engine no longer has](conversations.md#continuing-later). One line says so.
- **Compaction** (`:compact`, and by itself between tasks) asks the model for a summary and goes on from that summary,
  with your own messages in front of the next task. By itself it starts at 200,000 tokens, or at 80% of the model's
  size if the provider's list of models tells the size (OpenRouter and Groq do). **Many models take less than
  200,000 tokens**, and for those nothing starts it in time: set a lower number yourself.

  ```toml
  [context]
  compact_at_tokens = 60000     # about two thirds of what your model takes
  ```
- **A conversation that no longer fits** ends the task with an error that says so. Nothing is dropped by itself, also
  not in the middle of a long task: `:compact`, `:rewind` or `:new` is your choice.

### When the provider says no

A task then ends with one line that says which it was:

| It says | What it is |
|---|---|
| `wrong key` | the provider answered 401: the key in your variable is wrong or missing |
| `unknown model` | it has no model of that name (404), or there is no chat API at that address |
| `rate limit`, `usage limit` | it answered 429. A goal waits and tries again, until the time the provider names if it names one |
| `no tool calls` | the model or the provider takes no requests with tools, or the model's tool calls can't be read five times in a row. twinloop can't work with such a model |
| `no longer fits` | the conversation is longer than the model takes |
| `failed`, `can't be reached` | the provider's own fault or the connection: a goal tries again later |

Nothing is tried again by itself within a task.

## A side question while the agent works (`:btw`)

```
:btw why did it change the lexer first?
btw · asked on the side; the agent isn't told, and the answer comes here · Ctrl+O shows it being written
btw · side answer, not from the agent's task · you asked: why did it change the lexer first?
  │ The parser's tests failed on tokens the lexer didn't produce, so it started there.
  the agent didn't see this · :btw <question> goes on in this side conversation · :btw new <question> starts a fresh one
```

| Command | What it does |
|---|---|
| `:btw <question>` | Asks on the side, while a task or a goal runs or between tasks. A further one goes on in the same side conversation. |
| `:btw new <question>` | The same in a fresh side conversation: the earlier questions and answers are not in it. |
| `:btw` | Says whether there is a side conversation, and what is being answered. |

- **The task goes on as if you hadn't asked.** Another engine answers, next to the agent's. Nothing of the question or the answer enters
  the main conversation, and the agent isn't told. To tell the agent something, send it a message.
- **It sees the conversation as it is at that moment**: the record of its tasks from twinloop's own log, with the same size limits as
  after `:rewind` (about 200,000 characters; old outputs go first, your messages last). A further question brings what the agent has done since.
- **It has no tools at all.** It answers from that record: it can't read files, run commands, search the web, ask you or approve anything.
  So it knows what the agent read and did, not what else is in your files.
- **Every line of the answer has a bar in front**, under a line that says it's a side answer, so it can't pass for the agent's reply.
  The side conversation has a tab on the Ctrl+O screen (`btw`), with all questions and answers.
- **One question at a time.** A second one while the first is being answered is refused, and says so. Between two tasks twinloop waits
  for the answer; Ctrl+C there stops that question, and the side conversation is kept.
- **It ends** with `:new`, when you continue another conversation or rewind this one, and when twinloop ends. It is never continued later.
- **Its tokens count**: toward a goal's `max_tokens` while that goal runs, and in `:usage` (a goal's line there names them as
  "side questions"). Questions and answers are in twinloop's log, as records of the type `btw`.
- **The model** is the one the main agent uses at that moment, unless you set another in `~/.config/twinloop/config.toml`
  (a project file can't):

  ```toml
  [btw]
  model = "haiku"
  ```

It works with every engine and with `--no-box`.

## The task list (`:todo`)

For longer work the agent keeps a short list of steps, and you see where it is. While it works, the live line has the current step and its place in the list:

```
⠹ 3 of 7: write the tests for the parser… (1m20s · ↑ 41.2k ↓ 3.1k tokens · Ctrl+C to cancel)
```

`:todo` shows the whole list, also while a task runs. So does Ctrl+O: the current step is at the top of the main tab, and `t` goes to the list.

```
the agent's task list: 2 of 7 done
  ✓  1 │ read the old parser
  ✓  2 │ write the new one
  ▸  3 │ write the tests for the parser
  ☐  4 │ update the README
```

- **It's the agent's own view, and proves nothing.** A step is done because the agent says so. The report of a goal names the steps that are still open,
  but only the check (and the reviewer and tester, if they are on) decides whether the goal is reached.
- It stays when the conversation is compacted and when you continue it later (`-c`, `--resume`). `:new` starts with an empty one.
- The agent decides when a list is worth it. Ask for one if you want it ("keep a task list"). `deny = ["Todo"]` under `[permissions]` turns it off.
- It needs the box: with `--no-box` there is none.

## Undo

Before the work comes out of the box, and before each edit with `--no-box`, twinloop keeps the old versions (outside the
project, sparse, up to 8 GiB per project; those of your current session are never dropped, older ones after 7 days).

```toml
[undo]                      # ~/.config/twinloop/config.toml only: a project file can't change these
keep_days = 7               # older backups are dropped, 1 to 3,650; never those of the session you're in
keep_runs = 200             # how many older ones are kept at most, 1 to 100,000 (one per task, command or edit)
run_gib = 2                 # the old versions one of them may take, in GiB, 0.01 to 1,024
project_gib = 8             # all of a project together, in GiB, 0.01 to 8,192, and at least run_gib
```

A file whose old version doesn't fit isn't changed without one: its change stays in the box and twinloop says so, with the two
sizes in use. A wrong value (not a number, below or above what is allowed) stops twinloop at the start and says which line and what is allowed.

`:undo` puts back everything the last task changed, commits from the box included; run it again to go one task further back.
Files you changed since are left alone. Not covered:
- commands you approved to run on your computer (use git for those);
- memory notes, which have `:memory undo`.

A file you changed between two tasks goes back only to your version, not to the one before it.
A change that can't be backed up (a huge file) isn't made.

## When the agent asks you something

If your answer changes what it does and the files don't say, the agent can ask you a question with 2 to 4 choices:

```
? The agent asks you
  │ Which database should the app use?
  1 │ SQLite: one file, nothing to install
  2 │ PostgreSQL: better with many users at once
  Tab, then 1 to 2, or your own answer and Enter · without one the agent decides in 2m
  the words after a bar are the agent's · an answer approves nothing
```

- **Tab goes to it, and nothing else does.** Until then the box stays yours: a number you type there is part of your message, however long
  you wait. Your text is kept.
- Then **a number picks a choice** at once, or you **type your own answer** and Enter sends it. If your own answer starts with such a number, type a
  space first. Enter alone leaves it to the agent.
- **It's not an approval.** Those come in a yellow or red box with "needs approval". Whatever a question says and whatever you answer, nothing gets
  allowed by it: what needs your yes still asks for it. A bar (`│`) marks the agent's words, shown exactly as it wrote them.
- **If nobody answers**, the agent is told so, chooses sensibly itself, and is told to say in its reply what it chose. That happens after
  `approval_timeout` (going to the question gives you at least 5 minutes), and at once while you're `:away` or during a goal.
  Those questions are listed with numbers when the task or goal ends, or at `:away off`, each with what the agent chose and why. The agent
  also notes there what it decided without asking, when you might have chosen differently. The list is only printed: if you want something else,
  say so in your next message ("2 is wrong"), and the agent gets the list with it ([more](goals.md#what-the-agent-decided-for-you)).
- **When a task gets big**, the agent is told to say so and to name `:goal`: a goal asks you everything first and works until a check passes.
  That is only a sentence to you. The agent can't start a goal.
- Only the main agent can ask, one question at a time. Sub-agents, the reviewer and the tester can't. The agent that proposes a goal asks in its own way,
  before the goal starts ([Goals](goals.md#it-asks-you-first)). It works with every engine, but only in the
  box: with `--no-box` the agent can only ask in its reply.

`deny = ["Question"]` under `[permissions]` turns it off. The bell and the desktop notification work as for approvals.

## Whose words are on the screen

Every line that a model wrote starts with a bar (`│`), and so does every line a program printed. twinloop's own lines never do, so a
reply can't pass for one of them. A code block in a reply has a background instead of the bar, so that it copies exactly as written.
[Whose words you are reading](goals.md#whose-words-you-are-reading) has the details.

## How the agent writes to you

twinloop tells the agent how to write its messages, because you read them without having seen its work:

- The result, the answer or what it needs from you comes first.
- Whole sentences with one thought each. Being understood counts more than being short.
- No names of functions, files or tests from its work unless you need them to find or try something.
- What it could not check, what it decided for you, and what is left for you to do are said plainly.
- Lists and tables only for what really is a list or a table.

The same goes for the answer to a side question, for a goal's draft and for a goal's conclusion. If you want another
style, say so in a message, or write it into the project's `CLAUDE.md` or your memory notes: what you say counts more.

## Models

The startup line shows the engine and model, for example
`model: default → claude-opus-5-6`. The line at the end of each task shows the
model that actually ran.

- `:model` lists the models this engine can use. Listing sends no prompt.
- `:model sonnet` switches, starting with the next task. You can give an
  alias or a full id. `:model default` resets.
- `--model haiku` sets the model for one launch.
- To set a default for each engine, put it in
  `~/.config/twinloop/config.toml`:

```toml
engine = "claude"

[engines.claude]
model = "sonnet"
```

Command-line flags override the config file. Each engine has its own `[engines.<name>]` section: for
`[engines.openai]` see [other providers](#other-providers---engine-openai).
