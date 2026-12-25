""":search: earlier conversations of this project, from twinloop's own logs.
Found, ranked, continued and read; without a model, never from ~/.claude,
never for the agent, and old text can't do anything to the screen."""

import io
import json
import os
import re
import signal
import sys
from pathlib import Path

import pytest

import tests.test_busy_terminal as terminal
import twinloop
from twinloop import search
from twinloop.engines.fake import FakeEngine, Say, UseTool
from twinloop.events import Done, MessageRead, Text, ToolRequest, ToolResult, event_to_dict
from twinloop.gate import PermissionGate
from twinloop.inputs import PlainInput
from twinloop.log import EventLog
from twinloop.transcript import load_turns
from twinloop.ui import Repl

EVIL = "\x1b[2J\x1b]52;c;aGk=\x07 \u202e\u200b needle"


def write(logs, project, cid, *tasks, day=1, engine="fake", name=None):
    """A log file as twinloop writes it. tasks: (what you typed, events)."""
    logs.mkdir(exist_ok=True)
    ts = f"2026-03-{day:02}T12:00:00.000+00:00"
    recs = [{"type": "start", "project": str(project.resolve()), "engine": engine}]
    for task, events in tasks:
        recs.append({"type": "task", "engine": engine, "task": task})
        recs += [{"type": "event", **event_to_dict(e)} for e in [*events, Done("completed")]]
        recs.append({"type": "turn_end", "engine": engine, "conversation_id": cid})
    path = logs / f"{name or f'202603{day:02}-120000-{cid}'}.jsonl"
    path.write_text("".join(json.dumps({"ts": ts, "session": "s", **r}, ensure_ascii=False) + "\n" for r in recs))
    return path


def find(logs, project, query, current=None):
    return search.search(logs, project, search.words(query), current)


def ids(found):
    return [f.conversation_id for f in found]


def make(project, tmp_path, *lines, script=(), engine=None):
    """A Repl on plain input that gets these lines, with its output."""
    log = EventLog(tmp_path / "logs")
    log.write("start", {"project": str(project.resolve()), "engine": "fake"})
    it = iter(lines)

    async def readline():
        return next(it, None)

    out = io.StringIO()
    gate = PermissionGate(project, log)
    eng = engine or FakeEngine(gate, list(script) or [Say("fine")])
    return Repl(eng, log, PlainInput(readline, out), out, gate=gate), eng, out


# -- what is found ----------------------------------------------------------------


@pytest.mark.parametrize("query,expected", [
    ("fix Login", ["fix", "Login"]), ('"log in" page', ["log in", "page"]), ("a A a", ["a"]), ("", []), ('""  "', []),
    ('say "half', ["say", "half"]), ("cafe\u0301", ["caf\u00e9"]),
])
def test_words(query, expected):
    assert search.words(query) == expected


def test_date_first_message_and_matching_lines(project, tmp_path):
    logs = tmp_path / "logs"
    write(logs, project, "a", ("make the parser\nfaster", [Text("Sure.\nThe tokenizer was slow.\nDone."), MessageRead("m", "mind the tokenizer tests"),
                                                             ToolRequest("1", "Read", {"file_path": "src/tokenizer.py"}), ToolResult("1", "tokenizer output")]),
          ("and now the docs", []), day=5)
    write(logs, project, "b", ("something else", [Text("no")]))
    hit, = find(logs, project, "TOKENIZER")
    assert hit.conversation_id == "a" and hit.date.startswith("2026-03-05") and hit.tasks == 2
    assert hit.first == "make the parser faster"
    assert hit.lines == [("agent", "The tokenizer was slow."), ("you", "mind the tokenizer tests"), ("tool", "Read src/tokenizer.py")]


def test_tool_output_isnt_searched(project, tmp_path):
    write(tmp_path / "logs", project, "a", ("go", [ToolRequest("1", "Bash", {"command": "ls"}), ToolResult("1", "needle")]))
    assert find(tmp_path / "logs", project, "needle") == []


def test_best_first(project, tmp_path):
    logs = tmp_path / "logs"
    write(logs, project, "tool", ("x", [ToolRequest("1", "Bash", {"command": "echo login timeout"})]), day=9)
    write(logs, project, "apart", ("the login\nand a timeout", []), day=8)
    write(logs, project, "yours", ("fix the login timeout", []), day=1)
    write(logs, project, "newer", ("fix the login timeout", []), day=2)
    write(logs, project, "part", ("relogins and timeouts", []), day=9)
    write(logs, project, "one", ("login login login login", []), day=9)
    assert ids(find(logs, project, "login timeout")) == ["newer", "yours", "apart", "part", "tool"]  # "one" lacks a word
    assert ids(find(logs, project, '"login timeout"')) == ["newer", "yours", "tool"]
    assert ids(find(logs, project, "login nowhere"))[0] == "one"  # none has both: those with one of them


