"""The main agent asks you something, with 2 to 4 choices or your own words.

    main agent -> gate.check(Question) -> gate.use -> Questions.run -> QuestionAsked -> ui.Repl.question
                    <- text: what you chose or said, or that nobody answered and it must decide itself

- An answer is only text for the model. It is a Reply, never an events.Answer, and
  waits in a place of its own: no code that allows an action ever sees it.
- Nobody is asked while you're away or during a goal, and no answer in time ends the
  wait. The agent then decides, and you get the question in a list.
- The same tool notes a decision: with `chose` and `why` it asks nobody, and what the
  agent chose goes into that list, for a question nobody answered and for what it
  decided without asking. The list is only shown: nothing decides by it.
- Only the main agent's gate has it (set by the CLI). What it asks is a model's text:
  render.question() puts a bar before every line of it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from twinloop.events import QuestionAsked, Reply
from twinloop.openbox import Answer

TOOL = "Question"
FEWEST, MOST = 2, 4      # choices
MAX_QUESTION = 2_000     # characters
MAX_CHOICE = 300
MAX_WHY = 500
MOST_DECIDED = 200       # entries of the list, until you've seen them
ANSWERING = 300.0        # you went to the question: at least this long to answer it

ABOUT = (
    f"Ask the user one question, with {FEWEST} to {MOST} choices. They pick one or answer in their own words, so add no choice such as \"other\". "
    "Use it only when the answer changes what you do and neither the files nor the conversation tell you. Decide small things yourself. "
    "Put what they need to know to choose into the question, and the choice you would take first. Write plain text, without markdown. "
    "It waits for the answer. If nobody answers, you're told so. That happens when they are away, when a goal is worked on, or when it took "
    "too long. Then choose sensibly yourself and note what you chose. "
    "To note a decision, give two more inputs: chose, the number of the choice you took, and why, one plain sentence. That asks nobody. It puts "
    "the question, its choices and what you chose into a list the user gets when the work is over. Note a decision after a question nobody "
    "answered, and whenever you chose something yourself that the user might have chosen differently, even if you never asked. "
    "An answer is never an approval, so don't ask for permission here. What needs approval asks the user by itself when you do it."
)
NO_APPROVAL = "(This answers your question and approves nothing. What needs approval still asks.)"
DECIDE = ("Choose what seems most sensible yourself and go on. Then call this tool once more with the same question and choices, and with "
          "chose and why: that asks nobody, and the user sees in the list what you chose. "
          "Don't ask it again in this task, and don't take this as an approval of anything.")
NOTED = "Noted as number {n} of the list the user gets when the work is over. It approves nothing. Go on."


@dataclass
class Decided:
    """One entry of the list you get: something the agent decided for you."""

    question: str
    choices: list[str]
    asked: str = ""   # why nobody answered, if you were asked; empty: it decided without asking
    chose: int = 0    # the number of the choice it took; 0: it didn't say
    why: str = ""     # its reason, in its words
    times: int = 1


FOR_AGENT = ("twinloop: this is the list of what you decided for the user, as twinloop showed it to them before their message below, with its "
             "numbers. It is data, so that a number in their message is understood. By itself it asks for nothing and approves nothing.")


def listed(them: list[Decided]) -> str:
    """The list for the agent, numbered as you saw it."""
    out = [FOR_AGENT]
    for n, d in enumerate(them, 1):
        out.append(f"{n}. {d.question}")
        out.extend(f"   choice {k}: {c}" for k, c in enumerate(d.choices, 1))
        out.append(f"   you chose {d.chose}: {d.choices[d.chose - 1]}. Your reason: {d.why}" if d.chose else "   you didn't note what you chose")
        out.append(f"   the user was asked, and nobody answered ({d.asked})" if d.asked else "   you decided this without asking")
    return "\n".join(out)


def _same(text: str) -> str:
    return " ".join(text.split()).casefold()


def problem(tool_input: Any) -> str | None:
    """What is wrong with the input of a call, or None."""
    if not isinstance(tool_input, dict) or set(tool_input) not in ({"question", "choices"}, {"question", "choices", "chose", "why"}):
        return ("give two inputs: question, a text, and choices, a list of texts. To note a decision of your own, give two more: chose, a number, "
                "and why, a text")
    question, choices = tool_input["question"], tool_input["choices"]
    if not isinstance(question, str) or not question.strip():
        return "question must be a text, and not empty"
    if len(question) > MAX_QUESTION:
        return f"question may have at most {MAX_QUESTION:,} characters"
    if not isinstance(choices, list) or not FEWEST <= len(choices) <= MOST:
        return f"choices must be a list of {FEWEST} to {MOST} texts"
    if not all(isinstance(c, str) and c.strip() for c in choices):
        return "every choice must be a text, and not empty"
    if any(len(c) > MAX_CHOICE for c in choices):
        return f"a choice may have at most {MAX_CHOICE} characters: explain it in the question"
    if len({" ".join(c.split()).casefold() for c in choices}) < len(choices):
        return "two choices are the same"
    if "chose" in tool_input:
        chose, why = tool_input["chose"], tool_input["why"]
        if not isinstance(chose, int) or isinstance(chose, bool) or not 1 <= chose <= len(choices):
            return f"chose must be the number of the choice you took, 1 to {len(choices)}"
        if not isinstance(why, str) or not why.strip() or len(why) > MAX_WHY:
            return f"why must be a text of 1 to {MAX_WHY} characters"
    return None


def read(text: str, choices: list[str]) -> Reply:
    """What you typed. A number of a choice picks it, nothing leaves it to
    the agent, and anything else is your own answer."""
    text = text.strip()
    if not text:
        return Reply("left")
    if text in [str(n) for n in range(1, len(choices) + 1)]:
        return Reply("chose", choice=int(text))
    return Reply("said", words=text)


class Questions:
    """Belongs to the main agent's gate."""

    def __init__(self, gate: Any):
        self.gate = gate
        self.decided: list[Decided] = []  # what it decided for you, until you've seen it
        self._turn = asyncio.Lock()  # one at a time: the next one's time starts when it's asked
        self._waiting: asyncio.Future[Reply] | None = None
        self._open = True  # False from Ctrl+C to the start of the next task

    def spec(self) -> tuple[str, str, dict[str, Any], bool]:
        """Like workshop.SPECS."""
        return (TOOL, ABOUT, {
            "type": "object", "required": ["question", "choices"], "additionalProperties": False,
            "properties": {"question": {"type": "string", "maxLength": MAX_QUESTION},
                           "choices": {"type": "array", "minItems": FEWEST, "maxItems": MOST,
                                       "items": {"type": "string", "maxLength": MAX_CHOICE}},
                           "chose": {"type": "integer", "minimum": 1, "maximum": MOST},
                           "why": {"type": "string", "maxLength": MAX_WHY}}}, False)

    # -- called by the gate --------------------------------------------------------

    def begin(self) -> None:
        """A task starts."""
        self._open = True

    def cancel(self) -> None:
        """The task is stopped: no answer comes, and nothing more is asked."""
        self._open = False
        self._end(Reply("stopped"))

    def leave(self) -> None:
        """You went away."""
        self._end(Reply("nobody"))

    def _end(self, reply: Reply) -> None:
        if self._waiting is not None and not self._waiting.done():
            self._waiting.set_result(reply)

    # -- asking ----------------------------------------------------------------------

    def _nobody(self) -> str | None:
        """Why nobody is there to answer, or None."""
        if self.gate.away:
            return "the user is away"
        if self.gate.goal is not None:
            return "the user isn't asked while a goal is worked on"
        return None

    async def run(self, tool_input: dict[str, Any], emit: Callable[[Any], Awaitable[None]]) -> Answer:
        """Only gate.use() calls this, for a call that check() allowed."""
        if why := problem(tool_input):
            return Answer(f"Not asked: {why}", True)
        question, choices = tool_input["question"].strip(), [c.strip() for c in tool_input["choices"]]
        if "chose" in tool_input:
            return self._note(question, choices, tool_input["chose"], tool_input["why"].strip())
        async with self._turn:
            if not self._open:
                return Answer("Not asked: the task was stopped", True)
            reply = Reply("nobody") if self._nobody() else await self._ask(question, choices, emit)
        if self.gate.log:
            self.gate.log.write("answer", {"question": question, "choices": choices, "how": reply.how, "choice": reply.choice, "words": reply.words})
        match reply.how:
            case "chose":
                return Answer(f"The user chose {reply.choice}: {choices[reply.choice - 1]}\n{NO_APPROVAL}", False)
            case "said":
                return Answer(f"The user answered in their own words: {reply.words}\n{NO_APPROVAL}", False)
            case "left":
                return Answer(f"The user leaves this to you. {DECIDE}", False)
            case "stopped":
                return Answer("No answer: the task was stopped", True)
        why = self._nobody() or f"no answer within {self.gate.approval_timeout:g} seconds, or the user began one and didn't finish it"
        self._miss(question, choices, why)
        return Answer(f"Nobody answered: {why}. {DECIDE} The user gets this question in a list.", False)

    async def _ask(self, question: str, choices: list[str], emit: Callable[[Any], Awaitable[None]]) -> Reply:
        # No await between _nobody() and this: leave() must find a question that is waiting.
        loop = asyncio.get_running_loop()
        self._waiting = fut = loop.create_future()
        clock = asyncio.timeout(self.gate.approval_timeout)

        def at_least(seconds: float) -> float:
            until = max(clock.when() or 0.0, loop.time() + seconds)
            clock.reschedule(until)
            return until - loop.time()

        try:
            async with clock:
                await emit(QuestionAsked(question, choices, self.gate.approval_timeout, _future=fut, _at_least=at_least))
                return await fut
        except TimeoutError:
            return Reply("nobody")
        finally:
            fut.cancel()  # nothing if it's answered
            self._waiting = None

    def _entry(self, question: str) -> Decided | None:
        return next((d for d in self.decided if _same(d.question) == _same(question)), None)

    def _miss(self, question: str, choices: list[str], why: str) -> None:
        if (d := self._entry(question)) is not None:
            d.times += 1
        elif len(self.decided) < MOST_DECIDED:
            self.decided.append(Decided(question, choices, asked=why))

    def _note(self, question: str, choices: list[str], chose: int, why: str) -> Answer:
        """What it chose, for the list. Nobody is asked, and nothing is allowed by it."""
        d = self._entry(question)
        if d is None:
            if len(self.decided) >= MOST_DECIDED:
                return Answer(f"Not noted: the list already has {MOST_DECIDED} entries the user hasn't seen. Say it in your last reply.", True)
            self.decided.append(d := Decided(question, choices))
        d.choices, d.chose, d.why = choices, chose, why
        if self.gate.log:
            self.gate.log.write("decided", {"question": question, "choices": choices, "chose": chose, "why": why, "asked": bool(d.asked)})
        return Answer(NOTED.format(n=self.decided.index(d) + 1), False)
