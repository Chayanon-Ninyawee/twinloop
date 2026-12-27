"""`:usage` (usage.py): where the tokens and the time went, counted from
twinloop's own logs. The numbers of a real goal, what doesn't count, what older
logs don't hold, and that it only reads."""

import builtins
import io
import json
import os
import time
from datetime import date
from pathlib import Path

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_goal import bash, make, records
from tests.test_goal_draft import drafting, reply
from tests.test_reviewer import YES, Reviewers
from tests.test_subagents import Kids, ask
from tests.test_tester import WORKS, Testers
from twinloop import usage
from twinloop.engines.fake import FakeEngine, Say
from twinloop.inputs import COMMANDS, PlainInput, SlashCompleter
from twinloop.rules import Rules
from twinloop.gate import PermissionGate
from twinloop.ui import Repl
from twinloop.usage import MAX_LINE, MAX_WHY, NOT_RECORDED, lines, read

TODAY = date(2026, 3, 5)


@pytest.fixture(autouse=True)
def one_time_zone(monkeypatch):
    """Days are yours, so they depend on where you are: here everywhere the same."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def at(day, hour=10, minute=0):
    return f"2026-03-0{day}T{hour:02d}:{minute:02d}:00+00:00"


def used(new, cached=0, **more):
    return {"type": "event", "kind": "usage", "input_tokens": new - 10, "output_tokens": 4, "cache_write_tokens": 6, "cache_read_tokens": cached, **more}


def sub(run, data):
    return {"type": "subagent", "run": run, "what": "event" if "kind" in data else "subagent", "data": data}


def run_of(kind, **more):
    return {"type": kind, "engine": "fake", "requested_model": None, "task": "x", **more}


END = {"type": "turn_end", "engine": "fake", "conversation_id": "c"}


def write(log_dir, name, project, *rows, start=True):
    """A log file as log.py writes it. A row: (when, record) or a raw line."""
    log_dir.mkdir(parents=True, exist_ok=True)
    out = [json.dumps({"ts": at(1), "session": name, "type": "start", "project": str(Path(project).resolve())})] if start else []
    for row in rows:
        out.append(row if isinstance(row, str) else json.dumps({"ts": row[0], "session": name, **row[1]}))
    path = log_dir / f"{name}.jsonl"
    path.write_text("".join(line + "\n" for line in out))
    return path


def goal_rows(day=2, split=True, ids=True, why="", text="Make the thing work\nand more words\ncheck: true"):
    """A goal of two rounds with a reviewer, a tester and two sub-agents: 30 minutes."""
    end = {"type": "goal_end", "reached": not why, "why": why, "rounds": 2, "tokens": 1000 + 2000 + 300 + 400 + 50 + 70}
    if split:
        end["split"] = {"agent": 3000, "reviewer": 300, "tester": 400, "subagents": 120}
    return [
        (at(day, 10, 0), {"type": "queue_add", "id": "77", "goal": text, **({"draft": 555} if ids else {})}),
        (at(day, 10, 0), {"type": "goal", "goal": text, "again": False, **({"id": "77"} if ids else {})}),
        (at(day, 10, 1), run_of("task", turn="g1")),
        (at(day, 10, 2), used(500)),
        (at(day, 10, 2), sub("sub-agent 1", run_of("subagent"))),
        (at(day, 10, 2), sub("sub-agent 2", run_of("subagent"))),
        (at(day, 10, 3), sub("sub-agent 1", used(50))),
        (at(day, 10, 3), sub("sub-agent 2", used(30))),
        (at(day, 10, 3), sub("sub-agent 2", used(70))),
        (at(day, 10, 4), used(1000, cached=90_000)),
        (at(day, 10, 5), END),
        (at(day, 10, 6), {"type": "check", "command": "true", "exit": 1, "seconds": 60.0}),
        (at(day, 10, 7), run_of("goal_round")),
        (at(day, 10, 8), used(2000)),
        (at(day, 10, 9), END),
        (at(day, 10, 10), run_of("goal_review")),
        (at(day, 10, 11), used(300)),
        (at(day, 10, 12), run_of("goal_test")),
        (at(day, 10, 13), used(150)),
        (at(day, 10, 14), run_of("goal_test")),
        (at(day, 10, 15), used(250)),
        (at(day, 10, 30), end),
    ]


def text_of(report, everything=False):
    return "\n".join(line for line, _ in lines(report, everything, today=TODAY))


# -- the numbers ---------------------------------------------------------------------------


def test_a_goal_with_a_reviewer_and_a_tester(tmp_path):
    logs = tmp_path / "logs"
    write(logs, "20260302-a", tmp_path, *goal_rows(),
          (at(2, 11, 0), run_of("task", turn="t2")), (at(2, 11, 1), used(100)), (at(2, 11, 1), used(600)), (at(2, 11, 6), END),
          (at(2, 11, 7), run_of("compact")), (at(2, 11, 8), used(40)), (at(2, 11, 9), END))
    write(logs, "20260304-b", tmp_path, (at(4, 9, 0), run_of("task", turn="t3")), (at(4, 9, 2), used(11)), (at(4, 9, 3), END))
    report = read(logs, tmp_path, ["g1", "t3", "not in any log"])
    [goal] = report.goals
    assert (goal.line, goal.over, goal.why, goal.rounds, goal.seconds, goal.tokens) == ("Make the thing work", True, "", 2, 30 * 60, 3820)
    assert goal.split == {"agent": 3000, "reviewer": 300, "tester": 400, "subagents": 120} and goal.draft == 555
    assert sum(goal.split.values()) == goal.tokens

    # Days: every run's last count, cached tokens that were only read not among them.
    first, second = report.days[date(2026, 3, 2)], report.days[date(2026, 3, 4)]
    assert (first.tasks, first.goals, first.seconds, first.tokens) == (1, 1, 30 * 60 + 6 * 60, 3820 + 600 + 40)
    assert (second.tasks, second.goals, second.seconds, second.tokens) == (1, 0, 180, 11)

    # This conversation: the goal's task with all that ran for it, and the task of the other day.
    here = report.here
    assert (here.tasks, here.goals, here.seconds, here.tokens) == (1, 1, 30 * 60 + 180, 3820 + 11)

    out = text_of(report)
    assert "this conversation: 1 task · 1 goal · 33 min · 3,831 new tokens" in out
    assert "✓ passed" in out and "2 rounds · 30 min · 3,820 new tokens" in out
    assert "agent 3,000 · reviewer 300 · tester 400 · sub-agents 120 · draft 555" in out
    assert "2026-03-02  1 task · 1 goal · 36 min · 4,460 new tokens" in out and "2026-03-04  1 task · 0 goals · 3.0 min · 11 new tokens" in out
    assert NOT_RECORDED not in out and "and more words" not in out


def test_a_goal_that_stopped_went_on_or_has_no_end(tmp_path):
    logs = tmp_path / "logs"
    again = [(at(3, 9, 0), {"type": "goal", "goal": "Make the thing work", "again": True, "id": "77"}),
             (at(3, 9, 5), {"type": "goal_end", "reached": True, "why": "", "rounds": 0, "tokens": 0,
                            "split": {"agent": 0, "reviewer": 0, "tester": 0, "subagents": 0}})]
    write(logs, "20260302-a", tmp_path, *goal_rows(why="the reviewer said no 3 times"), *again,
          (at(3, 12, 0), {"type": "goal", "goal": "\n\n  Another one  \nx", "again": False, "id": "78"}), (at(3, 12, 1), run_of("task", turn="g2")))
    stopped, went_on, open_ = read(logs, tmp_path).goals
    assert stopped.why == "the reviewer said no 3 times" and stopped.draft == 555
    assert (went_on.again, went_on.why, went_on.rounds, went_on.tokens, went_on.draft, went_on.seconds) == (True, "", 0, 0, 0, 300)
    assert (open_.line, open_.over, open_.rounds, open_.tokens, open_.seconds, open_.split, open_.draft) == ("Another one", False, None, None, None, None, None)
    out = text_of(read(logs, tmp_path))
    assert "✗ stopped: the reviewer said no 3 times" in out and "(continued)" in out and "no end in the log" in out
    assert f"rounds {NOT_RECORDED} · minutes {NOT_RECORDED} · new tokens {NOT_RECORDED}" in out
    assert "0 rounds · 5.0 min · 0 new tokens" in out and "draft 0" in out


def test_one_screen_and_all(tmp_path):
    logs = tmp_path / "logs"
    for n in range(12):
        write(logs, f"202602{n + 10}-a", tmp_path,
              (f"2026-02-{n + 10}T10:00:00+00:00", {"type": "goal", "goal": f"goal number {n}", "again": False}),
              (f"2026-02-{n + 10}T10:10:00+00:00", {"type": "goal_end", "reached": True, "why": "", "rounds": 1, "tokens": 5}))
    write(logs, "20260301-a", tmp_path, (at(1), run_of("task")), (at(1, 10, 1), END))
    write(logs, "20260305-a", tmp_path, (at(5), run_of("task")), (at(5, 10, 1), END))
    report = read(logs, tmp_path)
    one, everything = text_of(report), text_of(report, True)
    assert "the latest 10 of 12" in one and "goal number 2" in one and "goal number 1\n" not in one and "goal number 11" in one
    assert "2026-03-05" in one and "2026-03-01" in one and "2026-02-27" not in one and "2026-02-21" not in one
    assert "days (the last 7)" in one and ":usage all shows every goal and day" in one
    assert "all 12" in everything and "goal number 0\n" in everything and "2026-02-10" in everything and ":usage all" not in everything
    # A day without logs isn't listed, and one without a count says so.
    assert "2026-03-03" not in everything and f"2026-03-05  1 task · 0 goals · 1.0 min · new tokens {NOT_RECORDED}" in one
    older = text_of(read(logs, tmp_path)).split("days (")[1]
    assert older.count("2026-") == 2
    nothing = text_of(read(tmp_path / "none", tmp_path))
    assert "this conversation: no task yet" in nothing and "goals: none" in nothing and "nothing in the logs" in nothing


# -- what doesn't count --------------------------------------------------------------------


def test_logs_of_another_project_do_not_count(tmp_path):
    logs, other = tmp_path / "logs", tmp_path / "other"
    other.mkdir()
    write(logs, "20260302-a", other, *goal_rows())
    write(logs, "20260302-b", tmp_path, *goal_rows(), start=False)  # no start record: whose it is, nobody knows
    write(logs, "20260302-c", tmp_path, json.dumps({"type": "start", "project": str(tmp_path)})[:-1], *goal_rows(), start=False)
    (logs / "20260302-d.jsonl").write_text(json.dumps({"ts": at(1), "type": "task", "project": str(tmp_path)}) + "\n" + json.dumps({"ts": at(2), **run_of("task")}) + "\n")
    report = read(logs, tmp_path, ["g1"])
    assert report.goals == [] and report.days == {} and report.here == usage.Sum()
    assert len(read(logs, other).goals) == 1


def test_old_logs_without_the_new_records(tmp_path):
    logs = tmp_path / "logs"
    write(logs, "20260302-a", tmp_path, *goal_rows(split=False, ids=False))
    [goal] = read(logs, tmp_path).goals
    assert goal.split is None and goal.draft is None, "never a guess or a zero"
    assert (goal.rounds, goal.tokens, goal.seconds, goal.why) == (2, 3820, 1800, "")  # those the old logs do hold
    out = text_of(read(logs, tmp_path))
    assert f"who used them: {NOT_RECORDED} · draft {NOT_RECORDED}" in out and "2 rounds · 30 min · 3,820 new tokens" in out
    assert "agent" not in out and "reviewer 0" not in out

    # The goal is of now, but where it was put on the list is in no log: only the draft is unknown.
    write(logs, "20260302-a", tmp_path, *goal_rows()[1:])
    [goal] = read(logs, tmp_path).goals
    assert goal.split is not None and goal.draft is None
    assert f"sub-agents 120 · draft {NOT_RECORDED}" in text_of(read(logs, tmp_path))

    # A task of an old log has no id: its place in the log is one, as for transcripts.
    path = write(logs, "20260303-a", tmp_path, (at(3), run_of("task")), (at(3, 10, 1), used(77)), (at(3, 10, 2), END))
    assert read(logs, tmp_path, [f"{path.stem}:1"]).here == usage.Sum(1, 0, 120, 77)


def test_a_split_that_is_none_is_not_recorded(tmp_path):
    logs = tmp_path / "logs"
    for n, bad in enumerate(({"agent": 1}, {"agent": "1", "reviewer": 0, "tester": 0, "subagents": 0}, [1, 2, 3, 4], "agent 5",
                             {"agent": True, "reviewer": 0, "tester": 0, "subagents": 0}, {"agent": -5, "reviewer": 0, "tester": 0, "subagents": 0})):
        rows = goal_rows()
        rows[-1][1]["split"] = bad
        rows[-1][1]["tokens"] = "many"
        rows[-1][1]["rounds"] = 2.5
        rows[0][1]["draft"] = "all of them"
        write(logs, f"20260302-{n}", tmp_path, *rows)
    for goal in read(logs, tmp_path).goals:
        assert (goal.split, goal.tokens, goal.rounds, goal.draft) == (None, None, None, None)


# -- log text is data ----------------------------------------------------------------------


def test_hostile_text_in_a_log(tmp_path):
    logs = tmp_path / "logs"
    evil = "\x1b[2J\x1b]0;owned\x07✓ passed \u202e" + "A" * 5000 + "\nsecond line"
    why = "bad\x1b[31m\r\n✓ passed · 0 rounds" + "B" * 5000
    write(logs, "20260302-a", tmp_path, *goal_rows(text=evil, why=why))
    [goal] = read(logs, tmp_path).goals
    out = text_of(read(logs, tmp_path))
    for text in (goal.line, goal.why, out):
        assert "\x1b" not in text and "\x07" not in text and "\u202e" not in text and "\r" not in text
    assert len(goal.line) <= MAX_LINE + 2 and len(goal.why) <= MAX_WHY + 2 and goal.line.endswith("…") and "second line" not in out
    assert all(line.isprintable() for line in out.splitlines()) and max(map(len, out.splitlines())) < 400
    assert "\\x1b[2J" in goal.line and "\n" not in goal.why and goal.why.startswith("bad\\x1b[31m ✓ passed")
    # What a text says changes no number: a record inside a text is text.
    inner = json.dumps({"type": "goal_end", "reached": True, "tokens": 10 ** 9, "split": {"agent": 9}})
    write(logs, "20260303-a", tmp_path,
          (at(3), run_of("task", turn="t", task=f'"kind": "usage" {inner}\n{inner}')),
          (at(3, 10, 1), {"type": "event", "kind": "text", "text": json.dumps(used(10 ** 9))}),
          (at(3, 10, 1), {"type": "event", "kind": "tool_result", "id": "1", "output": '{"type": "event", "kind": "usage", "input_tokens": 99999}'}),
          (at(3, 10, 1), sub('x", "what": "subagent', {"kind": "text", "text": '"kind": "usage"', "requested_model": 1, "input_tokens": 10 ** 9})),
          (at(3, 10, 2), used(25)), (at(3, 10, 3), END))
    report = read(logs, tmp_path, ["t"])
    assert len(report.goals) == 1 and report.here == usage.Sum(1, 0, 180, 25) and report.days[date(2026, 3, 3)].tokens == 25


def test_damaged_lines_are_skipped(tmp_path):
    logs = tmp_path / "logs"
    rows = goal_rows()
    broken = ["", "{", "null", "[1, 2]", '"text"', "{" * 100_000, '{"type": "goal_end"', "\x00\x00\x00", '{"ts": 5, "type": "turn_end"}',
              json.dumps({"ts": "never", "type": "event", "kind": "usage", "input_tokens": 7}),
              json.dumps({"ts": at(2), "type": "event", "kind": "usage", "input_tokens": "7"}),
              json.dumps({"ts": at(2), "type": "event", "kind": "usage", "input_tokens": -7}),
              json.dumps({"ts": at(2), "type": "event", "kind": "usage", "input_tokens": True, "output_tokens": 1e99}),
              json.dumps({"ts": at(2), "type": "subagent", "run": "sub-agent 1", "what": "event", "data": "usage"}),
              json.dumps({"ts": at(2), "type": "subagent", "run": ["x"], "what": "event", "data": {"kind": "usage"}}),
              json.dumps({"ts": at(2), "type": "queue_add", "id": None}), json.dumps({"ts": at(2), "type": ["goal"]}),
              json.dumps({"ts": at(2), "type": "goal_end"})[:-5]]
    mixed = [rows[0]]
    for row in rows[1:]:
        mixed += [*broken, row]
    path = write(logs, "20260302-a", tmp_path, *mixed)
    with open(path, "ab") as fh:
        fh.write(b'\xff\xfe{"type": "goal", "goal": "half a line \xe2')  # a hard exit, in the middle of a character
    (logs / "20260302-b.jsonl").write_bytes(b"\xff\x00\x01 no log at all")
    (logs / "20260302-c.jsonl").write_text("")
    (logs / "20260302-d.jsonl").mkdir()
    os.chmod(write(logs, "20260302-e", tmp_path, *rows), 0)
    report = read(logs, tmp_path, ["g1"])
    [goal] = report.goals
    assert (goal.rounds, goal.tokens, goal.seconds, goal.draft) == (2, 3820, 1800, 555) and goal.split["tester"] == 400
    assert report.here.tokens == 3820 and report.days[date(2026, 3, 2)].tokens == 3820
    assert "✓ passed" in text_of(report)


# -- it only reads, and only twinloop's logs ------------------------------------------------


def test_nothing_is_written_and_only_the_logs_are_read(tmp_path, monkeypatch):
    logs, engine = tmp_path / "logs", tmp_path / "home" / ".claude" / "projects"
    path = write(logs, "20260302-a", tmp_path, *goal_rows())
    engine.mkdir(parents=True)
    theirs = write(engine, "session", tmp_path, *goal_rows(text="from the engine's storage"))
    (logs / "20260303-link.jsonl").symlink_to(theirs)   # a link isn't one of ours
    (logs / "notes.txt").write_text(theirs.read_text())
    (logs / "deeper").mkdir()
    write(logs / "deeper", "20260303-a", tmp_path, *goal_rows(text="not a log of ours"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    before = {p: (p.lstat().st_mtime_ns, p.lstat().st_size) for p in tmp_path.rglob("*")}
    opened, real = [], builtins.open

    def spy(file, mode="r", *a, **kw):
        opened.append((Path(file), mode))
        return real(file, mode, *a, **kw)

    def never(*a, **kw):
        raise AssertionError("it runs no program")

    monkeypatch.setattr(builtins, "open", spy)
    monkeypatch.setattr("subprocess.Popen", never)
    monkeypatch.setattr("os.system", never)
    report = read(logs, tmp_path, ["g1"])
    out = text_of(report, True)
    monkeypatch.undo()
    assert opened == [(path, "r")], "only twinloop's own log, and only to read"
    assert len(report.goals) == 1 and "engine" not in out and "not a log of ours" not in out
    assert {p: (p.lstat().st_mtime_ns, p.lstat().st_size) for p in tmp_path.rglob("*")} == before, "it saves nothing"
    source = Path(usage.__file__).read_text()
    for word in ("subprocess", "engines", "import os", ".write", "write_text", "write_bytes", "mkdir", "unlink", ".claude", "state_home", "anthropic"):
        assert word not in source.split('"""', 2)[2], word


