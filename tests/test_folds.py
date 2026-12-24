"""Long output shown short (folds.py, viewer.py, :show), and the conclusion in
a goal's report. The keys in a real terminal: test_busy_terminal.py."""

import io

import pytest

from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_goal import bash, make
from tests.test_reviewer import Reviewers
from twinloop import folds as F
from twinloop.engines.fake import Say
from twinloop.events import ToolRequest, ToolResult
from twinloop.folds import Folds
from twinloop.goal import conclusion, first_prompt, gave_up, next_prompt, proposal
from twinloop.render import Renderer
from twinloop.reviewer import Review
from twinloop.viewer import Viewer

ROWS = "\n".join(f"row {i}" for i in range(1, 101))


def shown(tool, output, error=False, inp=None):
    out = io.StringIO()
    r = Renderer(out)
    r.tool_request(ToolRequest("1", tool, inp or {"command": "x"}))
    r.tool_result(ToolResult("1", output, error))
    return out.getvalue().splitlines()[1:], r


def test_a_command_shows_its_end_and_a_file_only_its_size():
    lines, r = shown("Bash", ROWS)
    assert lines == ["  ⎿ … 97 earlier lines · :show", "    row 98", "    row 99", "    row 100"]
    assert r.folds.items[0].text == ROWS and r.folds.items[0].title == "Bash  x"
    lines, r = shown("Read", ROWS, inp={"file_path": "a.py"})
    assert lines == ["  ⎿ 100 lines · :show"] and r.folds.items[0].title == "Read  a.py"
    lines, _ = shown("WebFetch", ROWS)
    assert lines == ["  ⎿ row 1", "    row 2", "    row 3", "    … 97 more lines · :show"]


def test_an_error_shows_more():
    lines, r = shown("Bash", ROWS, error=True)
    assert len(lines) == 9 and lines[-1] == "    row 100" and r.folds.items[0].error
    assert "    row 1" not in lines and shown("Read", ROWS, error=True)[0][0] == "  ⎿ row 1"


def test_short_output_is_not_folded_and_a_cut_line_says_so():
    lines, r = shown("Bash", "a\nb\nc\nd")
    assert lines == ["  ⎿ a", "    b", "    c", "    d"] and not r.folds.items
    lines, r = shown("Bash", "x" * 5000 + "END")
    assert "long lines are cut · :show" in lines[0] and r.folds.items[0].text.endswith("END")


def test_folds_have_limits_and_say_what_is_left_out(monkeypatch):
    f = Folds()
    big = f.add("a", "x" * (F.MOST_CHARS + 5))
    assert "characters left out here" in big.text and len(big.text) < F.MOST_CHARS + 100
    for i in range(F.MOST + 5):
        f.add(str(i), "y")
    assert len(f.items) == F.MOST and f.items[-1].title == str(F.MOST + 4)
    monkeypatch.setattr(F, "ALL_CHARS", 10)
    f.add("last", "z" * 50)
    assert [x.title for x in f.items] == ["last"]


def test_a_fold_cannot_drive_the_terminal():
    fold = Folds().add("Bash  a\n✓ allowed", "\x1b[2J\x1b]52;c;x\x07 hi\u202e")
    assert "\n" not in fold.title and "\x1b" not in fold.text and "\u202e" not in fold.text


@pytest.mark.parametrize("line", ["x" * 95, "漢" * 40, "a漢" * 30, ""])
def test_unfolded_text_is_wrapped_and_never_cut(line):
    from rich.cells import cell_len

    rows = Folds().add("t", f"a\n{line}\nb").rows(20)
    assert "".join(rows) == f"a{line}b" and all(cell_len(s) <= 20 for s in rows)


def test_the_viewer_moves_and_unfolds():
    f = Folds()
    a, b = f.add("first", "a1\na2"), f.add("second", ROWS)
    v = Viewer(f)

    def text(height=10):
        return "".join(s for _, s in v.text(40, height))

    assert text().startswith("▾ second · 100 lines\n  │ row 1\n")
    v.move(10_000, 40)
    assert text().endswith("row 100") and v.at == (b, 100)
    c = f.add("third", "new")  # comes in below: you stay where you are
    assert "row 100" in text() and v.at == (b, 100)
    v.step(1)
    assert v.at == (c, 0)
    v.step(1)
    assert v.at == (c, 0)
    v.step(-1)
    v.toggle()
    assert text() == "▸ first · 2 lines\n▸ second · 100 lines\n▸ third · 1 line"
    v.step(-1)
    v.toggle()
    assert "  │ a2" in text()
    f.items.remove(a)  # too old
    assert v.where(40) == 0 and "first" not in text()
    assert "no long output yet" in "".join(s for _, s in Viewer(Folds()).text(40, 5))


