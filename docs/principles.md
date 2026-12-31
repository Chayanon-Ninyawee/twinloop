# The principles of twinloop

Every change to twinloop is judged by this page. A feature that serves none of
the five principles below is not needed, and one that works against them is
wrong, however useful it looks. How the parts are built is in
[`architecture.md`](architecture.md) and [`box-design.md`](box-design.md).

## The five principles

1. **Each side does the work that only it can do.**
2. **The agent lives in a virtual world where it may do anything, because
   nothing there is real.**
3. **Something becomes real only by crossing a border, and every crossing is a
   door that you opened in your settings.**
4. **A door opens by your yes or by evidence, never by the agent's words.**
5. **You never have to watch the agent. You try its work once, when you take it
   as your own.**

## What each side is able to do

This is about ability, not about what is allowed. The rights in the next part
follow from it.

**You can, and the agent cannot:**

- **Know what you want.** You are the only source of the purpose, and only you
  can tell whether a result is what you meant.
- **Know what is not written down:** who uses the software, what comes next,
  what was tried before and why it was dropped.
- **See the real thing:** the real program on your real computer, with your
  real accounts, and whether it is pleasant to use.
- **Judge what is worth it:** what matters, what is good enough, when to stop.
- **Carry the consequences.** The name, the account and the money are yours.
- **Be trusted.** You can hold a key. The agent can be turned by any text it
  reads.
- **Stay the same person over time,** and notice after weeks that a project
  drifts.

**The agent can, and you cannot:**

- **Read everything,** the whole code and long logs, in minutes and without
  getting bored.
- **Work without getting tired,** at night and in several copies at once.
- **Try and throw away:** write a thing three ways and keep one.
- **Be rewound, copied and restarted.**
- **Do the tedious part completely,** every test and every case, each time.
- **Be given exactly the knowledge you choose,** such as a reviewer that has
  heard nothing from the author.
- **Be recorded completely.**

**Where each is weak.** The agent is wrong with full confidence, doesn't know
what it doesn't know, and has nothing to lose. You are slow, have little
attention, stop reading questions that come often, and are sometimes away.

**So:** twinloop asks you only for what only you can give, which is the
purpose, the unwritten knowledge, a look at the real thing, a judgement of
worth, and your name under what is shared. It never asks you for reading work,
which the agent does better. It asks before the building starts, when an
answer costs nothing: a goal begins with the agent's questions to you, and what
it decides for you later is listed in full. And it should use what only an agent can do:
being copied, rewound and given chosen knowledge.

## Who does what

There are three parties, and each has one role. **The agent acts, twinloop
carries, you decide.**

| | The agent | twinloop | You |
|---|---|---|---|
| Role | acts, inside the world only | carries things across a border, by fixed rules | decide what the rules are, and say yes |
| Trusted? | no: neither its words nor its work | yes: it is a program you installed, and it uses no model to decide | yes |

**The agent may, without asking:** read, change and delete anything in its copy
of the project; run any program there; install packages from the known
registries; commit in the copy's git; use the browser, the screen and a virtual
machine inside; read the documentation sites; write memory notes; start
sub-agents that only read.

**The agent may ask for:** another web page or a search, a command on your
computer, a push, and an answer to a question. It may use what you opened
(a folder, a program, one exact command, an MCP server) and chooses only when.

**The agent never:** opens or closes a door, changes a setting, sees a key or a
secret file, works on your real files, decides that a goal is reached, changes
the check or a frozen file, answers a question in your place, makes a pull
request, merges, or moves the main branch.

**twinloop, by itself:** copies the project in and the work out, with a backup;
holds back what would run by itself; runs your check in a fresh box; starts the
reviewer and the tester; waits for a usage limit; sends the commit you said yes
to. It never chooses what the work is.

**Only you:** set a goal, its check and its frozen files; open and close doors;
say yes or no; undo and rewind; start a review and pick what gets fixed; trust
a skill, a project's instructions or memory changed elsewhere; take what waits;
merge, make a pull request and release; install a new twinloop.

## 2. A virtual world where nothing is real

The box is a private copy of the project, and inside it nothing asks. The agent
edits, builds, tests, commits and breaks things as it likes.