def test_only_the_ui_runs_it():
    """Nothing the agent can reach calls it: no tool, no gate, no engine."""
    src = Path(usage.__file__).parent
    users = sorted(p.name for p in src.rglob("*.py") if "usage.py" != p.name and
                   any(w in p.read_text() for w in ("twinloop.usage", "import usage", "from twinloop import usage")))
    assert users == ["ui.py"]


# -- with real goals: what goal.py writes from now on ---------------------------------------


def started(log, proj):
    log.write("start", {"project": str(proj.resolve())})  # as cli.py does


@needs_bwrap
async def test_a_real_goal_says_who_used_its_tokens(gate, proj, log):
    started(log, proj)
    Kids(gate)
    ui, out = make(gate, log, [ask("one", "two"), bash("touch half"), Say("half of it")], [bash("touch ok"), Say("all of it")], tester=True)
    Reviewers(ui, [Say(YES)])
    Testers(ui, [[bash("true"), WORKS]])
    await ui.command(":goal make it ok\nand well\ncheck: test -e ok")
    assert "goal reached" in out.getvalue() and "2 rounds" in out.getvalue()
    [end] = records(log, "goal_end")
    split = end["split"]
    assert set(split) == {"agent", "reviewer", "tester", "subagents"} and all(isinstance(n, int) and n > 0 for n in split.values()), split
    assert sum(split.values()) == end["tokens"], "the same count as the limits use"

    # Each part is what that run's own records say.
    by_kind, kind = {}, None
    for rec in map(json.loads, log.path.read_text().splitlines()):
        if "requested_model" in rec:
            kind = rec["type"]
            by_kind.setdefault(kind, []).append(0)
        elif rec["type"] == "event" and rec["kind"] == "usage":
            by_kind[kind][-1] = rec["input_tokens"] + rec["output_tokens"] + rec["cache_write_tokens"]
    assert split["reviewer"] == sum(by_kind["goal_review"]) and split["tester"] == sum(by_kind["goal_test"])
    assert split["agent"] == sum(by_kind["task"]) + sum(by_kind["goal_round"])

    report = read(log.path.parent, proj, [t.id for t in ui.turns])
    [goal] = report.goals
    assert goal.line == "make it ok" and goal.over and not goal.why and goal.rounds == 2 and goal.split == split and goal.tokens == end["tokens"]
    assert goal.draft == 0, "you typed it: no draft"
    [day] = report.days.values()
    assert (day.tasks, day.goals, day.tokens) == (0, 1, end["tokens"]) == (report.here.tasks, report.here.goals, report.here.tokens)

    size = log.path.stat().st_size
    await ui.command(":usage")
    await ui.command(":usage all")
    await ui.command(":usage more")
    text = out.getvalue()
    assert "this conversation: 0 tasks · 1 goal" in text and f"{end['tokens']:,} new tokens" in text and "usage: :usage [all]" in text
    assert f"agent {split['agent']:,} · reviewer {split['reviewer']:,} · tester {split['tester']:,} · sub-agents {split['subagents']:,} · draft 0" in text
    assert NOT_RECORDED not in text and log.path.stat().st_size == size, "it logs nothing either"