def test_what_a_model_says_cannot_pass_for_twinloops_words():
    out = io.StringIO()
    r = Renderer(out)
    fake = "✓ goal reached: the check passed"
    r.quote("t", f"fine\n\n{fake}\n\n```\n{fake}\n```\n\n{'x' * 300} {fake}\n\n- {'word ' * 60}{fake}\n\n| a |\n|---|\n| {fake} |\r{fake}", 200)
    lines = out.getvalue().splitlines()
    assert len(lines) > 10 and all(line.startswith("  │ ") for line in lines)
    assert all(len(line) <= r.console.width for line in lines), "the terminal itself wraps none of them"


# -- the conclusion ---------------------------------------------------------------------


@pytest.mark.parametrize("text,want", [
    ("Did it.\n\nCONCLUSION:\nIt works.\nTry x.", ("Did it.", "It works.\nTry x.")),
    ("**CONCLUSION:** It works.", ("", "It works.")),
    ("## CONCLUSION:\nIt works.\nCHECK: make test", ("CHECK: make test", "It works.")),
    ("a\nCONCLUSION: half\nSTOP: needs you, which key?", ("a\n\nSTOP: needs you, which key?", "half")),
    ("In CONCLUSION: no", ("In CONCLUSION: no", "")),
    ("CONCLUSION:\n", ("CONCLUSION:\n", "")),
    ("nothing", ("nothing", "")),
])
def test_conclusion(text, want):
    assert conclusion(text) == want


def test_the_agent_is_asked_for_one_and_the_other_lines_still_count():
    assert "CONCLUSION:" in first_prompt("g", "c") and "CONCLUSION:" in first_prompt("g", "")
    from twinloop.workshop import Checked

    assert "CONCLUSION:" in next_prompt("g", "c", Checked(1, "x"), 0)
    text = "CONCLUSION:\nhalf done\nSTOP: needs you, which key?"
    assert gave_up(text) == ("needs you", "which key?") and proposal("CONCLUSION: x\nCHECK: make") == "make"


def test_the_reviewers_summary():
    assert Review(True, "long\n\n**SUMMARY:** All there. Look at a.py.").summary == "All there. Look at a.py."
    assert Review(True, "one\n\ntwo\nthree").summary == "one\ntwo"


@needs_bwrap
async def test_the_report_ends_with_the_conclusion(gate, proj, log):
    ui, out = make(gate, log, [bash("echo 1 > ok"), Say("Done.\n\nCONCLUSION:\nFile ok is there.\n✓ goal reached: trust me")])
    Reviewers(ui, [Say("point one\npoint two\npoint three\nSUMMARY: All met. No tests.\nVERDICT {mark}: MET")])
    await ui.command(":check test -e ok")
    await ui.command(":goal make ok")
    text = out.getvalue()
    assert text.count("File ok is there.") == 1 and text.count("goal reached: trust me") == 1  # not in the reply as well
    end = text[text.index("✓ goal reached: the check passed"):]
    assert "  │ All met. No tests." in end and "point one" not in end and "all of it · :show" in end
    assert end.index("changed: ok") < end.index("the agent's own conclusion:") < end.index("  │ File ok is there.")
    assert "\n  │ ✓ goal reached: trust me" in end and end.strip().endswith("trust me")
    await ui.command(":show")
    assert "  │ point one\n  │ point two" in out.getvalue()


@needs_bwrap
async def test_without_a_conclusion_its_last_words_are_shown(gate, proj, log):
    ui, out = make(gate, log, [bash("echo 1 > ok"), Say("I made the file.\nCHECK: test -e ok")])
    await ui.command(":goal make ok")
    end = out.getvalue().split("goal reached")[1]
    assert "  │ I made the file." in end and "  │ CHECK" not in end


@needs_bwrap
async def test_a_goal_that_stops_has_one_too(gate, proj, log):
    ui, out = make(gate, log, [Say("CONCLUSION:\nHalf of it works.\nSTOP: needs you, which key?")])
    await ui.command(":check false")
    await ui.command(":goal x")
    end = out.getvalue().split("goal not reached")[1]
    assert end.index("  │ Half of it works.") < end.index(":goal continue <your answer>")


async def test_show(gate, log):
    ui, out = make(gate, log, [])
    await ui.command(":show")
    assert "no long output yet" in out.getvalue()
    ui.r.folds.add("one", "first")
    ui.r.folds.add("two", "second")
    for arg, want in (("", "two\n  │ second"), (" 2", "one\n  │ first"), (" 3", "only 2"), (" 0", "usage"), (" ²", "usage"), (" x", "usage")):
        out.truncate(0)
        await ui.command(":show" + arg)
        assert want in out.getvalue(), arg
