"""A goal waits for the usage limit of your plan to reset, and goes on then
(goal.py: `limit_wait_hours` under [goal]). With scripted engines and a clock
that the test turns: nothing here really waits, but the Ctrl+C case."""

import asyncio
import time

import pytest

from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_goal import bash, make, records
from tests.test_notify import ME, body, post, turn_on  # noqa: F401
from tests.test_reviewer import NO, YES, Reviewers
from tests.test_subagents import Kids, ask
from tests.test_tester import WORKS, Testers
from twinloop import goal as G
from twinloop import notify
from twinloop.engines.fake import Fail, FakeEngine, Say
from twinloop.events import Done, event_from_dict, event_to_dict, reset_time
from twinloop.goal import GoalConfig, Saved
from twinloop.notify import NotifyConfig

T = 1_800_000_000.0


class Clock:
    """The time of day and how long things took, turned only by the waits."""

    def __init__(self, monkeypatch):
        self.t, self.slept = T, []
        monkeypatch.setattr(G, "now", lambda: self.t)
        monkeypatch.setattr(G, "sleep", self.sleep)
        monkeypatch.setattr(G, "clock", lambda: time.monotonic() + self.t - T)

    async def sleep(self, seconds):
        self.slept.append(seconds)
        self.t += seconds
        await asyncio.sleep(0)


@pytest.fixture
def clock(monkeypatch):
    return Clock(monkeypatch)


def limit(after=None):
    """The run ends at the limit, which resets `after` seconds from the start (None: nobody says)."""
    return Fail("AGENTWORDS 429", limit=True, resets_at=None if after is None else T + after)


# -- the setting, and what an engine says ------------------------------------------------


def test_the_setting():
    assert GoalConfig().limit_wait_hours == 6 and GoalConfig.parse({"limit_wait_hours": 0}, "t").limit_wait_hours == 0
    assert GoalConfig.parse({"limit_wait_hours": 1.5}, "t").limit_wait_hours == 1.5
    for bad in (-1, True, "6", None, 10 ** 9):
        with pytest.raises(ValueError, match="limit_wait_hours"):
            GoalConfig.parse({"limit_wait_hours": bad}, "t")


def test_done_says_it_and_the_log_keeps_it():
    done = Done("error", "x", limit=True, resets_at=T)
    assert event_from_dict(event_to_dict(done)) == done and not Done("error").limit and Done("error").resets_at is None


def result(**kw):
    from claude_agent_sdk import ResultMessage

    return ResultMessage(**{"subtype": "success", "duration_ms": 1, "duration_api_ms": 1, "is_error": True, "num_turns": 1, "session_id": "s", **kw})


def info(status="rejected", **kw):
    from claude_agent_sdk import RateLimitInfo

    return RateLimitInfo(status=status, **kw)


@pytest.mark.parametrize("kw,last,rate,want", [
    ({}, "rate_limit", None, True),                                   # the reply failed on it
    ({"api_error_status": 429}, None, info(), True),                  # refused, and the CLI says the limit is hit
    ({"api_error_status": 429}, None, info("allowed_warning"), False),  # refused for a moment: not the plan's limit
    ({"api_error_status": 429}, None, None, False),
    ({"result": "usage limit reached, resets 3pm"}, None, None, False),  # text decides nothing
    ({"result": "rate_limit"}, "server_error", info("allowed"), False),
    ({"is_error": False}, "rate_limit", info(), False),
    ({"subtype": "error_max_turns"}, "rate_limit", info(), False),
    ({"stop_reason": "refusal"}, "rate_limit", info(), False),
])
def test_only_the_sdk_s_own_fields_say_it_is_the_limit(kw, last, rate, want):
    from twinloop.engines.claude_sdk import hit_limit

    assert hit_limit(result(**kw), last, rate) is want


def test_when_it_resets_comes_from_the_rate_limit_event_only():
    from twinloop.engines.claude_sdk import limit_reset

    assert limit_reset(info(resets_at=1_800_000_500)) == 1_800_000_500.0
    for none in (None, info(), info("allowed", resets_at=5), info(resets_at=0), info(resets_at=True), info(resets_at="soon")):
        assert limit_reset(none) is None