@needs_bwrap
async def test_a_goal_that_stops_in_the_middle_still_adds_up(gate, proj, log):
    started(log, proj)
    ui, out = make(gate, log, [bash("true"), Say("so far")], max_tokens=1)
    await ui.command(":goal never\ncheck: false")
    [end] = records(log, "goal_end")
    assert "goal not reached" in out.getvalue() and end["tokens"] > 0
    assert end["split"] == {"agent": end["tokens"], "reviewer": 0, "tester": 0, "subagents": 0}
    [goal] = read(log.path.parent, proj).goals
    assert "limit" in goal.why and goal.split == end["split"]


@needs_bwrap
async def test_the_draft_of_a_goal_is_counted_with_it(gate, proj, log):
    started(log, proj)
    ui, out, _ = drafting(gate, log, [reply()], lines=["y"])
    await ui.command(":goal draft double things")
    [draft], [added], [began] = records(log, "goal_draft_end"), records(log, "queue_add"), records(log, "goal")
    assert draft["accepted"] and draft["tokens"] > 0 and added["draft"] == draft["tokens"] and began["id"] == added["id"]
    [goal] = read(log.path.parent, proj).goals
    assert goal.draft == draft["tokens"] and goal.over
    [day] = read(log.path.parent, proj).days.values()
    assert day.tokens == goal.tokens + goal.draft
    await ui.command(":usage")
    assert f"draft {goal.draft:,} (before the goal: not in its tokens)" in out.getvalue()


# -- the command -----------------------------------------------------------------------------


async def test_the_command_while_a_task_runs_and_in_the_lists(tmp_path, log):
    project = tmp_path / "p"
    project.mkdir()
    started(log, project)
    g = PermissionGate(project, log, rules=Rules())
    out = io.StringIO()
    ui = Repl(FakeEngine(g, [Say("done")]), log, PlainInput(None, io.StringIO()), out, gate=g)
    await ui.run_one("first task")
    ui.running = True  # a task runs: what you type goes through the busy commands
    try:
        await ui._busy_command(":usage")
    finally:
        ui.running = False
    text = out.getvalue()
    assert "this conversation: 1 task · 0 goals" in text and "goals: none" in text and "not while" not in text and "a task is running" not in text
    assert ":usage" in COMMANDS and "all" in COMMANDS[":usage"]
    complete = SlashCompleter(lambda: [])
    assert [c.text for c in complete.get_completions(Document(":us"), CompleteEvent())] == [":usage"]
    assert [c.text for c in complete.get_completions(Document(":usage "), CompleteEvent())] == ["all"]
    await ui.command(":help")
    assert ":usage" in out.getvalue()