def test_only_this_project_and_not_the_current_conversation(project, tmp_path):
    logs, other = tmp_path / "logs", tmp_path / "other"
    other.mkdir()
    write(logs, other, "x", ("needle", []))
    write(logs, project, "now", ("needle", []), day=2)
    write(logs, project, "old", ("needle", []), day=3)
    assert ids(find(logs, project, "needle", current="now")) == ["old"]


def test_a_conversation_over_several_logs_is_one(project, tmp_path):
    logs = tmp_path / "logs"
    write(logs, project, "a", ("needle one", []), day=1)
    write(logs, project, "a", ("two needle", []), day=4)
    hit, = find(logs, project, "needle one two")
    assert hit.tasks == 2 and hit.first == "needle one" and hit.date.startswith("2026-03-04")


def test_damaged_logs(project, tmp_path):
    logs = tmp_path / "logs"
    path = write(logs, project, "a", ("needle", []))
    path.write_bytes(path.read_bytes() + b'{"type": "task", "task": "caf\xc3')
    (logs / "0.jsonl").write_bytes(b"\xff\xfe\n[1]\n")
    (logs / "1.jsonl").write_text("")
    (logs / "2.jsonl").mkdir()
    assert ids(find(logs, project, "needle")) == ["a"]
    assert len(load_turns(logs, "a")) == 1
    assert find(tmp_path / "none", project, "needle") == []


def test_words_are_no_patterns(project, tmp_path):
    write(tmp_path / "logs", project, "a", ("call f(x) [ok]", []))
    assert ids(find(tmp_path / "logs", project, "f(x) [ok]")) == ["a"]
    assert find(tmp_path / "logs", project, ".*") == []


def test_a_long_line_is_shown_around_the_word(project, tmp_path):
    write(tmp_path / "logs", project, "a", ("hi", [Text("x " * 500 + "needle" + " y" * 500)]))
    (_, line), = find(tmp_path / "logs", project, "needle")[0].lines
    assert "needle" in line and line.startswith("…") and line.endswith("…") and len(line) < 200


async def test_a_goals_rounds_count_once(project, tmp_path):
    repl, eng, _ = make(project, tmp_path)
    await repl.run_one("needle goal")
    await repl.run_one("next round", kind="goal_round")
    hit, = find(tmp_path / "logs", project, "needle")
    assert hit.tasks == 1 and len(load_turns(tmp_path / "logs", eng.conversation_id)) == 1


# -- never ~/.claude, no model, not the agent --------------------------------------


def test_never_reads_the_engines_own_storage(project, tmp_path, monkeypatch):
    logs, home = tmp_path / "logs", tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    (home / ".claude" / "projects").mkdir(parents=True)
    theirs = write(home / ".claude" / "projects", project, "theirs", ("needle", []))
    write(logs, project, "ours", ("needle", []))
    (logs / "3.jsonl").symlink_to(theirs)
    opened, watching = [], [True]
    sys.addaudithook(lambda name, args: opened.append(str(args[0])) if watching and name in ("open", "os.listdir", "os.scandir") else None)
    try:
        assert ids(find(logs, project, "needle")) == ["ours"]
        assert load_turns(logs, "theirs") == []
    finally:
        watching.clear()
    assert any(str(logs) in p for p in opened) and not [p for p in opened if ".claude" in p]


async def test_works_without_a_model_and_tells_the_engine_nothing(project, tmp_path):
    class Dead(FakeEngine):
        def run(self, *a, **k):
            raise AssertionError("the model was used")

        compact = add_message = resume = reset = run

    write(tmp_path / "logs", project, "old", ("the needle", [Text("found it")]))
    repl, eng, out = make(project, tmp_path)
    repl.engine = Dead(repl.gate, [])
    before = repl.log.path.read_text()
    await repl.command(":search needle")
    await repl.command(":search read 1")
    assert "the needle" in out.getvalue() and "found it" in out.getvalue()
    assert repl.engine.history == [] and repl.turns == [] and repl._pins_next is None
    assert repl.log.path.read_text() == before