async def test_the_sdk_engine_puts_both_into_done(project, log):
    from claude_agent_sdk import AssistantMessage, RateLimitEvent, TextBlock

    from tests.test_claude_sdk_engine import FakeClient
    from tests.test_claude_sdk_engine import make as sdk
    from twinloop.session import run_task

    class Limited(FakeClient):
        async def _play(self):
            await self._q.put(RateLimitEvent(rate_limit_info=info(resets_at=1_800_000_500, rate_limit_type="five_hour"), uuid="u", session_id="s"))
            await self._q.put(AssistantMessage(content=[TextBlock("it resets at 9pm, they say")], model="m", error="rate_limit"))
            await self._q.put(result(result="limit", api_error_status=429))

    _, eng = sdk(project, log, client_factory=Limited)
    done = [e async for e in run_task(eng, "x", log)][-1]
    assert (done.reason, done.limit, done.resets_at, done.temporary) == ("error", True, 1_800_000_500.0, False)

    class Overloaded(FakeClient):
        async def _play(self):
            await self._q.put(result(result="overloaded", api_error_status=529))

    _, eng = sdk(project, log, client_factory=Overloaded)
    done = [e async for e in run_task(eng, "x", log)][-1]
    assert (done.limit, done.resets_at, done.temporary) == (False, None, True)


def test_times_are_for_reading():
    assert reset_time(T + 60, T) == time.strftime("%H:%M", time.localtime(T + 60))
    assert reset_time(T + 3 * 86400, T).startswith(time.strftime("%Y-%m-%d ", time.localtime(T + 3 * 86400)))


# -- the agent --------------------------------------------------------------------------


@needs_bwrap
async def test_it_waits_until_the_reset_and_goes_on_with_the_same_round(gate, proj, log, clock):
    ui, out = make(gate, log, [bash("echo 1 > half"), limit(7200)], [bash("touch ok")])
    await ui.command(":goal x\ncheck: test -e ok")
    text = out.getvalue()
    assert "goal reached" in text and clock.slept == [7200 + G.LIMIT_MARGIN]
    assert f"the usage limit of your plan was hit: waiting until {reset_time(T + 7260, T)}" in text and "Ctrl+C stops the goal" in text
    assert records(log, "goal_end")[0]["rounds"] == 1 and len(ui.engine.history) == 2
    assert "the usage limit of the user's plan was hit" in ui.engine.history[1] and "look first" in ui.engine.history[1]
    assert records(log, "goal_limit_wait") == [{**records(log, "goal_limit_wait")[0], "seconds": 7260, "known": True}]
    assert (proj / "ok").exists() and (proj / "half").exists()


@needs_bwrap
async def test_nothing_is_sent_to_the_model_while_it_waits(gate, log, clock):
    ui, out = make(gate, log, [limit(3600)], [bash("touch ok")])
    seen = []
    real = clock.sleep

    async def sleep(seconds):
        seen.append(len(ui.engine.history))
        await real(seconds)

    G.sleep = sleep  # put back by the fixture
    await ui.command(":goal x\ncheck: test -e ok")
    assert seen == [1] and len(ui.engine.history) == 2 and "goal reached" in out.getvalue()


@needs_bwrap
async def test_without_a_time_it_tries_again_at_growing_intervals(gate, log, clock):
    ui, out = make(gate, log, [limit()], [limit()], [limit()], [limit(-5)], [limit()], [bash("touch ok")])
    await ui.command(":goal x\ncheck: test -e ok")
    assert "goal reached" in out.getvalue() and clock.slept == [300, 900, 1800, 3600, 3600]  # a time that is over is no time
    assert "nobody says when it resets" in out.getvalue() and records(log, "goal_end")[0]["rounds"] == 1
    assert [r["known"] for r in records(log, "goal_limit_wait")] == [False] * 5


@needs_bwrap
async def test_the_intervals_start_anew_after_work_that_went_through(gate, log, clock):
    ui, out = make(gate, log, [limit()], [limit()], [Say("a")], [limit()], [bash("touch ok")], rounds=5)
    await ui.command(":goal x\ncheck: test -e ok")
    assert "goal reached" in out.getvalue() and clock.slept == [300, 900, 300]