- **Make the world complete.** When the agent needs something from outside, the
  first question is whether it can be brought inside, and only the second is
  whether a door should open. The browser, the screen and the virtual machine
  exist for this reason.
- **Without a world there is no work.** If the box can't be built, nothing runs.
  twinloop never falls back to the real project.
- **The world must hold a bad model too.** Nothing about the box may depend on
  the agent being clever or well meant, so every engine gets the same walls.

## 3. Borders and doors

There are three borders, and work crosses them in this order.

| Border | What crosses | Who decides |
|---|---|---|
| The box to your project | files and commits, after each task | twinloop's rules, with an undo; what runs by itself waits for you |
| Your project to your computer and the network | commands outside, the web, a push | a door in your settings, or your yes |
| Your computer to what you share | a merge, a pull request, a release | you alone |

- **The settings are the whole truth.** What the agent may do is exactly what
  your settings say. Nothing is granted by a hidden default or a side effect,
  and a project's own file opens nothing until you said yes to the line.
- **You can always see it.** `:access` shows every door that is open now.
- **Secrets are real things.** Keys, logins and secret files never enter the
  world, so nothing done in it can carry them out.
- **What you share is yours.** A pull request is your code under your name. The
  agent makes none, merges nothing and never moves the main branch.

## 4. A yes or evidence, never words

- **Evidence is what twinloop measured itself.** A goal is reached by the exit
  code of your check in a fresh box. The risk shown beside a question is
  twinloop's own reading of the command. The reviewer and the tester hear
  nothing from the agent and can only hold work back.
- **About a door, the agent chooses at most when.** What is sent, where it goes
  and which program runs are fixed by you or by twinloop.
- **A question must be one you can judge.** It shows what will happen in full
  and what to look at. A question you can't judge should be a rule. Questions
  must stay rare, because people stop reading those that come often.
- **Doubt means no.** An error, a timeout, a missing answer and an unclear
  answer all refuse.
- **You can always tell who speaks.** Every screen line that a model wrote
  starts with a bar, and so does every line a program printed. twinloop's own
  lines never do, so nothing a model writes can pass for one of them.

## 5. No watching, one try

- **Undo comes before asking.** Because work is disposable, a backup is worth
  more than a question. Every change to the project can be taken back.
- **Reading is welcome and never required for safety.** Nothing that is safe in
  the world becomes unsafe because you didn't read it.
- **The one try is at the last border.** Before you merge or release, the work
  is still only a branch. You use the result and say whether it is what you
  wanted. twinloop's part is to make that short: what changed, which tests
  changed, and which files decide what runs.
- **The result backs up the words.** The agent's summary stays, and beside it
  the end of a goal shows what really came out: the output of your check, of
  the commands you asked to see (`show:`), and of what the tester ran.
- **You can be away.** Goals run, wait for a usage limit and queue up without
  you, and a list tells you afterwards what was decided in your absence.

## Habits that keep it understandable

- **One way to do a thing.** No second command, key or setting for what another
  already does.
- **Nothing silent.** What twinloop leaves out, holds back or decides for you is
  said, with the reason.
- **Limits are settings.** A number that can stop your work is yours to change.
- **Understood comes before short**, in everything written for you.

## What the principles ask for that isn't built

- **The clean test run inside the world.** Today the tests on a clean machine
  run only at GitHub, so the agent's work has to leave to be tested there. A
  fresh box or the virtual machine should run the same job (principle 2).
- **A door that opens by a setting plus evidence.** The first case is pushing a
  branch after a reached goal, as a backup. It needs a name and one set of
  rules, not a special case (principle 4).
- **Attention is never counted.** Nothing shows how many questions a task cost
  you (principle 5).
- **What only an agent can do is hardly used.** One box makes one attempt at a
  time, and nothing tries a task several ways and keeps the best (principle 1).

## What doesn't fit

- **`--no-box`** works on the real computer and asks before each change. That is
  watching, the opposite of principles 2 and 5. It exists for work on the system
  itself, which no copy can stand in for. It stays an exception that you choose
  each time. Whether it should grow at all is open.
