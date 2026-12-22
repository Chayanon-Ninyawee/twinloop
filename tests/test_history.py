import io

from twinloop.engines.fake import FakeEngine, Say, UseTool
from twinloop.gate import PermissionGate
from twinloop.inputs import PlainInput
from twinloop.ui import Repl


def scripted(lines):
    it = iter(lines)

    async def readline():
        try:
            return next(it) + "\n"
        except StopIteration:
            return None

    return readline


def make(project, log):
    return FakeEngine(PermissionGate(project, log), [
        Say("Looking at it."),
        UseTool("Read", {"file_path": "src/a.py"}, result="x = 1"),
        UseTool("Bash", {"command": "pytest -q"}, result="1 passed"),
        Say("Fixed the **bug** in `a.py`."),
    ])


async def run(project, log, lines):
    out = io.StringIO()
    repl = Repl(make(project, log), log, PlainInput(scripted(lines), out), out)
    await repl.loop()
    return repl, out.getvalue()


async def test_history_empty(project, log):
    _, text = await run(project, log, ["/history"])
    assert "no tasks in this conversation yet" in text


async def test_history_list_and_replay(project, log):
    repl, text = await run(project, log, ["fix the test", "n", "again please", "y", "/history", "/history 1", "/history 2"])
    listing = text[text.index("this conversation: 2 tasks"):]
    assert "1. fix the test" in listing and "2. again please" in listing
    assert "2 tools (1 denied)" in listing  # task 1: Bash denied
    assert "Fixed the" in listing  # last reply preview
    replay1 = listing[listing.index("task 1"):]
    assert "❯ fix the test" in replay1
    assert "Bash needed approval (shell commands always ask): denied" in replay1
    replay2 = listing[listing.index("task 2"):]
    assert "approved" in replay2 and "1 passed" in replay2


async def test_history_bad_index(project, log):
    _, text = await run(project, log, ["t", "y", "/history 5", "/history x", "/history 0"])
    assert text.count("no task") == 3


async def test_new_clears_history(project, log):
    repl, text = await run(project, log, ["t", "y", "/new", "/history"])
    assert repl.turns == []
    assert text.rstrip().endswith("bye") and "no tasks in this conversation yet" in text
