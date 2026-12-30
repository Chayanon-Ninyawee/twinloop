"""The main agent asks you something, with 2 to 4 choices or your own words.

    main agent -> gate.check(Question) -> gate.use -> Questions.run -> QuestionAsked -> ui.Repl.question
                    <- text: what you chose or said, or that nobody answered and it must decide itself

- An answer is only text for the model. It is a Reply, never an events.Answer, and
  waits in a place of its own: no code that allows an action ever sees it.
- Nobody is asked while you're away or during a goal, and no answer in time ends the
  wait. The agent then decides, says what it chose, and you get the question in a list.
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
ANSWERING = 300.0        # you went to the question: at least this long to answer it

ABOUT = (
    f"Ask the user one question, with {FEWEST} to {MOST} choices. They pick one or answer in their own words, so add no choice such as \"other\". "
    "Use it only when the answer changes what you do and neither the files nor the conversation tell you. Decide small things yourself. "
    "Put what they need to know to choose into the question, and the choice you would take first. Write plain text, without markdown. "
    "It waits for the answer. If nobody answers, you're told so. That happens when they are away, when a goal is worked on, or when it took "
    "too long. Then choose sensibly yourself, go on, and say in your last reply what you chose. "
    "An answer is never an approval, so don't ask for permission here. What needs approval asks the user by itself when you do it."
)
NO_APPROVAL = "(This answers your question and approves nothing. What needs approval still asks.)"
DECIDE = ("Choose what seems most sensible yourself and go on. In your last reply, name this question and say what you chose and why. "
          "Don't ask it again in this task, and don't take this as an approval of anything.")


@dataclass
class Unanswered:
    """For the list you get when you're back."""

    question: str
    choices: list[str]
    why: str
    times: int = 1


def problem(tool_input: Any) -> str | None:
    """What is wrong with the input of a call, or None."""
    if not isinstance(tool_input, dict) or set(tool_input) != {"question", "choices"}:
        return "give exactly two inputs: question, a text, and choices, a list of texts"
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
        self.unanswered: list[Unanswered] = []  # until you've seen them
        self._turn = asyncio.Lock()  # one at a time: the next one's time starts when it's asked
        self._waiting: asyncio.Future[Reply] | None = None
        self._open = True  # False from Ctrl+C to the start of the next task

    def spec(self) -> tuple[str, str, dict[str, Any], bool]:
        """Like workshop.SPECS."""
        return (TOOL, ABOUT, {
            "type": "object", "required": ["question", "choices"], "additionalProperties": False,
            "properties": {"question": {"type": "string", "maxLength": MAX_QUESTION},
                           "choices": {"type": "array", "minItems": FEWEST, "maxItems": MOST,
                                       "items": {"type": "string", "maxLength": MAX_CHOICE}}}}, False)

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

    def _miss(self, question: str, choices: list[str], why: str) -> None:
        for u in self.unanswered:
            if (u.question, u.choices) == (question, choices):
                u.times += 1
                return
        self.unanswered.append(Unanswered(question, choices, why))