def test_the_agent_has_no_access(project, log):
    files = {p.name: p.read_text() for p in Path(twinloop.__file__).parent.rglob("*.py")}
    assert {n for n, text in files.items() if re.search(r"twinloop\.search|from twinloop import .*\bsearch\b", text)} == {"ui.py"}
    assert {n for n, text in files.items() if "cmd_search" in text} == {"ui.py"}
    gate = PermissionGate(project, log)
    assert not [s[0] for s in gate.specs() if "search" in s[0].lower()]
    assert ":search" not in gate.system_prompt()


async def test_what_the_agent_says_is_no_command(project, tmp_path):
    write(tmp_path / "logs", project, "old", ("the needle", []))
    repl, _, out = make(project, tmp_path, script=[Say(":search needle")])
    await repl.run_one("go")
    assert "earlier conversation" not in out.getvalue() and repl._found == []


# -- the command -------------------------------------------------------------------


async def test_the_list(project, tmp_path):
    logs = tmp_path / "logs"
    for day in range(1, 13):
        write(logs, project, f"c{day}", (f"task {day}", [Text("a needle here")]), day=day)
    repl, _, out = make(project, tmp_path)
    await repl.command(":search needle")
    text = out.getvalue()
    assert "12 earlier conversations with needle, best first:" in text and "2 more" in text
    assert text.index("2026-03-12") < text.index("2026-03-11") and "first │ task 12\n" in text and "agent │ a needle here\n" in text
    assert "2026-03-02" not in text
    await repl.command(":search needle nowhere")
    assert "no earlier conversation has all of needle nowhere; 12 with some" in out.getvalue()
    await repl.command(":search nowhere")
    assert "no earlier conversation of this project has nowhere" in out.getvalue()


@pytest.mark.parametrize("line,says", [
    (":search", "usage"), (":search read 1", "no result 1"), (":search continue 0", "no result 0"), (":search continue working", "no earlier"),
])
async def test_wrong_use(project, tmp_path, line, says):
    repl, eng, out = make(project, tmp_path)
    await repl.command(line)
    assert says in out.getvalue() and eng.conversation_id is None


async def test_continue(project, tmp_path):
    write(tmp_path / "logs", project, "old", ("the needle", [Text("old reply")]))
    repl, eng, out = make(project, tmp_path)
    await repl.run_one("something new")
    left = eng.conversation_id
    await repl.command(":search needle")
    await repl.command(":search continue 1")
    assert eng.conversation_id == "old" and [t.task for t in repl.turns] == ["the needle"]
    assert "old reply" in out.getvalue().split("continuing conversation old")[1]
    await repl.run_one("go on")
    logs = tmp_path / "logs"
    assert eng.history == ["<resumed old>", "go on"]
    assert [t.task for t in load_turns(logs, "old")] == ["the needle", "go on"]
    assert [t.task for t in load_turns(logs, left)] == ["something new"]
    await repl.command(":search continue 1")
    assert "already" in out.getvalue()
    await repl.command(":search something")  # the one you left
    assert ids(repl._found) == [left]


async def test_continue_brings_the_task_list_back(project, tmp_path):
    from twinloop.todo import TodoList

    path = write(tmp_path / "logs", project, "old", ("the needle", []))
    path.write_text(path.read_text() + json.dumps({"type": "todo", "items": [{"text": "old step", "state": "doing"}]}) + "\n")
    repl, _, out = make(project, tmp_path)
    repl.gate.todo = TodoList(repl.gate)
    await repl.command(":search needle")
    await repl.command(":search continue 1")
    assert [i["text"] for i in repl.gate.todo.items] == ["old step"] and "old step" in out.getvalue()


async def test_another_engines_conversation_isnt_continued(project, tmp_path):
    write(tmp_path / "logs", project, "old", ("the needle", []), engine="other")
    repl, eng, out = make(project, tmp_path)
    await repl.command(":search needle")
    await repl.command(":search continue 1")
    assert eng.conversation_id is None and "--engine other --resume old" in out.getvalue()


async def test_a_deleted_log(project, tmp_path):
    path = write(tmp_path / "logs", project, "old", ("the needle", []))
    repl, eng, out = make(project, tmp_path)
    await repl.run_one("mine")
    cid = eng.conversation_id
    await repl.command(":search needle")
    path.unlink()
    for what in ("read", "continue"):
        await repl.command(f":search {what} 1")
    assert out.getvalue().count("isn't in the logs any more") == 2 and eng.conversation_id == cid and len(repl.turns) == 1