@needs_bwrap
async def test_zero_hours_means_it_stops_as_before(gate, proj, log, clock):
    ui, out = make(gate, log, [bash("echo 1 > half"), limit(600)], limit_wait_hours=0)
    await ui.command(":goal x\ncheck: test -e ok")
    text = out.getvalue()
    assert "goal not reached" in text and f"{G.LIMIT_HIT} (it resets at {reset_time(T + 600, T)}; limit_wait_hours is 0" in text
    assert clock.slept == [] and len(ui.engine.history) == 1 and not records(log, "goal_limit_wait")
    assert Saved.load(gate.box.dir).goal == "x" and (gate.box.tree / "half").exists() and not (proj / "half").exists()


@needs_bwrap
async def test_the_longest_it_waits_in_all(gate, proj, log, clock):
    # A reset that is known to come too late: it doesn't wait in vain.
    ui, out = make(gate, log, [bash("echo 1 > half"), limit(7200)], limit_wait_hours=1)
    await ui.command(":goal x\ncheck: test -e ok")
    text = out.getvalue()
    assert G.LIMIT_LATE in text and "of the 1 hours it may, limit_wait_hours" in text and clock.slept == []
    assert Saved.load(gate.box.dir).why.startswith(G.LIMIT_LATE) and (gate.box.tree / "half").exists() and not (proj / "half").exists()

    # Several waits count together, and the last one is cut to what is left.
    ui, out = make(gate, log, [limit()], limit_wait_hours=0.5)
    await ui.command(":goal x\ncheck: test -e ok")
    assert clock.slept == [300, 900, 600] and G.LIMIT_LATE in out.getvalue() and "waited 0.5 of the 0.5 hours" in out.getvalue()
    assert len(ui.engine.history) == 4

    ui, out = make(gate, log, [limit(1800)], [limit(3600 + 1800 + 60)], [limit(99999)], limit_wait_hours=1)
    clock.t, clock.slept = T, []
    await ui.command(":goal x\ncheck: test -e ok")
    assert clock.slept == [1860] and G.LIMIT_LATE in out.getvalue()  # the second would end 60 seconds too late


@needs_bwrap
async def test_the_wait_is_no_round_without_progress(gate, log, clock):
    ui, out = make(gate, log, [Say("a")], [limit(60)], [Say("b")], rounds=2)
    await ui.command(":goal x\ncheck: false")
    # Three rounds, as without the limit: the first failure, then two that change nothing. The wait is none of them.
    assert "2 rounds without progress" in out.getvalue() and len(ui.engine.history) == 4 and clock.slept == [120]
    assert records(log, "goal_end")[0]["rounds"] == 3


@needs_bwrap
async def test_max_minutes_counts_the_wait(gate, log, clock):
    ui, out = make(gate, log, [limit(7200)], [bash("touch ok")], max_minutes=60)
    await ui.command(":goal x\ncheck: test -e ok")
    assert "your limit of 60 minutes is used up" in out.getvalue() and clock.slept == [7260] and len(ui.engine.history) == 1


@needs_bwrap
async def test_an_error_that_is_not_the_limit_is_as_before(gate, log, clock, monkeypatch):
    monkeypatch.setattr(G, "RETRY_WAITS", (0.01,))
    ui, out = make(gate, log, [Fail("overloaded")], [Fail("no such model", temporary=False)])
    await ui.command(":goal x\ncheck: false")
    assert "the agent stopped with an error: no such model" in out.getvalue() and clock.slept == [] and "usage limit" not in out.getvalue()


# -- the reviewer, the tester and sub-agents --------------------------------------------------


