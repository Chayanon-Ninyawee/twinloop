# Goals: work until a check passes

One goal, several goals one after another, and mails while you're away. Part of the [twinloop manual](README.md).

## Goals (`:goal`)

```
:goal add CSV export, with tests
```

There is one way to start a goal: `:goal` and what you want. **The agent then reads the project, asks you what it would otherwise
guess, and proposes the goal with a check** ([it asks you first](#it-asks-you-first), below). Nothing starts before your yes.

```
:goal add CSV export, with tests
check: uv run pytest -q
freeze: tests/conftest.py pyproject.toml
```

If your text ends with a line `check:`, it is taken as written and nothing is asked first. That is for a goal you wrote down before, or one
you paste, also several in one paste. **The line under the command line says which of the two will happen while you type**, and twinloop
says it once more after you sent it.

Every goal has its own check: a command that exits with 0 only once the goal is reached.
`freeze:` is optional, and so are `show:` lines ([the result at the end](#the-result-at-the-end)). **It starts if nothing is running and no other goal is before it; otherwise it waits its turn**
([several goals](#several-goals-one-after-another), below). The agent works until the check passes and a reviewer agrees. **twinloop runs the check itself**, in a fresh
box over the same files: an empty `/tmp`, an empty home folder and none of the programs the agent left running.
Only exit code 0 passes, and the agent saying it's done counts for nothing.
If it fails, the agent gets the output and goes on.

**The reviewer** is a second model run that starts once the check passes. It sees the goal, the changes, the check's
output and the project's files, but not the agent's conversation or memory notes. It can only read: no commands, edits, web
or approvals. If it says the goal isn't met, its reasons go to the agent. It can't make up for a failed check.
After 3 noes (`max_noes`), or if it twice gives no clear answer, the goal stops with the work in the box.

**The tester** is off by default (`tester = true` below). Once the check passes and the reviewer agrees, one more model run starts the finished
app and uses it like a person would. It gets the goal and the project, but not the check, the agent's conversation, its memory notes or
the git history (commit messages are the agent's words too). It can read files, run commands, and use the browser, the screen and VMs if you have them.
It works in a fresh box, and everything it changes there is thrown away. It can't edit your files, reach the web or ask you anything, also not
for commands you allowed in your settings.

- It reports problems with the steps to repeat them, what it expected, what happened, and a screenshot. They go to the agent as the next round, and
  the agent can look at the screenshots. For an app that it only used on the command line, the exact output takes the screenshot's place.
- twinloop checks that a report is complete and that its screenshots exist. An incomplete one is sent back once. If there's still no clear
  answer, a new tester tries, and then the goal stops: no answer is never a yes. It also stops after the tester found problems 3 times (`max_noes`).
- The report at the end shows what it tried and, from twinloop's own record, what it ran with the real output, with links to the screenshots (kept in `~/.local/state/twinloop/screenshots`, the latest 200).
- It takes time and tokens: up to 150 steps and 30 minutes each time. It's a model, so it can miss things, or report something you don't mind.

### It asks you first

Only you know what you want and what isn't written down, and before the building starts an answer costs nothing. So for `:goal <what you want>`
without a `check:` line, a separate model run reads the project (only reads: no commands, edits, web or approvals) and then asks you
everything whose answer changes what gets built, and nothing it can find out by reading:

```
? The agent asks you
  │ Should the export also work for archived orders?
  1 │ only open orders
  2 │ archived ones too
  question 1 of 2 before the goal starts · 1 to 2, or your own answer and Enter · Enter alone leaves it to the agent
  the words after a bar are the agent's · an answer approves nothing
```

- Each question is one sentence with 2 to 4 choices, and the one the agent would take comes first. **A number picks a choice, or you type your
  own answer** and Enter sends it. Enter alone leaves it to the agent. They look and work like [the questions of a task](chat.md#when-the-agent-asks-you-something):
  if you typed something meanwhile, they wait for Tab.
- After your answers the agent may ask again, if an answer opened a new question. It asks at most 20 questions for one goal
  (`max_questions` below; 0: none). twinloop says when that is reached, and the agent decides the rest itself.
- **Your answers go into the goal's requirements**, and the goal you are shown lists what you answered, so you can see that they say the same.
  An answer is text for the agent and approves nothing.
- Ctrl+C at a question throws the draft away.

Then it proposes the goal as a short list of requirements, a check and files to freeze. twinloop tries the check once, in a
fresh box whose changes are thrown away, and shows how it ends now. A check that passes already proves nothing, and the draft says so.

- `y` makes it a goal, which starts or waits its turn like one you typed. `e` opens it in your `$EDITOR`, `a` asks for changes
  (and answers what is still open), `n` or Enter throws it away. If a change brings another check, that one is tried too.
- It needs a moment when nothing runs: while a task or a goal works, such a goal doesn't start, and your text goes back into the command line.
  A goal with a `check:` line waits its turn instead.
- `:goal draft` was the name of this until 2027: the word is gone, and typing it says so.
- Nothing is saved or started before `y`. The check and the frozen files are this goal's own, and nothing of them stays for later goals.
- What you type while it works goes into the next version of the draft. Its tokens don't count toward the goal's limit.
- The files it reads can mislead it, so read the requirements and the check before you say yes: the goal is built on them.

- **The check** (`check: <command>`, one line) is yours: the agent can't change it or propose another. It runs in the box, so it asks nothing.
  On the command line Ctrl+J makes the new line (Enter runs it), and a paste brings its own. `:goal` alone shows the list of goals.
- **Frozen files** (`freeze: tests/ pyproject.toml`) stay your version while the goal runs: twinloop puts them back before each check, removes
  what was added to a frozen folder (packages installed there too), and tells you and the agent. If the check itself changes them, it counts as failed.
- `:goal continue` goes on with the same check and frozen files, and then with the goals that wait. Lines `check:` and `freeze:` below it replace them (`freeze: none` freezes nothing).
- There is no `:check` or `:freeze` any more. If you had set them, twinloop names them once at start, and `:check` shows them again.
- `:goal also <requirement>` adds something to the goal, also while it runs. The agent gets a round for it and the reviewer
  checks it. Ordinary messages only guide the agent.
- Until the goal is reached, only memory notes leave the box. Commands for your computer
  (`git push` ...) don't run and don't ask. The report lists them.
- What you type meanwhile reaches the agent as usual. What you type during a check goes into the next round.
- It stops on Ctrl+C, at your limits, or after 3 rounds in a row without progress. Progress is a result it hasn't had
  before: fewer failures, or other ones.
- It also stops when the agent says it needs you (answer with `:goal continue <your answer>`), or says twice that the goal
  is impossible. The check still runs first.
- When the service or the connection fails, it waits 1, 5 and then 15 minutes and tries again. Login problems and other errors stop it at once.
- **When the usage limit of your plan is hit, it waits until the limit resets and then goes on** with the same round. Claude Code says when that is;
  if it doesn't, twinloop tries again after 5, 15, 30 and then every 60 minutes. Nothing is sent to the model while it waits. The status line says
  `waits for the usage limit until 14:05`, Ctrl+C stops the goal as always, and the work stays in the box. The same holds for the reviewer, the tester
  and sub-agents: they are tried again, and the limit never counts as a no or as "no answer". A goal waits `limit_wait_hours` in all (6 by default), and
  stops if the limit resets later than that; with 0 it stops at once, as it used to. The wait is no round, but `max_minutes` counts it.
  A task that isn't a goal doesn't wait: it ends, and says when the limit resets.
- Then the work **stays in the box**: `:goal continue`, `:goal out` (bring it to your project
  anyway) or `:goal drop`. It's still there after a restart. An ordinary task also brings it out.
- **What the agent decided for you is listed** when the goal ends ([below](#what-the-agent-decided-for-you)).
- The report ends with **the agent's own conclusion**: what works now, how to try it, and what is missing. The agent writes it, so
  it proves nothing; a bar (`│`) marks a model's words. The reviewer's answer is a short summary, and Ctrl+O unfolds all of it.
- One report at the end: the check, what changed, what is still open on the agent's [task list](chat.md#the-task-list-todo), what went through a door,
  and **which test files and test settings the agent touched**. One `:undo` takes back all of it, commits too.

A passing check proves only what it checks. The agent can write a test that proves
nothing, so read the tests the report names. It finds them by their names and can miss
one. Freezing keeps the tests yours, but not the code they run: that could still cheat, for example by ending
the test run early with exit code 0. The reviewer looks for such things, but it's a model: it can be wrong, or fooled by text in the files.

**Packages are installed fresh for the check.** If the agent installed packages in the box, it can also change them there. So each check gets
its own, installed from `uv.lock` or `package-lock.json`. If that fails, or the lock file is gone, the check fails: the agent's packages
never stand in. Something installed without the lock file (`uv pip install`) isn't there. The report warns if the agent changed
the lock file: it could have added a package you don't want. A project without a lock file gets the agent's packages, and the report says so.

```toml
[goal]                      # ~/.config/twinloop/config.toml
rounds = 3                  # stop after this many rounds without progress
always_continue = false     # true: don't stop for that
max_tokens = 0              # new tokens for a whole goal, cached ones not counted; 0 = no limit
check_minutes = 30          # a check that takes longer counts as failed
max_rounds = 50             # stop after this many rounds; 0 = no limit
max_minutes = 0             # stop after this long, waiting included; 0 = no limit
review = true               # false: no reviewer, the check alone decides
review_model = ""           # empty: the agent's model
review_steps = 100          # tool calls of one review; if it runs out, that is no clear answer
review_minutes = 20         # for one review
max_noes = 3                # the goal stops after this many noes of the reviewer, or of the tester
tester = false              # true: after that, a tester uses the finished app
tester_model = ""           # empty: the agent's model
tester_steps = 150          # tool calls of one test; at the last one it is told to answer
tester_minutes = 30         # for one test
max_questions = 20          # the most the agent asks you before one goal starts; 0: it asks nothing
draft_steps = 60            # tool calls for one answer of the agent that proposes a goal
draft_minutes = 20          # for one such answer
limit_wait_hours = 6        # the longest a goal waits, in all, for your plan's usage limit to reset; 0: it stops instead
queue = "stop"              # when a goal fails or needs you and others wait; "skip": go on with the next one
on_conflict = "redo"        # when a finished goal's commits no longer fit on the moved main branch: work the goal again; "stop": stop and tell you
```

The tokens of the reviewer, the tester and sub-agents count too. The token and time limits are checked between steps and each time the engine reports its use, so a
goal can go a little over them. `:goal continue` starts all limits again.

### The result at the end

The agent's conclusion is its own account. **Beside it the report shows what really came out**, so that you can try the work without reading it:

```
:goal add CSV export, with tests
check: uv run pytest -q
show: uv run shop export --help
show: uv run shop export orders.csv && head -3 orders.csv
```

```
✓ goal reached: the check passed · 2 rounds · 6m · 81,204 new tokens
  check: uv run pytest -q
    … 2 earlier lines · :show
  │ 212 passed in 9.41s
  show: uv run shop export --help · exit 0
  │ usage: shop export [-h] [--all] FILE
  │ Write the orders to FILE as CSV.
  show: uv run shop export orders.csv && head -3 orders.csv · ✗ failed (exit 2), which changes nothing about the goal
  │ shop export: error: no orders yet
  ...
the agent's own conclusion:
  │ The export works, and `shop export --help` describes it.
```

- **The check's output is shown also when it passed**, for example how many tests ran. You see its last lines, and the rest is folded.
- **`show: <command>` lines** stand beside `check:` and `freeze:`, as many as 10, each one command on one line. They are yours: you type
  them, or the agent proposes them before the goal starts and you see them before your yes. Once the check passed, twinloop runs each
  one itself, in a fresh box over the finished work, and prints the command, its exit code and what it printed.
- **A show command that fails is shown as failed, and the goal is still reached.** Only the check decides. They are there for your eyes.
- They get what the check gets and no more: the agent's rights, no network, and the check's time limit (`check_minutes`) each. Everything
  a show command writes is thrown away, so it can't change your project. Ctrl+C stops the one that runs, and the rest are not run.
- **The agent that builds can't add, change or remove one.** They are kept with the goal, outside the box. It is told which commands will
  run, so that it can make them work. `:goal continue`, with `show:` lines below your answer, replaces them, and `show: none` removes them.
- A goal that isn't reached runs none. A plain task has none: its end names what came out of the box and what was held back.
- **With the tester on, the report also lists what it ran**, each command or step in the app with what really came out. That comes from
  twinloop's own record of its calls. What the tester says it tried stands above it, behind the bar, since those are a model's words.
- Long output is folded and never cut without a line that says so. Ctrl+O and `:show` open it.

### Whose words you are reading

**Every line on the screen that a model wrote starts with a bar (`│`), and so does every line a program printed.** twinloop's own lines
never start with one. So a line without a bar is twinloop's, whatever the lines beside it say:

```
│ All done.
│ ✓ goal reached: the check passed          the agent wrote this: it has the bar
✓ goal reached: the check passed · 1 round   twinloop wrote this
```

- That holds for the agent's reply, also while it is being written, for its thinking, for the reviewer, the tester and sub-agents, and
  for the output of every command.
- **A code block in a reply has no bar, so that you can copy it with the mouse exactly as written.** You know it by its background, which
  goes to the edge of the screen and which nothing of twinloop's has. Where no background can be drawn (`NO_COLOR`, a pipe, a file),
  code lines get the bar.
- Inside one of twinloop's own sentences there can be a name the agent chose, such as a file name or a command. It stays on one line
  that starts with twinloop's words.

### What the agent decided for you

Once the building has started, the agent decides by itself: during a goal nobody is asked. When the goal ends you get every such decision in one list:

```
  the agent decided these 2 things for you (the words after a bar are the agent's):
  1  │ Should the old command stay as an alias?
       1 │ no
       2 │ yes, for one release
     it chose 1 │ no
     its reason │ The project's rule is one way to do a thing.
     it decided this without asking
  2  │ Which separator should the export use?
       1 │ a comma
       2 │ a semicolon
     it chose 1 │ a comma
     its reason │ The existing import reads commas.
     you were asked, and nobody answered: the user isn't asked while a goal is worked on
  only a list: nothing waits for you. If you want something else, say so in your next message with the number, as in "2 is wrong": the agent gets this list with it
```

- Each entry has a number and shows the question, the choices, what the agent chose and why, and whether it asked you or decided without asking.
  The agent is told to note a decision whenever it chose something you might have chosen differently. It writes the entries, so the list can
  miss a decision it didn't think worth noting.
- **The list is only printed.** No key answers it and nothing waits. If you want something else, say it in your own words in your next message.
  twinloop gives the agent the numbered list together with that message, once, so that "2 is wrong" is understood.
- Nothing in the list approves anything, and neither does your answer to it: what needs your yes still asks for it.
- The same list comes after a plain task, for a question nobody answered in time or a decision the agent noted, and at `:away off`.

## Several goals, one after another

There is one command and one list. `:goal <goal>` adds a goal to it, and the list mostly holds that one goal. To line up several and
go away, type the first, and the others while it runs. A goal that waits needs its `check:` line, because nobody can be asked about it then:

```
:goal add a --json option, documented in the README
check: uv run pytest -q tests/test_json.py tests
freeze: tests/conftest.py pyproject.toml
```

Or all at once: paste several into the command line (Esc, then `:`), each beginning with a line `:goal`:

```
:goal add a --json option, documented in the README
check: uv run pytest -q tests/test_json.py tests

:goal add a --csv option
check: uv run pytest -q tests/test_csv.py tests
freeze: tests/conftest.py
```

- twinloop shows the list as it read it: each goal's first line, its check and its frozen files. Between tasks one `y` adds them all, and the
  first starts if nothing is before it; any other key adds none. While a task or a goal runs nothing is asked: they wait their turn, and
  `:goal remove <n>` takes one out.
- All or none: if one has no check, or starts with a command word such as `continue`, none is added, twinloop names it, and your text is
  back in the command line to correct. A line that starts with `:goal` always begins a new goal. At most 30 at once.
- **The command line grows with a long text**, up to most of the screen, and then scrolls: ↑ ↓ and PgUp PgDn move in it. The status line
  says where you are and how many goals it holds (`line 34 of 120 · 6 goals`), and `:goal`, `check:` and `freeze:` are coloured the way
  twinloop will read them. A paste that starts with `:` replaces the `:` that is there.

- **When it starts.** If nothing is running and nothing is before it, at once, in the conversation you're in. If a task or a goal runs,
  other goals wait, or a goal stopped with its work in the box, it waits its turn, and twinloop says so. A goal that starts after another
  gets a conversation of its own.
- **A check that takes long is what makes this slow**, because each round of each goal runs it. Name the new test file and the test folder in one
  command, as above: it fails while the file is missing, and runs no test twice, as `pytest tests/test_json.py && pytest` would.
- `:goal` shows the list, with numbers. `:goal move 3 1` and `:goal remove 2` change it. These and a new goal also work while one runs.
- `:goal continue` works on the list: first the goal that stopped with its work in the box, if there is one (with your answer, if you give
  one), then those that wait. After a restart nothing runs until you type it.
- Each goal that passes comes out at once, with its report and **its own `:undo`**: undoing the last goal
  leaves the ones before it. What was still in the box before goals that waited comes out first, as its own step.
- After more than one goal, a summary lists every goal: passed, failed, needs you (and why), or not started.

**When a goal fails or needs you**, the goals after it wait. Its work stays in the box: `:goal continue [answer]` goes on with it and then
with the rest, `:goal out` brings it to your project anyway, `:goal drop` throws it away, and `:goal aside` sets the work
aside so that `:goal continue` starts the next goal. A new goal doesn't go on from that work by itself: it waits until you chose one of these.

With `queue = "skip"` under `[goal]` twinloop sets the work aside by itself and goes on, as long as another goal waits. The next goal starts
from your project as it is, and gets nothing of the failed one: no files, commits, memory notes or packages, nothing in `/tmp`, and no program
still running. A goal that needed the failed one probably fails too. Ctrl+C always stops, and so do two goals in a row that end with an
error of the agent or the service.

**Work that was set aside** is kept outside the box, also after a restart, until you decide. twinloop never deletes it by itself.
With its number in the list: `:goal continue 2 [answer]` puts it back in the box and goes on with its own check, `:goal out 2` brings it to
your project as it is, and `:goal drop 2` throws it away (it asks). Without a number these three mean the goal whose work is in the box.

**Files that need your yes** (`.envrc`, git hooks ...) don't stop the next goal. They stay out of your project and out of that goal, and the
summary names them. `:waiting` goes through them later. The same goes for a file you changed too: yours stays, and
the summary says where the goal's version is.

**After a restart** the list is still there, also if twinloop ended in the middle of a goal, but nothing runs until you type
`:goal continue`. The agent can't reach the list: no tool changes it, and nothing it says or writes is read as a command.

There is no `:queue` and no `:goal always` any more: typing one says where it went.

## One branch per topic: a goal continues, or stands on its own

A branch is a topic, and you make one pull request of it. So a goal that builds on work that isn't merged yet stays on the branch
of that work, and a goal that has nothing to do with it starts a new branch from the main branch.

- **At its start the agent is told the goals before it whose work isn't in main**: for each the first line of its text, its branch
  and the files it changed. twinloop reads the files from the commits it brought out, in the same throwaway box as "in main" below.
  A goal whose work is in main, that you called merged, or whose branch is gone is not named.
- **A goal that continues** works on that goal's branch, on top of its commits. **A goal on its own** starts a new branch from the
  base: the main branch of `origin` as of your last fetch, your own main branch in a project without a remote, or what `base` under
  `[git]` names (see below). The agent can't fetch, and you aren't asked to. So `git fetch` before a goal if the remote moved.
- **You can say which it is in the goal's text**, in your own words: "this continues the goal before", "on its own", or "stay on
  the branch you find". Then the agent follows that and chooses nothing. twinloop doesn't read these words itself: they are for the agent.
- **If you say nothing, the agent chooses**, and the choice stands with its reason on
  [the list of what it decided for you](#what-the-agent-decided-for-you) at the end of the goal. In doubt it continues the earlier
  work, because a goal that needs that work would not run without it.
- **A first goal, with nothing unmerged before it,** stands alone and starts from the base. One exception is left to the agent: if
  the branch you are on holds work of yours that the goal needs, it stays there and notes that as a decision.
- **`:goal` shows which it was**, in a line under each goal that made commits:

```
   1  passed   add a --json option
      on its own
      branch feat/json (twinloop made it) · 3 commits · not merged · :goal merged 1 if it is merged
   2  passed   make --json faster
      continues 1
      branch feat/json (twinloop made it) · 1 commit · not merged · :goal merged 2 if it is merged
   3  passed   add a --csv option
      on its own
      branch feat/csv (twinloop made it) · 2 commits · not merged · :goal merged 3 if it is merged
```

  twinloop finds this from the branch the commits came out on, never from what the agent said or what the goal's text says: a goal
  continues the goal in the list whose commits came out on the same branch last before its own. A goal with commits on two branches
  names both, as in "continues 1 (feat/json) · on its own (feat/csv)". A goal without commits has no such line.
- **Nothing else changes.** The agent only gets words. Commits come out as always, your checkout follows the agent's branch as
  always, and [a protected branch](box.md#protected-branches) stays protected: a commit on one stays in the box. Nothing here asks
  you anything or opens anything.

## Where a goal's work is: its branch, and whether it is in main

A goal's commits come out on a branch, and later you push that branch and merge it. twinloop notes with each goal what it brought out,
and `:goal` shows it under every finished goal:

```
   1  passed   add a --json option
      branch feat/json (twinloop made it) · 3 commits · in main
   2  passed   add a --csv option
      branch feat/csv (twinloop made it) · 2 commits · not merged · :goal merged 2 if it is merged
  in main or not: measured against origin/main as of your last fetch, 2 hours ago
```

- **What is noted.** The branch, the commits, whether twinloop made that branch or it was yours before, and every commit twinloop set
  the branch to. The note comes from what twinloop itself brought out of the box, never from what the agent says, and it lies with the
  list of goals, which the agent can't reach. Only goals are noted: a branch from a plain task comes out as always and is left alone.
- **"in main" is found without a model.** twinloop replays the goal's commits on the main branch in a small throwaway box. What comes
  out empty is in main already. So it is found after "Rebase and merge", where the commits get new names, and after "Squash and
  merge", where they become one. The box holds only the system's programs and your `.git` folder to read: none of your hooks runs, and
  nothing in your repository changes. It is worked out again only when the main branch or the goal's commits changed.
- **"3 of 5 commits in main, the rest not merged"** means what it says: a part was merged.
- **When twinloop can't tell, it says so and guesses nothing**: a maintainer changed the work while merging, the commits are gone
  from your repository, or the project is no git repository. Then you say it: `:goal merged 2` notes that the work of goal 2 is
  merged, and the list shows "merged, as you said". The same command again takes it back. Only you can say it, in the command line.
- **The last line says how old your last fetch is**, because twinloop fetches nothing by itself: it measures against the main
  branch as your repository has it. After a merge on the remote, `git fetch` first, then `:goal`.
- "the branch is gone" and "the branch was changed since twinloop last set it" are said when that is so: you deleted it after the
  merge, or committed on it yourself.
- A finished goal whose work isn't in main stays in the list when new goals come. The others go as before, and `:goal remove <n>`
  takes one out.

**Which branch is the main branch.** Without a setting it is the main branch of `origin` as of your last fetch, and in a project
without a remote your own main branch. Where that is wrong, as in a fork whose work goes to another repository, one line says it:

```toml
[git]
base = "upstream/main"
```

It can stand in the project's `.twinloop.toml`, for everyone, and in your own `.twinloop.local.toml`, which wins when both say it.
It opens nothing, so the shared file's line counts at once, and the start names it. Your settings for all projects don't take this
line, like `protected`. A name that isn't in your repository is said in the list, with nothing measured.

The list itself is only shown. What twinloop does when the main branch moved is the next part.

## Catching up: when the main branch moved

While a goal's branch waits to be merged, other work lands in the main branch. Before a new goal or a task starts, twinloop
looks at every branch that holds unmerged work of a goal, and rebuilds the ones the main branch has moved away from.

- **It compares with the main branch as of your last fetch.** twinloop never fetches by itself. So `git fetch` after a merge.
- **twinloop does the plain work itself, without a model.** In a small throwaway box it replays the branch's commits on the new
  main branch, one by one, with message, author and date unchanged. A commit whose change is in the main branch already is left
  out. Then it runs the check of the last finished goal on that branch, on the rebuilt files, in a box of its own. None of your
  hooks runs, and your repository is only read until the check has passed.
- **Only a rebuild whose check passed comes out.** Until then your branch and your files are as they were.
- **The agent gets a branch only when that fails**: a commit doesn't replay, or the check fails on the result. It is told which
  commits are in the main branch already and which are not, and it rebuilds the branch in the box. twinloop then compares its
  rebuild with your branch: it must stand on the main branch, hold one commit with the same message for every commit that was
  not merged, leave the files you froze as they are, and pass the same check. If it doesn't, the goal that no longer fits
  is [worked again](#a-goal-worked-again-when-its-commits-no-longer-fit-on_conflict). This happens before a goal and with
  `:goal catch up`. Before a plain task twinloop only does what needs no model, and says that a branch waits for the agent.
- **No commit is dropped silently.** Every commit of the branch that is not in the main branch is in the rebuild, also one you
  made there yourself. The agent can't leave one out, and its word that something is merged counts for nothing.
- **Never in the middle of a goal.** A goal that runs while you merge finishes on the old main branch, and its branch is moved
  before the next one starts. A goal that stopped with its work in the box is finished first.
- **When all of a branch is in the main branch**, nothing is rebuilt. Its goals show "in main", and the next work starts from
  the main branch.

```
catching up: branch feat/json is behind origin/main · its 3 commits replay on it · checking: pytest -q
  ✓ the check passed · branch feat/json is rebuilt on origin/main · :undo brings the old one back
  feat/json was pushed to origin before, so its next push must be forced. The command for it:
    git push --force-with-lease origin feat/json
```

**Your branch is replaced only when that is safe.** A rebuilt branch has new commits in place of the old ones, so this is the
one case where twinloop moves a branch of yours other than forward. It does so only if all of this holds, checked on your
computer when the commits come out, from notes the agent can't reach:

- twinloop made the branch itself, in a goal.
- Its tip is the one twinloop last set. So you added no commit to it, and nobody else did.
- The remote's copy of it, as of your last fetch, is missing or is a tip twinloop set. So nobody else pushed to it.
- It is not [a protected branch](box.md#protected-branches) and not the main branch.
- You have no uncommitted changes on it.

The old tip is written down first, so `:undo` brings the branch back as it was. If you are on the branch, your files follow it.

**In every other case, and in any doubt, your branch stays as it is** and the rebuilt work comes out under a new name, such as
`feat/json-2`. twinloop says which reason it was, and `:goal` then says that the old branch holds nothing new any more.
twinloop never deletes a branch: delete the old one yourself when you have looked. `:undo` takes the new branch away again.

**When a replaced branch was pushed before**, the remote still has the old commits, so a plain `git push` is refused. twinloop
says so and prints the command to copy, as above. It never pushes itself. `--force-with-lease` pushes only if the remote still
has what your last fetch saw, so it can't overwrite what someone pushed in between.

**The notes follow the work.** After a rebuild each goal points to its commits on the rebuilt branch, so "in main", "continues"
and the next catching up go on from there. A goal leaves the unmerged ones only when twinloop itself found its work in the main
branch or you said `:goal merged <n>`.

### A goal worked again, when its commits no longer fit (`on_conflict`)

Sometimes bringing the commits over one by one is not enough. The main branch changed the same code in another way, and the
agent can't put the two together, or it does and the check fails on the result. Then twinloop opens **that goal** again, on the
main branch as it is now:

- **Which goal.** The goal whose commit doesn't replay. When every commit replays and only the check fails, it is the goal whose
  check that is: the last finished one on the branch.
- **It is a goal like every goal.** The agent gets the goal's text as you wrote it, with its own check and its frozen files.
  Your limits hold (rounds, minutes, tokens), and so do the reviewer and, if you turned it on, the tester.
- **The version from before is at hand.** Your branch is in the box's git, and the agent is told its commits. So it reads the
  code and the tests it wrote then, and reuses what still fits instead of starting from nothing.
- **Only the goal's own check says that the new version is right.** twinloop takes the files as the agent committed them,
  puts them alone into a fresh box and runs the check there. What lies in the box without a commit is not part of it. Files you
  froze must be as the main branch or the version from before has them.
- **Other work on the same branch stays.** If other goals have commits on the branch, or you do, the agent has to bring each
  over as one commit with its message unchanged, before or after the goal's new commits as they were. twinloop compares that,
  and runs the check of the later work too.
- **The version from before stays untouched until the new one passed.** Then the branch is replaced through the same door as
  in every catching up, under the same conditions, or the new version gets a new name such as `feat/json-2`. `:undo` brings
  the version from before back.
- **If it doesn't pass within your limits, nothing is replaced.** The list of goals stops, and twinloop says which goal it was
  and why. Your branch, your files and the notes are as they were, and nothing of the attempt stays in the box.
  `:goal catch up` tries again.
- **It asks you nothing and opens nothing.** The agent has what it has in every goal, and no more.

```
catching up: branch feat/json is behind origin/main · the commit 3f2a9c1d07be (feat: read json) doesn't replay on origin/main · the agent gets it
catching up: branch feat/json stays as it is: it made no branch catch-up/feat/json · so its goal is worked again
catching up: goal 2 is worked again on origin/main, with its version from before at hand · branch feat/json stays as it is until the new version passed
...
✓ goal reached: the check passed · 2 rounds · 6m
  this is goal 2, worked again on origin/main, because its work on branch feat/json no longer fitted: the commit 3f2a9c1d07be (feat: read json) doesn't replay on origin/main
  ✓ the check passed · branch feat/json is rebuilt on origin/main · :undo brings the old one back
```

`:goal` shows it with the goal from then on:

```
  2 ✓ passed
      Read the settings from a json file.
      worked again on origin/main, because its work no longer fitted: the commit 3f2a9c1d07be (feat: read json) doesn't replay on origin/main · the version from before was at 8c41d2e7a90b
```

After an attempt that did not pass, the line says so instead, with the reason, until the branch is rebuilt or the main branch
moves again.

**To turn it off**, in your own settings (`:config user`):

```toml
[goal]
on_conflict = "stop"
```

Then twinloop stops at the first commit that doesn't replay and tells you which one. The agent doesn't get the branch, no goal
is worked again, and the goals after it wait. What twinloop can rebuild by itself, without a model, it still does.
`"redo"` is the default. Only your own settings are read for this: a line in `.twinloop.toml` or `.twinloop.local.toml`
changes nothing, because a project must not decide how much the agent works on your account.

What it doesn't do: a goal that never passed is not worked again, and neither is a commit that is no goal's (one you made
on the branch yourself). Then the branch stays as it is and twinloop says so, as before. While a goal is worked again, the
test of [all unmerged work together](#all-unmerged-work-as-one-branch-twinlooptogether) waits. It runs right after, on the
new branch.

**Which setting wins.** `on_conflict` answers one question only: what happens when a commit no longer replays. The other
settings answer other questions, and where two meet, the stricter one holds:

- `catch_up` decides *when* a branch is rebuilt, and `on_conflict` decides what happens when that can't be done. So `"stop"`
  holds with `"always"` and with `"needed"`, and a project's `catch_up` line can't make the agent work on a conflict.
- `:goal catch up` overrules `catch_up = "needed"`, and it does not overrule `on_conflict = "stop"`.
- The limits of a goal and its reviewer hold while a goal is worked again. When a limit is used up, the goals stop, also with
  `"redo"`.
- A protected branch is never written, whatever `on_conflict` says.
- A goal that stopped with its work in the box comes first: nothing is caught up and nothing is worked again until it is over.
- `together` is apart from it. When the goal that is finishing clashes with another branch in the test of all work together,
  its own agent gets that, also with `"stop"`, because that goal is still open and nothing finished is worked again.

### Always, or only when needed (`catch_up`)

```toml
[git]
catch_up = "needed"
```

- `"always"`, which holds without the line: a branch is rebuilt as soon as the main branch moved.
- `"needed"`: twinloop only looks whether the branch still fits, which means that every commit replays. A branch that fits is
  left as it is, and `:goal` says "behind main, still fits". It is rebuilt only when it no longer fits, or when you say so with
  `:goal catch up`. This is for projects where every rebuild costs something: a long test run on each push, or reviewers who
  lose their place after a forced push.

The line can stand in the project's `.twinloop.toml`, for everyone, and in your own `.twinloop.local.toml`, which wins when both
say it. It opens nothing, so the shared file's line counts at once, and the start names it. Another value is a mistake that the
start says, and your settings for all projects don't take this line.

**`:goal catch up`** does it now, for every branch that is behind, also with `"needed"` and also one that twinloop left alone
before. It says what it did for each branch, or that there was nothing to do. It needs a moment in which no task runs.

A branch stays as it is, with the reason in `:goal`, when no finished goal on it has a check: then nothing could say whether
the rebuilt branch works.

### The whole flow in your own project

1. Type the goals. Each comes out on a branch: a new one from the main branch, or the branch of the work it continues.
2. Push the branch and open a pull request. twinloop doesn't push by itself:

```
git push -u origin feat/json
```

3. Merge it on GitHub, with any of the three buttons: twinloop finds the work after a merge commit, "Rebase and merge" and
   "Squash and merge".
4. Fetch, so that your repository knows the new main branch:

```
git fetch
```

5. Type the next goal, or `:goal catch up`. twinloop finds which goals are in the main branch now and rebuilds the branches that
   are not. With more than one unmerged branch you can also push `twinloop/together` and merge that one pull request instead. A branch it replaced and that was pushed before needs the forced push it prints. The pull request of that branch
   then shows the rebuilt commits.

### The whole flow in someone else's project

You work in a fork: `origin` is your fork, and the project's own repository is another remote, here `upstream`.

1. Say once where the work goes, in your own `.twinloop.local.toml`, so the shared file stays untouched:

```toml
[git]
base = "upstream/main"
protected = ["main"]
catch_up = "needed"
```

   `"needed"` is the polite choice here: a forced push onto an open pull request makes reviewers read it again.
2. Fetch the project before a goal:

```
git fetch upstream
```

3. Type the goals, then push the branch to your fork and open the pull request against the project:

```
git push -u origin feat/json
```

4. When a maintainer merged it, or asks you to rebase, fetch `upstream` again and type `:goal catch up`. If the maintainer changed
   your work while merging, twinloop can't find it and says "can't tell". Then `:goal merged <n>` says it.

### Two settings on GitHub that matter here

Both are in the repository's settings on GitHub, and twinloop changes neither.

- **"Automatically delete head branches"** deletes the branch on GitHub after its pull request was merged. That fits twinloop:
  the remote's copy is then missing, your own branch stays, and `:goal` says that it holds nothing new any more. Delete it
  yourself with `git branch -d`.
- **"Require branches to be up to date before merging"**, in the rules of the main branch, lets a pull request be merged only
  when its branch holds the newest main branch. With it, keep `catch_up = "always"`, fetch before you go on, and push the
  rebuilt branch with the forced push twinloop prints.

## All unmerged work as one branch (`twinloop/together`)

Each topic has its own branch, and each branch passed its own check. That doesn't say that they work together. So when
the unmerged goals are on more than one branch, twinloop keeps one more branch, `twinloop/together`: the main branch plus all
of them, tested as a whole. One pull request from it takes everything.

- **When it is built.** After a goal's own check passed and before the reviewer looks, and again after
  [catching up](#catching-up-when-the-main-branch-moved).
- **How.** Without a model, in a small throwaway box: the main branch as of your last fetch, then the commits of each unmerged
  branch replayed on it, with message, author and date unchanged. The branches come in the order their goals finished, so the
  goal that just finished is last. None of your hooks runs.
- **The test.** On that version twinloop runs the check of every unmerged goal, each in a box of its own. A command that two
  goals share runs once. It stops at the first that fails.
- **Only a version that passed comes out**, and only as this one branch. Your topic branches and your files stay as they are.
  Nothing else of the throwaway box reaches your project, your git, the agent's box or the memory.
- **It can only hold work back.** It never makes up for a goal's own check that failed: then it doesn't even run.

```
checking: pytest -q
together: origin/main with the branches feat/json, feat/csv, built in a box of its own
  checking all of it: pytest -q tests/test_json.py
  checking all of it: pytest -q
  ✓ all of it passes together (2 checks)
✓ goal reached: the check passed · 1 round · 4m
together: the branch twinloop/together holds origin/main and the branches feat/json, feat/csv · one pull request from it takes all of them
```

**When a check fails there**, the goal that just finished is not passed. The agent gets the output and another round, which
counts like a round after a failed check, with the same limits. It fixes the work of its own goal, and the other branches
stay as they are. The version is built from commits, so work the agent didn't commit is not in it.

**When a commit doesn't replay**, two branches change the same lines. The agent is told the files, and moves its goal's work
on top of the branch it clashes with. The goal then shows as "continues N" in `:goal`, and the two reach you as one branch.

**A timeout or an error is never a pass.** When a check doesn't end in time, can't be used, or the version can't be built, the
goal is held: it stops like a goal that failed, with the reason, and its work stays in the box. The same holds when two
branches of earlier goals clash with each other, which the agent of this goal can't solve. `:goal continue` tries again.

**The branch is replaced under the same conditions as every branch of twinloop's own**, and never otherwise: it must still be
at a commit twinloop set it to, its copy on the remote must be one too, it must not be protected, and you must have no
uncommitted changes on it. `:undo` brings the version before back. A branch of that name that you made, or one you committed
on, is left alone. twinloop says so, and the goal still passes. Delete or rename yours, and the next time it is made anew.

**After catching up** the branch is built and tested again, from the rebuilt branches. Nothing is tested twice: as long as the
main branch, the branches and the checks are the same, the last result stands. `:goal catch up` tests it in any case. Outside
a goal nobody can fix a failure, so then the branch stays at the version that passed before, and `:goal` says what failed.

**When you merged it**, fetch, and type the next goal or `:goal catch up`. twinloop finds every goal's work in the main branch,
and `:goal` names the topic branches and `twinloop/together` as no longer needed. twinloop deletes none of them.

**With one unmerged branch there is none**: that branch is the pull request. An old `twinloop/together` is named as no longer
needed.

**`:goal` shows it under the list**: the branch, what it holds, and the last result with the checks that ran.

```
  together: branch twinloop/together holds origin/main and the branches feat/json, feat/csv · the last test of all of it passed: pytest -q tests/test_json.py · pytest -q
```

### Turning it off (`together`)

```toml
[git]
together = false
```

Then there is no such branch and no test of all work together, and `:goal` says so under the list. This is for projects
where every branch is its own pull request and a full test run is long. The line stands where `base` and `catch_up` stand: in
the project's `.twinloop.toml`, for everyone, and in your own `.twinloop.local.toml`, which wins when both say it. It opens
nothing, so the shared file's line counts at once, and the start names it. Another value than `true` or `false` is a mistake
that the start says.

## Mails while you're away (`:notify`)

twinloop can email you when a goal passed, failed or needs you, when several goals have ended, and when an approval has waited for some minutes.
It's off until you put this into your own config (a project's file can't turn it on or change it):

```toml
[notify]                    # ~/.config/twinloop/config.toml only
email = "me@example.com"    # one address; without it, no mails
command = "msmtp"           # your mail program, options too: "msmtp -a work"
events = ["passed", "failed", "needs_you", "goals", "approval", "limit"]   # leave out what you don't want
approval_minutes = 1        # how long an approval waits before you get a mail
```

Then restart twinloop and type `:notify test`, which sends one now. `:notify` shows what is set, what would keep mails from coming, and how the latest went.

- **You need a mail program** that takes a mail on its standard input and the address as its last word, as `msmtp` and `sendmail` do. Set it up
  and try it first: `printf 'Subject: hi\n\nhi\n' | msmtp me@example.com`. Your password stays in its settings (for msmtp best with `passwordeval`):
  twinloop never reads, stores or logs one, and throws away unread what the program prints, because that could hold one. It only tells you the exit code.
- twinloop starts it itself, on your computer and not in the box, without a shell and without your terminal, so it can't ask you for a password.
  It isn't started if it, or a file its options name, is in a folder the agent can change.
- **What a mail says**: the project's name, the first line of the goal, the result, the time and the new tokens. When several goals ended (the event `goals`), that line and result for each goal.
  When a goal waits for your plan's usage limit (the event `limit`): the goal's first line and until when it waits, one mail for each wait.
  No code, no file contents and nothing the agent wrote: if it needs you, the mail says so, and the question is in twinloop.
- **Approvals** are denied after `approval_timeout` (2 minutes by default). To have time to come back, raise both, for example
  `approval_timeout = 1800` under `[permissions]` and `approval_minutes = 5`. twinloop warns you if an approval would be denied before the mail.
  If you answer in time, no mail goes out. Pressing `v` starts the minutes anew.
- What you stop yourself with Ctrl+C sends nothing.
- **Sending only.** twinloop never reads a reply. The agent has no way to send or change a mail.
- Events within 20 seconds become one mail. A mail that fails never stops or delays a goal: you see one line about it, and it isn't tried again.
  When you quit, a mail that still waits goes out first, for 15 seconds at most.

The bell and the desktop notification are something else: `notify` under `[permissions]`.