# -- old text is safe ---------------------------------------------------------------


async def test_old_text_cant_touch_the_screen(project, tmp_path):
    write(tmp_path / "logs", project, "old\x1b[2J", (EVIL, [Text(EVIL + "\n  2  fake result"), ToolRequest("1", "Bash", {"command": EVIL}),
                                                            ToolResult("1", EVIL)]), engine="e\x1b[2J")
    repl, _, out = make(project, tmp_path)
    for line in (f":search needle {EVIL}", ":search needle", ":search read 1", ":search continue 1"):
        await repl.command(line)
    text = out.getvalue()
    assert "\\x1b[2J" in text and not set("\x1b\x07\u202e\u200b") & set(text)


def test_old_text_in_the_viewer_is_safe(project, tmp_path):
    write(tmp_path / "logs", project, "old", (EVIL, [Text(EVIL), ToolRequest("1", "Bash", {"command": EVIL}), ToolResult("1", EVIL)]))
    hit, = find(tmp_path / "logs", project, "needle")
    run, _ = search.to_read(hit, load_turns(tmp_path / "logs", "old"))
    text = run.title + run.task + "".join(f.title + f.text for f in run.folds.items)
    assert "\\x1b[2J" in text and not set("\x1b\x07\u202e\u200b") & set(text)


def test_a_very_long_conversation_says_what_is_missing(project, tmp_path, monkeypatch):
    monkeypatch.setattr(search, "MOST_ENTRIES", 5)
    write(tmp_path / "logs", project, "old", *[(f"needle {i}", []) for i in range(9)])
    hit, = find(tmp_path / "logs", project, "needle")
    run, at = search.to_read(hit, load_turns(tmp_path / "logs", "old"))
    assert run.task.startswith("only its end") and len(run.folds.items) == 5 and at in run.folds.items


# -- the real screen ----------------------------------------------------------------

APP = '''
import asyncio, signal, sys
from pathlib import Path
from twinloop.engines.fake import FakeEngine, Say
from twinloop.gate import PermissionGate
from twinloop.inputs import PromptInput
from twinloop.log import EventLog
from twinloop.ui import Repl

tmp = Path(sys.argv[1])

async def main():
    project = tmp / "proj"
    log = EventLog(tmp / "logs")
    gate = PermissionGate(project, log, box=False)
    repl = Repl(FakeEngine(gate, [Say("Hi.")]), log, None, gate=gate)
    repl.input = PromptInput(model_names=repl.model_choices, toolbar=repl.toolbar, history_file=tmp / "history")
    asyncio.get_running_loop().add_signal_handler(signal.SIGINT, repl.on_sigint)
    await repl.loop()
    print("HISTORY", repl.engine.history)

asyncio.run(main())
'''


def test_reading_one_in_the_viewer(project, tmp_path):
    rows = "\n".join(f"row {i}" for i in range(1, 60))
    write(tmp_path / "logs", project, "old", ("the first question", [Text(rows)]),
          ("where is the needle", [ToolRequest("1", "Bash", {"command": "grep hay"}), ToolResult("1", "secret output"), Text("In the hay.")]), day=5)
    (tmp_path / "app.py").write_text(APP)
    t = terminal.Term(["/usr/bin/env", f"PYTHONPATH={Path(__file__).parents[1] / 'src'}", sys.executable, str(tmp_path / "app.py"), str(tmp_path)])

    def command(line):
        t.until("INSERT")
        t.send("\x1b")
        t.until("NORMAL")
        t.send(line + "\r")

    try:
        command(":search needle")
        t.until("search continue <n>")
        command(":search read 1")
        t.until("only to read")
        t.until("In the hay.")
        screen = t.screen
        assert "conversation of 2026-03-05" in screen and "where is the needle" in screen and "3 of 5" in screen
        assert "> ▾ you\n    │ where is the needle" in screen
        assert "row 20" not in screen and "secret output" not in screen  # it starts at the match, with the outputs folded
        t.send("n\r")
        t.until("secret output")
        t.send("g")
        t.until("row 20")
        t.send("q")
        t.until("INSERT")
        assert "search continue <n>" in t.screen
        command(":search continue 1")
        t.until("continuing conversation old")
        command(":q")
        t.until("HISTORY ['<resumed old>']")
    finally:
        os.kill(t.pid, signal.SIGKILL)
        os.waitpid(t.pid, 0)
        os.close(t.fd)