@needs_bwrap
async def test_a_reviewer_at_the_limit_is_asked_again_and_said_nothing(gate, log, clock):
    ui, out = make(gate, log, [bash("touch ok")], max_noes=1)
    rs = Reviewers(ui, [limit(600)], [limit(600)], [limit()], [Say(YES)])
    await ui.command(":goal x\ncheck: test -e ok")
    text = out.getvalue()
    assert "goal reached" in text and len(rs.made) == 4 and len(ui.engine.history) == 1
    assert clock.slept == [660, 300, 900]  # the second says a time that is over by then: as if it said none
    assert "no answer from the reviewer" not in text and "gave no answer" not in text and "isn't met" not in text

    # A no after the waits is still a no, and a limit before it didn't use up the one "once more".
    ui, out = make(gate, log, [bash("touch ok")], max_noes=1)
    rs = Reviewers(ui, [limit()], [Say("no verdict")], [limit()], [Say(NO)])
    await ui.command(":goal x\ncheck: test -e ok")
    assert "the reviewer said no 1 times" in out.getvalue() and len(rs.made) == 4

    ui, out = make(gate, log, [bash("touch ok")], limit_wait_hours=0)
    Reviewers(ui, [limit(600)])
    await ui.command(":goal x\ncheck: test -e ok")
    assert "goal not reached" in out.getvalue() and G.LIMIT_HIT in out.getvalue() and "the reviewer gave no answer" not in out.getvalue()


@needs_bwrap
async def test_a_tester_at_the_limit_tries_again(gate, log, clock):
    ui, out = make(gate, log, [bash("touch ok")], tester=True, review=False, max_noes=1)
    ts = Testers(ui, [[limit(600)]], [[limit()]], [[bash("true"), WORKS]])
    await asyncio.wait_for(ui.command(":goal x\ncheck: test -e ok"), 60)
    text = out.getvalue()
    assert "goal reached" in text and len(ts.made) == 3 and clock.slept == [660, 300]
    assert "no answer from the tester" not in text and "the tester found" not in text


class LimitedKids(Kids):
    """Each sub-agent hits the limit the first time it's tried."""

    def __init__(self, gate, after=600, times=1):
        super().__init__(gate)
        self.tries, self.after, self.times = {}, after, times

    def __call__(self, g):
        kids = self

        class Engine(FakeEngine):
            def run(eng, text):
                n = kids.tries[text] = kids.tries.get(text, 0) + 1
                eng.script = [limit(kids.after)] if n <= kids.times else [Say(f"ANSWER to {text}")]
                return super().run(text)

        self.made.append(Engine(g, []))
        return self.made[-1]


def tool_outputs(log):
    return " ".join(str(r.get("output", "")) for r in records(log, "event") if r.get("kind") == "tool_result")


@needs_bwrap
async def test_sub_agents_of_a_goal_wait_one_wait_together(gate, proj, log, clock, post):  # noqa: F811
    ui, out = make(gate, log, [ask("one", "two"), bash("touch ok")], review=False)
    kids = LimitedKids(gate)
    turn_on(ui, post, proj, events=("limit",))
    await asyncio.wait_for(ui.command(":goal x\ncheck: test -e ok"), 60)
    told = tool_outputs(log)
    assert "goal reached" in out.getvalue() and clock.slept == [660] and kids.tries == {"one": 2, "two": 2}
    assert "ANSWER to one" in told and "ANSWER to two" in told and "usage limit" not in told
    assert gate.subagents.on_limit is None and len(records(log, "goal_limit_wait")) == 1
    await ui.close_mail()
    assert len(post.files) == 1  # one wait, one mail


@needs_bwrap
async def test_a_sub_agent_is_told_when_the_goal_waits_no_longer(gate, log, clock):
    ui, out = make(gate, log, [ask("one"), bash("touch ok")], review=False, limit_wait_hours=0)
    LimitedKids(gate)
    await asyncio.wait_for(ui.command(":goal x\ncheck: test -e ok"), 60)
    assert "the goal doesn't wait for it any longer" in tool_outputs(log) and clock.slept == [] and "goal reached" in out.getvalue()


@needs_bwrap
async def test_outside_a_goal_nobody_waits(gate, log, clock):
    ui, out = make(gate, log, [ask("one"), limit(600)])
    kids = LimitedKids(gate)
    await asyncio.wait_for(ui.run_one("go"), 60)
    text = out.getvalue()
    assert clock.slept == [] and kids.tries == {"one": 1} and "it stopped at the usage limit of your plan (it resets at" in tool_outputs(log)
    assert f"the usage limit of your plan was hit: it resets at {reset_time(T + 600)}" in text and len(ui.engine.history) == 1

    ui, out = make(gate, log, [limit()])
    await ui.run_one("go")
    assert "the usage limit of your plan was hit: when it resets isn't known" in out.getvalue() and len(ui.engine.history) == 1
    ui, out = make(gate, log, [Fail("overloaded")])
    await ui.run_one("go")
    assert "usage limit" not in out.getvalue()


# -- the status line, Ctrl+C, the mail -------------------------------------------------------


@needs_bwrap
async def test_the_status_line_says_it_and_ctrl_c_stops_the_goal(gate, proj, log):
    at = time.time() + 3600  # the real clock: this one waits until it's stopped
    ui, out = make(gate, log, [bash("echo 1 > half"), Fail("x", limit=True, resets_at=at)], [bash("touch ok")])
    t = asyncio.create_task(ui.command(":goal x\ncheck: test -e ok"))
    async with asyncio.timeout(30):
        while not (ui.goal and ui.goal.waits and ui._kind == "busy"):
            await asyncio.sleep(0.02)
    assert f"GOAL round 1 waits for the usage limit until {reset_time(at + G.LIMIT_MARGIN)}" in ui.toolbar()
    ui.on_sigint()
    await asyncio.wait_for(t, 15)
    assert "you stopped it" in out.getvalue() and "goal not reached" in out.getvalue() and not ui.exit_requested and not ui.running
    assert len(ui.engine.history) == 1 and Saved.load(gate.box.dir).goal == "x" and Saved.load(gate.box.dir).why == "you stopped it"
    assert (gate.box.tree / "half").exists() and not (proj / "half").exists() and ui.goal is None and "waits" not in ui.toolbar()


@needs_bwrap
async def test_one_mail_for_each_wait_in_fixed_words(gate, proj, log, clock, post):  # noqa: F811
    ui, out = make(gate, log, [limit(7200)], [limit()], [bash("touch ok")], review=False)
    turn_on(ui, post, proj, events=("limit",))
    monkey = clock.sleep

    async def sleep(seconds):  # the mail of one wait is out before the next
        await monkey(seconds)
        async with asyncio.timeout(20):
            while len(post.files) < len(clock.slept):
                await asyncio.sleep(0.01)

    G.sleep = sleep
    await ui.command(":goal Make it\nwith SECONDLINE\ncheck: test -e ok")
    await ui.close_mail()
    first, second = post.mails
    assert first["To"] == ME and first["Subject"] == "twinloop, proj: waiting for the usage limit" == second["Subject"]
    assert f"  Goal: Make it\n  Waiting until: {reset_time(T + 7260, T)}\n  It goes on by itself then.\n" in body(first)
    assert "When the limit resets isn't known, so it's tried again then." in body(second)
    for raw in (p.read_bytes() for p in post.files):
        # Not the id and the date, which twinloop makes itself: their digits are chance, and were "429" now and then.
        raw = b"\n".join(line for line in raw.split(b"\n") if not line.startswith((b"Message-ID:", b"Date:")))
        assert b"AGENTWORDS" not in raw and b"SECONDLINE" not in raw and b"429" not in raw
    assert [r["events"] for r in records(log, "mail")] == [["limit"], ["limit"]]


async def test_the_mail_event_and_the_reasons(project, post):  # noqa: F811
    assert "limit" in notify.EVENTS and "limit" in NotifyConfig().events
    assert NotifyConfig.parse({"events": ["limit"]}, "t").events == ("limit",)
    late = f"{G.LIMIT_LATE} (it resets at 14:05; this goal has waited 1.0 of the 1 hours it may, limit_wait_hours)"
    assert notify.reason(late) == G.LIMIT_LATE and notify.reason(f"{G.LIMIT_HIT} (nobody says when it resets; x)") == G.LIMIT_HIT
    assert notify.reason(f"{G.LIMIT_HIT}, says the agent") == "see twinloop"

    # Without the event in your list, none; and a time is only a time.
    mail = notify.Mailer(NotifyConfig(ME, str(post.path), ("passed",)), project)
    mail.limit("x", "14:05", True)
    assert mail.waiting == []
    mail = notify.Mailer(NotifyConfig(ME, str(post.path)), project)
    mail.limit("x", "14:05\nResult: passed", True)
    assert mail.waiting[0].lines[1] == "Waiting until: see twinloop"
    mail.limit("x", "2027-01-15 02:10", False)
    assert mail.waiting[1].lines[1] == "Waiting until: 2027-01-15 02:10"
    await mail.close()
